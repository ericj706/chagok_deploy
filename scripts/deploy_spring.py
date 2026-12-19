"""GitHub Actions orchestration for the initial Spring/RDS deployment stage."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import time
from urllib.error import HTTPError
from urllib.request import urlopen

from aws_deploy import aws, backend, read_state, send_commands, stage
from release import emit, summary


def state():
    previous = read_state(os.environ['DEPLOY_BUCKET'])
    if previous and previous.get('deployment_scope', 'all') != 'spring':
        raise RuntimeError('This environment already has a full backend release. Use deployment_scope=all.')
    changed = previous.get('release_id') != os.environ['RELEASE_ID']
    emit({'changed': str(changed).lower()})
    summary('A new Spring-only release is required.' if changed else 'This Spring release is already active.')


def preflight():
    # No Python server, python.env, model weights or model endpoint is required.
    code = """import pathlib, platform, re, subprocess, sys
release = platform.freedesktop_os_release()
assert (release.get('ID'), release.get('VERSION_ID'), platform.machine()) == ('amzn', '2023', 'x86_64'), 'Expected Amazon Linux 2023 x86_64'
assert sys.version_info[:2] == (3, 12), 'The SSM deployment utility needs Python 3.12'
java = subprocess.check_output(['/opt/chagok/runtime/java/bin/java', '-version'], stderr=subprocess.STDOUT, text=True)
assert re.search(r'version "21[.]', java), 'Expected Java 21'
assert pathlib.Path('/etc/chagok/spring.env').is_file(), 'Run setup_spring_database.py configure first'
print('Spring-only runtime is configured; AI/model readiness is not required')
"""
    commands = ['set -eu', shlex.join(['/usr/bin/python3.12', '-c', code]),
                'systemctl cat chagok-spring.service > /dev/null']
    send_commands(commands, 'CHAGOK Spring-only host readiness', timeout=120)


def upload():
    stage(include_web=False)


def activate():
    backend('activate', scope='spring')


def verify():
    base = os.environ['PUBLIC_BASE_URL'].rstrip('/')
    url = base + '/backend/auth/user?release=' + os.environ['RELEASE_ID']
    try:
        with urlopen(url, timeout=30):
            raise RuntimeError('The protected Spring API unexpectedly accepted an anonymous request.')
    except HTTPError as error:
        if error.code not in (401, 403):
            raise RuntimeError('The public Spring route returned HTTP ' + str(error.code)) from error
        try:
            payload = json.load(error)
        except (ValueError, UnicodeDecodeError) as invalid:
            raise RuntimeError('Expected a Spring JSON error; check the CloudFront /backend/* origin.') from invalid
        if not isinstance(payload, dict) or payload.get('status') != error.code:
            raise RuntimeError('The /backend route did not return the Spring error format.')
    metadata = json.loads(Path('artifacts/release.json').read_text(encoding='utf-8'))
    metadata.update({'ec2_instance_id': os.environ['EC2_INSTANCE_ID'],
                     'deployment_config': os.environ['GITHUB_SHA'], 'deployed_at': time.time()})
    Path('current-release.json').write_text(json.dumps(metadata, indent=2) + '\n', encoding='utf-8')
    aws('s3', 'cp', 'current-release.json',
        f"s3://{os.environ['DEPLOY_BUCKET']}/current/release.json", '--only-show-errors')
    summary('## Spring-only deployment successful\n- API: ' + base + '/backend' +
            '\n- Create the first administrator on EC2, then set schema mode to validate.' +
            '\n- React, Python and model files were not redeployed.')


def rollback():
    if Path('bundle-uploaded').exists():
        backend('rollback', scope='spring')
        summary('Spring deployment failed; the previous managed backend was restored where available.')
    else:
        print('No backend bundle was uploaded; live services were not changed.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['state', 'preflight', 'upload', 'activate', 'verify', 'rollback'])
    args = parser.parse_args()
    globals()[args.command]()


if __name__ == '__main__':
    main()
