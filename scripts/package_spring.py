"""Package only the executable Spring JAR; no React/Python/model files are read."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tarfile

from release import accepted_repositories, SHA


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--release-id', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'[0-9a-f]{24}', args.release_id):
        raise ValueError('Invalid release ID.')
    manifest = json.loads(os.environ['MANIFEST_JSON'])
    if not isinstance(manifest, dict) or set(manifest) != {'spring'}:
        raise ValueError('A Spring-only source manifest is required.')
    source = manifest['spring']
    if (not isinstance(source, dict) or set(source) != {'repository', 'sha'} or
            source['repository'] not in accepted_repositories('spring') or
            not isinstance(source['sha'], str) or not SHA.fullmatch(source['sha'])):
        raise ValueError('Invalid Spring source manifest.')
    jars = [path for path in Path('spring-source/build/libs').glob('*.jar')
            if not path.name.endswith('-plain.jar')]
    if len(jars) != 1:
        raise ValueError('Expected exactly one executable Spring JAR.')
    out = Path('artifacts')
    backend = out / 'backend'
    (backend / 'spring').mkdir(parents=True, exist_ok=True)
    shutil.copy2(jars[0], backend / 'spring/app.jar')
    metadata = {'release_id': args.release_id, 'sources': manifest, 'deployment_scope': 'spring'}
    text = json.dumps(metadata, indent=2) + '\n'
    (backend / 'release.json').write_text(text, encoding='utf-8')
    (out / 'release.json').write_text(text, encoding='utf-8')
    archive = out / 'backend.tar.gz'
    with tarfile.open(archive, 'w:gz') as bundle:
        bundle.add(backend / 'spring', arcname='spring')
        bundle.add(backend / 'release.json', arcname='release.json')
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (out / 'backend.tar.gz.sha256').write_text(digest + '  backend.tar.gz\n', encoding='ascii')
    print('Packaged Spring-only release: ' + args.release_id)


if __name__ == '__main__':
    main()
