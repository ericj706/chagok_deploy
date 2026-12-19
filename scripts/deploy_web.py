"""Deploy React only; do not require models, EC2, Python or backend release state changes."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import time
from urllib.request import urlopen

from aws_deploy import WEB_STATE, aws, publish_web, read_web_state
from release import emit, summary


def state():
    previous = read_web_state(os.environ['DEPLOY_BUCKET'])
    changed = previous.get('release_id') != os.environ['RELEASE_ID']
    emit({'changed': str(changed).lower()})
    summary('New React web deployment required.' if changed else 'This React release is already published.')


def deploy():
    rid = os.environ['RELEASE_ID']
    destination = Path('artifacts/web')
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree('react-source/dist', destination)
    index = destination / 'index.html'
    html = index.read_text(encoding='utf-8')
    if '</head>' not in html:
        raise ValueError('React index.html has no head element.')
    index.write_text(html.replace('</head>', f'<meta name="chagok-release" content="{rid}"></head>', 1), encoding='utf-8')
    sources = json.loads(os.environ['MANIFEST_JSON'])
    if set(sources) != {'react'}:
        raise ValueError('Web deployment requires the React-only manifest from the plan job.')
    current = {'release_id': rid, 'sources': sources, 'deployment_scope': 'web',
               'deployment_config': os.environ['GITHUB_SHA'], 'web_bucket': os.environ['WEB_BUCKET'],
               'cloudfront_distribution_id': os.environ['CLOUDFRONT_DISTRIBUTION_ID']}
    prefix = f"s3://{os.environ['DEPLOY_BUCKET']}/releases/{rid}"
    Path('web-release.json').write_text(json.dumps(current, indent=2) + '\n', encoding='utf-8')
    aws('s3', 'sync', str(destination), prefix + '/web/', '--only-show-errors')
    aws('s3', 'cp', 'web-release.json', prefix + '/web-release.json', '--only-show-errors')
    Path('web-started').touch()
    publish_web(rid)
    base = os.environ['PUBLIC_BASE_URL'].rstrip('/')
    with urlopen(base + '/?release=' + rid, timeout=30) as response:
        public_html = response.read().decode('utf-8')
    if f'name="chagok-release" content="{rid}"' not in public_html:
        raise RuntimeError('CloudFront did not return the expected React release.')
    current['deployed_at'] = time.time()
    Path('web-release.json').write_text(json.dumps(current, indent=2) + '\n', encoding='utf-8')
    aws('s3', 'cp', 'web-release.json',
        f"s3://{os.environ['DEPLOY_BUCKET']}/current/web-release.json", '--only-show-errors')
    summary(f'## React web deployment successful\n- Release: {rid}\n- URL: {base}\n- Backend and model deployment are separate.')


def rollback():
    if not Path('web-started').exists():
        print('The web origin was not changed by this run.')
        return
    previous = json.loads(WEB_STATE.read_text(encoding='utf-8'))
    if previous.get('release_id'):
        publish_web(previous['release_id'])
        summary('Restored the previous managed web release for this bucket/distribution.')
    else:
        summary('No previous managed release exists for this web bucket. Fix the origin/OAC/settings and retry.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['state', 'deploy', 'rollback'])
    args = parser.parse_args()
    {'state': state, 'deploy': deploy, 'rollback': rollback}[args.command]()


if __name__ == '__main__':
    main()
