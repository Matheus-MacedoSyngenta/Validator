"""Exercise Graph intake with a fictitious library and the real batch-ingest path."""
import io
import json
import secrets
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

import pytest
from fastapi.testclient import TestClient

from d2dv.ingest import sharepoint
from d2dv.web.app import create_app
from test_rules import KITS


class KitLibrary:
    host = "pilot.sharepoint.com"
    library_url = "https://pilot.sharepoint.com/sites/QC/Shared%20Documents"
    link = library_url + "/Forms/AllItems.aspx?id=%2Fsites%2FQC%2FShared%20Documents%2FFixture"
    drive = "kit-drive"
    graph_path = "/v1.0/drives/" + drive
    folder_path = graph_path + "/items/folder/children"
    tenant = "11111111-1111-4111-8111-111111111111"
    client = "22222222-2222-4222-8222-222222222222"

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.secret = secrets.token_urlsafe()
        self.content = {"pdf": (KITS / "study_FICTITIOUS_FICTA-001.pdf").read_bytes(),
                        "output": (KITS / "sispa_output_FICTITIOUS.json").read_bytes()}
        self.error = ""
        self.calls: list[str] = []
        for key, value in {"DRIVE_ID": self.drive, "TENANT_ID": self.tenant, "CLIENT_ID": self.client,
                           "CLIENT_SECRET": self.secret}.items():
            monkeypatch.setenv("D2DV_SHAREPOINT_" + key, value)
        monkeypatch.setattr(sharepoint, "build_opener", lambda *_: self)

    def item(self, kind: str, code: str, name: str) -> dict:
        item = {"id": code, "name": name, kind: {}, "parentReference": {"driveId": self.drive}}
        if kind == "file":
            item["size"] = len(self.content[code])
        return item

    def open(self, request: Request, timeout: int) -> io.BytesIO:
        url = urlsplit(request.full_url)
        self.calls.append(url.path)
        if url.hostname == "login.microsoftonline.com":
            assert url.path == f"/{self.tenant}/oauth2/v2.0/token"
            assert parse_qs(request.data.decode())["client_secret"] == [self.secret]
            result = {"access_token": "fixture-access", "expires_in": 3600}
        elif url.hostname == "graph.microsoft.com":
            assert request.get_header("Authorization") == "Bearer fixture-access"
            assert request.get_method() == "GET"
            if url.path == self.graph_path + "/root":
                if self.error == "access":
                    raise HTTPError(request.full_url, 403, "Denied", {}, None)
                result = dict(self.item("folder", "root", "Documents"), webUrl=self.library_url)
            elif url.path == self.graph_path + "/root:/Fixture":
                result = self.item("folder", "folder", "Fixture")
            elif url.path.startswith("/v1.0/shares/u!") and url.path.endswith("/driveItem"):
                result = self.item("file", "pdf", "fixture.pdf")
                if self.error == "other drive":
                    result["parentReference"]["driveId"] = "different"
            elif url.path == self.folder_path and not url.query:
                next_link = ("https://outside.example/page" if self.error == "foreign pagination" else
                             "https://graph.microsoft.com" + self.folder_path + "?page=2")
                result = {"value": [self.item("file", "pdf", "fixture.pdf")], "@odata.nextLink": next_link}
            elif url.path == self.folder_path and url.query == "page=2":
                result = {"value": [self.item("folder", "nested", "outputs")]}
            elif url.path == self.graph_path + "/items/nested/children":
                result = {"value": [self.item("file", "output", "fixture_output.json")]}
            elif url.path.endswith("/content"):
                item = url.path.split("/")[-2]
                destination = "outside.example" if self.error == "foreign download" else self.host
                raise HTTPError(request.full_url, 302, "Found", {"Location": f"https://{destination}/download/{item}?signed=fixture"}, None)
            else:
                raise AssertionError(url.path)
        else:
            assert url.hostname == self.host and request.get_header("Authorization") is None
            item = url.path.split("/")[-1]
            if self.error == "truncated" and item == "pdf":
                return io.BytesIO(b"")
            return io.BytesIO(self.content[item])
        return io.BytesIO(json.dumps(result).encode())


def test_remote_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    library = KitLibrary(monkeypatch)
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as api:
        assert api.get("/api/sources/sharepoint").json() == {"available": True}
        schema = api.put("/api/uploads", params={"name": "schema.json"}, content=(KITS / "sispa_schema.json").read_bytes()).json()["upload"]
        payload = {"schema_upload": schema, "sharepoint_links": [library.link, "https://pilot.sharepoint.com/:b:/s/QC/opaque?e=fixture"]}
        result = api.post("/api/batches", json=payload)
        assert result.status_code == 201, result.text
        bid = result.json()["batch_id"]
        manifest = api.get(f"/api/batches/{bid}/manifest").json()
        assert manifest["approval"] is None
        pair, = [r for r in manifest["rows"] if r["kind"] == "pair"]
        assert (pair["original_pdf_name"], pair["original_output_name"]) == ("fixture.pdf", "fixture_output.json")
        assert pair["original_pdf_path"] == sharepoint.GRAPH + "/drives/kit-drive/items/pdf"
        assert (tmp_path / bid / "input" / "STY0001.pdf").read_bytes() == library.content["pdf"]
        for private in ("signed=fixture", "?e=fixture", "fixture-access", library.secret):
            assert private not in str(manifest)
        assert library.calls.count(library.graph_path + "/items/pdf/content") == 1


@pytest.mark.parametrize("failure", ["access", "truncated", "other drive", "foreign link", "foreign download", "foreign pagination"])
def test_failed_import_can_be_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    library = KitLibrary(monkeypatch)
    library.error = failure
    link = {"other drive": "https://pilot.sharepoint.com/:b:/s/QC/opaque",
            "foreign link": "https://outside.example/folder"}.get(failure, library.link)
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as api:
        if failure == "access":
            assert api.get("/api/sources/sharepoint").json()["available"] is False
        schema = api.put("/api/uploads", params={"name": "schema.json"}, content=(KITS / "sispa_schema.json").read_bytes()).json()["upload"]
        payload = {"schema_upload": schema, "sharepoint_links": [link]}
        assert api.post("/api/batches", json=payload).status_code == 400
        assert not list(tmp_path.iterdir())
        library.error = ""
        payload["sharepoint_links"] = [library.link]
        assert api.post("/api/batches", json=payload).status_code == 201


def test_unconfigured_source_is_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    for key in ("DRIVE_ID", "TENANT_ID", "CLIENT_ID", "CLIENT_SECRET"):
        monkeypatch.delenv("D2DV_SHAREPOINT_" + key, raising=False)
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as api:
        assert api.get("/api/sources/sharepoint").json()["available"] is False

