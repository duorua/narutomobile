import runpy
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from zipfile import BadZipFile, ZipFile

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "ci" / "configure.py"


@pytest.fixture
def ocr(tmp_path, monkeypatch):
    # The script imports a top-level utils module. Keep it separate from agent/utils.
    monkeypatch.setitem(sys.modules, "utils", SimpleNamespace(assets_dir=tmp_path))
    configure = runpy.run_path(str(SCRIPT))["configure_ocr_model"]
    return configure, tmp_path / "resource" / "base" / "model" / "ocr"


def download(_url, path):
    with ZipFile(path, "w") as archive:
        for name in ("det.onnx", "rec.onnx", "keys.txt"):
            archive.writestr(name, name)


@pytest.mark.parametrize(
    ("failure", "error"),
    [("timeout", TimeoutError), ("bad_zip", BadZipFile), ("missing", ValueError), ("empty", ValueError)],
)
def test_retry_after_failed_download(ocr, monkeypatch, failure, error):
    configure, directory = ocr

    def broken_download(_url, path):
        if failure == "timeout":
            raise TimeoutError
        if failure == "bad_zip":
            path.write_bytes(b"truncated")
            return
        with ZipFile(path, "w") as archive:
            archive.writestr("det.onnx", "det")
            archive.writestr("keys.txt", "keys")
            if failure == "empty":
                archive.writestr("rec.onnx", b"")

    monkeypatch.setattr(urllib.request, "urlretrieve", broken_download)
    with pytest.raises(error):
        configure()
    assert not directory.exists()
    assert not (directory.parent / "ocr.zip").exists()

    monkeypatch.setattr(urllib.request, "urlretrieve", download)
    configure()
    assert (directory / "rec.onnx").read_text() == "rec.onnx"


def test_repair_incomplete_directory_once(ocr, monkeypatch):
    configure, directory = ocr
    directory.mkdir(parents=True)
    (directory / "det.onnx").write_bytes(b"local")
    (directory / "keys.txt").touch()

    monkeypatch.setattr(urllib.request, "urlretrieve", download)
    configure()
    assert (directory / "det.onnx").read_bytes() == b"local"
    assert (directory / "keys.txt").read_text() == "keys.txt"
    assert (directory / "rec.onnx").read_text() == "rec.onnx"

    monkeypatch.setattr(urllib.request, "urlretrieve", lambda *_: pytest.fail("unexpected download"))
    configure()
