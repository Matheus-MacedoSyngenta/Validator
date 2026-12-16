"""Exercise the local site from actual browser file inputs through a saved assessment."""
import shutil
import socket
import subprocess
import threading
from tempfile import TemporaryDirectory
import time
from pathlib import Path
from zipfile import ZipFile

import pytest
import respx
import uvicorn

from d2dv.config.settings import load_settings
from d2dv.web.app import create_app
from test_batch_outputs import simulated
from test_rules import KITS, ROOT


def run_browser_kit(root: Path) -> str:
    browser = next((p for p in [shutil.which("chromium"), shutil.which("google-chrome"), shutil.which("msedge"),
                    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"] if p and Path(p).exists()), None)
    if not browser:
        pytest.skip("Chromium or Edge is required for web acceptance")
    inputs = root / "inputs"
    inputs.mkdir(parents=True)
    for src, name in [("study_FICTITIOUS_FICTA-001.pdf", "fixture.pdf"),
                      ("sispa_output_FICTITIOUS.json","fixture_output.json"), ("sispa_schema.json","sispa_schema.json")]:
        shutil.copyfile(KITS / src, inputs / name)
    with ZipFile(root / "study-kit.zip", "w") as archive:
        archive.write(inputs / "fixture.pdf", "studies/fixture.pdf")
        archive.write(inputs / "fixture_output.json", "outputs/fixture_output.json")
    (root / "another.pdf").write_bytes((inputs / "fixture.pdf").read_bytes() + b"\n")
    (root / "other.json").write_text('{"kit": 2}', encoding="utf-8")
    config = ROOT / "config/settings.yaml"
    app = create_app(root / "batches", config)
    with TemporaryDirectory(ignore_cleanup_errors=True) as profile, socket.socket() as sock, respx.mock(assert_all_mocked=True) as router:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        router.post(str(load_settings(config).portkey.base_url)+"/chat/completions").mock(side_effect=simulated)
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets":[sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.05)
            args = ["node", str(ROOT/"tests/browser_smoke.cjs"), f"http://127.0.0.1:{port}", browser,
                    str(inputs.resolve()), str((root/"screenshots").resolve()), profile]
            result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=120)
            assert result.returncode == 0, result.stderr
            assert len(list((root/"screenshots").glob("*.png"))) == 8
            return result.stdout.strip()
        finally:
            server.should_exit = True
            thread.join(timeout=15)


def test_browser_kit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PORTKEY_API_KEY", "offline-kit")
    from test_sharepoint import KitLibrary
    library = KitLibrary(monkeypatch)
    assert "completed" in run_browser_kit(tmp_path)
    assert not library.calls
