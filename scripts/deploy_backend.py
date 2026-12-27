"""Run with Python 3.12 as root by SSM on Amazon Linux 2023. No data resets."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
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
RELEASE_DIRECTORY = re.compile(r"[0-9a-f]{24}\.[a-z0-9_]{8}")


class BackendRestoreError(RuntimeError):
    """Keep release files when service recovery could not be completed."""


def load_environment(path='/etc/chagok/spring.env'):
    """Read the one-assignment-per-line EnvironmentFile format used by our templates."""
    values = {}
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith(('#', ';')):
            continue
        key, separator, raw = line.partition('=')
        if not separator or not re.fullmatch(r'[A-Z_][A-Z0-9_]*', key.strip()):
            raise ValueError('Use one KEY=value assignment per line in the private environment file.')
        parts = shlex.split(raw, comments=False, posix=True)
        if len(parts) > 1:
            raise ValueError('Quote environment values that contain spaces: ' + key.strip())
        values[key.strip()] = parts[0] if parts else ''
    return values


def validate_spring_environment(scope='spring'):
    values = load_environment()
    required = ['SPRING_DATASOURCE_URL', 'SPRING_DATASOURCE_USERNAME',
                'SPRING_DATASOURCE_PASSWORD', 'JWT_SECRET', 'APP_CORS_ALLOWED_ORIGIN']
    if any(not values.get(key) or 'REPLACE_' in values[key] for key in required):
        raise RuntimeError('Fill the Spring datasource, JWT and web origin settings in /etc/chagok/spring.env.')
    if not values['SPRING_DATASOURCE_URL'].startswith('jdbc:postgresql://'):
        raise RuntimeError('This deployment requires a PostgreSQL JDBC URL.')
    if not values['APP_CORS_ALLOWED_ORIGIN'].startswith('https://'):
        raise RuntimeError('APP_CORS_ALLOWED_ORIGIN must use the public HTTPS web origin.')
    if values.get('AUTH_COOKIE_SECURE') != 'true':
        raise RuntimeError('Set AUTH_COOKIE_SECURE=true for the HTTPS web login.')
    mode = values.get('SPRING_JPA_HIBERNATE_DDL_AUTO', 'validate')
    if mode not in (('validate', 'update') if scope == 'spring' else ('validate',)):
        raise RuntimeError('Use validate for deployments; update is allowed only for initial Spring-only setup.')
    return values


def release_scope(path):
    if not path:
        return None
    value = json.loads((path / 'release.json').read_text(encoding='utf-8'))
    scope = value.get('deployment_scope', 'all')
    if scope not in ('all', 'spring'):
        raise ValueError('Unknown backend release scope.')
    return scope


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


def cleanup_releases():
    """Prune managed release folders while the caller holds the deployment lock."""
    releases = ROOT / 'releases'
    try:
        if releases.is_symlink():
            raise ValueError('The releases directory must not be a symbolic link.')
        directory = releases.resolve(strict=True)
        protected = set()
        for link in (CURRENT, PREVIOUS):
            if link.exists() and not link.is_symlink():
                raise ValueError('Cannot safely inspect release reference: ' + str(link))
            value = target(link)
            if value is not None:
                protected.add(value)
        candidates = sorted(releases.iterdir())
    except (OSError, ValueError, RuntimeError) as error:
        print('Release cleanup skipped: ' + str(error), file=sys.stderr)
        return

    for candidate in candidates:
        try:
            if (not RELEASE_DIRECTORY.fullmatch(candidate.name)
                    or candidate.is_symlink() or not candidate.is_dir()):
                continue
            resolved = candidate.resolve(strict=True)
            if resolved.parent != directory:
                continue
            if any(resolved == value or resolved in value.parents for value in protected):
                continue
            shutil.rmtree(resolved)
            print('Removed unused backend release: ' + candidate.name)
        except (OSError, ValueError, RuntimeError) as error:
            # Cleanup errors must not hide the original installation/startup failure.
            print('Could not remove unused backend release ' + candidate.name + ': '
                  + str(error), file=sys.stderr)


def switch(link, destination):
    temporary = link.with_name(link.name + ".next")
    if temporary.is_symlink():
        temporary.unlink()
    temporary.symlink_to(destination, target_is_directory=True)
    temporary.replace(link)


def healthy(scope='all'):
    try:
        if scope == 'all':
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


def wait_healthy(scope='all'):
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        if healthy(scope):
            return
        time.sleep(5)
    raise RuntimeError('Backend readiness check timed out for scope: ' + scope)


def restart():
    scope = release_scope(target(CURRENT))
    services = ['chagok-spring.service'] if scope == 'spring' else SERVICES
    run('systemctl', 'restart', *services)
    wait_healthy(scope)


def restore(old):
    active_scope = release_scope(target(CURRENT))
    if old:
        switch(CURRENT, old)
        if release_scope(old) == 'spring' and active_scope == 'all':
            # A failed first full deployment may have started Python before restoring Spring.
            run('systemctl', 'stop', 'chagok-python.service')
        restart()
    else:
        services = ['chagok-spring.service'] if active_scope == 'spring' else SERVICES
        run('systemctl', 'stop', *services)
        if CURRENT.is_symlink():
            CURRENT.unlink()


def extract(archive, destination):
    with tarfile.open(archive, "r:gz") as tar:
        # Python 3.12 data filter rejects absolute/traversal paths and unsafe links.
        tar.extractall(destination, filter="data")


def fetch(bucket, key, destination):
    run("aws", "s3", "cp", f"s3://{bucket}/{key}", str(destination), "--only-show-errors")


def activate(bucket, release_id, models_uri, previous_id='', scope='all'):
    old = target(CURRENT)
    if identity(old) == release_id:
        wait_healthy(scope)
        print("Requested backend version is already active.")
        return
    if identity(old) != (previous_id or None):
        raise RuntimeError('EC2 current release differs from the last successful S3 state.')
    if scope == 'spring' and old and release_scope(old) != 'spring':
        raise RuntimeError('Spring-only is an initial deployment stage. Use all after a full backend deployment.')
    files = ['/etc/chagok/spring.env'] + (['/etc/chagok/python.env'] if scope == 'all' else [])
    for file in files:
        if not Path(file).is_file():
            raise RuntimeError("Bootstrap/environment configuration is missing: " + file)
        if scope == 'all' and "REPLACE_" in Path(file).read_text(encoding="utf-8"):
            raise RuntimeError("Replace the private environment placeholders first: " + file)
    validate_spring_environment(scope)
    # Recover space left by interrupted SSM commands before downloading another copy.
    cleanup_releases()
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
    if release_scope(work) != scope:
        raise RuntimeError('Backend bundle scope does not match the requested deployment.')
    if not (work / 'spring/app.jar').is_file():
        raise RuntimeError('The backend bundle has no executable Spring JAR.')

    if scope == 'all':
        validate_runtime(json.loads((work / 'python/dependency-platform.json').read_text(encoding='utf-8')))
        # Models are versioned separately and retained with this release for rollback.
        models = work / 'models'
        run('aws', 's3', 'sync', models_uri, str(models), '--only-show-errors')
        required = [
            'model/slot.onnx', 'model/car_seg.onnx', 'model/car_obb.onnx',
            'model/model.onnx', 'model/model.onnx.data',
            'model/plate/plate_yolo.onnx',
            'model/plate/plate_ocr.onnx',
            'model/plate/ocr_chars.json',
        ]
        for name in required:
            if not (models / name).is_file():
                raise RuntimeError('Required model missing: ' + name)
        model_link = work / 'python/model'
        if model_link.is_dir() and not model_link.is_symlink():
            if any(model_link.iterdir()):
                raise RuntimeError('Unexpected content in packaged python/model.')
            model_link.rmdir()
        if not model_link.exists():
            model_link.symlink_to(models / 'model', target_is_directory=True)
        run('/usr/bin/python3.12', '-m', 'venv', str(work / 'venv'))
        run(str(work / 'venv/bin/python'), '-m', 'pip', 'install', '--only-binary=:all:',
            '--require-hashes', '--extra-index-url', 'https://download.pytorch.org/whl/cpu',
            '-r', str(work / 'python/requirements.lock'))
    run("chown", "-R", "chagok:chagok", str(work))

    if old:
        switch(PREVIOUS, old)
    switched = False

    try:
        switch(CURRENT, work)
        switched = True
        restart()
    except BaseException:
        if switched:
            print("Readiness failed; restoring the previous backend version.", file=sys.stderr)
            try:
                restore(old)
            except BaseException as error:
                raise BackendRestoreError(
                    'Backend recovery failed; release folders were retained for inspection.'
                ) from error
        raise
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
    try:
        restore(old)
    except BaseException as error:
        raise BackendRestoreError(
            'Backend rollback failed; release folders were retained for inspection.'
        ) from error
    print("Backend rollback completed.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["activate", "rollback"])
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--release-id", required=True)
    parser.add_argument("--models-uri", default="")
    parser.add_argument("--previous-id", default="")
    parser.add_argument('--scope', choices=['all', 'spring'], default='all')
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("SSM must run the deployment command as root.")
    if not RID.fullmatch(args.release_id):
        raise SystemExit("Invalid release ID.")
    if args.previous_id and not RID.fullmatch(args.previous_id):
        raise SystemExit("Invalid previous release ID.")
    if args.mode == 'activate' and args.scope == 'all' and not args.models_uri.startswith('s3://'):
        raise SystemExit("A versioned S3 model prefix is required.")
    validate_runtime()
    (ROOT / "releases").mkdir(parents=True, exist_ok=True)
    import fcntl
    with open("/var/lock/chagok-deploy.lock", "w", encoding="ascii") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)

        def terminate(_number, _frame):
            raise RuntimeError("Deployment command was interrupted.")

        previous_term = signal.signal(signal.SIGTERM, terminate)
        previous_int = signal.signal(signal.SIGINT, terminate)
        cleanup_after = True
        try:
            if args.mode == "activate":
                activate(args.bucket, args.release_id, args.models_uri, args.previous_id, args.scope)
            else:
                rollback(args.release_id, args.previous_id)
        except BackendRestoreError:
            cleanup_after = False
            raise
        finally:
            signal.signal(signal.SIGTERM, previous_term)
            signal.signal(signal.SIGINT, previous_int)
            if cleanup_after:
                cleanup_releases()


if __name__ == "__main__":
    main()
