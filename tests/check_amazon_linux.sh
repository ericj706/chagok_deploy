#!/usr/bin/env bash
set -euo pipefail
python3.12 -m venv /tmp/chagok-runtime-probe
/tmp/chagok-runtime-probe/bin/python -c \
  'import ctypes, ssl; ctypes.CDLL("libGL.so.1"); ctypes.CDLL("libglib-2.0.so.0"); print(ssl.OPENSSL_VERSION)'
/usr/lib/jvm/java-21-amazon-corretto.x86_64/bin/java -version
python3.12 scripts/resolve_dependencies.py \
  --requirements tests/fixtures/runtime-requirements.txt --output /tmp/dependency-report.json
python3.12 - <<'PY'
import json
import sys
from pathlib import Path
sys.path.insert(0, 'scripts')
from package_release import lock_requirements
from deploy_backend import validate_runtime
profile = json.loads(Path('/tmp/dependency-platform.json').read_text())
validate_runtime(profile)
report = json.loads(Path('/tmp/dependency-report.json').read_text())
Path('/tmp/runtime.lock').write_text(lock_requirements(report))
PY
/tmp/chagok-runtime-probe/bin/python -m pip install --require-hashes -r /tmp/runtime.lock
/tmp/chagok-runtime-probe/bin/python -c 'import packaging; print("Hash-verified wheel install:", packaging.__version__)'
