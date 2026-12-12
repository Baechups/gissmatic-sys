from django import template
from django.utils import timezone

from core.money import format_qty, format_money

register = template.Library()

BULAN = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
         "Agustus", "September", "Oktober", "November", "Desember"]


@register.filter
def money(value, currency=None):
    """{{ x|money }} → S$; {{ x|money:sale.currency }} → simbol mata uang dokumen (S$ / €)."""
    return format_money(value, currency=currency)


@register.simple_tag
def doc_currency(doc=None):
    """Data mata uang untuk form dokumen (static/js/app.js → ERPCur): id pelanggan overseas (EUR) + mata uang
    dokumen yang sedang diedit. Taruh di dalam konten form (sebelum app.js dimuat)."""
    import json
    from django.utils.safestring import mark_safe
    from sales.models import Customer
    ids = list(Customer.objects.filter(market=Customer.OVERSEAS).values_list("pk", flat=True))
    cur = getattr(doc, "currency", None) or "SGD"
    from quotations.models import Quotation
    qmap = {str(pk): c for pk, c in Quotation.objects.filter(sale__isnull=True).exclude(status=Quotation.REJECTED)
            .values_list("pk", "currency")}
    return mark_safe('<script id="doc-cur" type="application/json">%s</script>'
                     % json.dumps({"eur": ids, "q": qmap, "cur": cur if cur in ("SGD", "EUR", "USD") else "SGD",
                                   "fixed": bool(getattr(doc, "pk", None)) and bool(getattr(doc, "currency_fixed", False)),
                                   "usd": float(getattr(doc, "usd_rate", None) or 0)}))


@register.filter
def cur_symbol(currency):
    from core.money import symbol
    return symbol(currency)


@register.filter
def to_sgd(value, doc):
    """Nominal dokumen → S$ memakai kurs dokumen (doc punya .currency & .sgd_rate)."""
    from core.money import to_sgd as conv
    return conv(value, getattr(doc, "currency", None), getattr(doc, "sgd_rate", None))


@register.filter
def angka(value):
    return format_money(value, prefix="")


@register.filter
def kurs(value):
    """Kurs: sampai 4 desimal tanpa nol di belakang — 1.4500 → "1.45", 20900 → "20,900"."""
    if value in (None, ""):
        return "-"
    s = f"{value:,.4f}"
    return s.rstrip("0").rstrip(".")


@register.filter
def qty(value):
    return format_qty(value)


@register.filter
def sub(value, arg):
    """{{ a|sub:b }} → a − b (angka)."""
    try:
        return value - arg
    except TypeError:
        return value


@register.filter
def angka_input(value):
    """Angka untuk isian <input type=number>: 10.00 → '10', 2.50 → '2.5' (titik desimal, tanpa pemisah ribuan)."""
    if value in (None, ""):
        return ""
    s = format(value, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


@register.filter
def tgl(value):
    if not value:
        return "-"
    if hasattr(value, "hour"):
        value = timezone.localtime(value) if timezone.is_aware(value) else value
        return value.strftime("%d-%m-%Y %H:%M")
    return value.strftime("%d-%m-%Y")


@register.filter
def tgl_panjang(value):
    if not value:
        return "-"
    return f"{value.day} {BULAN[value.month]} {value.year}"


@register.filter
def tgl_doc(value):
    """Tanggal di dokumen cetak: selalu Inggris ("7 December 2026"), apa pun bahasa tampilan."""
    from core.utils import long_date
    return long_date(value)


@register.filter
def tgl_short(value):
    """Tanggal pendek di dokumen cetak: selalu Inggris ("10 Dec 2026"), apa pun bahasa tampilan."""
    if not value:
        return ""
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return f"{value.day:02d} {months[value.month - 1]} {value.year}"


@register.filter
def en(value):
    """Teks dari kode Python (status, pilihan) di dokumen cetak → selalu Inggris lewat katalog."""
    from django.utils import translation

    from core.i18n import tr_text
    with translation.override("en"):
        return tr_text(str(value))


@register.filter
def jam(value):
    if not value:
        return "-"
    if hasattr(value, "tzinfo") and hasattr(value, "date"):
        value = timezone.localtime(value)
    return value.strftime("%H:%M")


@register.filter
def nama_bulan(month):
    try:
        return BULAN[int(month)]
    except (ValueError, IndexError, TypeError):
        return ""


@register.simple_tag(takes_context=True)
def qs(context, **kwargs):
    """Mempertahankan query string (filter) sambil mengganti parameter tertentu."""
    params = context["request"].GET.copy()
    for k, v in kwargs.items():
        if v in (None, ""):
            params.pop(k, None)
        else:
            params[k] = v
    s = params.urlencode()
    return f"?{s}" if s else "?"


@register.filter
def get_item(d, key):
    try:
        return d.get(key)
    except AttributeError:
        return None


@register.inclusion_tag("partials/field.html")
def field(f, label=None, help=None):
    return {"f": f, "label": label or f.label, "help": help or f.help_text}


@register.filter
def angka_koma(value):
    """43,054,000.00"""
    from core.money import round_money
    if value is None:
        return "-"
    return f"{round_money(value):,.2f}"


@register.filter
def terbilang(value, currency=None):
    from core.money import terbilang as tb
    return tb(value, currency)


@register.filter
def split_pairs(value):
    """"a:A,b:B" → [("a","A"),("b","B")] untuk pilihan sederhana di template."""
    return [tuple(p.split(":", 1)) for p in value.split(",") if ":" in p]


@register.filter
def money_short(value):
    """1,250,000 → "1.25 M" (untuk kartu dashboard)."""
    from core.dashboard import short
    num, unit = short(value)
    return f"{num} {unit}".strip()

@register.filter
def persen(value):
    """Angka persen tanpa nol di belakang, 0.400 → "0.4", 60.00 → "60", 0.250 → "0.25"."""
    if value in (None, ""):
        return ""
    s = format(value, "f")
    s = s.rstrip("0").rstrip(".") if "." in s else s
    return s


@register.simple_tag(takes_context=True)
def push_sid(context):
    """v1.10.97: penanda sesi login (potongan hash, bukan kunci sesinya) — static/js/push.js memakainya untuk tahu
    kapan langganan notifikasi HP ini perlu didaftarkan ulang ke user yang sedang login."""
    import hashlib
    request = context.get("request")
    key = getattr(getattr(request, "session", None), "session_key", None) or ""
    return hashlib.sha256(("push:" + key).encode()).hexdigest()[:12] if key else ""


@register.simple_tag
def asset(path):
    """URL berkas statis. Saat DEBUG ditambah ?v=<waktu ubah> agar browser tidak memakai CSS/JS lama dari cache
    (produksi sudah memakai nama berkas ber-hash dari ManifestStaticFilesStorage)."""
    from django.conf import settings
    from django.contrib.staticfiles import finders
    from django.templatetags.static import static
    url = static(path)
    if settings.DEBUG:
        import os
        found = finders.find(path)
        if found:
            url += "?v=%d" % int(os.path.getmtime(found))
    return url
