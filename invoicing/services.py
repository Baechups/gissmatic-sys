import copy
import datetime as dt
from decimal import Decimal

from django.db import transaction

from core import audit
from core.exceptions import BusinessError
from core.models import CompanySetting, DocumentSequence
from sales.models import Sale

from .models import Invoice


AMOUNT_FIELDS = ("subtotal", "discount_total", "shipping_cost", "taxable_amount", "tax_amount", "total")


def allocations(sale):
    """{invoice_id: bagian pembayaran} — pembayaran penjualan dialokasikan ke invoice terlama dulu (v1.10.61)."""
    left, out = sale.amount_paid, {}
    for inv in sorted(sale.invoices.all(), key=lambda i: (i.invoice_date, i.pk)):
        out[inv.pk] = min(inv.total, max(left, Decimal(0)))
        left -= out[inv.pk]
    return out


def invoice_lines(sale, delivery=None):
    """Baris penjualan untuk invoice (belum digabung per set): invoice per surat jalan = barang & qty SJ itu (nilai
    baris dibagi proporsional qty); delivery None = semua baris penjualan. Salinan objek — jangan disimpan."""
    from core.money import round_money
    if delivery is None:
        return list(sale.lines.all())
    out = []
    for dl in delivery.lines.select_related("sale_line").order_by("sale_line__position", "id"):
        sl = copy.copy(dl.sale_line)
        if dl.qty != sl.qty:
            f = dl.qty / sl.qty
            sl.gross_amount = round_money(sl.gross_amount * f)
            sl.discount_amount = round_money(sl.discount_amount * f)
            sl.line_total = sl.gross_amount - sl.discount_amount
            sl.qty = dl.qty
        out.append(sl)
    pks = {l.pk for l in out}
    for l in out:
        if l.parent_id not in pks:      # komponen set tanpa baris setnya di SJ ini → tampil sebagai baris sendiri
            l.parent_id = None
    return out


def _amounts(sale, delivery, exclude=None):
    """Nilai invoice. Semua barang (delivery None) = nilai penjualan. Per SJ: jumlah baris SJ + ongkir header di
    invoice pertama; invoice yang melengkapi penjualan (semua barang terkirim & semua SJ ber-invoice) menampung sisa
    pembulatan supaya jumlah invoice = total penjualan."""
    if delivery is None:
        return {k: getattr(sale, k) for k in AMOUNT_FIELDS}
    from core.money import round_money
    from delivery.services import delivered_map
    others = [i for i in sale.invoices.all() if i.pk != getattr(exclude, "pk", None)]
    lines = invoice_lines(sale, delivery)
    gross = sum((l.gross_amount for l in lines), Decimal(0))
    disc = sum((l.discount_amount for l in lines), Decimal(0))
    ship = sale.shipping_cost if not others else Decimal(0)
    taxable = gross - disc + ship
    rate = Decimal(sale.tax_rate or 0) if sale.tax_enabled else Decimal(0)
    tax = round_money(taxable * rate / 100)
    sent = delivered_map(sale)
    done = all((sent.get(l.pk) or 0) >= l.qty for l in sale.lines.all())
    open_sj = sale.deliveries.filter(is_void=False).exclude(pk=delivery.pk).filter(invoice__isnull=True).exists()
    if done and not open_sj:
        taxable = sale.taxable_amount - sum((i.taxable_amount for i in others), Decimal(0))
        tax = sale.tax_amount - sum((i.tax_amount for i in others), Decimal(0))
        gross = taxable + disc - ship
    return {"subtotal": gross, "discount_total": disc, "shipping_cost": ship, "taxable_amount": taxable,
            "tax_amount": tax, "total": taxable + tax}


def set_amounts(inv):
    for k, v in _amounts(inv.sale, inv.delivery, exclude=inv).items():
        setattr(inv, k, v)


def company_snapshot(sale=None):
    c = CompanySetting.get()
    return {
        "name": c.name, "address": c.address, "phone": c.phone, "email": c.email,
        "website": c.website, "uen": c.uen, "gst_reg_no": c.gst_reg_no, "logo": c.logo.name if c.logo else "",
        "bank_info": c.bank_info, "payment_notes": c.payment_notes,
    }


def _tax_differs(sale, tax_enabled, tax_rate):
    rate = Decimal(tax_rate or 0) if tax_enabled else Decimal(0)
    return bool(tax_enabled) != sale.tax_enabled or (tax_enabled and rate != Decimal(sale.tax_rate or 0))


def apply_tax(sale, tax_enabled, tax_rate):
    """Hitung ulang total penjualan dengan GST yang dipilih saat membuat invoice. Sale harus terkunci."""
    from decimal import Decimal

    from core.money import compute_totals
    rate = Decimal(tax_rate or 0) if tax_enabled else Decimal("0")
    if tax_enabled and rate <= 0:
        raise BusinessError("Isi tarif GST (lebih dari 0%) atau hilangkan centang GST.")
    if rate > 100:
        raise BusinessError("Tarif GST tidak valid.")
    lines = [(l.gross_amount, l.discount_amount, l.line_total) for l in sale.lines.all()]
    totals = compute_totals(lines, bool(tax_enabled), rate, sale.shipping_cost)
    if totals["total"] < sale.amount_paid:
        raise BusinessError("Total baru lebih kecil dari pembayaran yang sudah diterima.")
    sale.tax_enabled = bool(tax_enabled)
    sale.tax_name = CompanySetting.get().tax_name if tax_enabled else ""
    sale.tax_rate = rate
    for k, v in totals.items():
        setattr(sale, k, v)
    from sales.services import _payment_status
    sale.payment_status = _payment_status(sale.total, sale.amount_paid)
    sale.save()


def earliest_invoice_date(sale):
    """Tanggal invoice paling awal (v1.10.84): tanggal penjualan, atau Tgl PO pelanggan bila lebih awal —
    PO yang telat diinput (mis. PO 12 Nov baru dimasukkan 16 Nov) tetap bisa ditagih bertanggal PO."""
    po = sale.customer_po_date
    return po if po and po < sale.date else sale.date


def check_invoice_date(sale, invoice_date):
    if invoice_date >= earliest_invoice_date(sale):
        return
    if earliest_invoice_date(sale) < sale.date:
        raise BusinessError(f"Tanggal invoice tidak boleh sebelum Tgl PO ({sale.customer_po_date:%d-%m-%Y}).")
    raise BusinessError("Tanggal invoice tidak boleh sebelum tanggal penjualan.")


@transaction.atomic
def create_invoice(sale_id, user, invoice_date, due_date=None, notes="", tax_enabled=None, tax_rate=None,
                   terms_days=None, save_terms_to_customer=False, bank_info=None, payment_notes=None,
                   use_signature=True, use_stamp=False, number=None, delivery_id=None):
    """Membuat invoice dari penjualan terkonfirmasi. Sejak v1.10.61 per surat jalan (delivery_id): isinya barang &
    qty SJ itu, 1 SJ = 1 invoice (idempoten). Tanpa delivery_id: penjualan yang belum punya SJ → invoice semua
    barang; sudah ada tepat 1 SJ → invoice SJ itu; lebih dari 1 SJ → wajib pilih SJ.

    GST (ya/tidak + tarif) dan jatuh tempo ditentukan di sini. Tidak mengubah stok.
    tax_enabled=None berarti memakai pajak yang sudah tersimpan di penjualan.
    """
    sale = Sale.objects.select_for_update().get(pk=sale_id)
    sjs = list(sale.deliveries.filter(is_void=False).order_by("date", "id"))
    if delivery_id is None and len(sjs) == 1:
        delivery_id = sjs[0].pk
    whole = Invoice.objects.filter(sale=sale, delivery__isnull=True).first()
    if delivery_id is None:
        if whole:
            return whole, False
        if sjs:
            raise BusinessError("Penjualan ini dikirim dengan beberapa surat jalan — buat invoice dari tiap surat jalan.")
        delivery = None
    else:
        delivery = next((d for d in sjs if d.pk == int(delivery_id)), None)
        if delivery is None:
            raise BusinessError("Surat jalan tidak ditemukan di penjualan ini atau sudah dibatalkan.")
        existing = Invoice.objects.filter(delivery=delivery).first()
        if existing:
            return existing, False
        if whole:
            raise BusinessError(f"Penjualan ini sudah punya invoice semua barang ({whole.number}).")
    if sale.status != Sale.CONFIRMED:
        raise BusinessError("Invoice hanya bisa dibuat dari penjualan yang sudah dikonfirmasi.")
    if sale.terms.exists():
        raise BusinessError("Penjualan ini memakai termin pembayaran — buat invoice per termin di halaman penjualan.")
    check_invoice_date(sale, invoice_date)
    if due_date is None:
        days = terms_days if terms_days is not None else (
            sale.customer.payment_terms_days if sale.customer.payment_terms_days is not None
            else CompanySetting.get().payment_terms_days)
        due_date = invoice_date + dt.timedelta(days=days)
    if due_date < invoice_date:
        raise BusinessError("Jatuh tempo tidak boleh sebelum tanggal invoice.")
    before = {"pajak": sale.tax_enabled, "tarif": sale.tax_rate, "total": sale.total}
    if tax_enabled is not None and _tax_differs(sale, tax_enabled, tax_rate):
        if sale.invoices.exists():
            raise BusinessError("GST harus sama dengan invoice sebelumnya di penjualan ini "
                                f"({'GST ' + format(sale.tax_rate, 'g') + '%' if sale.tax_enabled else 'tanpa GST'}).")
        apply_tax(sale, tax_enabled, tax_rate)
    snap = company_snapshot(sale)
    if bank_info is not None:
        snap["bank_info"] = bank_info.strip()
    if payment_notes is not None:
        snap["payment_notes"] = payment_notes.strip()
    # Penanda tangan dibekukan di invoice (perubahan profil kemudian tidak mengubah invoice lama)
    if user is not None and getattr(user, "pk", None):
        snap["signer_name"] = user.full_name or user.username
        snap["signer_title"] = user.signature_title
        snap["signature"] = user.signature_data if use_signature else ""
    if use_stamp:
        from quotations.services import stamp_for
        snap["stamp"] = stamp_for(user)
    if number is not None:
        from sales.project import _invoice_number_taken
        number = " ".join(number.split())[:30]
        if not number:
            raise BusinessError("Nomor invoice wajib diisi.")
        if _invoice_number_taken(number):                    # termasuk nomor invoice termin project
            raise BusinessError(f"Nomor invoice {number} sudah dipakai. Gunakan nomor lain.")
    inv = Invoice(
        sale=sale, delivery=delivery, number=number or DocumentSequence.next_number("INV", invoice_date),
        invoice_date=invoice_date, due_date=due_date, company_snapshot=snap,
        notes=notes or "", created_by=user,
    )
    set_amounts(inv)
    inv.save()
    if save_terms_to_customer and terms_days is not None:
        c = sale.customer
        if c.payment_terms_days != terms_days:
            audit.log(user, "pelanggan.termin", c, data={"sebelum": c.payment_terms_days, "sesudah": terms_days})
            c.payment_terms_days = terms_days
            c.save(update_fields=["payment_terms_days", "updated_at"])
    audit.log(user, "invoice.buat", inv, data={
        "penjualan": sale.number, "jatuh_tempo": due_date, "termin_hari": terms_days,
        "surat_jalan": delivery.number if delivery else "", "nilai": inv.total,
        "sebelum": before, "pajak": sale.tax_enabled, "tarif": sale.tax_rate, "total": sale.total})
    return inv, True


@transaction.atomic
def update_invoice(invoice_id, user, number, invoice_date, due_date, notes="", tax_enabled=False, tax_rate=None,
                   terms_days=None, save_terms_to_customer=False, bank_info="", payment_notes=""):
    """Ubah invoice (v1.10.42): nomor, tanggal, jatuh tempo, GST, rekening & catatan. Barang/harga/stok tidak berubah
    (ikut penjualan); penanda tangan & stempel tetap seperti saat dibuat. Tercatat di Audit Log (sebelum → sesudah)."""
    from sales.project import _invoice_number_taken
    inv = Invoice.objects.select_for_update().get(pk=invoice_id)
    sale = Sale.objects.select_for_update().get(pk=inv.sale_id)
    if sale.status == Sale.CANCELLED:
        raise BusinessError("Invoice dari penjualan yang dibatalkan tidak bisa diubah.")
    number = " ".join((number or "").split())[:30]
    if not number:
        raise BusinessError("Nomor invoice wajib diisi.")
    if number.lower() != inv.number.lower() and _invoice_number_taken(number, exclude_invoice=inv):
        raise BusinessError(f"Nomor invoice {number} sudah dipakai. Gunakan nomor lain.")
    check_invoice_date(sale, invoice_date)
    if due_date < invoice_date:
        raise BusinessError("Jatuh tempo tidak boleh sebelum tanggal invoice.")
    snap = dict(inv.company_snapshot or {})
    fields = lambda: {"nomor": inv.number, "tanggal": inv.invoice_date, "jatuh_tempo": inv.due_date,  # noqa: E731
                      "pajak": sale.tax_enabled, "tarif": sale.tax_rate, "total": inv.total, "catatan": inv.notes,
                      "rekening": snap.get("bank_info", ""), "catatan_bayar": snap.get("payment_notes", "")}
    before = fields()
    rate = tax_rate if tax_enabled else None
    if _tax_differs(sale, tax_enabled, rate):
        if sale.invoices.exclude(pk=inv.pk).exists():
            raise BusinessError("GST tidak bisa diubah: penjualan ini punya beberapa invoice (per surat jalan).")
        apply_tax(sale, tax_enabled, rate)
        set_amounts(inv)
    snap["bank_info"], snap["payment_notes"] = (bank_info or "").strip(), (payment_notes or "").strip()
    inv.number, inv.invoice_date, inv.due_date, inv.notes = number, invoice_date, due_date, (notes or "").strip()
    inv.company_snapshot = snap
    inv.save()
    if save_terms_to_customer and terms_days is not None:
        c = sale.customer
        if c.payment_terms_days != terms_days:
            audit.log(user, "pelanggan.termin", c, data={"sebelum": c.payment_terms_days, "sesudah": terms_days})
            c.payment_terms_days = terms_days
            c.save(update_fields=["payment_terms_days", "updated_at"])
    after = fields()
    changed = [k for k in before if before[k] != after[k]]
    if changed:
        audit.log(user, "invoice.ubah", inv, data={"penjualan": sale.number, "diubah": changed,
                                                  "sebelum": {k: before[k] for k in changed},
                                                  "sesudah": {k: after[k] for k in changed}})
    return inv, changed


@transaction.atomic
def delete_invoices(ids, user):
    """Hapus invoice yang penjualannya belum punya pembayaran → (jumlah_terhapus, [alasan dilewati]).
    Nomor tidak dipakai ulang (DocumentSequence terus naik). Hak & cabang dicek di view."""
    deleted, skipped = 0, []
    for inv in Invoice.objects.select_for_update(of=("self",)).select_related("sale").filter(pk__in=ids).order_by("pk"):
        if inv.sale.payments.filter(is_void=False).exists():
            skipped.append(f"{inv.number}: sudah ada pembayaran — void pembayarannya dulu bila ingin menghapus")
            continue
        audit.log(user, "invoice.hapus", inv, data={"nomor": inv.number, "penjualan": inv.sale.number,
                                                   "pelanggan": inv.sale.customer_name, "total": inv.total})
        inv.delete()
        deleted += 1
    return deleted, skipped


def suggest_number(sale, delivery=None):
    """Usulan nomor invoice: nomor terakhir di cabang yang sama, angka urut terakhirnya +1 (nol di depan dipertahankan).
    Kosong bila cabang itu belum pernah membuat invoice."""
    from core.numbering import next_after
    from core.numbering import pick_last
    numbers = list(Invoice.objects.filter(sale__branch_id=sale.branch_id).order_by("-created_at", "-id")
                   .values_list("number", flat=True)[:300])
    return next_after(pick_last(numbers), lambda n: Invoice.objects.filter(number__iexact=n).exists())
