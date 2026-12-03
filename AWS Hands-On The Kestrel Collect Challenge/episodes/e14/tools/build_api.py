#!/usr/bin/env python3
"""Build the API's Lambda package in build/api/.

    python tools/build_api.py

Copies functions/api/*.py and installs functions/api/requirements.txt for
Lambda's platform (Linux, arm64, Python 3.14). Terraform zips the folder.
Line endings are written as LF, so a Windows checkout builds the same zip
as the pipeline does, and Terraform sees no change between them.
"""
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "functions" / "api"
OUT = ROOT / "build" / "api"


def main():
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    for source in sorted(SRC.glob("*.py")):
        text = source.read_text(encoding="utf-8").replace("\r\n", "\n")
        (OUT / source.name).write_bytes(text.encode("utf-8"))
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-compile",
                    "--target", str(OUT), "--platform", "manylinux2014_aarch64",
                    "--implementation", "cp", "--python-version", "3.14",
                    "--only-binary=:all:", "-r", str(SRC / "requirements.txt")], check=True)
    files = sum(1 for p in OUT.rglob("*") if p.is_file())
    print(f"build/api: {files} files")


if __name__ == "__main__":
    main()
