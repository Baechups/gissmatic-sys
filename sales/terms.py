"""Termin pembayaran penjualan barang (v1.10.60): DP / progress payment, mis. 50% DP + 50% CBD (pelanggan baru) atau
50% DP + 50% 30/60 hari setelah kirim (nilai besar). Memakai SaleTerm & invoice termin yang sama dengan Transaksi
Project (`project._plan_terms`, `project.invoice_term`, `project.term_rows`) — semua termin "dari total".

Penjualan tanpa termin tetap seperti biasa: 1 invoice (invoicing.Invoice). Penjualan bertermin tidak memakai
invoice biasa; tiap termin ditagih dengan invoice sendiri. Faktur Excel termin = cetakan FAKTUR biasa: semua barang
tetap tercantum + 1 baris nama termin (mis. "DOWN PAYMENT 50%") dengan SUB TOTAL = nilai termin.
"""
from decimal import Decimal

from .models import SaleTerm

# Label & syarat termin tersimpan dan dicetak di invoice → bahasa Inggris
AFTER_PO, CBD, AFTER_SHIP = "After PO received", "Before delivery (CBD)", "After delivery"
CONDITIONS = [AFTER_PO, CBD, AFTER_SHIP]

# Pilihan cepat: (label, %, syarat, tempo hari) — tempo None = TOP pelanggan
PRESETS = {
    "dp50cbd": ("50% DP + 50% CBD", [("DOWN PAYMENT 50%", 50, AFTER_PO, 0), ("BALANCE PAYMENT 50%", 50, CBD, 0)]),
    "dp50top": ("50% DP + 50% setelah kirim (TOP)", [("DOWN PAYMENT 50%", 50, AFTER_PO, 0),
                                                     ("BALANCE PAYMENT 50%", 50, AFTER_SHIP, None)]),
    "dp30top": ("30% DP + 70% setelah kirim (TOP)", [("DOWN PAYMENT 30%", 30, AFTER_PO, 0),
                                                     ("BALANCE PAYMENT 70%", 70, AFTER_SHIP, None)]),
}


def presets(top_days):
    """PRESETS untuk form (JSON): tempo None diisi TOP pelanggan / default perusahaan."""
    return {k: {"name": name, "terms": [{"label": l, "percent": p, "condition": c,
                                         "due_days": top_days if d is None else d} for l, p, c, d in rows]}
            for k, (name, rows) in PRESETS.items()}


def save(sale, terms):
    """Simpan rencana termin penjualan barang (list kosong = tanpa termin, invoice biasa). Dipanggil setelah baris &
    total ditulis (services.save_draft)."""
    from .project import _plan_terms
    sale.terms.all().delete()
    if not terms:
        return
    plan = _plan_terms(sale, [dict(t, basis=SaleTerm.TOTAL) for t in terms])
    for pos, p in enumerate(plan):
        SaleTerm.objects.create(sale=sale, position=pos, label=p["label"], basis=SaleTerm.TOTAL, percent=p["percent"],
                                condition=p["condition"], due_days=p["due_days"], dpp=p["dpp"],
                                tax_amount=p["tax_amount"])


def retax(sale):
    """GST penjualan diubah saat invoice termin pertama (seperti invoice biasa) → DPP tetap, GST tiap termin dihitung
    ulang. Hanya selama belum ada termin yang ditagih."""
    from .project import _plan_terms
    terms = list(sale.terms.all())
    plan = _plan_terms(sale, [{"label": t.label, "basis": t.basis, "percent": t.percent, "condition": t.condition,
                               "due_days": t.due_days} for t in terms])
    for t, p in zip(terms, plan):
        t.dpp, t.tax_amount = p["dpp"], p["tax_amount"]
        t.save(update_fields=["dpp", "tax_amount"])


def payment_text(term):
    """PAYMENT di faktur: CASH (setelah PO) / CBD / '30 DAYS' (setelah kirim)."""
    cond = (term.condition or "").lower()
    if "cbd" in cond or "before delivery" in cond:
        return "CBD"
    if "after delivery" in cond and term.due_days:
        return f"{term.due_days} DAYS"
    return "CASH" if not term.due_days else f"{term.due_days} DAYS"


def is_cbd(term):
    return payment_text(term) == "CBD"


def unpaid_cbd(sale):
    """Termin CBD (bayar sebelum kirim) yang belum lunas → peringatan saat membuat surat jalan (tidak diblokir).
    Lunas = pembayaran sudah menutup termin itu & termin sebelumnya (walau invoicenya belum dibuat)."""
    if sale.kind != sale.ITEM:
        return []
    out, need = [], Decimal(0)
    for t in sale.terms.all():
        need += t.total
        if is_cbd(t) and sale.amount_paid < need:
            out.append(t)
    return out


def faktur_data(term):
    """Isi cetakan FAKTUR (invoicing.faktur_excel.build) untuk invoice termin penjualan barang."""
    from core.sets import merged
    from delivery.sj_excel import city_of
    from invoicing.faktur_excel import line_data, tax_fields
    sale = term.sale
    sjs = list(sale.deliveries.filter(is_void=False).order_by("date", "id").values_list("number", flat=True))
    lines = []
    for l in merged(sale.lines.all(), "product_sku", "product_name"):
        lines.append(line_data(l))
    extra = [("FREIGHT", sale.shipping_cost)] if sale.shipping_cost else []
    extra.append((term.label.upper(), term.dpp))
    return {"number": term.faktur_number or (sjs[0] if sjs else term.number), "sj_no": ", ".join(sjs)[:40] or "-",
            "date": term.invoice_date, "city": city_of(sale.warehouse), "to_name": sale.customer_name,
            "to_address": sale.customer_address, "po": sale.customer_po, "payment": payment_text(term),
            "lines": lines, "extra": extra, "subtotal": term.dpp,
            "total": term.total, **tax_fields(sale, term.tax_amount)}
