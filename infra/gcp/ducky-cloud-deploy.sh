#!/bin/bash
# Deploy the Ducky account service and relay (python -m duckterm.cloud) to its own VM.
#
# Run from a checkout with gcloud signed in. Each step skips what already exists,
# so rerunning is safe. In order:
#   infra/gcp/ducky-cloud-deploy.sh infra          network, firewall, static IP, VM, snapshots
#   (point DNS: an A record for $DOMAIN at the address `infra` prints)
#   infra/gcp/ducky-cloud-deploy.sh code <commit>  install that commit and the systemd unit;
#                     it must be on origin/main (reviewed and merged). `code --unreviewed <commit>`
#                     installs a branch commit and says so; use it only for a reviewed PR head.
#   infra/gcp/ducky-cloud-deploy.sh github         GitHub OAuth app id and secret (prompted)
#   infra/gcp/ducky-cloud-deploy.sh tls            Let's Encrypt certificate, then start
#   infra/gcp/ducky-cloud-deploy.sh apns <p8> <key id> <team id>
#   infra/gcp/ducky-cloud-deploy.sh apple <p8> <key id> <team id> <services id>
#   infra/gcp/ducky-cloud-deploy.sh check          service state and a request from here
#
# Secrets and keys travel over SSH stdin, never in a command line. The daily disk
# snapshots hold the same secrets, so compute IAM on the project stays owner-only.
set -euo pipefail

PROJECT=duckterm-20260920
REGION=us-central1
ZONE=us-central1-a
NAME=ducky-cloud-1
NETWORK=ducky-cloud
SUBNET_RANGE=10.81.0.0/24
DOMAIN=relay.duckterm.dev
BUNDLE_ID=com.rubberduckhq.ducky
REPO=https://github.com/utsavanand/duckterm
HERE=$(cd "$(dirname "$0")" && pwd)

g() { gcloud --project="$PROJECT" --quiet "$@"; }
exists() { "$@" >/dev/null 2>&1; }
# Runs stdin as root on the VM. Arguments must already be validated: they reach a shell.
on_vm() { g compute ssh "$NAME" --zone="$ZONE" --tunnel-through-iap --command="sudo bash -s -- $*"; }
# Replaces KEY=VALUE lines of the service's environment file with the ones on stdin.
set_env() {
  g compute ssh "$NAME" --zone="$ZONE" --tunnel-through-iap --command="sudo python3 -c '
import os, sys
path = \"/etc/ducky-cloud/env\"
lines = open(path).read().splitlines() if os.path.exists(path) else []
new = [line for line in sys.stdin.read().splitlines() if \"=\" in line]
keys = {line.split(\"=\", 1)[0] for line in new}
kept = [line for line in lines if line.split(\"=\", 1)[0] not in keys]
fd = os.open(path + \".new\", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.fchmod(fd, 0o600)
os.write(fd, (\"\\n\".join(kept + new) + \"\\n\").encode())
os.close(fd)
os.replace(path + \".new\", path)
'"
}
# Copies a local key file to /etc/ducky-cloud/<name> as root:ducky-cloud 0640.
put_key() {
  g compute ssh "$NAME" --zone="$ZONE" --tunnel-through-iap \
    --command="sudo install -m 0640 -o root -g ducky-cloud /dev/stdin /etc/ducky-cloud/$2" <"$1"
}
need() { [[ "$2" =~ $3 ]] || { echo "Invalid $1: $2" >&2; exit 2; }; }
# A rerun skips what exists; this says when what exists isn't what the script would create.
expect() {
  local what=$1 want=$2 have
  shift 2
  have=$("$@" 2>/dev/null || true)
  [ "$have" = "$want" ] || echo "WARNING: $what is '$have', expected '$want'; left unchanged" >&2
}

infra() {
  g services enable compute.googleapis.com iap.googleapis.com
  # Its own network: a public service shares nothing with the agent VMs.
  exists g compute networks describe "$NETWORK" ||
    g compute networks create "$NETWORK" --subnet-mode=custom
  exists g compute networks subnets describe "$NETWORK-$REGION" --region="$REGION" ||
    g compute networks subnets create "$NETWORK-$REGION" --network="$NETWORK" \
      --region="$REGION" --range="$SUBNET_RANGE"
  exists g compute firewall-rules describe "$NETWORK-iap-ssh" ||
    g compute firewall-rules create "$NETWORK-iap-ssh" --network="$NETWORK" \
      --allow=tcp:22 --source-ranges=35.235.240.0/20 --target-tags=ducky-cloud
  # 443 for the service and relay; 80 only for Let's Encrypt's HTTP challenge.
  exists g compute firewall-rules describe "$NETWORK-web" ||
    g compute firewall-rules create "$NETWORK-web" --network="$NETWORK" \
      --allow=tcp:80,tcp:443 --source-ranges=0.0.0.0/0 --target-tags=ducky-cloud
  expect "SSH rule sources" "35.235.240.0/20" \
    g compute firewall-rules describe "$NETWORK-iap-ssh" --format='value(sourceRanges.list())'
  expect "web rule ports" "80;443" g compute firewall-rules describe "$NETWORK-web" \
    --format='value(allowed[].ports.flatten().list(separator=";"))'
  exists g compute addresses describe ducky-cloud --region="$REGION" ||
    g compute addresses create ducky-cloud --region="$REGION"
  local address
  address=$(g compute addresses describe ducky-cloud --region="$REGION" --format='value(address)')
  exists g compute instances describe "$NAME" --zone="$ZONE" ||
    g compute instances create "$NAME" --zone="$ZONE" --machine-type=e2-small \
      --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
      --boot-disk-size=10GB --boot-disk-type=pd-balanced \
      --network-interface="subnet=$NETWORK-$REGION,address=$address" \
      --tags=ducky-cloud --no-service-account --no-scopes \
      --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring \
      --metadata=enable-oslogin=TRUE,block-project-ssh-keys=TRUE
  expect "VM service account" "" \
    g compute instances describe "$NAME" --zone="$ZONE" --format='value(serviceAccounts[].email)'
  expect "VM tags" "ducky-cloud" \
    g compute instances describe "$NAME" --zone="$ZONE" --format='value(tags.items.list())'
  # The spec's daily snapshot: the SQLite file is the only state on the VM.
  exists g compute resource-policies describe ducky-cloud-daily --region="$REGION" ||
    g compute resource-policies create snapshot-schedule ducky-cloud-daily --region="$REGION" \
      --daily-schedule --start-time=10:00 --max-retention-days=14
  g compute disks add-resource-policies "$NAME" --zone="$ZONE" \
    --resource-policies=ducky-cloud-daily 2>/dev/null || true
  # The VM can take a minute to accept SSH after creation.
  local attempt
  for attempt in 1 2 3 4 5 6; do
    on_vm <"$HERE/ducky-cloud-bootstrap.sh" && break
    [ "$attempt" = 6 ] && exit 1
    sleep 15
  done
  echo "Static address: $address"
  echo "Next: an A record for $DOMAIN -> $address, then: $0 code <commit>"
}

code() {
  local reviewed=1
  if [ "${1:-}" = --unreviewed ]; then reviewed=0; shift; fi
  need commit "${1:-}" '^[0-9a-f]{40}$'
  # Any fork's commit is reachable by SHA on GitHub, so only main's history is reviewed code.
  git -C "$HERE" fetch -q origin main
  if ! git -C "$HERE" merge-base --is-ancestor "$1" origin/main 2>/dev/null; then
    [ "$reviewed" = 0 ] || { echo "$1 is not on origin/main; pass --unreviewed to install it anyway" >&2; exit 2; }
    echo "Installing $1, which is not on origin/main (--unreviewed)." >&2
  fi
  # The unit file comes from this checkout; the code from the public repository at that commit.
  {
    echo "set -euo pipefail"
    echo "cat > /etc/systemd/system/ducky-cloud.service <<'UNIT'"
    cat "$HERE/../linux/ducky-cloud.service"
    echo "UNIT"
    # The build backend comes from Ubuntu's signed setuptools wheel, never from PyPI.
    echo "/opt/duckterm/venv/bin/pip install --quiet --no-index /usr/share/python-wheels/setuptools-*.whl /usr/share/python-wheels/wheel-*.whl"
    echo "/opt/duckterm/venv/bin/pip install --quiet --no-deps --no-build-isolation --force-reinstall 'duckterm @ git+$REPO@$1'"
    echo "systemctl daemon-reload"
    echo "systemctl enable ducky-cloud >/dev/null"
    echo "echo $1 > /opt/duckterm/deployed-commit"
    # Starts only once the certificate and GitHub settings exist.
    echo "if [ -s /etc/ducky-cloud/cert.pem ] && grep -q '^GITHUB_CLIENT_SECRET=.' /etc/ducky-cloud/env 2>/dev/null; then systemctl restart ducky-cloud; fi"
  } | on_vm
}

github() {
  local client_id secret
  read -rp "GitHub OAuth app client id: " client_id
  need "client id" "$client_id" '^[A-Za-z0-9.]{10,40}$'
  read -rsp "GitHub OAuth app client secret (hidden): " secret
  echo
  need "client secret" "$secret" '^[0-9a-f]{40}$'
  printf '%s\n' "DUCKY_CLOUD_DB=/var/lib/ducky-cloud/accounts.sqlite" \
    "DUCKY_CLOUD_URL=https://$DOMAIN" "DUCKY_CLOUD_PORT=443" \
    "DUCKY_CLOUD_CERT=/etc/ducky-cloud/cert.pem" "DUCKY_CLOUD_KEY=/etc/ducky-cloud/key.pem" \
    "GITHUB_CLIENT_ID=$client_id" "GITHUB_CLIENT_SECRET=$secret" | set_env
  echo "Saved. Put the client id in src/duckterm/mobile/account.py GITHUB_CLIENT_ID."
}

tls() {
  on_vm "$DOMAIN" <<'SCRIPT'
set -euo pipefail
domain=$1
# certbot answers the HTTP challenge on port 80 itself; nothing else listens there.
# No account email: expiry warnings aren't needed while the timer renews.
certbot certonly --standalone --non-interactive --agree-tos --register-unsafely-without-email \
  -d "$domain" --deploy-hook /etc/ducky-cloud/renewed.sh
RENEWED_LINEAGE=/etc/letsencrypt/live/$domain /etc/ducky-cloud/renewed.sh
SCRIPT
}

apns() {
  [ -f "${1:-}" ] || { echo "No such key file: ${1:-}" >&2; exit 2; }
  need "key id" "${2:-}" '^[A-Z0-9]{10}$'
  need "team id" "${3:-}" '^[A-Z0-9]{10}$'
  put_key "$1" apns.p8
  printf '%s\n' "APNS_KEY_FILE=/etc/ducky-cloud/apns.p8" "APNS_KEY_ID=$2" "APNS_TEAM_ID=$3" \
    "APNS_TOPIC=$BUNDLE_ID" | set_env
  on_vm <<<"systemctl try-restart ducky-cloud"
}

apple() {
  [ -f "${1:-}" ] || { echo "No such key file: ${1:-}" >&2; exit 2; }
  need "key id" "${2:-}" '^[A-Z0-9]{10}$'
  need "team id" "${3:-}" '^[A-Z0-9]{10}$'
  need "services id" "${4:-}" '^[A-Za-z0-9.-]{3,100}$'
  put_key "$1" apple.p8
  printf '%s\n' "APPLE_KEY_FILE=/etc/ducky-cloud/apple.p8" "APPLE_KEY_ID=$2" "APPLE_TEAM_ID=$3" \
    "APPLE_BUNDLE_ID=$BUNDLE_ID" "APPLE_SERVICES_ID=$4" | set_env
  on_vm <<<"systemctl try-restart ducky-cloud"
}

check() {
  on_vm <<'SCRIPT'
echo "deployed: $(cat /opt/duckterm/deployed-commit 2>/dev/null || echo none)"
echo "service: $(systemctl is-active ducky-cloud)"
end=$(openssl x509 -enddate -noout -in /etc/ducky-cloud/cert.pem 2>/dev/null | cut -d= -f2)
# No Let's Encrypt account email, so this line is the expiry warning.
if [ -n "$end" ]; then
  echo "certificate: $end ($(( ($(date -d "$end" +%s) - $(date +%s)) / 86400 )) days left)"
else
  echo "certificate: none"
fi
SCRIPT
  # From outside: a signed-out request must get the service's own 401.
  curl -sS --max-time 10 -o /dev/null -w "GET https://$DOMAIN/v1/me -> %{http_code}\n" \
    "https://$DOMAIN/v1/me"
}

case "${1:-}" in
  infra | code | github | tls | apns | apple | check) step=$1; shift; "$step" "$@" ;;
  *) sed -n '2,14p' "$0"; exit 2 ;;
esac
