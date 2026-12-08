#!/usr/bin/env bash
# Instalasi ERP Gissmatic di VPS Ubuntu 22.04/24.04 (jalankan sebagai root).
#   unzip gissmatic-erp-v1.zip -d /opt && cd /opt/gissmatic-erp
#   bash scripts/install-vps.sh erp.domainanda.co.id owner
# Kunci rahasia & sandi dibuat ACAK di server ini; tidak pernah dikirim ke mana pun.
set -euo pipefail

DOMAIN="${1:?Gunakan: install-vps.sh DOMAIN [USERNAME_OWNER]}"
OWNER_USER="${2:-owner}"
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP_DIR"

echo "==> Zona waktu Asia/Singapore"
timedatectl set-timezone Asia/Singapore || true

if ! swapon --show | grep -q .; then
  echo "==> Membuat swap 2 GB (aman untuk VPS RAM 2 GB)"
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "==> Pembaruan sistem & paket dasar"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get upgrade -y
apt-get install -y ca-certificates curl ufw fail2ban unattended-upgrades openssl cron unzip

echo "==> Firewall: hanya SSH, HTTP, HTTPS"
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable
systemctl enable --now fail2ban

if ! docker compose version >/dev/null 2>&1; then
  echo "==> Memasang Docker"
  # Paket resmi Ubuntu dulu (mendukung rilis terbaru), fallback ke skrip Docker.
  apt-get install -y docker.io docker-compose-v2 || apt-get install -y docker.io docker-compose-plugin \
    || curl -fsSL https://get.docker.com | sh
fi
systemctl enable --now docker

if [ ! -f .env ]; then
  echo "==> Membuat .env dengan kunci acak"
  SECRET=$(openssl rand -base64 48 | tr -d '\n/+=' | cut -c1-60)
  DBPASS=$(openssl rand -base64 32 | tr -d '\n/+=' | cut -c1-32)
  OWNERPASS="Gissmatic-$(openssl rand -base64 12 | tr -d '\n/+=' | cut -c1-12)"
  cat > .env <<EOF
DOMAIN=${DOMAIN}
DJANGO_DEBUG=0
DJANGO_SECRET_KEY=${SECRET}
DJANGO_ALLOWED_HOSTS=${DOMAIN}
DJANGO_CSRF_TRUSTED_ORIGINS=https://${DOMAIN}
DJANGO_HSTS_SECONDS=31536000
DB_NAME=gissmatic_erp
DB_USER=gissmatic
DB_PASSWORD=${DBPASS}
DB_HOST=db
DB_PORT=5432
INIT_OWNER_USERNAME=${OWNER_USER}
INIT_OWNER_PASSWORD=${OWNERPASS}
INIT_OWNER_NAME="Owner Gissmatic"
ALLOW_DEMO_DATA=0
EOF
  chmod 600 .env
  echo "$OWNERPASS" > /root/erp-owner-password.txt
  chmod 600 /root/erp-owner-password.txt
else
  echo "==> .env sudah ada, tidak diubah"
fi

echo "==> Build & jalankan aplikasi (beberapa menit)"
docker compose up -d --build

echo "==> Menunggu aplikasi siap"
for i in $(seq 1 60); do
  if docker compose exec -T web python -c "import urllib.request;urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8000/healthz', headers={'Host': '${DOMAIN}'}))" >/dev/null 2>&1; then
    echo "Aplikasi siap."; break
  fi
  sleep 5
done

echo "==> Jadwal backup harian 01:15 WIB"
mkdir -p backups
echo "15 1 * * * root cd $APP_DIR && ./scripts/backup.sh >> backups/backup.log 2>&1" > /etc/cron.d/gissmatic-erp-backup
chmod 644 /etc/cron.d/gissmatic-erp-backup
systemctl enable --now cron

docker compose ps
echo
echo "=================================================================="
echo " ERP Gissmatic terpasang:  https://${DOMAIN}"
echo " Login Owner          :  ${OWNER_USER}"
if [ -f /root/erp-owner-password.txt ]; then
echo " Sandi sementara      :  $(cat /root/erp-owner-password.txt)"
fi
echo " Segera login, GANTI SANDI, lalu hapus /root/erp-owner-password.txt"
echo " HTTPS aktif otomatis setelah DNS ${DOMAIN} mengarah ke IP VPS ini."
echo "=================================================================="
