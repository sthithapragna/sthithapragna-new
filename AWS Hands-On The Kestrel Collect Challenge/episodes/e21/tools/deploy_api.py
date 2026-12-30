#!/usr/bin/env python3
"""Deploy the API's code to Lambda, then check the new code is the one answering.

    python tools/deploy_api.py                   # build, deploy and check this commit
    python tools/deploy_api.py --dry-run         # build and zip, print the commands, deploy nothing
    python tools/deploy_api.py --allow-rollback  # deploy an older commit, on purpose

The pipeline runs this on every merge to main, after the tests pass
(.github/workflows/api.yml). In order:

1. Builds build/api/ with tools/build_api.py, which stamps the commit into it.
2. Zips it the same way every time, into build/api-deploy.zip.
3. Hands the zip to Lambda (update-function-code), and waits until Lambda
   says the update has finished.
4. Calls the function's health route directly. If it doesn't answer 200
   with this commit, the deploy fails, loudly: a smoke test.

Terraform creates the function and owns its settings. From episode 21 it
ignores the code, which only this script changes. Like tools/deploy.py, it
refuses a commit that isn't the newest on main, and code with uncommitted
changes.
"""
import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
BUILD = ROOT / "build" / "api"
ZIP = ROOT / "build" / "api-deploy.zip"
HEALTH_EVENT = {"rawPath": "/api/health", "requestContext": {"http": {"method": "GET"}}}


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, check=True,
                          capture_output=True, text=True).stdout.strip()


def run(cmd, dry_run=False):
    print("+ " + " ".join(cmd), flush=True)
    if dry_run:
        return ""
    res = subprocess.run([shutil.which("aws"), *cmd[1:]], capture_output=True, text=True)
    if res.returncode:
        sys.exit(f"Stopped: that command failed, so nothing after it ran.\n{res.stderr.strip()}\n"
                 "If it was a sign-in error on your own computer, run: aws login --profile collect-login")
    return res.stdout


def zip_folder(folder, target):
    """Zip a folder with fixed dates and modes, in name order: the same files
    always make the same zip, wherever it's built."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            info = zipfile.ZipInfo(path.relative_to(folder).as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, path.read_bytes())
    return target


def health_problem(answer, commit):
    """None if the function's answer is a healthy 200 from this commit, else what's wrong."""
    if not isinstance(answer, dict) or "errorMessage" in answer:
        return f"the function failed: {answer}"     # e.g. a missing package: it can't even start
    if answer.get("statusCode") != 200:
        return f"health answered {answer.get('statusCode')}: {answer.get('body')}"
    try:
        body = json.loads(answer.get("body") or "{}")
    except ValueError:
        return f"health's answer isn't JSON: {answer.get('body')}"
    if body.get("commit") != commit:
        return f"health says commit {body.get('commit')}, but we deployed {commit}"
    return None


def main():
    p = argparse.ArgumentParser(description="Deploy the API's code, then check it.")
    p.add_argument("--function", default=os.environ.get("COLLECT_API_FUNCTION", "collect-api"))
    p.add_argument("--dry-run", action="store_true", help="build and zip, print the commands, deploy nothing")
    p.add_argument("--allow-rollback", action="store_true",
                   help="deploy even though this isn't the newest commit on main")
    args = p.parse_args()

    if not shutil.which("aws") and not args.dry_run:
        sys.exit("The AWS CLI isn't on your PATH.")
    if git("status", "--porcelain", "--", "functions") and not args.dry_run:
        sys.exit("functions/ has uncommitted changes. Commit them first: "
                 "health reports the commit, so the code must match it.")
    head = git("rev-parse", "HEAD")
    tip = (git("ls-remote", "origin", "refs/heads/main").split() or [None])[0]
    if head != tip and not args.allow_rollback and not args.dry_run:
        sys.exit(f"This is commit {head[:12]}, but the newest on main is {(tip or 'unknown')[:12]}.\n"
                 "Deploying it would put older code live. If that's what you want, add --allow-rollback.")

    subprocess.run([sys.executable, str(ROOT / "tools" / "build_api.py")], check=True)
    commit = (BUILD / "build_info.py").read_text().split('"')[-2]
    zip_folder(BUILD, ZIP)
    print(f"{ZIP.relative_to(ROOT).as_posix()}: {ZIP.stat().st_size // 1024} KB, commit {commit}\n")

    run(["aws", "lambda", "update-function-code", "--function-name", args.function,
         "--zip-file", f"fileb://{ZIP.as_posix()}", "--query", "LastUpdateStatus", "--output", "text"],
        args.dry_run)
    run(["aws", "lambda", "wait", "function-updated-v2", "--function-name", args.function], args.dry_run)

    with tempfile.TemporaryDirectory() as tmp:
        event, out = pathlib.Path(tmp) / "event.json", pathlib.Path(tmp) / "answer.json"
        event.write_text(json.dumps(HEALTH_EVENT))
        run(["aws", "lambda", "invoke", "--function-name", args.function,
             "--cli-binary-format", "raw-in-base64-out", "--payload", f"fileb://{event.as_posix()}",
             str(out)], args.dry_run)
        if args.dry_run:
            print("\nDry run: nothing deployed.")
            return
        answer = json.loads(out.read_text() or "null")
    problem = health_problem(answer, commit)
    if problem:
        sys.exit(f"Deployed, but the smoke test failed: {problem}")
    print(f"\nDone. {args.function} answers health with commit {commit}.")


if __name__ == "__main__":
    main()
