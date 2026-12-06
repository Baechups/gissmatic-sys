#!/bin/sh
# Pulihkan database dari file backup.  PERINGATAN: data saat ini DITIMPA.
#   ./scripts/restore.sh backups/erp-20261023-0115.dump [backups/media-20261023-0115.tar.gz]
set -eu
cd "$(dirname "$0")/.."
# Baca hanya variabel yang diperlukan (tanpa "source" agar aman untuk nilai berspasi)
envval() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- | sed -e 's/^["\x27]//' -e 's/["\x27]$//'; }
DB_USER=$(envval DB_USER); DB_NAME=$(envval DB_NAME)
DUMP="${1:?Gunakan: restore.sh FILE.dump [FILE-media.tar.gz]}"
MEDIA="${2:-}"
printf "Data di database '%s' akan DITIMPA dengan %s. Ketik YA untuk lanjut: " "${DB_NAME:-gissmatic_erp}" "$DUMP"
read ans
[ "$ans" = "YA" ] || { echo "Dibatalkan."; exit 1; }
docker compose stop web
docker compose exec -T db pg_restore -U "${DB_USER:-gissmatic}" -d "${DB_NAME:-gissmatic_erp}" --clean --if-exists --no-owner < "$DUMP"
if [ -n "$MEDIA" ]; then
  docker compose run --rm -T --entrypoint sh web -c "tar xzf - -C /app" < "$MEDIA"
fi
docker compose start web
echo "Restore selesai. Periksa aplikasi lalu login."
