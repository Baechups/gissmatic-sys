"""Transaksi Project (v1.10.19): material (BOQ) + jasa dengan nilai sesuai PO, termin pembayaran dengan invoice per
termin, dan BAST jasa. Disimpan sebagai Sale kind=project supaya stok, surat jalan (material saja) & pembayaran memakai
alur yang sama, tetapi terpisah dari daftar/piutang/laporan penjualan biasa (Sale.objects.items()).

  Harga jual per baris = nilai PO bagian itu dibagi menurut harga hitungan (qty × harga hitungan; tanpa harga → menurut
  qty), dibulatkan ke rupiah; sisa pembulatan ke baris terakhir ber-qty 1.
  Termin: DPP = nilai bagian (material / jasa / total) × %; termin terakhir tiap bagian & GST termin terakhir menampung
  sisa pembulatan supaya jumlah termin = nilai kontrak.
"""
import datetime as dt
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from core import audit
from core.exceptions import BusinessError
from core.money import format_money, round_money, round_qty

from . import services
from .models import Sale, SaleLine, SaleTerm

ZERO = Decimal("0")

# Pilihan cepat termin (dari surat penawaran project): (label, dari, %, syarat tagih, tempo hari)
PRESETS = {
    "full": ("100% setelah selesai", [("100%", SaleTerm.TOTAL, 100, "After completion of work", 30)]),
    "dp30": ("30% DP + 70% setelah selesai", [("Down payment 30%", SaleTerm.TOTAL, 30, "After PO received", 14),
                                              ("70%", SaleTerm.TOTAL, 70, "After completion of work", 45)]),
    "m90": ("Material 90/5/5 + Jasa 100% BAST", [
        ("Material 90%", SaleTerm.MATERIAL, 90, "Material received", 30),
        ("Material 5%", SaleTerm.MATERIAL, 5, "After commissioning", 30),
        ("Material 5% (retention)", SaleTerm.MATERIAL, 5, "3-month retention", 30),
        ("Service 100%", SaleTerm.SERVICE, 100, "After handover certificate", 30)]),
}


def line_code(section, code, name):
    """Kode barang: Type yang diketik; jasa / baris tanpa Type memakai baris pertama nama (dicetak di SJ & faktur)."""
    first = ((name or "").strip().splitlines() or [""])[0]
    return (" ".join((code or "").split()) or " ".join(first.split()))[:60].strip()


def allocate(rows, value):
    """Harga satuan tiap baris supaya Σ qty × harga = value (nilai PO bagian ini)."""
    value = round_money(value or 0)
    qtys = [round_qty(r["qty"]) for r in rows]
    weights = [q * Decimal(r.get("calc_price") or 0) for q, r in zip(qtys, rows)]
    if not sum(weights):
        weights = qtys
    total_w = sum(weights)
    prices = [round_money(value * w / total_w / q) if total_w and q else ZERO for q, w in zip(qtys, weights)]
    diff = value - sum((round_money(q * p) for q, p in zip(qtys, prices)), ZERO)
    ones = [i for i, q in enumerate(qtys) if q == 1 and prices[i] + diff >= 0]
    if diff and ones:
        prices[ones[-1]] += diff
    return prices


def section_values(sale):
    lines = list(sale.lines.all())
    svc = sum((l.line_total for l in lines if l.section == SaleLine.SERVICE), ZERO)
    return sum((l.line_total for l in lines), ZERO) - svc, svc


def _plan_terms(sale, terms):
    """Validasi rencana termin & hitung DPP/GST → [dict]. terms: [{label, basis, percent, condition, due_days}]."""
    terms = [t for t in terms if t.get("label") or t.get("percent")]
    if not terms:
        raise BusinessError("Isi minimal satu termin pembayaran.")
    mat, svc = section_values(sale)
    values = {SaleTerm.MATERIAL: mat, SaleTerm.SERVICE: svc, SaleTerm.TOTAL: sale.taxable_amount}   # total = DPP (+ ongkir)
    names = {SaleTerm.MATERIAL: "material", SaleTerm.SERVICE: "jasa", SaleTerm.TOTAL: "total"}
    bases = {t["basis"] for t in terms}
    if SaleTerm.TOTAL in bases and len(bases) > 1:
        raise BusinessError("Termin 'Total' tidak bisa dicampur dengan termin per Material/Jasa.")
    if SaleTerm.TOTAL not in bases:
        for b, v in ((SaleTerm.MATERIAL, mat), (SaleTerm.SERVICE, svc)):
            if v and b not in bases:
                raise BusinessError(f"Nilai {names[b]} belum punya termin.")
    plan = []
    for i, t in enumerate(terms, 1):
        pct = Decimal(t.get("percent") or 0)
        if pct <= 0 or pct > 100:
            raise BusinessError(f"Termin {i}: persen harus 1–100.")
        if not values[t["basis"]]:
            raise BusinessError(f"Termin {i}: tidak ada nilai {names[t['basis']]} di transaksi ini.")
        plan.append({**t, "label": (t.get("label") or f"Termin {i}").strip()[:80], "percent": pct,
                     "condition": (t.get("condition") or "").strip()[:120], "due_days": int(t.get("due_days") or 0)})
    for b in bases:
        s = sum((p["percent"] for p in plan if p["basis"] == b), ZERO)
        if s != 100:
            raise BusinessError(f"Jumlah persen termin {names[b]} harus 100% (sekarang {s:g}%).")
        group = [p for p in plan if p["basis"] == b]
        for p in group:
            p["dpp"] = round_money(values[b] * p["percent"] / 100)
        group[-1]["dpp"] += values[b] - sum((p["dpp"] for p in group), ZERO)
    rate = Decimal(sale.tax_rate or 0) if sale.tax_enabled else ZERO
    for p in plan:
        p["tax_amount"] = round_money(p["dpp"] * rate / 100)
    plan[-1]["tax_amount"] += sale.tax_amount - sum((p["tax_amount"] for p in plan), ZERO)
    return plan


def _product_for(section, code, name, unit):
    from inventory.models import Product
    from pricing import services as pricing
    from inventory.catalog import pick
    p = pick(code)
    if p:
        return p
    if section == SaleLine.MATERIAL:
        pl = pricing.get(code)
        if pl:
            return Product(sku=pl.sku, name=(name or pl.description or pl.sku).splitlines()[0][:500], unit=unit or "pcs")
    return Product(sku=code, name=((name or "").strip().splitlines() or [code])[0][:500] or code, unit=unit or "pcs",
                   track_stock=section == SaleLine.MATERIAL)


@transaction.atomic
def save_project(user, header, lines, terms, sale=None, idempotency_key=None):
    """Simpan draft Transaksi Project → (sale, dibuat_baru, [peringatan]).
    header: customer, date, warehouse, number, customer_po, customer_po_date, salesperson, notes, project_title, attn,
            material_value, service_value, tax_enabled, tax_rate, quotation (opsional)
    lines: [{section, code, name, qty, unit, brand, calc_price, supply}]  terms: [{label, basis, percent, condition, due_days}]
    supply material (v1.10.50): ready / indent / kosong = otomatis dari stok bebas gudang."""
    if sale is not None and sale.kind != Sale.PROJECT:
        raise BusinessError("Bukan transaksi project.")
    if not (header.get("project_title") or "").strip():
        raise BusinessError("Judul project wajib diisi.")
    rows = []
    for i, l in enumerate(lines, 1):
        code = line_code(l["section"], l.get("code"), l.get("name"))
        if not code:
            raise BusinessError(f"Baris {i}: isi Type atau nama barang / pekerjaan.")
        unit = " ".join((l.get("unit") or "").split()).lower()[:20] or ("lot" if l["section"] == SaleLine.SERVICE else "pcs")
        rows.append({"section": l["section"], "product": _product_for(l["section"], code, l.get("name"), unit),
                     "name": (" ".join((l.get("name") or "").split()) or code)[:500], "unit": unit,
                     "qty": l["qty"], "brand": (l.get("brand") or "").strip()[:60],
                     "supply": l.get("supply") if l["section"] == SaleLine.MATERIAL else "",
                     "calc_price": round_money(l["calc_price"]) if l.get("calc_price") not in (None, "") else None})
        if l.get("per_set") not in (None, "") and l["section"] == SaleLine.MATERIAL:   # komponen set (v1.10.56)
            rows[-1].update(per_set=l["per_set"], calc_price=None, unit_price=ZERO)
    if not rows:
        raise BusinessError("Isi minimal satu baris material atau jasa.")
    warnings = []
    for sec, key in ((SaleLine.MATERIAL, "material_value"), (SaleLine.SERVICE, "service_value")):
        part = [r for r in rows if r["section"] == sec and r.get("per_set") is None]    # komponen set: harga 0
        calc = sum((round_qty(r["qty"]) * (r["calc_price"] or ZERO) for r in part), ZERO)
        value = header.get(key)
        value = round_money(value) if value not in (None, "") else calc
        if part and value <= 0:
            raise BusinessError(f"Isi nilai PO {'material' if sec == SaleLine.MATERIAL else 'jasa'}.")
        if not part and value:
            raise BusinessError(f"Nilai PO {'material' if sec == SaleLine.MATERIAL else 'jasa'} diisi tetapi belum ada barisnya.")
        for r, price in zip(part, allocate(part, value)):
            r["unit_price"] = price
        got = sum((round_money(round_qty(r["qty"]) * r["unit_price"]) for r in part), ZERO)
        if part and got != value:
            warnings.append(f"Nilai {'material' if sec == SaleLine.MATERIAL else 'jasa'} jadi {format_money(got, currency=header['customer'].currency)} (selisih "
                            f"pembulatan {format_money(value - got, currency=header['customer'].currency)} — tambahkan baris qty 1 supaya pas)")
    order = sorted(range(len(rows)), key=lambda i: rows[i]["section"] == SaleLine.SERVICE)   # material dulu, lalu jasa
    h = {k: header[k] for k in ("customer", "date", "warehouse", "number", "customer_po", "customer_po_date",
                                "salesperson", "notes") if header.get(k) is not None}
    h["tax_enabled"] = False                       # GST project diatur di bawah (tarif dari form, bukan default invoice)
    sale, created = services.save_draft(user, h, [{**rows[i], "discount_percent": 0} for i in order], sale=sale,
                                        idempotency_key=idempotency_key)
    sale.kind = Sale.PROJECT
    sale.project_title = header["project_title"].strip()[:200]
    sale.attn = (header.get("attn") or "").strip()[:255]
    sale.save(update_fields=["kind", "project_title", "attn", "updated_at"])
    from invoicing.services import apply_tax
    apply_tax(sale, bool(header.get("tax_enabled")), header.get("tax_rate"))
    plan = _plan_terms(sale, terms)
    sale.terms.all().delete()
    for pos, p in enumerate(plan):
        SaleTerm.objects.create(sale=sale, position=pos, label=p["label"], basis=p["basis"], percent=p["percent"],
                                condition=p["condition"], due_days=p["due_days"], dpp=p["dpp"], tax_amount=p["tax_amount"])
    q = header.get("quotation")
    if q is not None and created:
        from quotations import services as qsv
        qsv.link_sale(q.pk, sale, user)
    audit.log(user, "project.simpan", sale, data={"judul": sale.project_title, "total": sale.total,
                                                 "termin": len(plan), "baru": created})
    return sale, created, warnings


@transaction.atomic
def copy_project(sale_id, user):
    """Salin transaksi project (mis. yang dibatalkan) ke draft baru (v1.10.57): material + komponen set, jasa, nilai PO,
    GST & termin ikut; tanggal hari ini, nomor baru, Ready/Indent kembali Otomatis (dihitung dari stok sekarang)."""
    from core import sets
    src = Sale.objects.get(pk=sale_id, kind=Sale.PROJECT)
    lines = sets.copy(src.lines.all(), lambda l: {
        "section": l.section or SaleLine.MATERIAL, "code": l.product_sku if l.section != SaleLine.SERVICE else "",
        "name": l.product_name, "qty": l.qty, "unit": l.unit, "brand": l.brand, "calc_price": l.calc_price})
    mat, svc = section_values(src)
    header = {"customer": src.customer, "date": timezone.localdate(), "warehouse": src.warehouse,
              "customer_po": src.customer_po, "customer_po_date": src.customer_po_date, "salesperson": src.salesperson,
              "notes": src.notes, "project_title": src.project_title, "attn": src.attn,
              "material_value": mat or None, "service_value": svc or None,
              "tax_enabled": src.tax_enabled, "tax_rate": src.tax_rate}
    terms = [{"label": t.label, "basis": t.basis, "percent": t.percent, "condition": t.condition,
              "due_days": t.due_days} for t in src.terms.all()]
    new, _, warnings = save_project(user, header, lines, terms)
    new.copied_from = src
    new.save(update_fields=["copied_from"])
    audit.log(user, "project.salin", new, data={"dari": src.number})
    return new, warnings


def _invoice_number_taken(number, exclude_term=None, exclude_invoice=None):
    from invoicing.models import Invoice
    return (Invoice.objects.filter(number__iexact=number).exclude(pk=getattr(exclude_invoice, "pk", None)).exists()
            or SaleTerm.objects.filter(number__iexact=number).exclude(pk=getattr(exclude_term, "pk", None)).exists())


@transaction.atomic
def invoice_term(term_id, user, invoice_date, number=None, notes="", use_signature=True, faktur_number="",
                 tax_enabled=None, tax_rate=None):
    """Buat invoice untuk satu termin (nomor dari urutan INV yang sama dengan invoice biasa). Penjualan barang
    (v1.10.60): GST boleh diubah di invoice termin pertama (seperti invoice biasa) — GST semua termin dihitung ulang."""
    from core.models import DocumentSequence
    from invoicing.services import check_invoice_date, company_snapshot
    term = SaleTerm.objects.select_for_update().get(pk=term_id)
    sale = Sale.objects.select_for_update().get(pk=term.sale_id)
    if term.is_invoiced:
        return term, False
    if sale.status != Sale.CONFIRMED:
        raise BusinessError("Invoice termin hanya untuk transaksi yang sudah dikonfirmasi.")
    check_invoice_date(sale, invoice_date)   # boleh mundur sampai Tgl PO pelanggan (sama dengan invoice biasa)
    number = " ".join((number or "").split())[:30]
    if number:
        if _invoice_number_taken(number):
            raise BusinessError(f"Nomor invoice {number} sudah dipakai. Gunakan nomor lain.")
    else:
        number = DocumentSequence.next_number("INV", invoice_date)
        while _invoice_number_taken(number):
            number = DocumentSequence.next_number("INV", invoice_date)
    if tax_enabled is not None and (bool(tax_enabled), Decimal(tax_rate or 0) if tax_enabled else ZERO) != (
            sale.tax_enabled, Decimal(sale.tax_rate or 0) if sale.tax_enabled else ZERO):
        if sale.kind != Sale.ITEM or sale.terms.exclude(number="").exists():
            raise BusinessError("GST tidak bisa diubah setelah ada termin yang ditagih.")
        from invoicing.services import apply_tax

        from . import terms as item_terms
        apply_tax(sale, tax_enabled, tax_rate)
        sale.save()
        item_terms.retax(sale)
        term.refresh_from_db()
    snap = company_snapshot()
    if user is not None and getattr(user, "pk", None):
        snap["signer_name"] = user.full_name or user.username
        snap["signer_title"] = user.signature_title
        snap["signature"] = user.signature_data if use_signature else ""
    term.number, term.invoice_date = number, invoice_date
    term.due_date = invoice_date + dt.timedelta(days=term.due_days)
    term.invoice_notes = (notes or "").strip()
    term.faktur_number = " ".join((faktur_number or "").split())[:40]
    term.company_snapshot = snap
    term.invoiced_by, term.invoiced_at = user, timezone.now()
    term.save()
    audit.log(user, "project.invoice_termin", sale, data={"termin": term.label, "invoice": number, "total": term.total})
    return term, True


@transaction.atomic
def update_term_invoice(term_id, user, number, invoice_date, due_days, notes="", faktur_number="", use_signature=True):
    """Ubah invoice termin (v1.10.62): nomor, tanggal, tempo, no. faktur, catatan, tanda tangan. Nilai DPP/GST tetap
    (ikut transaksi). Tanda tangan: dicentang & belum ada → tanda tangan pengubah; tidak dicentang → dihapus."""
    from invoicing.services import check_invoice_date
    term = SaleTerm.objects.select_for_update().get(pk=term_id)
    sale = Sale.objects.select_for_update().get(pk=term.sale_id)
    if not term.is_invoiced:
        raise BusinessError("Termin ini belum ditagih.")
    if sale.status == Sale.CANCELLED:
        raise BusinessError("Invoice dari transaksi yang dibatalkan tidak bisa diubah.")
    number = " ".join((number or "").split())[:30]
    if not number:
        raise BusinessError("Nomor invoice wajib diisi.")
    if number.lower() != term.number.lower() and _invoice_number_taken(number, exclude_term=term):
        raise BusinessError(f"Nomor invoice {number} sudah dipakai. Gunakan nomor lain.")
    check_invoice_date(sale, invoice_date)   # boleh mundur sampai Tgl PO pelanggan (sama dengan invoice biasa)
    snap = dict(term.company_snapshot or {})
    fields = lambda: {"nomor": term.number, "tanggal": term.invoice_date, "tempo": term.due_days,  # noqa: E731
                      "faktur": term.faktur_number, "catatan": term.invoice_notes,
                      "tanda_tangan": bool((term.company_snapshot or {}).get("signature"))}
    before = fields()
    if not use_signature:
        snap["signature"] = ""
    elif not snap.get("signature") and getattr(user, "signature_data", ""):
        snap["signer_name"] = user.full_name or user.username
        snap["signer_title"] = user.signature_title
        snap["signature"] = user.signature_data
    term.number, term.invoice_date, term.due_days = number, invoice_date, max(int(due_days), 0)
    term.due_date = invoice_date + dt.timedelta(days=term.due_days)
    term.invoice_notes = (notes or "").strip()
    term.faktur_number = " ".join((faktur_number or "").split())[:40]
    term.company_snapshot = snap
    term.save()
    after = fields()
    changed = [k for k in before if before[k] != after[k]]
    if changed:
        audit.log(user, "project.invoice_termin_ubah", sale, data={
            "termin": term.label, "invoice": term.number, "diubah": changed,
            "sebelum": {k: before[k] for k in changed}, "sesudah": {k: after[k] for k in changed}})
    return term, changed


@transaction.atomic
def cancel_term_invoice(term_id, user, reason):
    """Batalkan invoice termin yang belum terbayar (pembayaran dialokasikan urut tanggal invoice)."""
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise BusinessError("Alasan pembatalan wajib diisi (minimal 5 karakter).")
    term = SaleTerm.objects.select_for_update().get(pk=term_id)
    sale = Sale.objects.select_for_update().get(pk=term.sale_id)
    if not term.is_invoiced:
        return term
    row = next(r for r in term_rows(sale) if r["term"].pk == term.pk)
    if row["paid"] > 0:
        raise BusinessError(f"Invoice {term.number} sudah (sebagian) terbayar — void pembayarannya dulu.")
    audit.log(user, "project.invoice_termin_batal", sale, data={"termin": term.label, "invoice": term.number}, reason=reason)
    term.number, term.invoice_date, term.due_date, term.invoice_notes, term.faktur_number = "", None, None, "", ""
    term.company_snapshot, term.invoiced_by, term.invoiced_at = {}, None, None
    term.save()
    return term


@transaction.atomic
def set_bast(sale_id, user, number, date, signer_name=None, signer_title=None):
    """No. & tgl BAST + penanda tangan "Diserahkan Oleh" (v1.10.51; None = tidak diubah)."""
    sale = Sale.objects.select_for_update().get(pk=sale_id)
    if sale.kind != Sale.PROJECT or sale.status != Sale.CONFIRMED:
        raise BusinessError("BAST hanya untuk transaksi project yang sudah dikonfirmasi.")
    sale.ba_number = " ".join((number or "").split())[:40]
    sale.ba_date = date if sale.ba_number else None
    if signer_name is not None:
        sale.ba_signer_name = " ".join(signer_name.split())[:80]
    if signer_title is not None:
        sale.ba_signer_title = " ".join(signer_title.split())[:60]
    sale.save(update_fields=["ba_number", "ba_date", "ba_signer_name", "ba_signer_title", "updated_at"])
    audit.log(user, "project.bast", sale, data={"no_bast": sale.ba_number, "tgl": sale.ba_date,
                                               "penanda_tangan": sale.ba_signer_name, "jabatan": sale.ba_signer_title})
    return sale


def bast_city(sale, co):
    """Kota di tanda tangan BAST: kota perusahaan (Pengaturan Perusahaan)."""
    return co.quotation_city


def bast_signer(sale):
    """(nama, jabatan) usulan "Diserahkan Oleh": yang tersimpan di project ini, lalu sales."""
    if sale.ba_signer_name:
        return sale.ba_signer_name, sale.ba_signer_title
    u = sale.salesperson or sale.created_by
    return ((u.full_name or u.username), u.signature_title) if u else ("", "")


def term_rows(sale, today=None):
    """Termin + status. Pembayaran dialokasikan ke invoice termin urut tanggal invoice (yang lama dulu)."""
    today = today or timezone.localdate()
    terms = list(sale.terms.all())
    left = sale.amount_paid
    paid = {}
    for t in sorted((t for t in terms if t.is_invoiced), key=lambda t: (t.invoice_date, t.position)):
        paid[t.pk] = min(t.total, max(left, ZERO))
        left -= paid[t.pk]
    rows = []
    for t in terms:
        p = paid.get(t.pk, ZERO)
        if not t.is_invoiced:
            status = "bast" if t.needs_bast and not sale.ba_number else "belum"
        elif p >= t.total:
            status = "lunas"
        elif t.due_date and t.due_date < today:
            status = "telat"
        else:
            status = "sebagian" if p > 0 else "ditagih"
        rows.append({"term": t, "paid": p, "status": status})
    return rows


def summary(sale):
    mat, svc = section_values(sale)
    terms = list(sale.terms.all())
    invoiced = sum((t.total for t in terms if t.is_invoiced), ZERO)
    goods = [l for l in sale.lines.select_related("product") if l.section != SaleLine.SERVICE and l.product.track_stock]
    from delivery.services import delivered_map
    sent = delivered_map(sale)
    return {"material": mat, "service": svc, "invoiced": invoiced, "paid": sale.amount_paid,
            "unpaid_invoiced": max(invoiced - sale.amount_paid, ZERO), "not_invoiced": sale.total - invoiced,
            "outstanding": sale.total - sale.amount_paid,
            "terms_invoiced": sum(1 for t in terms if t.is_invoiced), "terms": len(terms),
            "goods": len(goods), "goods_sent": sum(1 for l in goods if (sent.get(l.pk) or ZERO) >= l.qty),
            "invoiced_pct": int(invoiced * 100 / sale.total) if sale.total else 0}
