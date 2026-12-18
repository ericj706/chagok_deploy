"""Keep existing source-CI callers compatible while allowing CD to pin all sources."""
import json
import os

from release import emit, resolve, validate_manifest


def main():
    pinned = os.environ.get('MANIFEST_JSON', '')
    component = os.environ.get('SOURCE_COMPONENT') or 'all'
    repository = os.environ.get('SOURCE_REPOSITORY', '')
    ref = os.environ.get('SOURCE_REF', '')
    if pinned:
        if component != 'all' or repository or ref:
            raise ValueError('manifest_json cannot be combined with a source override.')
        manifest = validate_manifest(json.loads(pinned))
    else:
        manifest, _ = resolve(component, repository, ref)
    emit({name + '_' + key: value for name, item in manifest.items()
          for key, value in item.items()})
    print(json.dumps(manifest, indent=2))


if __name__ == '__main__':
    main()
