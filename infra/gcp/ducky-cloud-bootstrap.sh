#!/bin/bash
# First setup of the Ducky account service VM, run as root by ducky-cloud-deploy.sh.
# Rerunning is safe.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
# openssl signs APNs and Sign in with Apple tokens; Ubuntu's curl speaks HTTP/2 to APNs.
# python3-setuptools-whl and python3-wheel-whl: the build backend (setuptools 68 needs
# wheel to build), so pip never fetches one from PyPI.
apt-get install -y -q ca-certificates curl git openssl python3 python3-venv certbot unattended-upgrades python3-setuptools-whl python3-wheel-whl
if ! id ducky-cloud >/dev/null 2>&1; then
  useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin ducky-cloud
fi
install -d -m 0750 -o root -g ducky-cloud /etc/ducky-cloud
install -d -m 0755 /opt/duckterm
[ -x /opt/duckterm/venv/bin/python ] || python3 -m venv /opt/duckterm/venv
# Let's Encrypt keeps its files root-only; the service reads copies it may open.
cat >/etc/ducky-cloud/renewed.sh <<'HOOK'
#!/bin/bash
set -euo pipefail
install -m 0640 -o root -g ducky-cloud "$RENEWED_LINEAGE/fullchain.pem" /etc/ducky-cloud/cert.pem
install -m 0640 -o root -g ducky-cloud "$RENEWED_LINEAGE/privkey.pem" /etc/ducky-cloud/key.pem
systemctl try-restart ducky-cloud
if ! systemctl is-active --quiet ducky-cloud && grep -q '^GITHUB_CLIENT_SECRET=.' /etc/ducky-cloud/env 2>/dev/null; then
  systemctl start ducky-cloud
fi
HOOK
chmod 0700 /etc/ducky-cloud/renewed.sh
date --utc --iso-8601=seconds >/opt/duckterm/bootstrap-complete
