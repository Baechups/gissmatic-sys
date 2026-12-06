#!/bin/sh
# Salin backup ke Google Drive, folder "ERP Gissmatic" (v1.10.27). Dipanggil otomatis di akhir scripts/backup.sh.
#   - remote rclone "gdrive" (scope drive.file = hanya file buatan rclone) dibuat sekali lewat hubungkan-gdrive.bat
#     di komputer pemilik → /root/.config/rclone/rclone.conf
#   - salinan di Drive yang lebih tua dari 90 hari dihapus (backup di server tetap 30 terakhir)
# Belum terhubung / rclone belum ada → dilewati tanpa error, backup di server tetap jalan.
set -eu
cd "$(dirname "$0")/.."
REMOTE="${GDRIVE_REMOTE:-gdrive}"
FOLDER="${GDRIVE_FOLDER:-ERP Gissmatic}"
KEEP_DAYS="${GDRIVE_KEEP_DAYS:-90}"

command -v rclone >/dev/null 2>&1 || { echo "Google Drive: rclone belum terpasang, dilewati."; exit 0; }
rclone listremotes 2>/dev/null | grep -qx "$REMOTE:" || { echo "Google Drive: belum dihubungkan, dilewati."; exit 0; }

rclone copy backups "$REMOTE:$FOLDER" --include "erp-*.dump" --include "media-*.tar.gz"
rclone delete "$REMOTE:$FOLDER" --min-age "${KEEP_DAYS}d" --include "erp-*.dump" --include "media-*.tar.gz"
echo "Google Drive: salinan di \"$FOLDER\" = $(rclone lsf "$REMOTE:$FOLDER" --include "erp-*.dump" | wc -l) backup database."
