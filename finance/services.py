import uuid
from decimal import Decimal

from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone

from core import audit
from core.exceptions import BusinessError
from core.models import DocumentSequence
from core.money import round_qty, round_rupiah

from .models import ZERO, Bill, BillPayment, CashEntry, SupplierPO, SupplierPOLine

ALLOWED_EXT = {"pdf", "jpg", "jpeg", "png"}
ALLOWED_TYPES = {"application/pdf", "image/jpeg", "image/png"}
MAX_BYTES = 10 * 1024 * 1024  # 10 MB


def attach(obj, f):
    """Simpan file bukti (PDF/JPG/PNG, maks. 10 MB) ke field lampiran obj (belum di-save)."""
    if not f:
        return
    name = (f.name or "")[:200]
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    ctype = (f.content_type or "").lower()
    if ext not in ALLOWED_EXT or (ctype and ctype not in ALLOWED_TYPES):
        raise BusinessError("Format bukti harus PDF, JPG, atau PNG.")
    if f.size and f.size > MAX_BYTES:
        raise BusinessError("Ukuran file bukti maksimal 10 MB.")
    obj.file_data, obj.file_name, obj.file_type = f.read(), name, ctype or "application/octet-stream"


# ------------------------------------------------------------------ Kas

def balance(branch, book, before=None, upto=None):
    """Saldo kas (masuk − keluar, tanpa yang dibatalkan). before: tanggal < before; upto: tanggal ≤ upto."""
    qs = CashEntry.objects.filter(branch=branch, book=book, is_void=False)
    if before:
        qs = qs.filter(date__lt=before)
    if upto:
        qs = qs.filter(date__lte=upto)
    s = qs.aggregate(i=Sum("amount_in"), o=Sum("amount_out"))
    return (s["i"] or ZERO) - (s["o"] or ZERO)


@transaction.atomic
def add_cash(user, data, f=None):
    amt_in, amt_out = round_rupiah(data.get("amount_in") or 0), round_rupiah(data.get("amount_out") or 0)
    if amt_in <= 0 and amt_out <= 0:
        raise BusinessError("Isi nominal masuk atau keluar.")
    if amt_in > 0 and amt_out > 0:
        raise BusinessError("Isi salah satu saja: masuk atau keluar.")
    e = CashEntry(branch=data["branch"], book=data["book"], date=data["date"], description=data["description"][:255],
                  category=data.get("category") or "lain", reference=(data.get("reference") or "")[:100],
                  amount_in=amt_in, amount_out=amt_out, created_by=user)
    attach(e, f)
    e.save()
    audit.log(user, "kas.catat", e, data={"buku": e.book, "cabang": e.branch.code, "masuk": amt_in, "keluar": amt_out})
    return e


@transaction.atomic
def transfer(user, branch, date, amount, from_book, to_book, description=""):
    """Pindah dana antar buku kas di cabang yang sama (mis. isi Kas Kecil dari Kas Besar)."""
    amount = round_rupiah(amount or 0)
    if amount <= 0:
        raise BusinessError("Nominal transfer harus lebih dari 0.")
    if from_book == to_book:
        raise BusinessError("Buku kas asal dan tujuan tidak boleh sama.")
    labels = dict(CashEntry.BOOK_CHOICES)
    desc = description or f"Isi {labels[to_book]} {branch.code}"
    key = uuid.uuid4()
    common = dict(branch=branch, date=date, category="transfer", transfer_key=key, created_by=user)
    out = CashEntry.objects.create(book=from_book, description=desc[:255], amount_out=amount, **common)
    CashEntry.objects.create(book=to_book, description=f"{desc} (dari {labels[from_book]})"[:255], amount_in=amount, **common)
    audit.log(user, "kas.transfer", out, data={"cabang": branch.code, "dari": from_book, "ke": to_book, "nominal": amount})
    return out


@transaction.atomic
def void_cash(user, entry_id, reason):
    e = CashEntry.objects.select_for_update().get(pk=entry_id)
    if e.is_void:
        return e
    if hasattr(e, "bill_payment"):
        raise BusinessError("Transaksi ini pembayaran tagihan — batalkan dari halaman tagihannya.")
    reason = (reason or "").strip()
    if not reason:
        raise BusinessError("Isi alasan pembatalan.")
    qs = CashEntry.objects.filter(transfer_key=e.transfer_key) if e.transfer_key else CashEntry.objects.filter(pk=e.pk)
    qs.update(is_void=True, void_reason=reason[:255], voided_by=user, voided_at=timezone.now())
    audit.log(user, "kas.batal", e, reason=reason)
    return e


# ------------------------------------------------------------------ PO supplier

def po_number_base(branch, date):
    return f"GIS{date:%d%m%Y}-{branch.code}"


def norm_supplier(name):
    return " ".join((name or "").split())[:120]


def next_po_number(branch, date, supplier, exclude=None):
    """GIS{ddmmyyyy}-{cabang}-{urut 3 digit}; urutan per supplier + tanggal + cabang (v1.10.37): supplier A 001, 002,
    003; supplier B mulai lagi 001. Nomor lama tanpa urutan (GIS30102026-SG) dihitung 001.
    Nomor PO bukan identitas unik — yang unik: supplier + nomor (identitas internal tetap id)."""
    import re
    base = po_number_base(branch, date)
    pat = re.compile(re.escape(base) + r"(?:-(\d+))?$", re.I)
    used = 0
    qs = SupplierPO.objects.filter(number__istartswith=base, supplier__iexact=norm_supplier(supplier))
    if exclude is not None:
        qs = qs.exclude(pk=exclude)
    for n in qs.values_list("number", flat=True):
        m = pat.match(n.strip())
        if m:
            used = max(used, int(m.group(1)) if m.group(1) else 1)
    return f"{base}-{used + 1:03d}"


def _is_auto_number(number, branch, date):
    """Nomor kosong atau berpola otomatis (GIS{tgl}-{cabang}-nnn) → dihitung ulang saat disimpan agar urut."""
    import re
    return not number or bool(re.fullmatch(re.escape(po_number_base(branch, date)) + r"(-\d+)?", number, re.I))


def default_delivery_address():
    """Alamat kirim bawaan di form PO: alamat perusahaan (Pengaturan Perusahaan) — teks tetap bisa diedit per PO."""
    from core.models import CompanySetting
    return CompanySetting.get().address


def current_po_note():
    """NOTE TERBARU untuk PO baru: teks PO terakhir (diubah di satu PO → dipakai PO berikutnya); belum ada → kosong."""
    last = SupplierPO.objects.exclude(note_box="").order_by("-id").values_list("note_box", flat=True).first()
    return last or ""


def note_rows(text):
    """Teks NOTE TERBARU → [(label, isi)]: baris "Nama : ..." jadi label + isi (rata titik dua), lainnya (None, teks)."""
    rows = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        k, sep, v = line.partition(":")
        if sep and 0 < len(k.strip()) <= 15 and v.strip():
            rows.append((k.strip(), v.strip()))
        else:
            rows.append((None, line))
    return rows


def supplier_contacts():
    """{supplier: {attn, phone, fax}} dari PO terakhir tiap supplier — mengisi otomatis form PO baru."""
    out = {}
    for s, attn, ph, fax in (SupplierPO.objects.order_by("-date", "-id")
                             .values_list("supplier", "supplier_attn", "supplier_phone", "supplier_fax")[:1000]):
        out.setdefault(s, {"attn": attn, "phone": ph, "fax": fax})
    return out


@transaction.atomic
def save_po(user, header, lines, po=None):
    from purchasing.services import find_product
    if not lines:
        raise BusinessError("Minimal satu barang harus diisi.")
    if po and po.is_cancelled:
        raise BusinessError("PO yang dibatalkan tidak bisa diubah.")
    fields = ["branch", "date", "subject", "supplier", "supplier_attn", "supplier_phone", "supplier_fax", "franco",
              "delivery_to", "payment_term", "delivery_term", "notes", "tax_enabled", "tax_rate",
              "price_includes_tax", "note_box"]
    created = po is None
    if created:
        po = SupplierPO(created_by=user)
        if getattr(user, "branch_id", None):      # v1.10.39: cabang & nomor PO = cabang pembuat
            from core.models import Branch
            header = {**header, "branch": Branch.objects.get(pk=user.branch_id)}
    elif po.branch_id != header["branch"].pk:
        raise BusinessError("Cabang PO tidak bisa diganti setelah disimpan.")
    for k in fields:
        if k in header:
            setattr(po, k, header[k] if header[k] is not None else getattr(po, k))
    po.tax_rate = po.tax_rate or ZERO
    if not po.tax_enabled:
        po.price_includes_tax = False
    po.supplier = norm_supplier(po.supplier)
    if not po.supplier:
        raise BusinessError("Isi nama supplier.")
    # antre per cabang: PO yang disimpan bersamaan tidak mendapat nomor yang sama untuk supplier yang sama
    DocumentSequence.lock(f"PS{po.branch.code}", po.date)
    if created:
        from core.numbering import clean
        number = clean(header.get("number"))
        po.number = (next_po_number(po.branch, po.date, po.supplier) if _is_auto_number(number, po.branch, po.date)
                     else number)
    # nomor yang sudah tersimpan tidak berubah saat PO diubah; unik per supplier + nomor
    if SupplierPO.objects.filter(supplier__iexact=po.supplier, number__iexact=po.number).exclude(pk=po.pk).exists():
        raise BusinessError(f"Nomor PO {po.number} sudah dipakai untuk supplier {po.supplier}. Kosongkan nomor agar "
                            "dibuat otomatis, atau pakai nomor lain.")
    po.save()
    po.lines.all().delete()
    subtotal = ZERO
    for pos, l in enumerate(lines):
        qty, price = round_qty(l["qty"]), round_rupiah(l["unit_price"])
        if qty <= 0:
            raise BusinessError(f"Baris {pos + 1}: qty harus lebih dari 0.")
        total = round_rupiah(qty * price)
        subtotal += total
        code = l["type_code"].strip()[:60]
        product = find_product(code)
        SupplierPOLine.objects.create(po=po, position=pos, product=product, type_code=code,
                                      description=l.get("description") or (product.name if product else ""),
                                      qty=qty, uom=(l.get("uom") or "PC")[:20], unit_price=price, line_total=total)
    if po.tax_enabled and po.price_includes_tax:
        # Harga sudah termasuk PPN: jumlah baris = Grand Total; Total (DPP) = jumlah × 100/(100+PPN)
        po.total = subtotal
        po.subtotal = round_rupiah(subtotal * 100 / (100 + po.tax_rate))
        po.tax_amount = po.total - po.subtotal
    else:
        po.subtotal = subtotal
        po.tax_amount = round_rupiah(subtotal * po.tax_rate / 100) if po.tax_enabled else ZERO
        po.total = po.subtotal + po.tax_amount
    po.save(update_fields=["subtotal", "tax_amount", "total", "updated_at"])
    audit.log(user, "po_supplier.buat" if created else "po_supplier.ubah", po,
              data={"supplier": po.supplier, "total": po.total, "baris": len(lines)})
    # v1.10.32: dibuat/diubah pemberi approval → langsung disetujui; selain itu menunggu approval lagi
    if can_approve(user, po):
        _set_approved(po, user)
    else:
        po.approval_status, po.approved_by, po.approved_at, po.reject_reason = SupplierPO.WAITING, None, None, ""
        po.signature_data = po.stamp_data = ""
        po.save(update_fields=["approval_status", "approved_by", "approved_at", "reject_reason", "signature_data",
                               "stamp_data", "updated_at"])
        _notify_po(po, user, approvers(po), f"{user.display_name} minta approval PO {po.number}",
                   f"{po.supplier} • {po.total:,.0f}".replace(",", "."))
    return po


# ------------------------------------------------------------------ Approval PO supplier (v1.10.32)

def can_approve(user, po=None):
    """Pemberi approval PO supplier: Owner, Admin, Finance — PO semua cabang (v1.10.39: PO terbuka untuk semua cabang).
    Sales & Gudang hanya membuat."""
    from core.permissions import can
    return can(user, "supplier_po.approve")


def approvers(po):
    """Yang bisa menyetujui PO ini: Owner, Admin, Finance (semua cabang)."""
    from django.db.models import Q

    from accounts.models import User
    from core.permissions import ADMIN, FINANCE, OWNER
    users = (User.objects.filter(is_active=True)
             .filter(Q(groups__name__in=[OWNER, ADMIN, FINANCE]) | Q(is_superuser=True)).distinct())
    return [u for u in users if can_approve(u, po)]


def waiting_for(user):
    """PO yang menunggu approval user ini (badge menu Pembelian) — semua cabang."""
    if not can_approve(user):
        return SupplierPO.objects.none()
    return SupplierPO.objects.filter(approval_status=SupplierPO.WAITING, status=SupplierPO.OPEN)


def _notify_po(po, actor, users, title, meta="", note=""):
    from django.urls import reverse

    from core import notify
    notify.send(users, actor, title, reverse("supplier_po_detail", args=[po.pk]), meta, note, obj=po, kind="po")


def _set_approved(po, user):
    """Disetujui: tanda tangan + stempel + nama yang menyetujui dipakai di PDF (Best Regards)."""
    po.approval_status, po.approved_by, po.approved_at, po.reject_reason = (
        SupplierPO.APPROVED, user, timezone.now(), "")
    po.signature_data = user.signature_data or ""
    po.stamp_data = _stamp_for(user)
    po.signer_name = user.get_full_name() or user.username
    po.save(update_fields=["approval_status", "approved_by", "approved_at", "reject_reason", "signature_data",
                           "stamp_data", "signer_name", "updated_at"])


@transaction.atomic
def approve_po(user, po_id):
    from django.core.exceptions import PermissionDenied
    po = SupplierPO.objects.select_for_update().get(pk=po_id)
    if not can_approve(user, po):
        raise PermissionDenied("Anda tidak bisa menyetujui PO ini.")
    if po.is_cancelled:
        raise BusinessError("PO sudah dibatalkan.")
    if po.is_approved:
        return po
    _set_approved(po, user)
    audit.log(user, "po_supplier.setuju", po, data={"supplier": po.supplier, "total": po.total})
    if po.created_by_id:
        _notify_po(po, user, [po.created_by], f"PO {po.number} disetujui {user.display_name}",
                   "PDF sudah bisa diunduh")
    return po


@transaction.atomic
def reject_po(user, po_id, reason):
    from django.core.exceptions import PermissionDenied
    po = SupplierPO.objects.select_for_update().get(pk=po_id)
    if not can_approve(user, po):
        raise PermissionDenied("Anda tidak bisa menolak PO ini.")
    reason = " ".join((reason or "").split())[:255]
    if not reason:
        raise BusinessError("Isi alasan PO ditolak.")
    if po.is_cancelled:
        raise BusinessError("PO sudah dibatalkan.")
    po.approval_status, po.approved_by, po.approved_at, po.reject_reason = SupplierPO.REJECTED, user, timezone.now(), reason
    po.signature_data = po.stamp_data = ""
    po.save(update_fields=["approval_status", "approved_by", "approved_at", "reject_reason", "signature_data",
                           "stamp_data", "updated_at"])
    audit.log(user, "po_supplier.tolak", po, reason=reason)
    if po.created_by_id:
        _notify_po(po, user, [po.created_by], f"PO {po.number} ditolak {user.display_name}",
                   "Perbaiki lalu simpan lagi", f"Alasan: {reason}")
    return po


@transaction.atomic
def cancel_po(user, po_id, reason):
    po = SupplierPO.objects.select_for_update().get(pk=po_id)
    if po.bills.filter(is_void=False).exists():
        raise BusinessError("PO ini sudah punya tagihan — batalkan tagihannya dulu.")
    po.status = SupplierPO.CANCELLED
    po.notes = (po.notes + f"\n[Dibatalkan] {reason}".rstrip()).strip()
    po.save(update_fields=["status", "notes", "updated_at"])
    audit.log(user, "po_supplier.batal", po, reason=reason or "")
    return po


def last_buy_prices():
    """{product_id: (harga beli terakhir sebelum PPN, nomor PO, tanggal)} dari PO supplier yang aktif."""
    out = {}
    rows = (SupplierPOLine.objects.filter(po__status=SupplierPO.OPEN, po__approval_status=SupplierPO.APPROVED,
                                          product__isnull=False)
            .order_by("product_id", "-po__date", "-po_id")
            .values_list("product_id", "unit_price", "po__number", "po__date", "po__price_includes_tax", "po__tax_rate"))
    for pid, price, num, date, incl, rate in rows:
        if pid not in out:
            out[pid] = (round_rupiah(price * 100 / (100 + rate)) if incl else price, num, date)
    return out


def _stamp_for(user):
    from core.models import CompanySetting
    from core.permissions import can
    return CompanySetting.get().stamp_data if can(user, "docs.stamp") else ""


# ------------------------------------------------------------------ Tagihan

@transaction.atomic
def create_bill(user, data, f=None):
    amount = round_rupiah(data.get("amount") or 0)
    if amount <= 0:
        raise BusinessError("Nominal tagihan harus lebih dari 0.")
    if data.get("po"):          # tagihan dari PO supplier = cabang PO itu sendiri
        data = {**data, "branch": data["po"].branch}
    b = Bill(kind=data["kind"], branch=data["branch"], vendor=data["vendor"][:120], category=data.get("category") or "",
             number=(data.get("number") or "")[:100], date=data["date"], due_date=data["due_date"], amount=amount,
             po=data.get("po"), notes=data.get("notes") or "", created_by=user)
    attach(b, f)
    b.save()
    audit.log(user, "tagihan.buat", b, data={"dari": b.vendor, "nominal": amount, "jatuh_tempo": b.due_date})
    return b


@transaction.atomic
def pay_bill(user, bill_id, date, amount, book, notes=""):
    """Bayar tagihan (boleh sebagian) → otomatis tercatat kas keluar di buku kas cabang tagihan."""
    b = Bill.objects.select_for_update().get(pk=bill_id)
    if b.is_void:
        raise BusinessError("Tagihan ini sudah dibatalkan.")
    amount = round_rupiah(amount or 0)
    if amount <= 0:
        raise BusinessError("Nominal bayar harus lebih dari 0.")
    if amount > b.balance:
        raise BusinessError(f"Nominal melebihi sisa tagihan (Rp {b.balance:,.0f}).".replace(",", "."))
    cat = "tagihan_supplier" if b.kind == Bill.SUPPLIER else "tagihan_rutin"
    desc = f"Bayar {b.vendor}" + (f" {b.number}" if b.number else "") + (f" ({b.po.number})" if b.po else "")
    e = CashEntry.objects.create(branch=b.branch, book=book, date=date, description=desc[:255], category=cat,
                                 reference=(b.number or "")[:100], amount_out=amount, created_by=user)
    p = BillPayment.objects.create(bill=b, date=date, amount=amount, cash_entry=e, notes=(notes or "")[:255],
                                   created_by=user)
    Bill.objects.filter(pk=b.pk).update(amount_paid=F("amount_paid") + amount)
    audit.log(user, "tagihan.bayar", b, data={"nominal": amount, "kas": book})
    return p


@transaction.atomic
def void_payment(user, payment_id, reason):
    p = BillPayment.objects.select_for_update().select_related("cash_entry").get(pk=payment_id)
    if p.is_void:
        return p
    Bill.objects.select_for_update().filter(pk=p.bill_id).update(amount_paid=F("amount_paid") - p.amount)
    p.is_void = True
    p.save(update_fields=["is_void"])
    CashEntry.objects.filter(pk=p.cash_entry_id).update(is_void=True, void_reason=(reason or "Pembayaran tagihan dibatalkan")[:255],
                                                        voided_by=user, voided_at=timezone.now())
    audit.log(user, "tagihan.bayar_batal", p.bill, data={"nominal": p.amount}, reason=reason or "")
    return p


@transaction.atomic
def void_bill(user, bill_id, reason):
    b = Bill.objects.select_for_update().get(pk=bill_id)
    if b.payments.filter(is_void=False).exists():
        raise BusinessError("Tagihan ini sudah ada pembayaran — batalkan pembayarannya dulu.")
    b.is_void, b.void_reason = True, (reason or "")[:255]
    b.save(update_fields=["is_void", "void_reason"])
    audit.log(user, "tagihan.batal", b, reason=reason or "")
    return b


def open_bills():
    return Bill.objects.filter(is_void=False, amount_paid__lt=F("amount"))


def supplier_debts(bills=None):
    """Hutang per supplier: [(nama, sisa, jumlah tagihan)] terbesar dulu."""
    rows = {}
    for b in (open_bills() if bills is None else bills).filter(kind=Bill.SUPPLIER).only("vendor", "amount", "amount_paid"):
        r = rows.setdefault(b.vendor, [Decimal("0"), 0])
        r[0] += b.balance
        r[1] += 1
    return sorted(((k, v[0], v[1]) for k, v in rows.items()), key=lambda x: -x[1])
