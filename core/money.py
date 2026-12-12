"""Aturan uang & kuantitas yang konsisten di seluruh aplikasi.

- Mata uang dasar: dolar Singapura (SGD), dua desimal.
- Uang disimpan NUMERIC(18,2), dihitung dengan Decimal.
- Semua nominal dibulatkan ke sen dengan ROUND_HALF_UP pada setiap baris (bruto, diskon) dan pada pajak.
- Tampilan: pemisah ribuan koma, desimal titik — S$ 1,234.56.
"""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CURRENCY_CODE = "SGD"
CURRENCY_SYMBOL = "S$"
# Mata uang dokumen: pelanggan lokal = SGD, pelanggan overseas = EUR. Nominal dokumen disimpan dalam mata uangnya
# sendiri; laporan gabungan dikonversi ke S$ memakai kurs dokumen (Sale.eur_rate), lihat sgd_expr().
SGD, EUR, USD = "SGD", "EUR", "USD"
CURRENCY_CHOICES = [(SGD, "SGD"), (EUR, "EUR"), (USD, "USD")]
CURRENCY_SYMBOLS = {SGD: "S$", EUR: "€", USD: "US$"}
CURRENCY_NAMES = {SGD: ("Singapore dollar", "Singapore dollars", "cent", "cents"), EUR: ("euro", "euros", "cent", "cents"),
                  USD: ("US dollar", "US dollars", "cent", "cents")}
CENT = Decimal("0.01")
QTY_STEP = Decimal("0.01")
ZERO = Decimal("0")


def round_money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def round_qty(value):
    return Decimal(value).quantize(QTY_STEP, rounding=ROUND_HALF_UP)


def to_decimal(value, default=ZERO):
    if value in (None, ""):
        return default
    try:
        return Decimal(str(value).replace(",", "."))
    except (InvalidOperation, ValueError):
        return default


def symbol(currency=None):
    """Simbol mata uang dokumen: "S$" (bawaan) atau "€"."""
    return CURRENCY_SYMBOLS.get(currency or SGD, CURRENCY_SYMBOL)


def fx(list_currency, doc_currency, eur_rate, usd_rate=None):
    """Pengali harga dasar (mata uang price list) → mata uang dokumen, lewat EUR.
    eur_rate = S$ per 1 EUR, usd_rate = US$ per 1 EUR. Mata uang sama = 1; kurs yang dibutuhkan kosong = 0."""
    a, b = list_currency or SGD, doc_currency or SGD
    if a == b:
        return Decimal(1)
    per_eur = {EUR: Decimal(1), SGD: Decimal(eur_rate or 0), USD: Decimal(usd_rate or 0)}
    if not per_eur.get(a) or not per_eur.get(b):
        return ZERO
    return per_eur[b] / per_eur[a]


def sgd_rate(currency, eur_rate, usd_rate=None):
    """S$ per 1 unit mata uang dokumen: SGD = 1, EUR = kurs EUR, USD = kurs EUR ÷ kurs USD."""
    return fx(currency, SGD, eur_rate, usd_rate)


def to_sgd(value, currency=None, rate=None):
    """Nominal dokumen → S$. rate = S$ per 1 unit mata uang dokumen (Sale.sgd_rate); dokumen SGD apa adanya."""
    if value is None:
        return None
    if currency and currency != SGD:
        return round_money(Decimal(value) * Decimal(rate or 0))
    return value


def sgd_expr(field, prefix=""):
    """Ekspresi ORM nilai S$ dari kolom nominal penjualan (untuk Sum lintas mata uang).
    prefix = jalur ke Sale, mis. "sale__" untuk Payment/SaleLine/Invoice."""
    from django.db.models import Case, DecimalField, ExpressionWrapper, F, When
    out = DecimalField(max_digits=20, decimal_places=2)
    expr = field if hasattr(field, "resolve_expression") else F(field)
    return Case(When(**{prefix + "currency": SGD}, then=ExpressionWrapper(expr, output_field=out)),
                default=ExpressionWrapper(expr * F(prefix + "sgd_rate"), output_field=out), output_field=out)


def format_money(value, prefix=None, currency=None):
    """prefix None = simbol mata uang (currency kosong = S$); prefix "" = angka saja."""
    if value is None:
        return "-"
    if prefix is None:
        prefix = symbol(currency) + " "
    v = round_money(value)
    return f"{'-' if v < 0 else ''}{prefix}{abs(v):,.2f}"


def format_qty(value):
    if value is None:
        return "-"
    v = Decimal(value).quantize(QTY_STEP)
    if v == v.to_integral():
        return f"{v:,.0f}"
    return f"{v:,.2f}".rstrip("0").rstrip(".")


def compute_line(qty, unit_price, discount_percent, discount_nominal=None):
    """Mengembalikan (bruto, nilai_diskon, total_baris) dibulatkan ke sen.
    discount_nominal terisi = diskon nominal untuk baris itu (v1.10.99), persen diabaikan."""
    gross = round_money(Decimal(qty) * Decimal(unit_price))
    if discount_nominal is not None:
        disc = min(round_money(discount_nominal), gross)
    else:
        disc = round_money(gross * Decimal(discount_percent or 0) / Decimal(100))
    return gross, disc, gross - disc


def compute_totals(lines, tax_enabled, tax_rate, shipping=ZERO):
    """lines: iterable (bruto, diskon, total_baris). Ongkos kirim ikut DPP (dikenai GST). Mengembalikan dict total."""
    subtotal = sum((l[0] for l in lines), ZERO)
    discount = sum((l[1] for l in lines), ZERO)
    shipping = round_money(shipping or 0)
    dpp = subtotal - discount + shipping
    tax = round_money(dpp * Decimal(tax_rate or 0) / Decimal(100)) if tax_enabled else ZERO
    return {
        "subtotal": subtotal,
        "discount_total": discount,
        "shipping_cost": shipping,
        "taxable_amount": dpp,
        "tax_amount": tax,
        "total": dpp + tax,
    }


_ONES = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen",
         "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def _words(n):
    n = int(n)
    if n < 20:
        return _ONES[n]
    if n < 100:
        return (_TENS[n // 10] + ("-" + _ONES[n % 10] if n % 10 else "")).strip()
    if n < 1000:
        return (_ONES[n // 100] + " hundred " + _words(n % 100)).strip()
    for div, word in ((10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (10**3, "thousand")):
        if n >= div:
            return (_words(n // div) + f" {word} " + _words(n % div)).strip()
    return ""


def terbilang(value, currency=None):
    """1250.50 → 'One thousand two hundred fifty Singapore dollars and fifty cents' (EUR: '... euros and fifty cents')."""
    v = round_money(value or 0)
    one, many, cent, cents_word = CURRENCY_NAMES.get(currency or SGD, CURRENCY_NAMES[SGD])
    dollars, cents = divmod(int(abs(v) * 100), 100)
    words = (_words(dollars) or "zero") + " " + (one if dollars == 1 else many)
    if cents:
        words += " and " + _words(cents) + " " + (cent if cents == 1 else cents_word)
    return ("Minus " + words) if v < 0 else words[0].upper() + words[1:]
