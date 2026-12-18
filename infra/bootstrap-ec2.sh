#!/usr/bin/env bash
# One-time setup on a fresh Ubuntu 24.04 x86_64 EC2 instance. Run from this repository.
set -euo pipefail
if [[ "$EUID" -ne 0 ]]; then
  echo 'Run with sudo: sudo bash infra/bootstrap-ec2.sh' >&2
  exit 1
fi
source /etc/os-release
if [[ "$ID" != ubuntu || "$VERSION_ID" != 24.04 || "$(uname -m)" != x86_64 ]]; then
  echo 'This deployment targets Ubuntu 24.04 x86_64 only.' >&2
  exit 1
fi
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
apt-get update
apt-get install -y openjdk-21-jre-headless python3.12 python3.12-venv \
  nginx curl unzip ca-certificates libgl1 libglib2.0-0
if ! command -v aws >/dev/null 2>&1; then
  echo 'Install AWS CLI v2 using the official installer, then rerun this script.' >&2
  echo 'https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html' >&2
  exit 1
fi
if ! id chagok >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /var/lib/chagok --shell /usr/sbin/nologin chagok
fi
install -d -m 755 /opt/chagok /opt/chagok/releases
install -d -m 700 /opt/chagok/incoming /etc/chagok
install -d -o chagok -g chagok -m 750 /var/lib/chagok
for name in spring python; do
  if [[ ! -e "/etc/chagok/$name.env" ]]; then
    install -m 600 "$root/infra/$name.env.example" "/etc/chagok/$name.env"
  fi
  install -m 644 "$root/infra/systemd/chagok-$name.service" "/etc/systemd/system/chagok-$name.service"
done
systemctl daemon-reload
systemctl enable chagok-spring.service chagok-python.service
echo 'Fill /etc/chagok/{spring,python}.env privately. Configure NGINX and the EC2 instance role.'
echo 'Services will start after the first verified SSM deployment; existing env files were preserved.'
