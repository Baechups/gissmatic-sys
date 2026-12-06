from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from core import audit
from core.exceptions import BusinessError
from core.models import DocumentSequence
from core.money import round_qty
from inventory.models import StockMovement
from inventory.services import apply_movement
from sales.forms import clean_serials
from sales.models import Sale, SaleLine

from .models import Delivery, DeliveryLine, SerialNumber

ZERO = Decimal("0")


def stock_taken_at_confirm(sale_line):
    """Alur lama (sebelum v1.8): stok sudah dikurangi saat konfirmasi penjualan."""
    mv = {m for m in sale_line.stock_movements.values_list("movement_type", flat=True)}
    return StockMovement.SALE in mv and StockMovement.SALE_CANCEL not in mv


def delivered_map(sale):
    """{sale_line_id: qty terkirim (surat jalan aktif)}"""
    rows = (DeliveryLine.objects.filter(sale_line__sale=sale, delivery__is_void=False)
            .values("sale_line_id").annotate(q=Sum("qty")))
    return {r["sale_line_id"]: r["q"] for r in rows}


def delivered_serials(sale):
    out = {}
    for dl in DeliveryLine.objects.filter(sale_line__sale=sale, delivery__is_void=False):
        out.setdefault(dl.sale_line_id, []).extend(dl.serial_list)
    return out


def ships(sale, line):
    """Baris dikirim dengan surat jalan? Transaksi Project (v1.10.19): hanya material — jasa memakai BAST."""
    return not (sale.kind == Sale.PROJECT and line.section == SaleLine.SERVICE)


def outstanding_lines(sale):
    done = delivered_map(sale)
    out = []
    for l in sale.lines.select_related("product"):
        if not ships(sale, l):
            continue
        rem = l.qty - (done.get(l.pk) or ZERO)
        out.append((l, done.get(l.pk) or ZERO, max(rem, ZERO)))
    return out


def indent_lines():
    """Baris pesanan terkonfirmasi yang barangnya belum ada di gudang (v1.10.11; dihitung di delivery/indent.py sejak
    v1.10.34) → [baris SaleLine + .sent .waiting .stock]. Semua cabang — saring per cabang user di view."""
    from .indent import allocate
    lines, _ = allocate()
    out = []
    for l in lines:
        if l.rem > l.avail:
            l.waiting = l.rem - l.avail
            out.append(l)
    return out


def delivery_status(sale):
    if sale.status != Sale.CONFIRMED:
        return ""
    if sale.service_only:
        return "service"
    rows = outstanding_lines(sale)
    sent = sum((d for _, d, _ in rows), ZERO)
    rem = sum((r for _, _, r in rows), ZERO)
    if rem <= 0:
        return "done"
    return "partial" if sent > 0 else "pending"


def check_available(sale, warehouse, wanted, done=None):
    """PO Indent (v1.10.34): qty kirim tidak boleh melebihi stok yang tersedia untuk pesanan ini (barang indent yang
    belum datang tidak bisa dikirim); PO "tunggu lengkap" → SJ baru bisa dibuat setelah semua sisa barang tersedia dan
    memuat seluruh sisa. wanted: {SaleLine: qty kirim}. done (SJ baru): {sale_line_id: qty terkirim}."""
    from inventory.models import StockLevel

    from .indent import sale_availability
    stocked = {sl: q for sl, q in wanted.items() if sl.product.track_stock and q > 0}
    list(StockLevel.objects.select_for_update().filter(product_id__in={sl.product_id for sl in stocked},
                                                      warehouse__in={warehouse.pk, sale.warehouse_id}))   # antre
    avail = sale_availability(sale, warehouse)
    for sl, qty in stocked.items():
        a = avail.get(sl.pk, ZERO)
        if qty > a:
            raise BusinessError(f"{sl.product_sku}: qty kirim {qty.normalize():f} melebihi stok yang tersedia untuk pesanan "
                                f"ini ({max(a, ZERO).normalize():f}). Barang indent yang sudah datang dicatat dulu di "
                                "Barang Masuk.")
    if done is None or sale.delivery_method != Sale.COMPLETE_SHIP:
        return
    rows = {l.pk: rem for l, _, rem in outstanding_lines(sale) if rem > 0 and l.product.track_stock}
    if any(avail.get(pk, ZERO) < rem for pk, rem in rows.items()):
        raise BusinessError("PO ini memakai metode tunggu lengkap — surat jalan baru bisa dibuat setelah semua barang "
                            "tersedia (lihat tab PO Indent).")
    sent_now = {sl.pk: q for sl, q in wanted.items()}
    if any(sent_now.get(pk, ZERO) != rem for pk, rem in rows.items()):
        raise BusinessError("PO tunggu lengkap: surat jalan harus memuat seluruh sisa pesanan sekaligus.")


@transaction.atomic
def create_delivery(user, sale_id, header, lines, idempotency_key=None):
    """lines: [{sale_line: SaleLine|id, qty, serial_numbers}]. Stok gudang berkurang (kecuali alur lama)."""
    if idempotency_key:
        existing = Delivery.objects.filter(idempotency_key=idempotency_key).first()
        if existing:
            return existing, False
    sale = Sale.objects.select_for_update().get(pk=sale_id)
    if sale.status != Sale.CONFIRMED:
        raise BusinessError("Surat jalan hanya bisa dibuat untuk penjualan yang sudah dikonfirmasi.")
    warehouse = header.get("warehouse") or sale.warehouse
    date = header.get("date") or timezone.localdate()
    if date < sale.date:
        raise BusinessError("Tanggal surat jalan tidak boleh sebelum tanggal penjualan.")
    done = delivered_map(sale)
    picked = []
    for l in lines:
        sl = l["sale_line"] if isinstance(l["sale_line"], SaleLine) else SaleLine.objects.get(pk=l["sale_line"])
        if sl.sale_id != sale.pk:
            raise BusinessError("Baris tidak sesuai dengan penjualan ini.")
        qty = round_qty(l.get("qty") or 0)
        if qty <= 0:
            continue
        if not ships(sale, sl):
            raise BusinessError(f"{sl.product_sku}: jasa project tidak dikirim dengan surat jalan (pakai BAST).")
        rem = sl.qty - (done.get(sl.pk) or ZERO)
        if qty > rem:
            raise BusinessError(f"{sl.product_sku}: qty kirim {qty} melebihi sisa yang belum dikirim ({rem}).")
        sns = [s for s in clean_serials(l.get("serial_numbers")).splitlines() if s]
        if len(sns) > qty:
            raise BusinessError(f"{sl.product_sku}: jumlah serial number ({len(sns)}) melebihi qty kirim ({qty}).")
        picked.append((sl, qty, sns))
    if not picked:
        raise BusinessError("Isi qty kirim minimal untuk satu barang.")
    check_available(sale, warehouse, {sl: qty for sl, qty, _ in picked}, done)
    from core.numbering import clean
    number = clean(header.get("number"))
    if number and Delivery.objects.filter(number__iexact=number).exists():
        raise BusinessError(f"Nomor surat jalan {number} sudah dipakai. Gunakan nomor lain.")
    if not number:                                   # nomor SJ otomatis: urutan dipakai bersama satu cabang → antre
        branch = sale.branch or getattr(sale.warehouse, "branch", None)
        if branch is not None:
            DocumentSequence.lock(f"SJ{branch.code}", date)
    d = Delivery(
        number=number or suggest_number(sale, date) or DocumentSequence.next_number("SJ", date), date=date, sale=sale,
        warehouse=warehouse,
        ship_to_name=(header.get("ship_to_name") or sale.customer_name)[:200],
        ship_to_address=header.get("ship_to_address") if header.get("ship_to_address") is not None else sale.customer_address,
        attn=(header.get("attn") or "")[:100], phone=(header.get("phone") or sale.customer_phone or "")[:60],
        customer_po=(header.get("customer_po") if header.get("customer_po") is not None else sale.customer_po)[:60],
        vehicle=(header.get("vehicle") or "")[:100], notes=header.get("notes") or "",
        idempotency_key=idempotency_key, created_by=user)
    try:
        with transaction.atomic():
            d.save()
    except IntegrityError:
        existing = Delivery.objects.filter(idempotency_key=idempotency_key).first() if idempotency_key else None
        if existing:
            return existing, False
        raise
    from inventory import booking
    for sl, qty, sns in sorted(picked, key=lambda x: x[0].product_id):
        booking.consume(sale, sl.product, qty)
        legacy = stock_taken_at_confirm(sl)
        dl = DeliveryLine.objects.create(
            delivery=d, sale_line=sl, product=sl.product, product_sku=sl.product_sku, product_name=sl.product_name,
            unit=sl.unit, qty=qty, serial_numbers="\n".join(sns), stock_taken_at_confirm=legacy)
        if not legacy and sl.product.track_stock:
            apply_movement(sl.product, warehouse, -qty, StockMovement.DELIVERY, user,
                           reference=f"{d.number} / {sale.number}", reason=f"Kirim ke {d.ship_to_name}", delivery_line=dl)
        for sn in sns:
            dup = SerialNumber.objects.filter(product=sl.product, serial__iexact=sn, is_active=True).select_related("delivery_line__delivery").first()
            if dup:
                raise BusinessError(f"Serial number {sn} ({sl.product_sku}) sudah tercatat di surat jalan "
                                    f"{dup.delivery_line.delivery.number}.")
            SerialNumber.objects.create(serial=sn, product=sl.product, delivery_line=dl, sale=sale,
                                        customer=sale.customer, delivered_on=date)
    audit.log(user, "surat_jalan.buat", d, data={"penjualan": sale.number, "baris": len(picked),
                                                 "sn": sum(len(x[2]) for x in picked)})
    return d, True


def _check_serials(sl, sns, exclude_line=None):
    for sn in sns:
        dup = (SerialNumber.objects.filter(product=sl.product, serial__iexact=sn, is_active=True)
               .select_related("delivery_line__delivery"))
        if exclude_line is not None:
            dup = dup.exclude(delivery_line=exclude_line)
        dup = dup.first()
        if dup:
            raise BusinessError(f"Serial number {sn} ({sl.product_sku}) sudah tercatat di surat jalan "
                                f"{dup.delivery_line.delivery.number}.")


def _check_not_invoiced(d, action):
    """Invoice per surat jalan (v1.10.61) memakai barang & qty SJ ini → SJ ber-invoice tidak boleh berubah isinya."""
    from invoicing.models import Invoice
    inv = Invoice.objects.filter(delivery=d).first()
    if inv:
        raise BusinessError(f"Surat jalan {d.number} sudah dibuatkan invoice {inv.number} — hapus invoicenya dulu "
                            f"sebelum surat jalan {action}.")


@transaction.atomic     # wajib: select_for_update di bawah; tanpa ini simpan = error 500 di produksi (v1.10.61–v1.10.101)
def update_delivery(user, delivery_id, header, lines):
    """Ubah surat jalan yang sudah dibuat (nomor tetap). Gudang asal tidak bisa diubah.
    Selisih qty menyesuaikan stok gudang lewat pergerakan 'Ubah surat jalan' (DELIVERY_EDIT).
    lines: [{sale_line, qty, serial_numbers}] untuk semua baris pesanan; qty 0 = tidak ada di surat jalan ini."""
    d = Delivery.objects.select_for_update().get(pk=delivery_id)
    if d.is_void:
        raise BusinessError("Surat jalan yang sudah dibatalkan tidak bisa diubah.")
    sale = Sale.objects.select_for_update().get(pk=d.sale_id)
    date = header.get("date") or d.date
    if date < sale.date:
        raise BusinessError("Tanggal surat jalan tidak boleh sebelum tanggal penjualan.")
    existing = {dl.sale_line_id: dl for dl in d.lines.select_related("product", "sale_line")}
    if any(round_qty(l["qty"] or 0) != (existing[l["sale_line"].pk].qty if l["sale_line"].pk in existing else 0)
           for l in lines):
        _check_not_invoiced(d, "diubah barang/qty-nya")
    before = {dl.product_sku: str(dl.qty) for dl in existing.values()}
    done_all = delivered_map(sale)
    plan = []
    for l in lines:
        sl = l["sale_line"] if isinstance(l["sale_line"], SaleLine) else SaleLine.objects.get(pk=l["sale_line"])
        if sl.sale_id != sale.pk:
            raise BusinessError("Baris tidak sesuai dengan penjualan ini.")
        qty = round_qty(l.get("qty") or 0)
        if qty < 0:
            raise BusinessError(f"{sl.product_sku}: qty tidak boleh minus.")
        cur = existing[sl.pk].qty if sl.pk in existing else ZERO
        if qty > cur and not ships(sale, sl):
            raise BusinessError(f"{sl.product_sku}: jasa project tidak dikirim dengan surat jalan (pakai BAST).")
        allowed = sl.qty - ((done_all.get(sl.pk) or ZERO) - cur)
        if qty > allowed:
            raise BusinessError(f"{sl.product_sku}: qty kirim {qty} melebihi sisa pesanan yang bisa dikirim ({allowed}).")
        sns = [s for s in clean_serials(l.get("serial_numbers")).splitlines() if s]
        if len(sns) > qty:
            raise BusinessError(f"{sl.product_sku}: jumlah serial number ({len(sns)}) melebihi qty kirim ({qty}).")
        plan.append((sl, qty, sns))
    if not any(q > 0 for _, q, _ in plan):
        raise BusinessError("Surat jalan harus berisi minimal satu barang. Untuk membatalkan, gunakan tombol Batalkan.")
    extra = {sl: qty - (existing[sl.pk].qty if sl.pk in existing else ZERO) for sl, qty, _ in plan}
    check_available(sale, d.warehouse, {sl: q for sl, q in extra.items() if q > 0}, None)   # hanya tambahan qty
    ref = f"{d.number} / {sale.number}"
    for sl, qty, sns in sorted(plan, key=lambda x: x[0].product_id):
        dl = existing.get(sl.pk)
        if dl is None and qty <= 0:
            continue
        if dl is None:                                    # barang baru ditambahkan ke surat jalan ini
            legacy = stock_taken_at_confirm(sl)
            dl = DeliveryLine.objects.create(
                delivery=d, sale_line=sl, product=sl.product, product_sku=sl.product_sku, product_name=sl.product_name,
                unit=sl.unit, qty=qty, serial_numbers="\n".join(sns), stock_taken_at_confirm=legacy)
            if not legacy and sl.product.track_stock:
                apply_movement(sl.product, d.warehouse, -qty, StockMovement.DELIVERY, user, reference=ref,
                               reason=f"Kirim ke {header.get('ship_to_name') or d.ship_to_name} (tambahan saat ubah)",
                               delivery_line=dl)
        else:
            stock_out = not dl.stock_taken_at_confirm and dl.stock_movements.filter(
                movement_type=StockMovement.DELIVERY).exists()
            if qty <= 0:                                  # barang dikeluarkan dari surat jalan → stok kembali
                if stock_out:
                    apply_movement(dl.product, d.warehouse, dl.qty, StockMovement.DELIVERY_EDIT, user, reference=ref,
                                   reason=f"Ubah surat jalan: {dl.product_sku} dihapus ({dl.qty} → 0)")
                StockMovement.objects.filter(delivery_line=dl).update(delivery_line=None)  # riwayat tetap ada
                dl.delete()                               # S/N baris ini ikut terhapus
                continue
            delta = qty - dl.qty
            if delta and stock_out:
                apply_movement(dl.product, d.warehouse, -delta, StockMovement.DELIVERY_EDIT, user, reference=ref,
                               reason=f"Ubah surat jalan: {dl.product_sku} qty {dl.qty} → {qty}")
            dl.qty = qty
            dl.serial_numbers = "\n".join(sns)
            dl.save(update_fields=["qty", "serial_numbers"])
            dl.serials.all().delete()
        _check_serials(sl, sns, exclude_line=dl)
        for sn in sns:
            SerialNumber.objects.create(serial=sn, product=sl.product, delivery_line=dl, sale=sale,
                                        customer=sale.customer, delivered_on=date)
    for f in ("ship_to_name", "ship_to_address", "attn", "phone", "customer_po", "vehicle", "notes"):
        if f in header and header[f] is not None:
            setattr(d, f, header[f])
    from core.numbering import clean
    number = clean(header.get("number"))
    if number and number != d.number:
        if Delivery.objects.filter(number__iexact=number).exclude(pk=d.pk).exists():
            raise BusinessError(f"Nomor surat jalan {number} sudah dipakai. Gunakan nomor lain.")
        audit.log(user, "surat_jalan.ganti_nomor", d, data={"sebelum": d.number, "sesudah": number})
        d.number = number
    d.date = date
    d.save()
    SerialNumber.objects.filter(delivery_line__delivery=d).update(delivered_on=date)
    after = {dl.product_sku: str(dl.qty) for dl in d.lines.all()}
    audit.log(user, "surat_jalan.ubah", d, data={"sebelum": before, "sesudah": after, "tanggal": str(date)})
    return d


@transaction.atomic
def void_delivery(delivery_id, user, reason):
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise BusinessError("Alasan pembatalan wajib diisi (minimal 5 karakter).")
    d = Delivery.objects.select_for_update().get(pk=delivery_id)
    if d.is_void:
        return d, False
    _check_not_invoiced(d, "dibatalkan")
    for dl in d.lines.select_related("product").order_by("product_id"):
        mv = set(dl.stock_movements.values_list("movement_type", flat=True))
        if StockMovement.DELIVERY in mv and StockMovement.DELIVERY_VOID not in mv:
            apply_movement(dl.product, d.warehouse, dl.qty, StockMovement.DELIVERY_VOID, user,
                           reference=d.number, reason=f"Batal surat jalan: {reason}", delivery_line=dl)
    SerialNumber.objects.filter(delivery_line__delivery=d).update(is_active=False)
    original = d.number
    d.number = void_number(original, exclude=d.pk)
    d.is_void = True
    d.void_reason = reason
    d.voided_by = user
    d.voided_at = timezone.now()
    d.save()
    audit.log(user, "surat_jalan.batal", d, reason=reason, data={"nomor": original, "nomor_batal": d.number})
    return d, True


VOID_SUFFIX = "-BATAL"


def void_number(number, exclude=None):
    """Nomor SJ batal (v1.10.72): diberi akhiran -BATAL agar nomor aslinya bisa dipakai lagi untuk SJ lain
    (nomor asli tetap tercatat di Audit Log & referensi gerakan stok). Bentrok -> -BATAL2, -BATAL3, dst."""
    max_len = Delivery._meta.get_field("number").max_length
    others = Delivery.objects.exclude(pk=exclude)
    n = 1
    while True:
        suffix = VOID_SUFFIX if n == 1 else f"{VOID_SUFFIX}{n}"
        candidate = number[:max_len - len(suffix)] + suffix
        if not others.filter(number__iexact=candidate).exists():
            return candidate
        n += 1


@transaction.atomic
def update_sale_serials(sale_id, user, serials_by_line):
    """Simpan SN di baris penjualan (dicatat saat customer order; dipakai sebagai isian awal surat jalan)."""
    sale = Sale.objects.select_for_update().get(pk=sale_id)
    if sale.status == Sale.CANCELLED:
        raise BusinessError("Penjualan sudah dibatalkan.")
    changed = 0
    for l in sale.lines.all():
        if l.pk not in serials_by_line:
            continue
        text = clean_serials(serials_by_line[l.pk])
        if len(text.splitlines()) > l.qty:
            raise BusinessError(f"{l.product_sku}: jumlah serial number melebihi qty ({l.qty}).")
        if text != l.serial_numbers:
            l.serial_numbers = text
            l.save(update_fields=["serial_numbers"])
            changed += 1
    if changed:
        audit.log(user, "penjualan.serial_number", sale, data={"baris": changed})
    return changed


def suggest_number(sale, date=None):
    """Nomor surat jalan (v1.10.8, terpisah dari nomor pesanan): GIS{yy}.{mm}{cabang}-000001, urut per cabang per bulan,
    kembali ke 000001 tiap bulan; kirim bertahap = nomor berikutnya. Melanjutkan angka terbesar di bulan itu, termasuk
    nomor pesanan lama yang berformat sama (sebelum v1.10.8 nomor pesanan = nomor SJ), agar tidak kembar."""
    import re
    date = date or timezone.localdate()
    branch = sale.branch or getattr(sale.warehouse, "branch", None)
    if branch is None:
        return ""
    prefix = f"GIS{date:%y}.{date:%m}{branch.code}-"
    pat = re.compile(r"^" + re.escape(prefix) + r"(\d+)(?:-\d+)?$", re.I)
    used = list(Delivery.objects.filter(number__istartswith=prefix).values_list("number", flat=True)) + \
        list(Sale.objects.filter(number__istartswith=prefix).values_list("number", flat=True))
    n = max((int(m.group(1)) for m in map(pat.match, used) if m), default=0) + 1
    while Delivery.objects.filter(number__iexact=f"{prefix}{n:06d}").exists():
        n += 1
    return f"{prefix}{n:06d}"
