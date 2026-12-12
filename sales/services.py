from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from core import audit, sets
from core.exceptions import BusinessError
from core.models import CompanySetting, DocumentSequence
from core.money import compute_line, compute_totals, format_money, round_qty, round_money
from inventory.models import StockMovement
from inventory.services import apply_movement
from pricing import levels

from .models import Payment, Sale, SaleLine

ZERO = Decimal("0")


def _snapshot_customer(sale, customer, only_blank=False):
    """Salin nama/telp/alamat/email pelanggan ke penjualan. only_blank: isian yang diketik di form tidak ditimpa."""
    for attr, val in (("customer_name", customer.doc_name[:200]), ("customer_phone", customer.phone),
                      ("customer_address", customer.address), ("customer_email", customer.email or "")):
        if not (only_blank and getattr(sale, attr)):
            setattr(sale, attr, val)


def sync_doc_name(customer):
    """Nama pelanggan berubah → perbarui nama di penjualan barang yang belum ditagih (belum ada invoice / invoice
    termin), agar SJ & invoice berikutnya memakai nama terbaru. Yang sudah ditagih tetap (riwayat). → jumlah."""
    name = customer.doc_name[:200]
    return (Sale.objects.filter(customer=customer, kind=Sale.ITEM, invoices__isnull=True)
            .exclude(status=Sale.CANCELLED).exclude(terms__invoice_date__isnull=False)
            .exclude(customer_name=name).update(customer_name=name))


def _validate_lines(lines):
    """lines: list of dict(product, qty, unit_price, discount_percent)."""
    if not lines:
        raise BusinessError("Minimal satu barang harus diisi.")
    sets.expand(lines)          # komponen barang 1 set: qty = qty set × per set, harga 0 (v1.10.56)
    clean = []
    for i, l in enumerate(lines, start=1):
        p = l["product"]
        qty = round_qty(l["qty"])
        price = round_money(l["unit_price"])
        disc = Decimal(l.get("discount_percent") or 0).quantize(Decimal("0.01"))
        nominal = l.get("discount_nominal")
        if nominal is not None:                     # diskon rupiah per baris (v1.10.99); persen = hasil hitung
            nominal = round_money(nominal)
            gross = round_money(qty * price)
            if nominal < 0:
                raise BusinessError(f"Baris {i}: diskon tidak boleh negatif.")
            if nominal > gross:
                raise BusinessError(f"Baris {i}: diskon S$ melebihi nilai baris ({format_money(gross)}).")
            disc = (nominal * 100 / gross).quantize(Decimal("0.01")) if gross else ZERO
        if qty <= 0:
            raise BusinessError(f"Baris {i}: qty harus lebih dari 0.")
        if price < 0:
            raise BusinessError(f"Baris {i}: harga tidak boleh negatif.")
        if not (ZERO <= disc <= 100):
            raise BusinessError(f"Baris {i}: diskon harus 0–100%.")
        c = {"product": p, "qty": qty, "unit_price": price, "discount_percent": disc, "discount_nominal": nominal,
             "ship_per_unit": max(round_money(l.get("ship_per_unit") or 0), ZERO)}
        for k in ("list_price", "list_currency", "price_factor", "serial_numbers", "price_level", "price_minus", "price_up",
                  "section", "calc_price", "brand", "name", "unit", "supply", "deadline", "delivery_note"):      # 5 terakhir: Transaksi Project (v1.10.19)
            c[k] = l.get(k)
        c["per_set"] = l.get("per_set") or None
        clean.append(c)
    return clean


SERVICE_WORDS = ("jasa", "biaya", "ongkos", "service")


def looks_like_service(*texts):
    """Barang di luar katalog yang kode/namanya diawali JASA / BIAYA / ONGKOS / SERVICE dianggap jasa (tanpa stok & SJ)."""
    return any((t or "").strip().lower().startswith(SERVICE_WORDS) for t in texts)


def _ensure_products(lines, user):
    """Barang dari price list / di luar katalog yang belum ada dibuat otomatis (stok 0)."""
    from inventory.catalog import resolve
    for l in lines:
        l["product"] = resolve(l["product"], user)


def _supply_for(sale, product, l):
    """PO Indent (v1.10.34): Ready / Indent seperti dipilih marketing; kosong → dari stok bebas gudang pesanan saat
    disimpan (stok − sisa pesanan indent; cukup = Ready, kurang = Indent). Barang non-stok/jasa tidak diberi status."""
    from .models import SaleLine
    if not product.track_stock:
        return ""
    if l.get("supply") in (SaleLine.READY, SaleLine.INDENT):
        return l["supply"]
    from delivery.indent import indent_demand
    from inventory.models import StockLevel
    stock = (StockLevel.objects.filter(product=product, warehouse=sale.warehouse).values_list("qty", flat=True).first()
             if product.pk else None) or ZERO
    if product.pk:                           # stok yang datang = jatah pesanan indent lama dulu (v1.10.40)
        stock -= indent_demand([product.pk], [sale.warehouse_id]).get((product.pk, sale.warehouse_id), ZERO)
    return SaleLine.READY if stock >= round_qty(l["qty"]) else SaleLine.INDENT


def _drop_stale_supply(sale, lines):
    """Ready/Indent yang hanya terbawa dari isian form lama (sama dengan status tersimpan barang itu) dihitung ulang
    bila qty atau gudangnya berubah (v1.10.59) — mis. salinan 25 pcs Indent diubah jadi 5 pcs padahal stok cukup.
    Status yang diganti marketing sendiri tetap dipakai."""
    old = {}
    for o in sale.lines.all():
        old.setdefault(o.product_id, []).append((o.qty, o.supply))
    wh_changed = getattr(sale, "_old_warehouse_id", sale.warehouse_id) != sale.warehouse_id
    for l in lines:
        prev = old.get(l["product"].pk) or []
        sup = l.get("supply")
        if sup and any(s == sup for _, s in prev) and (wh_changed or (round_qty(l["qty"]), sup) not in prev):
            l["supply"] = ""


def _write_lines_and_totals(sale, lines):
    _drop_stale_supply(sale, lines)
    sale.lines.all().delete()
    computed = []
    parent = None
    for pos, l in enumerate(lines):
        p = l["product"]
        gross, disc, total = compute_line(l["qty"], l["unit_price"], l["discount_percent"], l.get("discount_nominal"))
        sup = _supply_for(sale, p, l)
        is_part = l.get("per_set") is not None
        line = SaleLine.objects.create(
            parent=parent if is_part else None, per_set=l["per_set"] if is_part else None, sale=sale, position=pos, product=p, product_sku=p.sku, product_name=(l.get("name") or p.name)[:500],
            unit=(l.get("unit") or p.unit)[:20], section=l.get("section") or "", calc_price=l.get("calc_price"),
            brand=(l.get("brand") or "")[:60],
            qty=l["qty"], unit_price=l["unit_price"], discount_percent=l["discount_percent"],
            gross_amount=gross, discount_amount=disc, line_total=total,
            discount_fixed=l.get("discount_nominal") is not None,
            list_price=l.get("list_price"),
            list_currency=((l.get("list_currency") or "SGD") if l.get("list_price") else "")[:3],
            price_factor=l.get("price_factor"), serial_numbers=l.get("serial_numbers") or "",
            price_level=levels.clean_level(l.get("price_level")), price_minus=levels.clean_minus(l.get("price_minus")),
            price_up=levels.clean_up(l.get("price_up")), ship_per_unit=l.get("ship_per_unit") or ZERO,
            delivery_note=(l.get("delivery_note") or "")[:60],
            supply=sup, deadline=l.get("deadline") or (getattr(sale, "_indent_deadline", None) if sup == "indent" else None),
        )
        if not is_part:
            parent = line
        computed.append((gross, disc, total))
    totals = compute_totals(computed, sale.tax_enabled, sale.tax_rate, sale.shipping_cost)
    for k, v in totals.items():
        setattr(sale, k, v)
    sale.save()


@transaction.atomic
def save_draft(user, header, lines, sale=None, idempotency_key=None, terms=None):
    """Membuat atau memperbarui draft. header: date, customer, warehouse, tax_enabled, customer_po, notes.
    terms: termin pembayaran penjualan barang (v1.10.60, sales/terms.py) — None = tidak diubah, [] = tanpa termin."""
    if sale is None and idempotency_key:
        existing = Sale.objects.filter(idempotency_key=idempotency_key).first()
        if existing:
            return existing, False  # klik ganda: kembalikan draft yang sudah dibuat
    lines = _validate_lines(lines)
    _ensure_products(lines, user)
    for i, l in enumerate(lines, start=1):
        if not l["product"].is_active and (sale is None or not sale.lines.filter(product=l["product"]).exists()):
            raise BusinessError(f"Baris {i}: barang {l['product'].sku} tidak aktif.")
    customer = header["customer"]
    if not customer.is_active:
        raise BusinessError("Pelanggan tidak aktif.")
    settings_obj = CompanySetting.get()
    from core.numbering import clean
    number = clean(header.get("number"))
    if number and Sale.objects.filter(number__iexact=number).exclude(pk=getattr(sale, "pk", None)).exists():
        raise BusinessError(f"Nomor penjualan {number} sudah dipakai. Gunakan nomor lain.")
    if sale is None:
        sale = Sale(number=number, created_by=user, idempotency_key=idempotency_key)
        created = True
    else:
        sale = Sale.objects.select_for_update().get(pk=sale.pk)
        if sale.status != Sale.DRAFT:
            raise BusinessError("Penjualan yang sudah dikonfirmasi/dibatalkan tidak bisa diedit. "
                                "Gunakan pembatalan lalu 'Salin ke draft baru'.")
        created = False
        sale._old_warehouse_id = sale.warehouse_id
        if number and number != sale.number:
            audit.log(user, "penjualan.ganti_nomor", sale, data={"sebelum": sale.number, "sesudah": number})
            sale.number = number
    sale.date = header["date"]
    sale.customer = customer
    sale.warehouse = header["warehouse"]
    sale.tax_enabled = bool(header.get("tax_enabled"))
    sale.tax_name = settings_obj.tax_name if sale.tax_enabled else ""
    sale.tax_rate = settings_obj.tax_rate if sale.tax_enabled else ZERO
    if sale.tax_enabled and sale.tax_rate <= 0:
        raise BusinessError("Tarif pajak belum diatur. Minta Owner mengisi tarif di Pengaturan Perusahaan, atau nonaktifkan pajak.")
    if header.get("salesperson"):
        sale.salesperson = header["salesperson"]
    elif sale.salesperson_id is None:
        sale.salesperson = user
    sp = sale.salesperson
    if sp is not None and sp.branch_id:
        sale.branch_id = sp.branch_id
    elif header.get("branch"):
        sale.branch = header["branch"]
    elif sale.branch_id is None and getattr(user, "branch_id", None):
        sale.branch_id = user.branch_id
    sale.shipping_cost = round_money(header.get("shipping_cost") or 0)
    if sale.shipping_cost < 0:
        raise BusinessError("Ongkos kirim tidak boleh negatif.")
    # Mata uang dokumen: dari penawaran asalnya (header["currency"]); tanpa itu ikut jenis pelanggan
    # (lokal = SGD, overseas = EUR). Draft yang sudah ada mempertahankan mata uangnya selama pelanggannya sama.
    from core.money import sgd_rate as _sgd_rate
    old = Sale.objects.filter(pk=sale.pk).values_list("customer_id", "currency").first() if sale.pk else None
    if header.get("currency"):
        sale.currency = header["currency"]
    elif not (old and old[0] == customer.pk):
        sale.currency = customer.currency
    sale.eur_rate = header.get("eur_rate") or None
    if header.get("usd_rate"):
        sale.usd_rate = header["usd_rate"]
    if sale.currency != "SGD" and not sale.eur_rate:
        sale.eur_rate = settings_obj.eur_rate     # wajib ada: konversi laporan ke S$
    if sale.currency == "USD" and not sale.usd_rate:
        sale.usd_rate = settings_obj.usd_rate
    sale.sgd_rate = None if sale.currency == "SGD" else _sgd_rate(sale.currency, sale.eur_rate, sale.usd_rate)
    sale.price_factor = header.get("price_factor")
    sale.price_level = levels.clean_level(header.get("price_level"))
    sale.price_minus = levels.clean_minus(header.get("price_minus"))
    sale.price_up = levels.clean_up(header.get("price_up"))
    sale.customer_po = header.get("customer_po", "")
    sale.customer_po_date = header.get("customer_po_date") or None
    sale.service_only = bool(header.get("service_only"))
    sale.notes = header.get("notes", "")
    if header.get("delivery_method") in (Sale.PARTIAL_SHIP, Sale.COMPLETE_SHIP):
        sale.delivery_method = header["delivery_method"]
    sale._indent_deadline = header.get("indent_deadline")   # deadline barang indent (bisa diubah per barang di PO Indent)
    if not sale.number:     # kosong → nomor otomatis POGIS{cabang}-{urut}-{bulan}-{tahun}-{kode sales} (cabang sudah ditentukan di atas)
        if sale.branch_id:
            from core.models import Branch
            DocumentSequence.lock(f"PO{Branch.objects.get(pk=sale.branch_id).code}", sale.date)   # antre agar urut tidak kembar
        sale.number = (suggest_number(sale.branch_id, sale.date, getattr(sale.salesperson, "sales_code", ""))
                       or DocumentSequence.next_number("SO", sale.date))
    _snapshot_customer(sale, customer)
    # Form gaya Quotation Desk: nama/alamat/kontak boleh diketik, plus commercial terms
    for key, attr, size in (("customer_name", "customer_name", 200), ("address", "customer_address", None),
                            ("phone", "customer_phone", 50), ("email", "customer_email", 254)):
        if (header.get(key) or "").strip():
            v = header[key].strip()
            setattr(sale, attr, v[:size] if size else v)
    for key in ("attn", "payment_term", "incoterms", "prepared_by"):
        if key in header:
            setattr(sale, key, (header.get(key) or "").strip())
    for key in ("margin_percent", "discount_percent"):
        if key in header:
            setattr(sale, key, header.get(key))
    try:
        with transaction.atomic():
            sale.save()
    except IntegrityError:
        if idempotency_key:
            existing = Sale.objects.filter(idempotency_key=idempotency_key).first()
            if existing:
                return existing, False
        raise
    _write_lines_and_totals(sale, lines)
    if terms is not None:
        from . import terms as item_terms
        item_terms.save(sale, terms)
    if not sale.service_only and sale.lines.exists() and not sale.lines.filter(product__track_stock=True).exists():
        sale.service_only = True        # isinya jasa/non-stok semua → Berita Acara, tanpa surat jalan
        sale.save(update_fields=["service_only"])
    audit.log(user, "penjualan.draft_baru" if created else "penjualan.draft_ubah", sale,
              data={"total": sale.total, "baris": len(lines)})
    return sale, created


@transaction.atomic
def delete_drafts(ids, user, allow_cancelled=False):
    """Hapus massal penjualan → (jumlah_terhapus, [alasan dilewati]). Draft; plus yang Dibatalkan bila
    allow_cancelled (Owner/Admin/Finance/Sales). Hak & cabang dicek di view."""
    deleted, skipped = 0, []
    for sale in Sale.objects.select_for_update().filter(pk__in=ids).order_by("pk"):
        if sale.status == Sale.DRAFT:
            action = "penjualan.draft_hapus"
        elif sale.status == Sale.CANCELLED and allow_cancelled:
            try:
                _detach_cancelled(sale)
            except BusinessError as e:
                skipped.append(f"{sale.number}: {e.message}")
                continue
            action = "penjualan.batal_hapus"
        else:
            skipped.append(f"{sale.number}: sudah {sale.get_status_display().lower()} — "
                           + ("batalkan dulu" if sale.status == Sale.CONFIRMED else "tidak punya hak menghapus"))
            continue
        audit.log(user, action, sale, data={"nomor": sale.number, "pelanggan": sale.customer_name,
                                           "total": sale.total, "status": sale.status})
        sale.delete()
        deleted += 1
    return deleted, skipped


def _detach_cancelled(sale):
    """Bersihkan dokumen milik penjualan yang dibatalkan sebelum dihapus: pembayaran (void), surat jalan (batal),
    serial number, invoice. Pergerakan stok TETAP disimpan (hanya dilepas dari penjualan) agar saldo & riwayat
    stok tidak berubah; nomor penjualan/SJ tetap terbaca di kolom Referensi."""
    from delivery.models import Delivery, SerialNumber
    from invoicing.models import Invoice
    if sale.payments.filter(is_void=False).exists():
        raise BusinessError("masih ada pembayaran aktif")
    if sale.deliveries.filter(is_void=False).exists():
        raise BusinessError("masih ada surat jalan aktif")
    StockMovement.objects.filter(Q(sale_line__sale=sale) | Q(delivery_line__delivery__sale=sale)).update(
        sale_line=None, delivery_line=None)
    SerialNumber.objects.filter(sale=sale).delete()
    Delivery.objects.filter(sale=sale).delete()
    sale.payments.all().delete()
    Invoice.objects.filter(sale=sale).delete()


@transaction.atomic
def delete_draft(sale_id, user):
    sale = Sale.objects.select_for_update().get(pk=sale_id)
    if sale.status != Sale.DRAFT:
        raise BusinessError("Hanya draft yang boleh dihapus. Transaksi terkonfirmasi tidak dapat dihapus.")
    number = sale.number
    audit.log(user, "penjualan.draft_hapus", sale, data={"nomor": number, "total": sale.total})
    sale.delete()
    return number


@transaction.atomic
def confirm_sale(sale_id, user):
    """Konfirmasi pesanan customer (dapat PO). Barang READY: stok gudang LANGSUNG berkurang di sini (pergerakan
    'Penjualan', v1.9.88) — surat jalannya tidak mengurangi stok lagi (delivery.services.stock_taken_at_confirm).
    Barang INDENT (v1.10.40): stok TIDAK dikurangi (tidak pernah minus); stok berkurang saat surat jalan dibuat
    setelah barang datang. Barang ready yang stoknya ternyata tidak cukup saat konfirmasi otomatis jadi indent.
    Pembatalan penjualan mengembalikan stok yang dipotong di sini. Idempoten bila sudah dikonfirmasi."""
    sale = Sale.objects.select_for_update().get(pk=sale_id)
    if sale.status == Sale.CONFIRMED:
        return sale, False
    if sale.status == Sale.CANCELLED:
        raise BusinessError("Penjualan yang sudah dibatalkan tidak bisa dikonfirmasi.")
    lines = list(sale.lines.select_related("product").order_by("product_id", "id"))
    if not lines:
        raise BusinessError("Penjualan tidak memiliki barang.")
    if not sale.customer.is_active:
        raise BusinessError("Pelanggan tidak aktif.")
    _snapshot_customer(sale, sale.customer, only_blank=bool(sale.prepared_by or sale.payment_term))
    from delivery.indent import indent_demand
    from inventory.models import StockLevel
    stocked = [l for l in lines if l.product.track_stock]
    for line in stocked:                     # urut product_id → kunci stok berurutan (cegah deadlock); baris indent
        StockLevel.objects.select_for_update().get_or_create(product=line.product, warehouse=sale.warehouse)  # juga
    waiting = indent_demand({l.product_id for l in stocked}, [sale.warehouse_id])   # jatah pesanan indent lama
    sale.auto_indent = []
    for line in stocked:
        if line.supply == SaleLine.INDENT:
            continue                         # indent: stok tidak dikurangi sekarang (berkurang saat surat jalan)
        level = StockLevel.objects.get(product=line.product, warehouse=sale.warehouse)
        if level.qty - waiting.get((line.product_id, sale.warehouse_id), ZERO) < line.qty:
            line.supply = SaleLine.INDENT    # stok bebas tidak cukup → jadi indent, stok tidak dibuat minus
            line.save(update_fields=["supply"])
            sale.auto_indent.append(line.product_sku)
            continue
        apply_movement(line.product, sale.warehouse, -line.qty, StockMovement.SALE, user,
                       reference=sale.number, reason=f"Penjualan dikonfirmasi (PO) — {sale.customer_name}"[:255],
                       sale_line=line)
    sale.status = Sale.CONFIRMED
    sale.confirmed_by = user
    sale.confirmed_at = timezone.now()
    sale.payment_status = _payment_status(sale.total, sale.amount_paid)
    sale.save()
    audit.log(user, "penjualan.konfirmasi", sale, data={"total": sale.total, "gudang": sale.warehouse.code,
                                                        "jadi_indent": sale.auto_indent})
    return sale, True


def confirm_note(sale):
    """Kalimat stok untuk pesan setelah konfirmasi (v1.10.40: barang indent tidak mengurangi stok)."""
    indent = sale.lines.filter(supply=SaleLine.INDENT, product__track_stock=True).exists()
    note = (f"Stok {sale.warehouse.name} dikurangi untuk barang ready; barang indent tidak mengurangi stok — stok "
            f"berkurang saat surat jalan dibuat." if indent else f"Stok {sale.warehouse.name} sudah dikurangi.")
    if getattr(sale, "auto_indent", None):
        note += f" Stok tidak cukup, dijadikan indent: {', '.join(sale.auto_indent)}."
    return note


@transaction.atomic
def cancel_sale(sale_id, user, reason):
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise BusinessError("Alasan pembatalan wajib diisi (minimal 5 karakter).")
    sale = Sale.objects.select_for_update().get(pk=sale_id)
    if sale.status == Sale.CANCELLED:
        return sale, False
    if sale.status == Sale.DRAFT:
        raise BusinessError("Draft tidak perlu dibatalkan; hapus saja draft tersebut.")
    if sale.payments.filter(is_void=False).exists():
        raise BusinessError("Masih ada pembayaran aktif. Batalkan (void) pembayaran terlebih dahulu.")
    if sale.deliveries.filter(is_void=False).exists():
        raise BusinessError("Masih ada surat jalan aktif. Batalkan surat jalan terlebih dahulu (stok kembali ke gudang).")
    if sale.terms.exclude(number="").exists():
        raise BusinessError("Masih ada invoice termin. Batalkan invoice terminnya terlebih dahulu.")
    for line in sale.lines.select_related("product").order_by("product_id", "id"):
        has_sale = line.stock_movements.filter(movement_type=StockMovement.SALE).exists()
        has_rev = line.stock_movements.filter(movement_type=StockMovement.SALE_CANCEL).exists()
        if has_sale and not has_rev:
            apply_movement(line.product, sale.warehouse, line.qty, StockMovement.SALE_CANCEL, user,
                           reference=sale.number, reason=f"Pembatalan: {reason}", sale_line=line)
    sale.status = Sale.CANCELLED
    sale.cancelled_by = user
    sale.cancelled_at = timezone.now()
    from inventory import booking
    booking.release_sale(sale, "Penjualan dibatalkan")
    sale.cancel_reason = reason
    sale.save()
    audit.log(user, "penjualan.batal", sale, data={"total": sale.total}, reason=reason)
    return sale, True


@transaction.atomic
def copy_to_draft(sale_id, user):
    src = Sale.objects.get(pk=sale_id)
    lines = sets.copy(src.lines.select_related("product"), lambda l: {
        "product": l.product, "qty": l.qty, "unit_price": l.unit_price, "discount_percent": l.discount_percent,
        "discount_nominal": l.discount_amount if l.discount_fixed else None,
        "list_price": l.list_price, "list_currency": l.list_currency, "price_factor": l.price_factor,
        "price_level": l.price_level, "price_minus": l.price_minus, "price_up": l.price_up,
        "ship_per_unit": l.ship_per_unit})
    header = {
        "date": timezone.localdate(), "customer": src.customer, "warehouse": src.warehouse,
        "tax_enabled": False, "customer_po": src.customer_po, "customer_po_date": src.customer_po_date,
        "service_only": src.service_only, "notes": src.notes,
        "shipping_cost": src.shipping_cost, "eur_rate": src.eur_rate, "price_factor": src.price_factor,
        "salesperson": src.salesperson, "branch": src.branch,
        "number": suggest_number(getattr(src.salesperson, "branch_id", None) or src.branch_id, code=_marketing_code(src)),
        "price_level": src.price_level, "price_minus": src.price_minus, "price_up": src.price_up,
    }
    terms = [{"label": t.label, "percent": t.percent, "condition": t.condition, "due_days": t.due_days}
             for t in src.terms.all()]
    new, _ = save_draft(user, header, lines, terms=terms)
    new.copied_from = src
    new.save(update_fields=["copied_from"])
    audit.log(user, "penjualan.salin", new, data={"dari": src.number})
    return new


def _payment_status(total, paid):
    if paid <= 0:
        return Sale.UNPAID if total > 0 else Sale.PAID
    if paid >= total:
        return Sale.PAID
    return Sale.PARTIAL


def _refresh_paid(sale):
    paid = sale.payments.filter(is_void=False).aggregate(s=Sum("amount"))["s"] or ZERO
    sale.amount_paid = paid
    sale.payment_status = _payment_status(sale.total, paid)
    sale.save(update_fields=["amount_paid", "payment_status", "updated_at"])


@transaction.atomic
def add_payment(sale_id, user, date, amount, method, reference="", notes="", idempotency_key=None):
    if idempotency_key:
        existing = Payment.objects.filter(idempotency_key=idempotency_key).first()
        if existing:
            return existing, False
    sale = Sale.objects.select_for_update().get(pk=sale_id)
    if sale.status != Sale.CONFIRMED:
        raise BusinessError("Pembayaran hanya bisa dicatat untuk penjualan yang sudah dikonfirmasi.")
    amount = round_money(amount)
    if amount <= 0:
        raise BusinessError("Nominal pembayaran harus lebih dari 0.")
    if date > timezone.localdate():
        raise BusinessError("Tanggal pembayaran tidak boleh di masa depan.")
    if amount > sale.balance_due:
        raise BusinessError(f"Nominal melebihi sisa tagihan ({sale.balance_due:,.2f}).")
    if method == Payment.RETUR:
        raise BusinessError("Nota kredit dibuat lewat menu Retur, bukan Catat pembayaran.")
    if method == Payment.CREDIT:
        from returns.services import customer_credit
        bal = customer_credit(sale.customer)
        if amount > bal:
            raise BusinessError(f"Saldo kredit pelanggan hanya {format_money(bal, currency=sale.currency)}.")
    try:
        with transaction.atomic():
            p = Payment.objects.create(
                sale=sale, date=date, amount=amount, method=method, reference=reference or "",
                notes=notes or "", created_by=user, idempotency_key=idempotency_key,
            )
    except IntegrityError:
        existing = Payment.objects.filter(idempotency_key=idempotency_key).first() if idempotency_key else None
        if existing:
            return existing, False
        raise
    _refresh_paid(sale)
    audit.log(user, "pembayaran.catat", p, data={"penjualan": sale.number, "nominal": amount, "metode": method})
    return p, True


@transaction.atomic
def void_payment(payment_id, user, reason):
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise BusinessError("Alasan pembatalan pembayaran wajib diisi (minimal 5 karakter).")
    sale_id = Payment.objects.values_list("sale_id", flat=True).get(pk=payment_id)
    sale = Sale.objects.select_for_update().get(pk=sale_id)
    p = Payment.objects.select_for_update().get(pk=payment_id)
    if p.is_void:
        return p, False
    if p.method == Payment.RETUR:
        raise BusinessError("Ini potongan nota kredit retur — batalkan dari halaman nota kreditnya.")
    p.is_void = True
    p.void_reason = reason
    p.voided_by = user
    p.voided_at = timezone.now()
    p.save()
    _refresh_paid(sale)
    audit.log(user, "pembayaran.void", p, data={"penjualan": sale.number, "nominal": p.amount}, reason=reason)
    return p, True


def _marketing_code(sale):
    """Kode marketing untuk nomor pesanan: dari nomor penawarannya bila ada, selain itu kode sales marketingnya."""
    from django.core.exceptions import ObjectDoesNotExist

    from quotations.services import marketing_code
    try:
        code = marketing_code(sale.quotation.number)
    except ObjectDoesNotExist:
        code = ""
    return code or getattr(sale.salesperson, "sales_code", "")


def suggest_number(branch_id, date=None, code=""):
    """Nomor otomatis pesanan (v1.10.8, beda dari nomor surat jalan & invoice):
    POGIS{cabang}-{urut}-{bulan}-{tahun}-{kode marketing}, mis. POGISSG-001-10-26-LK2/C.
    Urut 3 digit per cabang per bulan (kembali ke 001 tiap bulan), melanjutkan angka terbesar yang sudah dipakai.
    Kode = kode marketing dari nomor penawaran (LK2/C; quotations.services.marketing_code), kalau tidak ada
    kode sales marketingnya; kosong → tanpa akhiran."""
    import re

    from core.models import Branch
    branch = Branch.objects.filter(pk=branch_id).first() if branch_id else None
    if branch is None:
        return ""
    date = date or timezone.localdate()
    head = f"POGIS{branch.code}-"
    tail = f"-{date:%m}-{date:%y}"
    pat = re.compile(r"^" + re.escape(head) + r"(\d+)" + re.escape(tail) + r"(?:-.*)?$", re.I)
    used = Sale.objects.filter(number__istartswith=head).values_list("number", flat=True)
    n = max((int(m.group(1)) for m in map(pat.match, used) if m), default=0) + 1
    code = "".join((code or "").split())

    def fmt(k):
        return (f"{head}{k:03d}{tail}" + (f"-{code}" if code else ""))[:30]
    while Sale.objects.filter(number__iexact=fmt(n)).exists():
        n += 1
    return fmt(n)


@transaction.atomic
def renumber(sale_id, user, number):
    """Ganti nomor penjualan yang sudah dikonfirmasi (selama belum ada invoice)."""
    from django.core.exceptions import ObjectDoesNotExist

    from core.numbering import clean
    sale = Sale.objects.select_for_update().get(pk=sale_id)
    number = clean(number)
    if not number:
        raise BusinessError("Nomor penjualan wajib diisi.")
    try:
        sale.invoice
        raise BusinessError("Penjualan ini sudah punya invoice — nomor tidak bisa diubah lagi.")
    except ObjectDoesNotExist:
        pass
    if Sale.objects.filter(number__iexact=number).exclude(pk=sale.pk).exists():
        raise BusinessError(f"Nomor penjualan {number} sudah dipakai. Gunakan nomor lain.")
    if number != sale.number:
        audit.log(user, "penjualan.ganti_nomor", sale, data={"sebelum": sale.number, "sesudah": number})
        sale.number = number
        sale.save(update_fields=["number", "updated_at"])       # nomor surat jalan terpisah, tidak ikut berubah
    return sale


@transaction.atomic
def set_po_info(sale_id, user, po, po_date):
    """Ubah No. PO & Tgl PO penjualan (juga setelah dikonfirmasi)."""
    sale = Sale.objects.select_for_update().get(pk=sale_id)
    if sale.status == Sale.CANCELLED:
        raise BusinessError("Penjualan yang dibatalkan tidak bisa diubah.")
    before = {"po": sale.customer_po, "tgl_po": sale.customer_po_date}
    sale.customer_po = " ".join((po or "").split())[:60]
    sale.customer_po_date = po_date
    sale.save(update_fields=["customer_po", "customer_po_date", "updated_at"])
    audit.log(user, "penjualan.ubah_po", sale, data={"sebelum": before, "sesudah": {
        "po": sale.customer_po, "tgl_po": sale.customer_po_date}})
    return sale


@transaction.atomic
def set_service(sale_id, user, on, ba_number="", ba_date=None):
    """Mode jasa (Berita Acara, tanpa surat jalan). Tidak bisa diaktifkan bila sudah ada surat jalan aktif."""
    from delivery.models import Delivery
    sale = Sale.objects.select_for_update().get(pk=sale_id)
    if sale.status == Sale.CANCELLED:
        raise BusinessError("Penjualan yang dibatalkan tidak bisa diubah.")
    if on and not sale.service_only and Delivery.objects.filter(sale=sale, is_void=False).exists():
        raise BusinessError("Sudah ada surat jalan untuk penjualan ini — batalkan surat jalannya dulu.")
    sale.service_only = bool(on)
    if on:
        sale.ba_number = " ".join((ba_number or "").split())[:40]
        sale.ba_date = ba_date
    sale.save(update_fields=["service_only", "ba_number", "ba_date", "updated_at"])
    audit.log(user, "penjualan.mode_jasa", sale, data={"jasa": sale.service_only, "no_ba": sale.ba_number})
    return sale
