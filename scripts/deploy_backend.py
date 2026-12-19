"""Run with Python 3.12 as root by SSM on Amazon Linux 2023. No data resets."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

ROOT = Path("/opt/chagok")
CURRENT = ROOT / "current"
PREVIOUS = ROOT / "previous"
SERVICES = ["chagok-python.service", "chagok-spring.service"]
RID = re.compile(r"[0-9a-f]{24}")


def validate_runtime(dependency_profile=None):
    release = platform.freedesktop_os_release()
    if (release.get('ID'), release.get('VERSION_ID'), platform.machine(),
            sys.version_info[:2]) != ('amzn', '2023', 'x86_64', (3, 12)):
        raise ValueError('EC2 must use Amazon Linux 2023 x86_64 and Python 3.12.')
    if dependency_profile is not None:
        expected = {'system': 'Linux', 'machine': 'x86_64', 'python': '3.12',
                    'os_id': 'amzn', 'os_version': '2023', 'libc': 'glibc'}
        if any(dependency_profile.get(key) != value for key, value in expected.items()):
            raise ValueError('The dependency report was resolved for another platform.')
        current = platform.libc_ver()
        build_version = dependency_profile.get('libc_version', '')
        if not re.fullmatch(r'\d+(\.\d+)+', build_version):
            raise ValueError('Missing/invalid build glibc version.')
        if current[0] != 'glibc' or tuple(map(int, current[1].split('.'))) < tuple(map(int, build_version.split('.'))):
            raise ValueError('EC2 glibc is older than the dependency resolution environment.')


def run(*args):
    subprocess.run(list(args), check=True)


def identity(path):
    if not path or not path.exists():
        return None
    return json.loads((path / "release.json").read_text(encoding="utf-8"))["release_id"]


def target(link):
    if not link.is_symlink():
        return None
    value = link.resolve(strict=True)
    if ROOT / "releases" not in value.parents:
        raise ValueError("Release link points outside /opt/chagok/releases.")
    return value


def switch(link, destination):
    temporary = link.with_name(link.name + ".next")
    if temporary.is_symlink():
        temporary.unlink()
    temporary.symlink_to(destination, target_is_directory=True)
    temporary.replace(link)


def healthy():
    try:
        with urlopen("http://127.0.0.1:8000/plate/health", timeout=20) as response:
            model = json.load(response)
        if model.get("상태") != "ready" or model.get("엔진") != "onnx":
            return False
        try:
            with urlopen("http://127.0.0.1:8080/auth/user", timeout=5):
                return False
        except HTTPError as error:
            payload = json.load(error)
            return (error.code in (401, 403) and isinstance(payload, dict)
                    and payload.get('status') == error.code)
    except (OSError, ValueError, URLError):
        return False


def wait_healthy():
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        if healthy():
            return
        time.sleep(5)
    raise RuntimeError("Spring/Python/model readiness check timed out.")


def restart():
    run("systemctl", "restart", *SERVICES)
    wait_healthy()


def restore(old):
    if old:
        switch(CURRENT, old)
        restart()
    else:
        run("systemctl", "stop", *SERVICES)
        if CURRENT.is_symlink():
            CURRENT.unlink()


def extract(archive, destination):
    with tarfile.open(archive, "r:gz") as tar:
        # Python 3.12 data filter rejects absolute/traversal paths and unsafe links.
        tar.extractall(destination, filter="data")


def fetch(bucket, key, destination):
    run("aws", "s3", "cp", f"s3://{bucket}/{key}", str(destination), "--only-show-errors")


def activate(bucket, release_id, models_uri, previous_id=''):
    old = target(CURRENT)
    if identity(old) == release_id:
        wait_healthy()
        print("Requested backend version is already active.")
        return
    if identity(old) != (previous_id or None):
        raise RuntimeError('EC2 current release differs from the last successful S3 state.')
    for file in ("/etc/chagok/spring.env", "/etc/chagok/python.env"):
        if not Path(file).is_file():
            raise RuntimeError("Bootstrap/environment configuration is missing: " + file)
        if "REPLACE_" in Path(file).read_text(encoding="utf-8"):
            raise RuntimeError("Replace the private environment placeholders first: " + file)
    work = Path(tempfile.mkdtemp(prefix=release_id + ".", dir=ROOT / "releases"))
    prefix = f"releases/{release_id}"
    archive = work / "backend.tar.gz"
    fetch(bucket, prefix + "/backend.tar.gz", archive)
    checksum_file = work / "backend.tar.gz.sha256"
    fetch(bucket, prefix + "/backend.tar.gz.sha256", checksum_file)
    expected = checksum_file.read_text(encoding="ascii").split()[0]
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise RuntimeError("Invalid backend checksum.")
    if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        raise RuntimeError("Backend checksum mismatch.")
    extract(archive, work)
    if identity(work) != release_id:
        raise RuntimeError("Backend manifest mismatch.")
    validate_runtime(json.loads((work / 'python/dependency-platform.json').read_text(encoding='utf-8')))

    # Models are versioned separately and retained with this release for rollback.
    models = work / "models"
    run("aws", "s3", "sync", models_uri, str(models), "--only-show-errors")
    required = [
        "model/slot.onnx", "model/car_seg.onnx", "model/car_obb.onnx",
        "model/yolo26l-seg.onnx",
        "model/model.onnx", "model/model.onnx.data",
        "chagokdata/results/현승/onnx/plate_yolo.onnx",
        "chagokdata/results/현승/onnx/plate_ocr.onnx",
        "chagokdata/results/현승/onnx/ocr_chars.json",
    ]
    for name in required:
        if not (models / name).is_file():
            raise RuntimeError("Required model missing: " + name)
    model_link = work / "python/model"
    # The archive excludes model weights; replace its optional empty directory safely.
    if model_link.is_dir() and not model_link.is_symlink():
        if any(model_link.iterdir()):
            raise RuntimeError("Unexpected content in packaged python/model.")
        model_link.rmdir()
    if not model_link.exists():
        model_link.symlink_to(models / "model", target_is_directory=True)
    run("/usr/bin/python3.12", "-m", "venv", str(work / "venv"))
    run(str(work / "venv/bin/python"), "-m", "pip", "install", "--only-binary=:all:",
        "--require-hashes", "--extra-index-url", "https://download.pytorch.org/whl/cpu",
        "-r", str(work / "python/requirements.lock"))
    run("chown", "-R", "chagok:chagok", str(work))

    if old:
        switch(PREVIOUS, old)
    switched = False

    def terminate(_number, _frame):
        raise RuntimeError("Deployment command was interrupted.")

    previous_term = signal.signal(signal.SIGTERM, terminate)
    previous_int = signal.signal(signal.SIGINT, terminate)
    try:
        switch(CURRENT, work)
        switched = True
        restart()
    except BaseException:
        if switched:
            print("Readiness failed; restoring the previous backend version.", file=sys.stderr)
            restore(old)
        raise
    finally:
        signal.signal(signal.SIGTERM, previous_term)
        signal.signal(signal.SIGINT, previous_int)
    print("Backend activated: " + release_id)


def rollback(release_id, previous_id):
    current = target(CURRENT)
    if identity(current) == (previous_id or None):
        print("Previous backend is already active.")
        return
    if identity(current) != release_id:
        raise RuntimeError("Refusing to roll back an unrelated active release.")
    old = target(PREVIOUS) if previous_id else None
    if identity(old) != (previous_id or None):
        raise RuntimeError("Previous backend version does not match rollback state.")
    restore(old)
    print("Backend rollback completed.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["activate", "rollback"])
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--release-id", required=True)
    parser.add_argument("--models-uri", default="")
    parser.add_argument("--previous-id", default="")
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("SSM must run the deployment command as root.")
    if not RID.fullmatch(args.release_id):
        raise SystemExit("Invalid release ID.")
    if args.previous_id and not RID.fullmatch(args.previous_id):
        raise SystemExit("Invalid previous release ID.")
    if args.mode == "activate" and not args.models_uri.startswith("s3://"):
        raise SystemExit("A versioned S3 model prefix is required.")
    validate_runtime()
    (ROOT / "releases").mkdir(parents=True, exist_ok=True)
    import fcntl
    with open("/var/lock/chagok-deploy.lock", "w", encoding="ascii") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.mode == "activate":
            activate(args.bucket, args.release_id, args.models_uri, args.previous_id)
        else:
            rollback(args.release_id, args.previous_id)


if __name__ == "__main__":
    main()

