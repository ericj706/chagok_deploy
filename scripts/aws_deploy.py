"""AWS-side deployment orchestration. All external arguments use argv/JSON, not eval."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import urlopen

from release import emit, summary

STATE = Path("previous-state.json")
WEB_STATE = Path('previous-web-state.json')


def aws(*args, capture=True):
    result = subprocess.run(["aws", *args], check=True, text=True,
                            stdout=subprocess.PIPE if capture else None)
    return result.stdout.strip() if capture else ""


def read_json_state(bucket, key, destination):
    result = subprocess.run(
        ["aws", "s3api", "get-object", "--bucket", bucket, "--key", key, str(destination)],
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if result.returncode:
        if "NoSuchKey" not in result.stderr and "404" not in result.stderr:
            raise RuntimeError("Cannot read deployment state: " + result.stderr)
        destination.write_text("{}\n", encoding="utf-8")
    return json.loads(destination.read_text(encoding="utf-8"))


def read_state(bucket):
    value = read_json_state(bucket, 'current/release.json', STATE)
    if value:
        if value.get("ec2_instance_id") != os.environ["EC2_INSTANCE_ID"]:
            raise ValueError("EC2 differs from the previous environment. Use a separate DEPLOY_BUCKET.")
    return value


def read_web_state(bucket, full_state=None):
    web = read_json_state(bucket, 'current/web-release.json', Path('web-release-state.json'))
    if full_state is None:
        full_state = read_json_state(bucket, 'current/release.json', Path('backend-release-state.json'))
    candidates = [item for item in (web, full_state) if item and
                  item.get('web_bucket') == os.environ['WEB_BUCKET'] and
                  item.get('cloudfront_distribution_id', os.environ['CLOUDFRONT_DISTRIBUTION_ID'])
                  == os.environ['CLOUDFRONT_DISTRIBUTION_ID']]
    previous = max(candidates, key=lambda item: float(item.get('deployed_at', 0)), default={})
    WEB_STATE.write_text(json.dumps(previous), encoding='utf-8')
    return previous


def state():
    old = read_state(os.environ["DEPLOY_BUCKET"])
    read_web_state(os.environ['DEPLOY_BUCKET'], old)
    changed = (old.get("release_id") != os.environ["RELEASE_ID"] or
               old.get('web_bucket') != os.environ['WEB_BUCKET'] or
               old.get('cloudfront_distribution_id', os.environ['CLOUDFRONT_DISTRIBUTION_ID'])
               != os.environ['CLOUDFRONT_DISTRIBUTION_ID'])
    emit({"changed": str(changed).lower()})
    summary("New release required." if changed else "This exact source/config/model version is already deployed.")


def stage(include_web=True):
    bucket, rid = os.environ["DEPLOY_BUCKET"], os.environ["RELEASE_ID"]
    script = Path("scripts/deploy_backend.py")
    digest = hashlib.sha256(script.read_bytes()).hexdigest()
    Path("deployer.sha256").write_text(digest, encoding="ascii")
    prefix = f"s3://{bucket}/releases/{rid}"
    for filename in ("backend.tar.gz", "backend.tar.gz.sha256", "release.json"):
        aws("s3", "cp", "artifacts/" + filename, prefix + "/" + filename, "--only-show-errors")
    aws("s3", "cp", str(script), prefix + "/deploy_backend.py", "--only-show-errors")
    if include_web:
        aws("s3", "sync", "artifacts/web", prefix + "/web/", "--only-show-errors")
    Path("bundle-uploaded").touch()


def wait_command(command_id, timeout=2000):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = subprocess.run(
            ["aws", "ssm", "get-command-invocation", "--command-id", command_id,
             "--instance-id", os.environ["EC2_INSTANCE_ID"], "--output", "json"],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if result.returncode:
            if "InvocationDoesNotExist" in result.stderr:
                time.sleep(5)
                continue
            raise RuntimeError("SSM status lookup failed: " + result.stderr)
        invocation = json.loads(result.stdout)
        status = invocation["Status"]
        if status == "Success":
            print(invocation.get("StandardOutputContent", ""))
            return
        if status in {"Failed", "TimedOut", "Cancelled"}:
            print(invocation.get("StandardOutputContent", ""))
            print(invocation.get("StandardErrorContent", ""))
            raise RuntimeError("SSM deployment command ended with " + status)
        time.sleep(10)
    subprocess.run(["aws", "ssm", "cancel-command", "--command-id", command_id], check=False)
    raise RuntimeError("Timed out waiting for SSM; cancellation was requested.")


def send_commands(commands, comment, timeout=1800):
    payload = {
        'DocumentName': 'AWS-RunShellScript',
        'InstanceIds': [os.environ['EC2_INSTANCE_ID']],
        'TimeoutSeconds': timeout,
        'Parameters': {'commands': commands, 'executionTimeout': [str(timeout)]},
        'Comment': comment,
    }
    Path('ssm-command.json').write_text(json.dumps(payload), encoding='utf-8')
    command_id = json.loads(aws('ssm', 'send-command', '--cli-input-json',
                                'file://ssm-command.json'))['Command']['CommandId']
    print('SSM command:', command_id)
    wait_command(command_id, timeout=timeout + 200)


def preflight():
    # Fail before builds/uploads if the host was not bootstrapped for this runtime.
    code = """import pathlib, platform, re, subprocess, sys
os_release = platform.freedesktop_os_release()
assert (os_release.get('ID'), os_release.get('VERSION_ID'), platform.machine()) == ('amzn', '2023', 'x86_64'), 'Expected Amazon Linux 2023 x86_64'
assert sys.version_info[:2] == (3, 12), 'Expected Python 3.12'
java = subprocess.check_output(['/opt/chagok/runtime/java/bin/java', '-version'], stderr=subprocess.STDOUT, text=True)
assert re.search(r'version "21[.]', java), 'Expected Java 21 at the managed runtime path'
for name in ('spring', 'python'):
    file = pathlib.Path('/etc/chagok') / (name + '.env')
    assert file.is_file(), 'Missing private environment file: ' + name
    assert 'REPLACE_' not in file.read_text(), 'Fill private environment placeholders: ' + name
print('Amazon Linux 2023 x86_64 / Python 3.12 / private environment files verified')
"""
    commands = ['set -eu', shlex.join(['/usr/bin/python3.12', '-c', code]),
                '/opt/chagok/runtime/java/bin/java -version',
                'systemctl cat chagok-python.service chagok-spring.service > /dev/null']
    send_commands(commands, 'CHAGOK Amazon Linux host readiness preflight', timeout=120)


def backend(mode, scope='all'):
    bucket, rid = os.environ["DEPLOY_BUCKET"], os.environ["RELEASE_ID"]
    prefix = f"s3://{bucket}/releases/{rid}"
    script = f"/opt/chagok/incoming/{rid}/deploy_backend.py"
    digest = Path("deployer.sha256").read_text(encoding="ascii").strip()
    old = json.loads(STATE.read_text(encoding="utf-8"))
    argv = [
        "/usr/bin/python3.12", script, mode, "--bucket", bucket, "--release-id", rid,
        "--models-uri", os.environ['MODELS_S3_URI'] if scope == 'all' else '',
        "--previous-id", old.get("release_id", ""),
    ]
    if scope != 'all':
        argv += ['--scope', scope]
    checker = (
        "import hashlib,pathlib; "
        f"assert hashlib.sha256(pathlib.Path({script!r}).read_bytes()).hexdigest()=={digest!r}"
    )
    commands = [
        "set -eu",
        "export AWS_DEFAULT_REGION=" + shlex.quote(os.environ["AWS_REGION"]),
        "mkdir -p " + shlex.quote(str(Path(script).parent)),
        "chmod 700 " + shlex.quote(str(Path(script).parent)),
        shlex.join(["aws", "s3", "cp", prefix + "/deploy_backend.py", script, "--only-show-errors"]),
        shlex.join(["/usr/bin/python3.12", "-c", checker]),
        shlex.join(argv),
    ]
    send_commands(commands, f'CHAGOK {mode} {rid}')


def publish_web(release_id):
    source = f"s3://{os.environ['DEPLOY_BUCKET']}/releases/{release_id}/web/"
    destination = f"s3://{os.environ['WEB_BUCKET']}/"
    # Retain old hashed assets so open browser tabs and rollback can still use them.
    aws("s3", "sync", source, destination, "--exclude", "*", "--include", "assets/*",
        "--cache-control", "public,max-age=31536000,immutable", "--only-show-errors")
    aws("s3", "sync", source, destination, "--exclude", "assets/*", "--exclude", "index.html",
        "--cache-control", "no-cache", "--only-show-errors")
    aws("s3", "cp", source + "index.html", destination + "index.html",
        "--content-type", "text/html; charset=utf-8", "--cache-control", "no-store",
        "--only-show-errors")
    distribution = os.environ["CLOUDFRONT_DISTRIBUTION_ID"]
    invalidation = json.loads(aws("cloudfront", "create-invalidation", "--distribution-id", distribution,
                                  "--paths", "/*"))["Invalidation"]["Id"]
    aws("cloudfront", "wait", "invalidation-completed", "--distribution-id", distribution,
        "--id", invalidation)


def web():
    Path("web-started").touch()
    publish_web(os.environ["RELEASE_ID"])


def verify():
    base = os.environ["PUBLIC_BASE_URL"].rstrip("/")
    rid = os.environ["RELEASE_ID"]
    with urlopen(base + "/?release=" + rid, timeout=30) as response:
        html = response.read().decode("utf-8")
    if f'name="chagok-release" content="{rid}"' not in html:
        raise RuntimeError("CloudFront is not serving the expected React release.")
    try:
        with urlopen(base + "/backend/auth/user", timeout=30):
            raise RuntimeError("Protected API unexpectedly allowed an anonymous request.")
    except HTTPError as error:
        if error.code not in (401, 403):
            raise RuntimeError("Public Spring API returned an unexpected status.") from error
        try:
            payload = json.load(error)
        except (ValueError, UnicodeDecodeError) as invalid:
            raise RuntimeError('Expected a Spring JSON error, not an S3/CloudFront error page.') from invalid
        if not isinstance(payload, dict) or payload.get('status') != error.code:
            raise RuntimeError('The public /backend route did not return the Spring error format.')
    current = json.loads(Path("artifacts/release.json").read_text(encoding="utf-8"))
    current.update({"web_bucket": os.environ["WEB_BUCKET"],
                    "ec2_instance_id": os.environ["EC2_INSTANCE_ID"],
                    "deployment_config": os.environ["GITHUB_SHA"],
                    'cloudfront_distribution_id': os.environ['CLOUDFRONT_DISTRIBUTION_ID'],
                    'deployed_at': time.time()})
    Path("current-release.json").write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    aws("s3", "cp", "current-release.json",
        f"s3://{os.environ['DEPLOY_BUCKET']}/current/release.json", "--only-show-errors")
    summary("## Deployment successful\n- Release: " + rid + "\n- URL: " + base)


def rollback():
    if not Path("bundle-uploaded").exists():
        print("No uploaded bundle; live services were not changed by this run.")
        return
    errors = []
    try:
        backend("rollback")
    except (RuntimeError, subprocess.CalledProcessError) as error:
        errors.append(str(error))
    previous_web = WEB_STATE if WEB_STATE.exists() else STATE
    old = json.loads(previous_web.read_text(encoding="utf-8"))
    if Path("web-started").exists():
        if old.get("release_id"):
            try:
                publish_web(old["release_id"])
            except (RuntimeError, subprocess.CalledProcessError) as error:
                errors.append(str(error))
        else:
            print("First deployment has no prior web release to restore.")
    if errors:
        raise RuntimeError("Rollback needs attention: " + "; ".join(errors))
    summary("Deployment failed. The previous known backend/web release was restored where available.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["state", "preflight", "stage", "backend", "web", "verify", "rollback"])
    args = parser.parse_args()
    if args.command == "backend":
        backend("activate")
    else:
        globals()[args.command]()


if __name__ == "__main__":
    main()
