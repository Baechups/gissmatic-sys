"""Up %, level harga P1..Pn, dan minus.

Cara hitung (sesuai sheet CAL & file penawaran JKT):
  P1 naik  = P1 × (1 + up/100)                   mis. "Up 3%" saat ada kenaikan harga
  Pn       = P1 × (1 − selisih)^(n−1)            selisih default 5% → P2 = P1×0,95, P3 = P1×0,95², ...
  Pn − m   = Pn × (1 − m/100)                    mis. P1−0,5 = P1 × 0,995
  FP (faktor) = (1 + up%) × 0,95^(n−1) × (1 − minus%)   mis. Up 3% P9 = 1,03 × 0,95^8 = 0,683
  Harga Rp = P1 × FP × kurs, dibulatkan ke atas ke kelipatan yang diatur.
"""
from decimal import Decimal

from django import forms

MAX_LEVEL = 20
LEVELS = [(str(i), f"P{i}") for i in range(1, MAX_LEVEL + 1)]  # opsi "Manual" (faktor pengali) dihapus atas permintaan user
MINUS_VALUES = ([Decimal(i) / 2 for i in range(0, 21)]          # 0 – 10 % per 0,5
                + [Decimal(i) for i in range(11, 61)])           # 11 – 60 % per 1 (mis. PNET−60% S7-300, v1.10.67)


def _fmt(d):
    s = format(d.normalize(), "f")
    return s.replace(".", ",")


UP_VALUES = [Decimal(i) / 2 for i in range(0, 61)]  # 0 – 30 % per 0,5
UP = [(format(u.normalize(), "f"), "Up 0" if u == 0 else f"Up {_fmt(u)}%") for u in UP_VALUES]
MINUS = [(format(m.normalize(), "f"), "−0" if m == 0 else f"−{_fmt(m)}%") for m in MINUS_VALUES]


def level_factor(level, minus=0, step_pct=5, up=0):
    level = int(level or 1)
    f = ((Decimal(1) + Decimal(up or 0) / 100) * (Decimal(1) - Decimal(step_pct) / 100) ** (level - 1)
         * (Decimal(1) - Decimal(minus or 0) / 100))
    return f.quantize(Decimal("0.00000001"))


def label(level, minus, up=0):
    if level is None:
        return ""
    if int(level) == 0:
        return "Manual"
    m, u = Decimal(minus or 0), Decimal(up or 0)
    return (f"Up {_fmt(u)}% " if u else "") + f"P{level}" + (f" −{_fmt(m)}%" if m else "")


UP_MAX = Decimal(100)


def parse_up(v):
    """"7,25" / "7.25" / "5%" → Decimal; kosong → None; tidak valid → ValueError."""
    s = str(v if v is not None else "").strip().replace("%", "").replace(" ", "").replace(",", ".")
    if not s:
        return None
    try:
        d = Decimal(s)
    except ArithmeticError:
        raise ValueError("Up harus angka, mis. 5 atau 7,25.") from None
    if not d.is_finite() or not (0 <= d <= UP_MAX) or d != d.quantize(Decimal("0.01")):
        raise ValueError("Up 0–100%, maksimal 2 angka di belakang koma.")
    return d


class UpField(forms.CharField):
    """Up (naik %) diketik bebas (v1.10.87); hasil bersih = teks titik desimal ("7.25") atau "" agar alur lama tetap jalan."""

    def to_python(self, value):
        try:
            d = parse_up(super().to_python(value))
        except ValueError as e:
            raise forms.ValidationError(str(e)) from None
        return "" if d is None else format(d.normalize(), "f")


def user_up(user, co):
    """Up default dokumen baru: milik sales (Profil saya) bila diisi, selain itu Up perusahaan."""
    own = getattr(user, "default_price_up", None)
    return own if own is not None else co.default_price_up


def header_fields(form, prefix_id=True):
    """Tambahkan field level & minus ke form header (penjualan/penawaran)."""
    form.fields["price_level"] = forms.ChoiceField(label="Default level", choices=LEVELS, required=False)
    form.fields["price_minus"] = forms.ChoiceField(label="Default minus", choices=MINUS, required=False)
    form.fields["price_up"] = UpField(label="Default Up (naik %)", required=False, max_length=10,
                                      help_text="Ketik bebas, mis. 7,25. Up default Anda diatur di Profil saya.")
    form.fields["price_up"].widget.attrs.update({"class": "input num", "id": "id_price_up", "inputmode": "decimal",
                                                 "list": "up-list", "autocomplete": "off"})
    form.fields["price_level"].widget.attrs.update({"class": "input", "id": "id_price_level"})
    form.fields["price_minus"].widget.attrs.update({"class": "input", "id": "id_price_minus"})


def line_fields(form):
    form.fields["price_level"] = forms.ChoiceField(choices=[("", "P default")] + LEVELS, required=False)
    form.fields["price_minus"] = forms.ChoiceField(choices=[("", "− default")] + MINUS, required=False)
    form.fields["price_up"] = UpField(required=False, max_length=10)
    form.fields["price_up"].widget.attrs.update({"class": "input num js-up", "placeholder": "Up", "inputmode": "decimal",
                                                 "list": "up-list", "autocomplete": "off", "title": "Up % (kosong = ikut default)"})
    form.fields["price_level"].widget.attrs.update({"class": "input js-lvl"})
    form.fields["price_minus"].widget.attrs.update({"class": "input js-minus"})


def clean_level(v):
    return int(v) if v not in (None, "") else None


def clean_up(v):
    return Decimal(v) if v not in (None, "") else None


def clean_minus(v):
    return Decimal(v) if v not in (None, "") else None
