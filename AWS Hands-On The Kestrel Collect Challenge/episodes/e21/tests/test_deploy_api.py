"""Tests for tools/deploy_api.py: the zip it makes, and how it reads the smoke test."""
import json
import pathlib
import sys
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import deploy_api  # noqa: E402


def test_the_same_files_make_the_same_zip(tmp_path):
    folder = tmp_path / "api"
    (folder / "pkg").mkdir(parents=True)
    (folder / "app.py").write_text("print('hi')\n")
    (folder / "pkg" / "x.py").write_text("x = 1\n")
    first = deploy_api.zip_folder(folder, tmp_path / "one.zip").read_bytes()
    (folder / "app.py").touch()                     # a new date on disk changes nothing
    second = deploy_api.zip_folder(folder, tmp_path / "two.zip").read_bytes()
    assert first == second
    assert zipfile.ZipFile(tmp_path / "one.zip").namelist() == ["app.py", "pkg/x.py"]


def test_the_smoke_test_wants_this_commit():
    healthy = {"statusCode": 200, "body": json.dumps({"ok": True, "commit": "1a2b3c4d5e6f"})}
    assert deploy_api.health_problem(healthy, "1a2b3c4d5e6f") is None
    assert "but we deployed" in deploy_api.health_problem(healthy, "999999999999")
    assert "answered 500" in deploy_api.health_problem({"statusCode": 500, "body": "{}"}, "1a2b3c4d5e6f")
    crashed = {"errorMessage": "Unable to import module 'app': No module named 'boto3'"}
    assert "failed" in deploy_api.health_problem(crashed, "1a2b3c4d5e6f")
