"""Aturan uang & kuantitas yang konsisten di seluruh aplikasi.

- Uang disimpan NUMERIC(18,2), dihitung dengan Decimal.
- Semua nominal rupiah dibulatkan ke rupiah penuh dengan ROUND_HALF_UP
  pada setiap baris (bruto, diskon) dan pada pajak.
"""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

RUPIAH = Decimal("1")
QTY_STEP = Decimal("0.01")
ZERO = Decimal("0")


def round_rupiah(value):
    return Decimal(value).quantize(RUPIAH, rounding=ROUND_HALF_UP)


def round_qty(value):
    return Decimal(value).quantize(QTY_STEP, rounding=ROUND_HALF_UP)


def to_decimal(value, default=ZERO):
    if value in (None, ""):
        return default
    try:
        return Decimal(str(value).replace(",", "."))
    except (InvalidOperation, ValueError):
        return default


def format_rupiah(value, prefix="Rp "):
    if value is None:
        return "-"
    v = round_rupiah(value)
    neg = v < 0
    s = f"{abs(v):,.0f}".replace(",", ".")
    return f"{'-' if neg else ''}{prefix}{s}"


def format_qty(value):
    if value is None:
        return "-"
    v = Decimal(value).quantize(QTY_STEP)
    if v == v.to_integral():
        s = f"{v:,.0f}"
    else:
        s = f"{v:,.2f}".rstrip("0").rstrip(".")
    return s.replace(",", "#").replace(".", ",").replace("#", ".")


def compute_line(qty, unit_price, discount_percent, discount_nominal=None):
    """Mengembalikan (bruto, nilai_diskon, total_baris) dalam rupiah penuh.
    discount_nominal terisi = diskon rupiah untuk baris itu (v1.10.99), persen diabaikan."""
    gross = round_rupiah(Decimal(qty) * Decimal(unit_price))
    if discount_nominal is not None:
        disc = min(round_rupiah(discount_nominal), gross)
    else:
        disc = round_rupiah(gross * Decimal(discount_percent or 0) / Decimal(100))
    return gross, disc, gross - disc


def compute_totals(lines, tax_enabled, tax_rate, shipping=ZERO):
    """lines: iterable (bruto, diskon, total_baris). Ongkos kirim ikut DPP (dikenai PPN). Mengembalikan dict total."""
    subtotal = sum((l[0] for l in lines), ZERO)
    discount = sum((l[1] for l in lines), ZERO)
    shipping = round_rupiah(shipping or 0)
    dpp = subtotal - discount + shipping
    tax = round_rupiah(dpp * Decimal(tax_rate or 0) / Decimal(100)) if tax_enabled else ZERO
    return {
        "subtotal": subtotal,
        "discount_total": discount,
        "shipping_cost": shipping,
        "taxable_amount": dpp,
        "tax_amount": tax,
        "total": dpp + tax,
    }


_SATUAN = ["", "satu", "dua", "tiga", "empat", "lima", "enam", "tujuh", "delapan", "sembilan", "sepuluh", "sebelas"]


def _terbilang(n):
    n = int(n)
    if n < 12:
        return _SATUAN[n]
    if n < 20:
        return _terbilang(n - 10) + " belas"
    if n < 100:
        return (_terbilang(n // 10) + " puluh " + _terbilang(n % 10)).strip()
    if n < 200:
        return ("seratus " + _terbilang(n - 100)).strip()
    if n < 1000:
        return (_terbilang(n // 100) + " ratus " + _terbilang(n % 100)).strip()
    if n < 2000:
        return ("seribu " + _terbilang(n - 1000)).strip()
    for div, word in ((10**12, "triliun"), (10**9, "miliar"), (10**6, "juta"), (10**3, "ribu")):
        if n >= div:
            return (_terbilang(n // div) + f" {word} " + _terbilang(n % div)).strip()
    return ""


def terbilang(value):
    """1250000 → 'Satu juta dua ratus lima puluh ribu rupiah'."""
    n = int(round_rupiah(value or 0))
    if n == 0:
        return "Nol rupiah"
    words = " ".join(_terbilang(abs(n)).split())
    return ("Minus " if n < 0 else "") + words[0].upper() + words[1:] + " rupiah"
