"""Local pilot API acceptance using fictitious study files."""
import io
import json
import time
from pathlib import Path
from zipfile import ZipFile

import pytest
import respx
import yaml
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from d2dv.config.settings import load_settings
from d2dv.engine.store import approved_inputs
from d2dv.web.app import create_app
from d2dv.web.hosted import create_hosted_app
from test_batch_outputs import simulated
from test_engine import prepare
from test_rules import KITS, ROOT


def test_exclude_and_local_origin(tmp_path: Path) -> None:
    folder = prepare(tmp_path, 2, approve=False)
    with TestClient(create_app(folder.parent), base_url="http://127.0.0.1") as web:
        api = "/api/batches/" + folder.name
        assert web.post(api + "/approve", json={}, headers={"Origin": "https://other.example"}).status_code == 403
        assert web.put("/api/uploads", params={"name": "../invalid.pdf"}, content=b"data").status_code == 400
        assert web.post(api + "/commands", json={"action":"run"}).status_code == 409
        result = web.post(api + "/approve", json={"exclude":["STY0002"]})
        assert result.json()["approved_studies"] == ["STY0001"]
        assert approved_inputs(folder)[1] == ["STY0001"]
        assert web.post(api + "/commands", json={"action":"cancel"}).status_code == 202
        assert web.get(api).json()["state"] == "cancelled"
        assert web.post(api + "/commands", json={"action":"run"}).status_code == 409


@pytest.fixture
def hosted_origin(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.delenv("D2DV_EPHEMERAL_STORAGE", raising=False)
    origin = "https://pilot.example.test"
    monkeypatch.delenv("D2DV_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setenv("RENDER_EXTERNAL_URL", origin)
    monkeypatch.delenv("D2DV_PILOT_PASSWORD", raising=False)
    monkeypatch.setenv("PORTKEY_API_KEY", "offline-web-kit")
    return origin


@pytest.mark.parametrize("hosted", [False, True], ids=["local-files", "hosted-zip"])
def test_upload_run_review_and_export(tmp_path: Path, hosted_origin: str, hosted: bool) -> None:
    config = ROOT / "config/settings.yaml"
    root = tmp_path / "batches"
    app = create_hosted_app(root) if hosted else create_app(root, config)
    with TestClient(app, base_url=hosted_origin if hosted else "http://127.0.0.1") as web:
        if hosted:
            web.headers["Origin"] = hosted_origin

        def upload(name: str, source: str) -> str:
            return web.put("/api/uploads", params={"name":name}, content=(KITS/source).read_bytes()).json()["upload"]

        if hosted:
            stream = io.BytesIO()
            with ZipFile(stream, "w") as archive:
                archive.write(KITS/"study_FICTITIOUS_FICTA-001.pdf", "fixture.pdf")
                archive.write(KITS/"sispa_output_FICTITIOUS.json", "fixture_output.json")
            files = [web.put("/api/uploads", params={"name": "kit.zip"}, content=stream.getvalue()).json()["upload"]]
        else:
            files = [upload("fixture.pdf","study_FICTITIOUS_FICTA-001.pdf"),
                     upload("fixture_output.json","sispa_output_FICTITIOUS.json")]
        result = web.post("/api/batches", json={"uploads":files, "schema_upload":upload("schema.json","sispa_schema.json")})
        bid = result.json()["batch_id"]
        api = "/api/batches/" + bid
        assert web.get("/api/batches").json()[0]["state"] == "awaiting_approval"
        assert web.get(api+"/manifest").json()["rows"]
        assert web.post(api+"/approve",json={"include_medium":True}).is_success
        with respx.mock(assert_all_mocked=False) as router:
            router.post(str(load_settings(config).portkey.base_url)+"/chat/completions").mock(side_effect=simulated)
            assert web.post(api+"/commands", json={"action":"run"}).is_success
            for _ in range(200):
                time.sleep(.1)
                s = web.get(api).json()
                if s["state"] == "completed" or s["error"]:
                    break
        assert s["counts"] == {"completed":1}, s
        assert web.get(api+"/views/summary").json()["totals"]["REVIEW"] == 1
        data = web.get(api+"/views/detailed").json()
        row = next(r for r in data["review_queue"] if r["critical"] and r["outcome"] == "review")
        field = row["field"]
        history = api+"/history/STY0001"
        report = web.get(api+"/studies/STY0001/report").content
        assert web.get(api+"/studies/STY0001/organized").is_success
        assert json.loads(report)["study_code"] == "STY0001"
        assert "Final - Stage 1" in web.get("/viewer/"+bid+"/STY0001").text
        h = web.get(history,params={"field":field}).json()
        payload = dict(study="STY0001",field=field,report_hash=h["report_hash"],revision=0,
                       reviewer="Kit reviewer",role="reviewer",note="Kit assessment",action="Validator wrong")
        def save(**changes) -> None:
            payload.update(changes)
            r = web.post(api+"/reviews",json=payload)
            assert r.is_success, r.text
            payload["revision"] = r.json()["revision"]
        save()
        state = web.get(api+"/reviews").json()
        assert state["marks"][0]["mark"] == "Pending specialist" and state["metrics"]["adjudicated"] == 0
        assert web.post(api+"/reviews",json={**payload,"revision":0}).status_code == 409
        assert web.post(api+"/reviews",json={**payload,"action":"Confirm"}).status_code == 409
        save(action="Confirm",role="specialist",reviewer="Kit specialist")
        assert web.get(api+"/reviews").json()["metrics"]["false_error_rate_pct"] == 100
        with io.BytesIO(web.get(api+"/excel").content) as stream:
            book = load_workbook(stream, read_only=True)
            rows = list(book["Review queue"].values)
            assert any(r[rows[0].index("Mark")] == "Validator wrong" for r in rows[1:])
            book.close()
        save(action="Undo")
        assert web.get(api+"/reviews").json()["marks"][0]["mark"] == "Pending specialist"
        save(action="Undo")
        assert web.get(api+"/reviews").json()["marks"][0]["mark"] is None
        save(action="Not sure")
        save(action="Error confirmed")
        assert web.get(api+"/reviews").json()["metrics"] == {"adjudicated":1,"validator_wrong":0,"false_error_rate_pct":0}
        assert len(web.get(history, params={"field":field}).json()["events"]) == 6
        assert web.get(api+"/studies/STY0001/report").content == report
    if hosted:
        with TestClient(create_hosted_app(root), base_url=hosted_origin) as restarted:
            assert restarted.get(api).json()["state"] == "completed"
            assert restarted.get(api+"/reviews").json()["marks"][0]["mark"] == "Error confirmed"
            assert restarted.get(api+"/studies/STY0001/report").content == report


@pytest.mark.parametrize("previous_deployment", [False, True], ids=["new", "upgraded"])
def test_hosted_opens_without_login(tmp_path: Path, hosted_origin: str, monkeypatch: pytest.MonkeyPatch,
                                    previous_deployment: bool) -> None:
    if previous_deployment:
        monkeypatch.setenv("D2DV_PILOT_PASSWORD", "unused-legacy-setting")
    with TestClient(create_hosted_app(tmp_path), base_url=hosted_origin) as web:
        assert web.get("/healthz", headers={"Host": "internal.example.test"}).json() == {"status": "ok"}
        for path in ("/", "/static/app.js", "/api/batches"):
            response = web.get(path)
            assert response.status_code == 200
            assert "www-authenticate" not in response.headers
        assert web.get("/api/workspace").json() == {"server_folders": False, "temporary_storage": False}
        assert web.get("/", headers={"Host": "foreign.example.test"}).status_code == 400
        assert web.put("/api/uploads?name=kit.txt", headers={"Origin": "https://elsewhere.example.test"}).status_code == 403


@pytest.mark.parametrize("setting", ["RENDER_EXTERNAL_URL", "PORTKEY_API_KEY"])
def test_hosted_requires_configuration(tmp_path: Path, hosted_origin: str, monkeypatch: pytest.MonkeyPatch,
                                       setting: str) -> None:
    monkeypatch.delenv(setting)
    with pytest.raises(ValueError, match=setting):
        create_hosted_app(tmp_path)


def test_free_blueprint_uses_temporary_storage(tmp_path: Path, hosted_origin: str, monkeypatch: pytest.MonkeyPatch) -> None:
    service, = yaml.safe_load((ROOT / "render.yaml").read_bytes())["services"]
    assert service["plan"] == "free" and "disk" not in service
    storage = next(v["value"] for v in service["envVars"] if v["key"] == "D2DV_EPHEMERAL_STORAGE")
    monkeypatch.setenv("D2DV_EPHEMERAL_STORAGE", storage)
    with TestClient(create_hosted_app(tmp_path), base_url=hosted_origin) as web:
        assert web.get("/api/workspace").json() == {"server_folders": False, "temporary_storage": True}


def test_hosted_refuses_http(tmp_path: Path, hosted_origin: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("D2DV_PUBLIC_ORIGIN", "http://pilot.example.test")
    with pytest.raises(ValueError, match="HTTPS origin"):
        create_hosted_app(tmp_path)


def test_declared_pairs_from_producer(tmp_path: Path) -> None:
    root = tmp_path / "batches"
    with TestClient(create_app(root), base_url="http://127.0.0.1") as web:
        def upload(name: str, content: bytes) -> str:
            return web.put("/api/uploads", params={"name": name}, content=content).json()["upload"]

        pdf = (KITS / "study_FICTITIOUS_FICTA-001.pdf").read_bytes()
        alpha = upload("alpha.pdf", pdf)
        beta = upload("beta.pdf", pdf + b"\n")
        first = upload("alpha.json", b'{"name":"first"}')
        second = upload("beta.json", b'{"name":"second"}')
        schema = upload("schema.json", (KITS / "sispa_schema.json").read_bytes())
        pairs = [{"study": alpha, "output": second}, {"study": beta, "output": first}]
        for invalid in ([pairs[0], pairs[0]], [{"study": second, "output": alpha}]):
            assert web.post("/api/batches", json={"schema_upload": schema, "pairs": invalid}).status_code == 400
            assert web.get("/api/batches").json() == []
        payload = {"schema_upload": schema, "pairs": pairs}
        result = web.post("/api/batches", json=payload)
        assert result.status_code == 201, result.text
        api = "/api/batches/" + result.json()["batch_id"]
        manifest = web.get(api + "/manifest").json()
        assert manifest["approval"] is None
        assert [(r["original_pdf_name"], r["original_output_name"], r["paired_by"]) for r in manifest["rows"]
                if r["kind"] == "pair"] == [("alpha.pdf", "beta.json", "producer manifest"),
                                             ("beta.pdf", "alpha.json", "producer manifest")]
        assert web.post(api + "/commands", json={"action": "run"}).status_code == 409
        assert web.post("/api/batches", json=payload).status_code == 400
        assert web.post(api + "/approve", json={}).json()["approved_studies"] == ["STY0001", "STY0002"]


def test_ordered_upload_selection_with_an_invalid_output(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as web:
        def upload(name: str, data: bytes) -> str:
            return web.put("/api/uploads", params={"name": name}, content=data).json()["upload"]

        pdf = (KITS / "study_FICTITIOUS_FICTA-001.pdf").read_bytes()
        studies = [upload(name, pdf + b"\n" * index) for index, name in enumerate(["z.pdf", "b.pdf", "a.pdf"])]
        outputs = [upload("red.json", b'{"kit":1}'), upload("broken.json", b"{"), upload("blue.json", b'{"kit":3}')]
        schema = upload("schema.json", (KITS / "sispa_schema.json").read_bytes())
        body = {"study_uploads": studies, "output_uploads": outputs, "schema_upload": schema}
        for invalid in ({"output_uploads": [studies[0]]}, {"study_uploads": outputs, "output_uploads": studies},
                        {"uploads": studies}):
            assert web.post("/api/batches", json={**body, **invalid}).status_code == 400
        result = web.post("/api/batches", json=body)
        assert result.status_code == 201, result.text
        bid = result.json()["batch_id"]
        api = "/api/batches/" + bid
        rows = web.get(api + "/manifest").json()["rows"]
        assert [(r["original_pdf_name"], r["original_output_name"]) for r in rows if r["code"]] == [
            ("z.pdf", "red.json"), ("b.pdf", ""), ("a.pdf", "blue.json")]
        assert any(r["original_name"] == "broken.json" and r["reason"] == "invalid JSON" for r in rows)
        pair_rows = [r for r in rows if r["kind"] == "pair"]
        assert all(r["confidence"] == "medium" and r["paired_by"] == "upload order" for r in pair_rows)
        reused = {r["code"]: pair_rows[0]["output_sha256"] for r in pair_rows}
        assert web.post(api + "/approve", json={"assignments": reused}).status_code == 409
        assert web.post(api + "/approve", json={"include_medium": True, "exclude": ["STY0001"]}).is_success
        assert approved_inputs(tmp_path / bid)[1] == ["STY0003"]


def test_local_delivery_sender(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from submit_d2d_batch import submit

    delivery = tmp_path / "delivery.json"
    delivery.write_text(json.dumps({"schema_file": str(KITS / "sispa_schema.json"), "pairs": [
        {"study": str(KITS / "study_FICTITIOUS_FICTA-001.pdf"), "output": str(KITS / "sispa_output_FICTITIOUS.json")}
    ]}))
    with TestClient(create_app(tmp_path / "batches"), base_url="http://127.0.0.1") as web:
        bid = submit(delivery, web)
        assert web.get("/api/batches/" + bid).json()["state"] == "awaiting_approval"


def test_private_preview_origin_and_uploads(tmp_path: Path) -> None:
    origin = "https://pilot.example.test"
    root = tmp_path / "pilot"
    with TestClient(create_app(root, preview_origin=origin), base_url="http://127.0.0.1:8010") as web:
        # A private proxy can preserve the external Host or rewrite it to loopback.
        for host in ("pilot.example.test", "localhost:8010"):
            headers = {"Host": host, "Origin": origin}
            assert web.get("/api/workspace", headers=headers).json() == {"server_folders": False, "temporary_storage": False}
            response = web.post("/api/batches", headers=headers, json={"folders": ["."], "schema_path": "schema.json"})
            assert response.status_code == 400
            assert "Upload the batch files" in response.json()["detail"]
        assert web.get("/", headers={"Host": "foreign.example.test"}).status_code == 400
        blocked = web.put("/api/uploads?name=kit.txt", content=b"kit", headers={"Origin": "https://foreign.example.test"})
        assert blocked.status_code == 403
        assert web.get("/api/sources/sharepoint").json()["available"] is False
        uploads = []
        for name, source in [("fixture.pdf", "study_FICTITIOUS_FICTA-001.pdf"),
                             ("fixture_output.json", "sispa_output_FICTITIOUS.json"), ("schema.json", "sispa_schema.json")]:
            uploads.append(web.put("/api/uploads", params={"name": name}, content=(KITS / source).read_bytes(),
                                   headers={"Origin": origin}).json()["upload"])
        response = web.post("/api/batches", headers={"Origin": origin}, json={"uploads": uploads[:2], "schema_upload": uploads[2]})
        assert response.status_code == 201, response.text
        bid = response.json()["batch_id"]
    with TestClient(create_app(root, preview_origin=origin), base_url=origin) as restarted:
        manifest = restarted.get(f"/api/batches/{bid}/manifest").json()
        assert manifest["approval"] is None
        assert any(r["kind"] == "pair" and r["original_pdf_name"] == "fixture.pdf" for r in manifest["rows"])


@pytest.mark.parametrize("origin", ["http://public.example", "https://*.example", "https://example.test/path"])
def test_private_preview_requires_an_exact_https_origin(tmp_path: Path, origin: str) -> None:
    with pytest.raises(ValueError, match="HTTPS origin"):
        create_app(tmp_path, preview_origin=origin)
