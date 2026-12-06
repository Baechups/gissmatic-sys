#!/bin/sh
# Backup database + file media (logo). Jalankan dari folder aplikasi di VPS.
#   ./scripts/backup.sh            → backups/erp-YYYYmmdd-HHMM.dump + media-*.tar.gz
# Jadwalkan harian (crontab -e):
#   15 1 * * * cd /opt/gissmatic-erp && ./scripts/backup.sh >> backups/backup.log 2>&1
set -eu
cd "$(dirname "$0")/.."
# Baca hanya variabel yang diperlukan (tanpa "source" agar aman untuk nilai berspasi)
envval() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- | sed -e 's/^["\x27]//' -e 's/["\x27]$//'; }
DB_USER=$(envval DB_USER); DB_NAME=$(envval DB_NAME)
STAMP=$(date +%Y%m%d-%H%M)
mkdir -p backups
docker compose exec -T db pg_dump -U "${DB_USER:-gissmatic}" -d "${DB_NAME:-gissmatic_erp}" -Fc > "backups/erp-$STAMP.dump"
docker compose exec -T web tar czf - -C /app media > "backups/media-$STAMP.tar.gz"
# Simpan 30 backup terakhir
ls -1t backups/erp-*.dump 2>/dev/null | tail -n +31 | xargs -r rm -f
ls -1t backups/media-*.tar.gz 2>/dev/null | tail -n +31 | xargs -r rm -f
echo "Backup selesai: backups/erp-$STAMP.dump ($(du -h "backups/erp-$STAMP.dump" | cut -f1))"
# Salinan di luar server: Google Drive folder "ERP Gissmatic" (v1.10.27); gagal salin tidak menggagalkan backup
./scripts/backup-gdrive.sh || echo "PERINGATAN: salin ke Google Drive gagal (backup di server tetap ada)."
