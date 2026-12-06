# Hubungkan backup ERP ke Google Drive (v1.10.27) — dijalankan SEKALI oleh pemilik di komputernya.
# Cara: klik dua kali hubungkan-gdrive.bat (di folder Downloads\erp-deploy). Browser terbuka → login Google sendiri →
# klik Izinkan. Izin yang diminta hanya "drive.file": rclone hanya bisa melihat/mengubah file yang ia buat sendiri
# (folder "ERP Gissmatic"), bukan isi Drive lainnya. Token langsung dikirim ke server, tidak ditampilkan.
$ErrorActionPreference = "Stop"
$Server = "gissmatic@SERVER-IP"

function Find-Rclone {
    $c = Get-Command rclone -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    $f = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Recurse -Filter rclone.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($f) { return $f.FullName }
    return $null
}

Write-Host "=========================================================="
Write-Host " Hubungkan backup ERP Gissmatic ke Google Drive"
Write-Host "=========================================================="
$rclone = Find-Rclone
if (-not $rclone) {
    Write-Host "[1/3] Memasang rclone (alat salin ke Google Drive)..."
    $ErrorActionPreference = "Continue"
    winget install --id Rclone.Rclone -e --accept-source-agreements --accept-package-agreements | Out-Host
    $ErrorActionPreference = "Stop"
    $rclone = Find-Rclone
    if (-not $rclone) { throw "rclone gagal dipasang. Coba jalankan ulang file ini." }
} else {
    Write-Host "[1/3] rclone sudah ada."
}

Write-Host ""
Write-Host "[2/3] Browser akan terbuka. Login dengan akun Google tempat backup disimpan, lalu klik Izinkan / Allow."
Write-Host "      (Jika muncul 'Google hasn't verified this app', klik Advanced -> lanjutkan ke rclone.)"
# {"scope":"drive.file"} dalam base64 TANPA "=" di akhir (rclone menolak padding: "illegal base64 data")
$ErrorActionPreference = "Continue"   # rclone menulis petunjuk ke stderr; jangan dianggap error
$out = & $rclone authorize "drive" "eyJzY29wZSI6ImRyaXZlLmZpbGUifQ" 2>&1 | Out-String
$ErrorActionPreference = "Stop"
$m = [regex]::Match($out, "--->\s*(.+?)\s*<---", "Singleline")
if (-not $m.Success) { throw "Tidak mendapat izin dari Google. Jalankan ulang file ini." }
$blob = $m.Groups[1].Value.Trim()
if ($blob.StartsWith("{")) {
    $token = $blob
} else {
    # rclone baru mengirim konfigurasi base64: {"token":"{...}"}
    $pad = $blob + ("=" * ((4 - $blob.Length % 4) % 4))
    $json = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($pad.Replace("-", "+").Replace("_", "/")))
    $token = ($json | ConvertFrom-Json).token
}
if (-not $token -or -not $token.Contains("access_token")) { throw "Format izin tidak dikenal. Jalankan ulang file ini." }

Write-Host ""
Write-Host "[3/3] Menyimpan sambungan di server..."
$conf = "[gdrive]`ntype = drive`nscope = drive.file`ntoken = $token`n"
$tmp = [IO.Path]::GetTempFileName()
try {
    [IO.File]::WriteAllText($tmp, $conf, (New-Object Text.UTF8Encoding $false))
    cmd /c "ssh -o ServerAliveInterval=30 $Server ""sudo -n sh -c 'umask 077; mkdir -p /root/.config/rclone && cat > /root/.config/rclone/rclone.conf'"" < ""$tmp"""
    if ($LASTEXITCODE -ne 0) { throw "Gagal menyimpan di server." }
} finally {
    Remove-Item $tmp -Force -ErrorAction SilentlyContinue
}
Write-Host ""
Write-Host "Mengunggah backup pertama ke Google Drive folder 'ERP Gissmatic' (beberapa menit)..."
$ErrorActionPreference = "Continue"
ssh -o ServerAliveInterval=30 $Server "cd /opt/gissmatic-erp && sudo -n ./scripts/backup-gdrive.sh"
Write-Host ""
Write-Host "SELESAI. Mulai sekarang backup harian (01:15 WIB) otomatis disalin ke Google Drive folder 'ERP Gissmatic'."
