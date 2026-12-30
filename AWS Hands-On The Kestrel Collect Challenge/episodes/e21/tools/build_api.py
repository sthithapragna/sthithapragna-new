#!/usr/bin/env python3
"""Build the API's Lambda package in build/api/.

    python tools/build_api.py

Copies functions/api/*.py and installs functions/api/requirements.txt for
Lambda's platform (Linux, arm64, Python 3.14). Line endings are written as
LF, so a Windows checkout builds the same files as the pipeline does.

From episode 21 it also writes build_info.py into the package: the commit
it was built from, so GET /api/health can say which code is answering. A
build from a checkout with uncommitted changes to functions/ says so, with
"-dirty" on the end.
"""
import os
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "functions" / "api"
OUT = ROOT / "build" / "api"


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, check=True,
                          capture_output=True, text=True).stdout.strip()


def commit():
    """The commit this package is built from, as 12 characters."""
    try:
        sha = os.environ.get("GITHUB_SHA") or git("rev-parse", "HEAD")
        dirty = bool(git("status", "--porcelain", "--", "functions"))
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return sha[:12] + ("-dirty" if dirty else "")


def main():
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    for source in sorted(SRC.glob("*.py")):
        text = source.read_text(encoding="utf-8").replace("\r\n", "\n")
        (OUT / source.name).write_bytes(text.encode("utf-8"))
    built_from = commit()
    (OUT / "build_info.py").write_bytes(
        f'"""Written by tools/build_api.py. Not in Git."""\nCOMMIT = "{built_from}"\n'.encode("utf-8"))
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-compile",
                    "--target", str(OUT), "--platform", "manylinux2014_aarch64",
                    "--implementation", "cp", "--python-version", "3.14",
                    "--only-binary=:all:", "-r", str(SRC / "requirements.txt")], check=True)
    files = sum(1 for p in OUT.rglob("*") if p.is_file())
    print(f"build/api: {files} files, commit {built_from}")


if __name__ == "__main__":
    main()
