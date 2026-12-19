#!/usr/bin/env bash
# One-time host setup for Amazon Linux 2023 x86_64. Never replaces the system Python.
set -euo pipefail
mode="${1:-host}"
if [[ "$mode" != host && "$mode" != --packages-only && "$mode" != --spring-only ]]; then
  echo 'Usage: sudo bash infra/bootstrap-ec2.sh [--packages-only|--spring-only]' >&2
  exit 1
fi
if [[ "$EUID" -ne 0 ]]; then
  echo 'Run with sudo: sudo bash infra/bootstrap-ec2.sh' >&2
  exit 1
fi
source /etc/os-release
if [[ "$ID" != amzn || "$VERSION_ID" != 2023 || "$(uname -m)" != x86_64 ]]; then
  echo 'This deployment targets Amazon Linux 2023 x86_64.' >&2
  echo 'Check cat /etc/os-release and uname -m before continuing.' >&2
  exit 1
fi
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
packages=(java-21-amazon-corretto-devel python3.12 nginx git awscli-2 ca-certificates shadow-utils)
if [[ "$mode" == --spring-only ]]; then
  packages+=(postgresql15)
else
  packages+=(python3.12-pip mesa-libGL glib2)
fi
if ! dnf install -y "${packages[@]}"; then
  echo 'Package installation failed. Check the DNF error above.' >&2
  echo 'Older AMIs may need a repository upgrade; see docs/amazon-linux-setup.md.' >&2
  exit 1
fi
java_home=/usr/lib/jvm/java-21-amazon-corretto.x86_64
"$java_home/bin/java" -version
/usr/bin/python3.12 -c 'import sys, venv, ssl; assert sys.version_info[:2] == (3, 12)'
aws --version

# CI and dependency resolution use the same RPMs, without attempting to start systemd.
if [[ "$mode" == --packages-only ]]; then
  echo 'Amazon Linux runtime packages verified; host services were not configured.'
  exit 0
fi

dnf install -y amazon-ssm-agent
if ! id chagok >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /var/lib/chagok --shell /usr/sbin/nologin chagok
fi
install -d -m 755 /opt/chagok /opt/chagok/releases /opt/chagok/runtime
install -d -m 700 /opt/chagok/incoming /etc/chagok
install -d -o chagok -g chagok -m 750 /var/lib/chagok
if [[ -e /opt/chagok/runtime/java && ! -L /opt/chagok/runtime/java ]]; then
  echo '/opt/chagok/runtime/java already exists and is not a symlink; inspect it first.' >&2
  exit 1
fi
ln -sfn "$java_home" /opt/chagok/runtime/java
install -d -m 755 /etc/nginx/chagok
if [[ ! -e /etc/nginx/chagok/backend-location.conf ]]; then
  install -m 644 "$root/infra/nginx-backend.conf" /etc/nginx/chagok/backend-location.conf
fi
services=(spring)
if [[ "$mode" != --spring-only ]]; then
  services+=(python)
fi
for name in "${services[@]}"; do
  if [[ ! -e "/etc/chagok/$name.env" ]]; then
    install -m 600 "$root/infra/$name.env.example" "/etc/chagok/$name.env"
  fi
  install -m 644 "$root/infra/systemd/chagok-$name.service" "/etc/systemd/system/chagok-$name.service"
done
systemctl daemon-reload
for name in "${services[@]}"; do
  systemctl enable "chagok-$name.service"
done
systemctl enable --now amazon-ssm-agent.service nginx.service
if [[ "$mode" == --spring-only ]]; then
  # Public CA bundle, readable by the Spring service; no database credentials here.
  /usr/bin/python3.12 - <<'PY'
from pathlib import Path
from urllib.request import urlopen
import os
destination = Path('/etc/pki/tls/certs/chagok-rds-ca.pem')
with urlopen('https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem', timeout=60) as response:
    certificate = response.read()
if b'-----BEGIN CERTIFICATE-----' not in certificate:
    raise RuntimeError('The RDS trust store did not return a PEM certificate bundle.')
temporary = destination.with_suffix('.tmp')
temporary.write_bytes(certificate)
os.chmod(temporary, 0o644)
temporary.replace(destination)
PY
  echo 'Spring-only host ready. Next: sudo /usr/bin/python3.12 scripts/setup_spring_database.py configure'
  echo 'Python is installed only as the SSM/provisioning utility; no AI dependencies or models are installed.'
  exit 0
fi
echo 'Fill /etc/chagok/{spring,python}.env privately; existing files were preserved.'
echo 'Configure the instance IAM role, RDS/models, and the NGINX HTTPS origin.'
echo 'Spring/Python will start after the first SSM deployment; no JAR is required here.'
