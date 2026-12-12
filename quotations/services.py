from decimal import Decimal

from django.db import IntegrityError, transaction

from core import audit, sets
from core.exceptions import BusinessError
from core.models import CompanySetting
from core.money import round_qty, round_money
from sales import services as sales_services

from pricing import levels

from .models import ROMAN, Quotation, QuotationLine


def format_number(seq, date, code):
    n = f"{seq}/QTT/{ROMAN[date.month]}/{date:%y}"
    return f"{n}/{code}" if code else n


def marketing_code(number):
    """Kode marketing dari nomor penawaran → akhiran nomor pesanan POGIS (v1.10.9):
    1644/QTT/X/26/LK2/C → LK2/C; tanpa kode → ""."""
    import re
    m = re.match(r"^[^/]+/QTT/[IVXLC]+/\d{2}(?:/(.+))?$", " ".join((number or "").split()), re.I)
    return (m.group(1) or "") if m else ""


def peek_seq():
    """Nomor urut berikutnya tanpa mengunci (untuk pratinjau di form)."""
    co = CompanySetting.get()
    last = Quotation.objects.order_by("-seq").values_list("seq", flat=True).first() or 0
    return max(co.quotation_next_number, last + 1)


def _next_seq():
    """Mengunci baris pengaturan agar nomor tidak ganda saat dibuat bersamaan."""
    co = CompanySetting.objects.select_for_update().get(pk=CompanySetting.get().pk)
    last = Quotation.objects.order_by("-seq").values_list("seq", flat=True).first() or 0
    seq = max(co.quotation_next_number, last + 1)
    co.quotation_next_number = seq + 1
    co.save(update_fields=["quotation_next_number"])
    return seq


def stamp_for(user):
    """Gambar stempel perusahaan untuk dibubuhkan; dicek hak aksesnya di server."""
    from core.permissions import can
    if not can(user, "docs.stamp"):
        raise BusinessError("Anda tidak memiliki izin membubuhkan stempel perusahaan.")
    data = CompanySetting.get().stamp_data
    if not data:
        raise BusinessError("Stempel perusahaan belum diunggah di Pengaturan Perusahaan.")
    return data


REV_RE = r"(\d+)(?:[Rr](\d+))?"


def _manual_number(number, exclude_pk=None):
    """Nomor diketik sendiri. Wajib diawali angka urut, boleh diikuti R<n> untuk revisi (mis. 1598R1/QTT/X/26/C).
    Pasangan angka urut + revisi, dan nomor lengkapnya, tidak boleh dipakai penawaran lain. → (nomor, seq, rev)"""
    import re
    number = " ".join((number or "").split())
    m = re.match(REV_RE, number)
    if not m:
        raise BusinessError("Nomor penawaran harus diawali angka urut, mis. 1577/QTT/X/26/C (revisi: 1577R1/QTT/X/26/C).")
    seq, rev = int(m.group(1)), int(m.group(2) or 0)
    others = Quotation.objects.exclude(pk=exclude_pk) if exclude_pk else Quotation.objects.all()
    if others.filter(number__iexact=number).exists():
        raise BusinessError(f"Nomor {number} sudah dipakai penawaran lain.")
    dup = others.filter(seq=seq, rev=rev).first()
    if dup:
        what = f"Angka urut {seq}" + (f" revisi R{rev}" if rev else "")
        raise BusinessError(f"{what} sudah dipakai penawaran {dup.number}. Pakai angka lain.")
    co = CompanySetting.objects.select_for_update().get(pk=CompanySetting.get().pk)
    if co.quotation_next_number <= seq:
        co.quotation_next_number = seq + 1   # nomor otomatis berikutnya melanjutkan dari nomor manual
        co.save(update_fields=["quotation_next_number"])
    return number[:40], seq, rev


def _write_lines(q, lines):
    if not lines:
        raise BusinessError("Minimal satu barang harus diisi.")
    q.lines.all().delete()
    subtotal = Decimal("0")
    sets.expand(lines)
    parent = None
    for pos, l in enumerate(lines):
        qty = round_qty(l["qty"])
        price = round_money(l["unit_price"])
        if qty <= 0:
            raise BusinessError(f"Baris {pos + 1}: qty harus lebih dari 0.")
        total = round_money(qty * price)
        subtotal += total
        is_part = l.get("per_set") not in (None, "")
        line = QuotationLine.objects.create(
            parent=parent if is_part else None, per_set=l["per_set"] if is_part else None,
            quotation=q, position=pos, product=l.get("product"), type_code=l["type_code"][:60],
            description=l.get("description", ""), qty=qty, uom=(l.get("uom") or "PC")[:20],
            unit_price=price, line_total=total, stock_note=(l.get("stock_note") or "")[:60],
            list_price=l.get("list_price"),
            list_currency=((l.get("list_currency") or "SGD") if l.get("list_price") else "")[:3],
            price_factor=l.get("price_factor"), price_level=levels.clean_level(l.get("price_level")),
            price_minus=levels.clean_minus(l.get("price_minus")), price_up=levels.clean_up(l.get("price_up")),
            ship_per_unit=round_money(l.get("ship_per_unit") or 0),
            section=l.get("section") or QuotationLine.MATERIAL, brand=(l.get("brand") or "")[:60],
            panel=l.get("panel"))
        if not is_part:
            parent = line
    q.subtotal = subtotal
    q.save(update_fields=["subtotal", "updated_at"])


def margin_price(base, list_currency, q, round_to=None):
    """Harga jual per unit dari harga dasar (price list): dikonversi ke mata uang penawaran, lalu
    ÷ (1 − margin%) — margin dihitung atas harga jual — lalu × (1 − diskon tambahan%). Dibulatkan ke sen."""
    from core.money import fx
    m = Decimal(q.margin_percent or 0)
    d = Decimal(q.discount_percent or 0)
    if m >= 100:
        raise BusinessError("Margin harus di bawah 100%.")
    price = Decimal(base) * fx(list_currency or "SGD", q.currency, q.eur_rate, q.usd_rate)
    return round_money(price / (1 - m / 100) * (1 - d / 100))


def price_lines(q, lines):
    """Baris tanpa Unit Price → dihitung dari harga dasar (price list) + margin penawaran."""
    from pricing import services as pricing
    for pos, l in enumerate(lines):
        if l.get("unit_price") is not None or l.get("per_set") not in (None, ""):
            continue
        base, cur = l.get("list_price"), l.get("list_currency")
        if base is None:
            pl = pricing.get((l.get("type_code") or "").strip())
            if pl is not None:
                base, cur = pl.price, pl.currency
                l["list_price"], l["list_currency"] = base, cur
        if base is None:
            raise BusinessError(f"Baris {pos + 1} ({l.get('type_code') or '-'}): tidak ada di price list — isi Unit Price.")
        l["unit_price"] = margin_price(base, cur, q)


HEADER_FIELDS = ["date", "customer", "customer_name", "attn", "phone", "email", "location", "lamp", "subject",
                 "brand", "intro", "price_term", "payment_term", "payment_note", "delivery_term", "extra_terms",
                 "validity", "closing", "show_grand_total", "city", "signer_name", "signer_title",
                 "shipping_cost", "eur_rate", "price_factor", "price_level", "price_minus", "price_up",
                 # commercial terms (form Quotation Desk)
                 "currency", "usd_rate", "gst_on", "margin_percent", "discount_percent", "incoterms", "validity_days",
                 "customer_ref", "prepared_by", "remarks", "address",
                 # penawaran project
                 "kind", "project_title", "cc", "sf_percent", "round_to", "material_price", "service_price",
                 "print_line_prices", "scope", "notes", "panels"]


@transaction.atomic
def save_quotation(user, header, lines, quotation=None, sales_code="", idempotency_key=None, number=None):
    """number: nomor penawaran yang diketik manual (kosong = otomatis)."""
    if quotation is None:
        if idempotency_key:
            existing = Quotation.objects.filter(idempotency_key=idempotency_key).first()
            if existing:
                return existing, False
        code = (sales_code or "").strip().upper()
        if number and number.strip():
            num, seq, rev = _manual_number(number)
        else:
            seq, rev = _next_seq(), 0
            num = format_number(seq, header["date"], code)
        q = Quotation(seq=seq, rev=rev, number=num, sales_code=code, created_by=user, idempotency_key=idempotency_key)
        created = True
    else:
        q = Quotation.objects.select_for_update().get(pk=quotation.pk)
        if q.sale_id:
            raise BusinessError("Penawaran sudah dijadikan penjualan dan tidak bisa diubah. Buat revisi baru.")
        created = False
        if number and " ".join(number.split()) != q.number:
            old = q.number
            q.number, q.seq, q.rev = _manual_number(number, exclude_pk=q.pk)
            audit.log(user, "penawaran.ganti_nomor", q, data={"dari": old, "ke": q.number})
    for f in HEADER_FIELDS:
        if f in header:
            setattr(q, f, header[f])
    if q.branch_id is None:
        maker = q.created_by or user
        q.branch_id = maker.branch_id if maker else None
    q.shipping_cost = round_money(q.shipping_cost or 0)
    co = CompanySetting.get()
    if not header.get("currency"):                # tidak dipilih di form → ikut jenis pelanggan (lokal SGD, overseas EUR)
        q.currency = q.customer.currency
    if "gst_on" not in header and created:
        # tidak dipilih (bukan dari form penawaran) → bawaan pajak perusahaan; pelanggan overseas tanpa GST
        q.gst_on = bool(co.tax_default_on) and q.customer.market != q.customer.OVERSEAS
    q.tax_rate = co.tax_rate
    q.discount_percent = q.discount_percent or 0
    if q.currency != "SGD" and not q.eur_rate:
        q.eur_rate = co.eur_rate
    if q.currency == "USD" and not q.usd_rate:
        q.usd_rate = co.usd_rate
    if q.kind == Quotation.ITEM:
        price_lines(q, lines)
    q.price_level = levels.clean_level(q.price_level)
    q.price_minus = levels.clean_minus(q.price_minus)
    q.price_up = levels.clean_up(q.price_up)
    if "use_signature" in header:
        if not header["use_signature"]:
            q.signature_data = ""
        elif not q.signature_data:
            owner = q.created_by or user
            q.signature_data = owner.signature_data or user.signature_data
    if "use_stamp" in header:
        if not header["use_stamp"]:
            q.stamp_data = ""
        elif not q.stamp_data:
            q.stamp_data = stamp_for(user)
    try:
        with transaction.atomic():
            q.save()
    except IntegrityError:
        if idempotency_key:
            existing = Quotation.objects.filter(idempotency_key=idempotency_key).first()
            if existing:
                return existing, False
        raise BusinessError("Nomor penawaran bentrok dengan penawaran lain yang baru saja disimpan. Coba simpan lagi.")
    _write_lines(q, lines)
    if q.kind == Quotation.PROJECT:
        from . import project
        project.finish(q)
    audit.log(user, "penawaran.buat" if created else "penawaran.ubah", q, data={"subtotal": q.subtotal})
    return q, created


@transaction.atomic
def set_status(qid, status, user):
    q = Quotation.objects.select_for_update().get(pk=qid)
    if q.sale_id and status != Quotation.ACCEPTED:
        raise BusinessError("Penawaran sudah menjadi penjualan.")
    q.status = status
    q.save(update_fields=["status", "updated_at"])
    if status == Quotation.REJECTED:
        from inventory import booking
        booking.release_quotation(q, user, "Penawaran ditolak / batal")
    audit.log(user, "penawaran.status", q, data={"status": status})
    return q


@transaction.atomic
def link_sale(qid, sale, user):
    """Tautkan penjualan (dibuat dari form Penjualan baru) ke penawaran asalnya; status → Disetujui."""
    q = Quotation.objects.select_for_update().get(pk=qid)
    if q.sale_id and q.sale_id != sale.pk:
        raise BusinessError(f"Penawaran {q.number} sudah dijadikan penjualan {q.sale.number}.")
    if q.status == Quotation.REJECTED:
        raise BusinessError(f"Penawaran {q.number} berstatus ditolak/batal.")
    q.sale = sale
    q.status = Quotation.ACCEPTED
    q.save(update_fields=["sale", "status", "updated_at"])
    from inventory import booking
    booking.attach_sale(q, sale)
    audit.log(user, "penawaran.ke_penjualan", q, data={"penjualan": sale.number, "via": "form penjualan baru"})
    return q


@transaction.atomic
def convert_to_sale(qid, user, warehouse):
    """Membuat DRAFT penjualan dari penawaran. Hanya baris yang terhubung ke barang di katalog yang disalin."""
    q = Quotation.objects.select_for_update().get(pk=qid)
    if q.sale_id:
        return q.sale, [], False
    if q.kind == Quotation.PROJECT:
        raise BusinessError("Penawaran project dijadikan Transaksi Project (tombol \"Jadikan transaksi project\"), bukan penjualan biasa.")
    from inventory.models import Product
    from pricing import services as pricing
    skipped = []

    def make(l):
        product = l.product
        if product is None:
            # Type ada di price list → barang otomatis dibuat di katalog (stok 0, untuk indent)
            from inventory.catalog import pick
            product = pick(l.type_code)
            pl = pricing.get(l.type_code.strip()) if product is None else None
            if pl:
                product = Product(sku=pl.sku, name=(l.description or pl.description or pl.sku).splitlines()[0][:500], unit="pcs")
        if product is None and l.type_code.strip():
            # Di luar katalog & price list → barang non-stok (tidak masuk stok)
            product = Product(sku=" ".join(l.type_code.split())[:60],
                              name=((l.description or "").strip().splitlines() or [l.type_code])[0][:500] or l.type_code,
                              unit=(l.uom or "pcs").lower()[:20],
                              track_stock=l.section != l.SERVICE and not sales_services.looks_like_service(l.type_code, l.description))
        if product is None:
            skipped.append(l.description[:30] or "(tanpa type)")
            return None
        return {"product": product, "qty": l.qty, "unit_price": l.unit_price, "discount_percent": 0,
                "list_price": l.list_price, "list_currency": l.list_currency, "price_factor": l.price_factor,
                "price_level": l.price_level, "price_minus": l.price_minus, "price_up": l.price_up,
                "ship_per_unit": l.ship_per_unit}
    lines = sets.copy(q.lines.select_related("product"), make)   # komponen set ikut (v1.10.56)
    if not lines:
        raise BusinessError("Tidak ada barang dari katalog di penawaran ini. Tambahkan barangnya ke data Barang dulu.")
    header = {"date": q.date if q.date else None, "customer": q.customer, "warehouse": warehouse,
              "customer_po": "", "notes": f"Dari penawaran {q.number}", "shipping_cost": q.shipping_cost,
              "eur_rate": q.eur_rate, "price_factor": q.price_factor, "price_level": q.price_level,
              "currency": q.currency, "usd_rate": q.usd_rate, "tax_enabled": q.gst_on,
              "salesperson": q.created_by, "branch": q.branch,
              # nomor: usulan cabang (melanjutkan format yang diketik user), kosong = nomor otomatis
              "number": sales_services.suggest_number(getattr(q.created_by, "branch_id", None) or q.branch_id,
                                                      code=marketing_code(q.number) or getattr(q.created_by, "sales_code", "")),
              "price_minus": q.price_minus, "price_up": q.price_up}
    from django.utils import timezone
    header["date"] = timezone.localdate()
    sale, _ = sales_services.save_draft(user, header, lines)
    q.sale = sale
    q.status = Quotation.ACCEPTED
    q.save(update_fields=["sale", "status", "updated_at"])
    from inventory import booking
    booking.attach_sale(q, sale)
    audit.log(user, "penawaran.ke_penjualan", q, data={"penjualan": sale.number, "dilewati": skipped})
    return sale, skipped, True


def next_revision(src):
    """Nomor revisi berikutnya untuk penawaran src → (rev, nomor). 1598/QTT/X/26/C → 1598R1/QTT/X/26/C;
    selalu melanjutkan dari R tertinggi untuk angka urut yang sama (revisi dari R1 saat R2 ada → R3)."""
    import re

    from django.db.models import Max
    m = re.match(REV_RE + r"(.*)$", src.number)
    digits = m.group(1) if m else str(src.seq)   # pertahankan nol di depan (0005R1)
    rest = m.group(3) if m else src.number[len(digits):]
    top = Quotation.objects.filter(seq=src.seq).aggregate(m=Max("rev"))["m"] or 0
    rev = max(top, src.rev) + 1
    return rev, f"{digits}R{rev}{rest}"[:40]


@transaction.atomic
def revise(qid, user):
    """Salin penawaran menjadi revisi bernomor sama + R<n> (mis. 1598R1/...). Penawaran asal tetap ada & tidak diubah."""
    src = Quotation.objects.get(pk=qid)
    from django.utils import timezone
    header = {f: getattr(src, f) for f in HEADER_FIELDS}
    header["date"] = timezone.localdate()
    lines = sets.copy(src.lines.all(), lambda l: {
        "product": l.product, "type_code": l.type_code, "description": l.description, "qty": l.qty,
        "uom": l.uom, "unit_price": l.unit_price, "stock_note": l.stock_note, "list_price": l.list_price,
        "list_currency": l.list_currency, "price_factor": l.price_factor, "price_level": l.price_level,
        "price_minus": l.price_minus, "price_up": l.price_up, "ship_per_unit": l.ship_per_unit,
        "section": l.section, "brand": l.brand, "panel": l.panel})
    header["use_signature"] = bool(src.signature_data)
    from core.permissions import can
    header["use_stamp"] = bool(src.stamp_data) and can(user, "docs.stamp") and bool(CompanySetting.get().stamp_data)
    _, number = next_revision(src)
    q, _ = save_quotation(user, header, lines, sales_code=src.sales_code, number=number)
    audit.log(user, "penawaran.revisi", q, data={"dari": src.number})
    return q


@transaction.atomic
def delete_quotations(ids, user):
    """Hapus penawaran yang belum dijadikan penjualan. Sales hanya boleh menghapus miliknya sendiri.
    → (jumlah_terhapus, [alasan dilewati])"""
    from core.permissions import can
    any_ok = can(user, "quotations.delete_any")
    deleted, skipped = 0, []
    from sales.models import Sale
    for q in Quotation.objects.select_for_update(of=("self",)).select_related("sale").filter(pk__in=ids).order_by("pk"):
        if q.sale_id and q.sale.status != Sale.CANCELLED:
            skipped.append(f"{q.number}: sudah dijadikan penjualan {q.sale.number} (batalkan penjualannya dulu)")
            continue
        if q.sale_id and not any_ok:
            skipped.append(f"{q.number}: penjualannya sudah dibatalkan — hanya Admin/Owner yang bisa menghapus")
            continue
        if not any_ok and q.created_by_id != user.pk:
            skipped.append(f"{q.number}: bukan penawaran Anda")
            continue
        audit.log(user, "penawaran.hapus", q, data={"nomor": q.number, "pelanggan": q.customer_name,
                                                   "nilai": str(q.subtotal), "tanggal": q.date.isoformat()})
        q.delete()
        deleted += 1
    return deleted, skipped
