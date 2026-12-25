#!/bin/bash
# Préparation unique sur VPS Debian 12 ou Ubuntu 24.04, après connexion par clé.
set -euo pipefail
test "$(hostname)" = wavy-erp-prod
test "$EUID" = 0
test "$PWD" = /opt/wavy-devops
test ! -e /etc/wavy/machine-id
: "${ADMIN_CIDR:?Adresse IP administrateur avec masque requise}"
python3 -c 'import ipaddress,sys; n=ipaddress.ip_network(sys.argv[1]); assert n.prefixlen==n.max_prefixlen' "$ADMIN_CIDR"
. /etc/os-release
case "$ID:$VERSION_ID" in ubuntu:24.04|debian:12) ;; *) exit 1;; esac
apt-get update
apt-get install -y ca-certificates curl python3-yaml git ufw restic chrony unattended-upgrades
install -d -m755 /etc/apt/keyrings
curl -fsSL "https://download.docker.com/linux/$ID/gpg" -o /etc/apt/keyrings/docker.asc
chmod 644 /etc/apt/keyrings/docker.asc
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/$ID $VERSION_CODENAME stable" >/etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
systemctl enable --now docker chrony unattended-upgrades
install -d -m700 /etc/wavy /var/lib/wavy
install -m600 /etc/machine-id /etc/wavy/machine-id
install -m600 prod/application.example /etc/wavy/application.env
install -m600 prod/restic.example /etc/wavy/restic.env
install -m600 prod/alert.example /etc/wavy/alert.env
umask 077
openssl rand -hex 48 >/etc/wavy/repository.key
python3 - <<'PY'
from pathlib import Path
import secrets
p=Path('/etc/wavy/application.env')
p.write_text(''.join(k+'='+ (secrets.token_hex(32) if k.endswith(('_PASSWORD','_SECRET')) else v)+'\n'
                     for k,v in (line.split('=',1) for line in p.read_text().splitlines())))
PY
install -o root -g root -m755 prod/check-release.py /usr/local/sbin/wavy-check-release
install -m644 prod/wavy*{service,timer} /etc/systemd/system/
systemctl daemon-reload
ufw default deny incoming
ufw allow from "$ADMIN_CIDR" to any port 22 proto tcp
echo 'Tester une deuxième connexion SSH par clé avant activation des restrictions SSH et du pare-feu.'
