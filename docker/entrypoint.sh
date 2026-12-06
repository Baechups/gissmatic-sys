#!/bin/sh
set -e
# Tunggu database siap
for i in $(seq 1 30); do
  pg_isready -h "${DB_HOST:-db}" -p "${DB_PORT:-5432}" -U "${DB_USER:-gissmatic}" >/dev/null 2>&1 && break
  echo "Menunggu database..."; sleep 2
done
python manage.py migrate --noinput
python manage.py init_setup
exec "$@"
