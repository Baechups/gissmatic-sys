"""Usulan nomor dokumen yang diketik user (invoice, penjualan, surat jalan): nomor terakhir cabang yang sama,
angka urutnya +1. Tiap cabang bisa memakai format masing-masing; user tetap boleh mengetik nomor lain."""
import re


def _is_date_part(m):
    t = m.group()
    if len(t) == 4 and 2000 <= int(t) <= 2099:                       # tahun 2026
        return True
    return len(t) == 6 and t.startswith("20") and 1 <= int(t[4:]) <= 12   # periode 202610


AUTO_RE = re.compile(r"^(SO|SJ|INV)-\d{6}-\d{4}$")     # nomor otomatis lama (SO-202610-0018)


def _seq(number):
    runs = [m for m in re.finditer(r"\d+", number or "") if not _is_date_part(m)]
    if not runs:
        return None
    return int(max(runs, key=lambda x: (len(x.group()), x.start())).group())


def pick_last(numbers):
    """Dasar usulan dari daftar nomor cabang (terbaru dibuat dulu): bila user sudah memakai format sendiri
    (bukan nomor otomatis SO-/SJ-/INV-YYYYMM-NNNN), lanjutkan format itu dari angka urut terbesar;
    selain itu nomor terbaru."""
    numbers = [n for n in numbers if n]
    custom = [n for n in numbers if not AUTO_RE.match(n) and _seq(n) is not None]
    if custom:
        return max(custom, key=lambda n: (_seq(n), -custom.index(n)))
    return numbers[0] if numbers else ""


def next_after(last, exists=None, tries=50):
    """'INV/SG/0156/X/26' → 'INV/SG/0157/X/26'; 'SO-202610-0018' → 'SO-202610-0019'.
    Angka urut = deret angka terpanjang yang bukan tahun/periode (bila sama panjang, yang paling kanan);
    nol di depan dipertahankan. exists(nomor) → True bila sudah dipakai (dicoba nomor berikutnya)."""
    if not last:
        return ""
    runs = [m for m in re.finditer(r"\d+", last) if not _is_date_part(m)]
    if not runs:
        return ""
    m = max(runs, key=lambda x: (len(x.group()), x.start()))
    n, width = int(m.group()), len(m.group())
    for _ in range(tries):
        n += 1
        cand = last[:m.start()] + str(n).zfill(width) + last[m.end():]
        if exists is None or not exists(cand):
            return cand
    return ""


def clean(number):
    return " ".join((number or "").split())[:30]
