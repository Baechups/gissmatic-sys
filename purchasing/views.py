import os
import tempfile
import uuid

from django.contrib import messages
from django.db.models import F, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core.exceptions import BusinessError
from core.export import export_table
from core.idempotency import new_token
from core.models import CompanySetting, Warehouse
from core.permissions import can, capability_required
from core.utils import paginate, parse_date

from . import excel, services
from .forms import DEFAULT_CUTOFF, POHeaderForm, POLineFormSet, ReceiptHeaderForm, ReceiptLineFormSet, ReceiptUploadForm
from .models import PurchaseOrder, PurchaseOrderLine, Receipt, ReceiptLine


def _suppliers():
    s = (set(PurchaseOrder.objects.values_list("supplier", flat=True))
         | set(Receipt.objects.values_list("supplier", flat=True)))
    return sorted(x for x in s if x)


# ------------------------------------------------------------------ Order list
@capability_required("purchase.view")
def order_list(request):
    qs = PurchaseOrderLine.objects.select_related("po")
    q = request.GET.get("q", "").strip()
    supplier = request.GET.get("supplier", "")
    status = request.GET.get("status", "open")
    if q:
        for t in q.split():
            qs = qs.filter(Q(type_code__icontains=t) | Q(po__title__icontains=t) | Q(po__reference__icontains=t)
                           | Q(po__number__icontains=t) | Q(booking__icontains=t))
    if supplier:
        qs = qs.filter(po__supplier=supplier)
    if status == "open":
        qs = qs.filter(is_cancelled=False, qty_received__lt=F("qty_ordered"))
    elif status == "waiting":
        qs = qs.filter(is_cancelled=False, qty_received__lte=0)
    elif status == "partial":
        qs = qs.filter(is_cancelled=False, qty_received__gt=0, qty_received__lt=F("qty_ordered"))
    elif status == "complete":
        qs = qs.filter(is_cancelled=False, qty_received__gte=F("qty_ordered"))
    elif status == "cancelled":
        qs = qs.filter(is_cancelled=True)
    qs = qs.order_by(F("po__order_date").desc(nulls_last=True), "-po_id", "line_no", "id")
    if request.GET.get("export"):
        rows = [(l.po.number, l.po.supplier, l.po.label, l.po.order_date, l.type_code, l.qty_ordered, l.qty_received,
                 l.outstanding, l.booking, l.status_label) for l in qs]
        return export_table("order-list", ["Order", "Supplier", "Judul", "Tgl order", "Tipe", "Qty order", "Datang",
                                           "Sisa", "Booking", "Status"], rows,
                            request.GET.get("export"), "Order list")
    return render(request, "purchasing/order_list.html", {
        "page": paginate(request, qs, 50), "q": q, "supplier": supplier, "status": status, "suppliers": _suppliers(),
        "can_manage": can(request.user, "purchase.manage")})


@capability_required("purchase.view")
def po_detail(request, pk):
    po = get_object_or_404(PurchaseOrder, pk=pk)
    lines = po.lines.prefetch_related("receipts__receipt", "receipts__warehouse")
    return render(request, "purchasing/po_detail.html", {"po": po, "lines": lines,
                                                         "can_manage": can(request.user, "purchase.manage")})


@capability_required("purchase.manage")
def po_form(request):
    header = POHeaderForm(request.POST or None)
    lines = POLineFormSet(request.POST or None, initial=[{}], prefix="lines")
    if request.method == "POST":
        if header.is_valid() and lines.is_valid():
            data = [{"type_code": f.cleaned_data["type_code"], "qty": f.cleaned_data["qty"],
                     "booking": f.cleaned_data.get("booking"),
                     "notes": f.cleaned_data.get("notes")}
                    for f in lines.forms if f.cleaned_data and not f.cleaned_data.get("DELETE")]
            try:
                po = services.create_po(request.user, header.cleaned_data, data)
                messages.success(request, f"Order {po.number} disimpan ({len(data)} barang).")
                return redirect("po_detail", pk=po.pk)
            except BusinessError as e:
                header.add_error(None, e.message)
        else:
            messages.error(request, "Periksa kembali isian yang ditandai merah.")
    return render(request, "purchasing/po_form.html", {"header": header, "lines": lines, "suppliers": _suppliers()})


@require_POST
@capability_required("purchase.manage")
def po_line_cancel(request, pk):
    line = get_object_or_404(PurchaseOrderLine, pk=pk)
    try:
        services.cancel_po_line(pk, request.user, request.POST.get("reason"))
        messages.success(request, f"{line.type_code} ditandai batal.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("po_detail", pk=line.po_id)


# ------------------------------------------------------------------ Barang masuk
@capability_required("purchase.view")
def receipt_list(request):
    qs = ReceiptLine.objects.select_related("receipt", "warehouse", "po_line__po")
    q = request.GET.get("q", "").strip()
    supplier = request.GET.get("supplier", "")
    dfrom, dto = parse_date(request.GET.get("date_from")), parse_date(request.GET.get("date_to"))
    kind = request.GET.get("kind", "")
    if q:
        for t in q.split():
            qs = qs.filter(Q(type_code__icontains=t) | Q(receipt__supplier_doc__icontains=t) | Q(receipt__number__icontains=t)
                           | Q(booking__icontains=t) | Q(notes__icontains=t) | Q(po_line__po__title__icontains=t))
    if supplier:
        qs = qs.filter(receipt__supplier=supplier)
    if dfrom:
        qs = qs.filter(receipt__date__gte=dfrom)
    if dto:
        qs = qs.filter(receipt__date__lte=dto)
    if kind == "stock":
        qs = qs.filter(affects_stock=True)
    elif kind == "history":
        qs = qs.filter(affects_stock=False)
    qs = qs.order_by("-receipt__date", "-receipt_id", "id")
    if request.GET.get("export"):
        rows = [(l.receipt.date, l.receipt.number, l.receipt.supplier_doc, l.receipt.supplier, l.type_code, l.warehouse.name,
                 l.qty, l.booking, l.po_line.po.label if l.po_line else "", "Ya" if l.affects_stock else "Riwayat",
                 "Batal" if l.receipt.is_void else "") for l in qs]
        return export_table("barang-masuk", ["Tanggal", "No. BM", "Surat jalan", "Supplier", "Tipe", "Gudang", "Qty",
                                             "Booking", "Order", "Tambah stok", "Status"], rows,
                            request.GET.get("export"), "Barang masuk")
    return render(request, "purchasing/receipt_list.html", {
        "page": paginate(request, qs, 50), "q": q, "supplier": supplier, "kind": kind, "suppliers": _suppliers(),
        "date_from": request.GET.get("date_from", ""), "date_to": request.GET.get("date_to", ""),
        "can_manage": can(request.user, "purchase.manage")})


@capability_required("purchase.view")
def receipt_detail(request, pk):
    r = get_object_or_404(Receipt, pk=pk)
    return render(request, "purchasing/receipt_detail.html", {
        "r": r, "lines": r.lines.select_related("warehouse", "po_line__po", "product"),
        "can_manage": can(request.user, "purchase.manage")})


@capability_required("purchase.manage")
def receipt_form(request):
    import datetime as _dt
    from django.utils import timezone
    po = None
    initial_lines = [{}]
    h_init = {"date": timezone.localdate(), "token": new_token(), "warehouse": services.default_warehouse(request.user),
              "booking_until": timezone.localdate() + _dt.timedelta(days=7)}
    if request.GET.get("po"):
        po = get_object_or_404(PurchaseOrder, pk=request.GET["po"])
        h_init["supplier"] = po.supplier
        initial_lines = [{"po_line": l.pk, "type_code": l.type_code, "qty": l.outstanding, "booking": l.booking}
                         for l in po.lines.all() if l.outstanding > 0] or [{}]
    header = ReceiptHeaderForm(request.POST or None, initial=h_init)
    lines = ReceiptLineFormSet(request.POST or None, initial=initial_lines, prefix="lines")
    if request.method == "POST":
        if header.is_valid() and lines.is_valid():
            h = header.cleaned_data
            token = h.get("token")
            existing = Receipt.objects.filter(source_key=f"form|{token}").first() if token else None
            if existing:
                return redirect("receipt_detail", pk=existing.pk)
            data = []
            for f in lines.forms:
                d = f.cleaned_data
                if not d or d.get("DELETE"):
                    continue
                pl = PurchaseOrderLine.objects.filter(pk=d["po_line"]).first() if d.get("po_line") else None
                qty, books = d.get("qty"), d.get("book") or []
                if qty and qty > 0:
                    # teks booking baris = ringkasan booking customer; tanpa booking → teks dari order (PO)
                    text = ", ".join(f"{c} {q.normalize()}" for c, q in books) or d.get("booking")
                    data.append({"type_code": d["type_code"], "qty": qty, "warehouse": h["warehouse"], "booking": text,
                                 "bookings": books, "booking_until": h.get("booking_until"),
                                 "notes": d.get("notes"), "po_line": pl, "supplier": h.get("supplier")})
            try:
                r = services.create_receipt(request.user, h, data,
                                            source_key=f"form|{token}" if token else None)
                booked = [b for rl in r.lines.all() for b in rl.bookings.select_related("product", "warehouse")]
                note = ("Dibooking: " + "; ".join(f"{b.product.sku} {b.customer_name} {b.qty.normalize()} ({b.warehouse.name})"
                                                   for b in booked) + f" s/d {booked[0].valid_until:%d-%m-%Y}.") if booked else ""
                messages.success(request, f"Barang masuk {r.number} dicatat. Stok bertambah. {note}".strip())
                return redirect("receipt_detail", pk=r.pk)
            except BusinessError as e:
                header.add_error(None, e.message)
        else:
            messages.error(request, "Periksa kembali isian yang ditandai merah.")
    return render(request, "purchasing/receipt_form.html", {"header": header, "lines": lines, "po": po,
                                                            "suppliers": _suppliers()})


@require_POST
@capability_required("purchase.manage")
def receipt_void(request, pk):
    try:
        services.void_receipt(pk, request.user, request.POST.get("reason"))
        messages.success(request, "Barang masuk dibatalkan; stok dikembalikan.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("receipt_detail", pk=pk)


_UPLOAD_DIR = os.path.join(tempfile.gettempdir(), "gissmatic-uploads")


@capability_required("purchase.manage")
def receipt_upload(request):
    cs = CompanySetting.get()
    form = ReceiptUploadForm(request.POST or None, request.FILES or None,
                             initial={"cutoff": cs.receipt_stock_cutoff or DEFAULT_CUTOFF,
                                      "warehouse": services.default_warehouse(request.user)})
    result, token = None, None
    if request.method == "POST" and request.POST.get("confirm"):
        # Langkah 2: simpan sungguhan memakai file yang sudah dicek
        token = request.POST.get("confirm")
        info = request.session.get("receipt_upload", {}).get(token)
        if not info or not os.path.exists(info["path"]):
            messages.error(request, "File sementara sudah tidak ada. Unggah ulang.")
            return redirect("receipt_upload")
        cutoff = parse_date(info.get("cutoff"))
        whs = Warehouse.objects.filter(pk=info.get("wh"), is_active=True).first()
        if whs is None:
            messages.error(request, "Gudang penerima sudah tidak aktif. Unggah ulang.")
            return redirect("receipt_upload")
        arrival = info.get("mode") == "arrival"
        try:
            if arrival:
                st = excel.import_arrivals(info["path"], request.user, cutoff=cutoff, default_sj=info.get("sj", ""),
                                           warehouse=whs, dry_run=False)
            else:
                st = excel.import_workbook(info["path"], request.user, cutoff=cutoff, warehouse=whs, dry_run=False)
        except BusinessError as e:
            messages.error(request, e.message)
            return redirect("receipt_upload")
        if cutoff and cs.receipt_stock_cutoff != cutoff:
            cs.receipt_stock_cutoff = cutoff
            cs.save(update_fields=["receipt_stock_cutoff"])
        os.unlink(info["path"])
        request.session.get("receipt_upload", {}).pop(token, None)
        request.session.modified = True
        if arrival:
            messages.success(request, f"Barang datang tersimpan: {st['stock_lines']} baris menambah stok"
                                      + (f" ({st['unmatched_lines']} tanpa order)" if st["unmatched_lines"] else "")
                                      + f", {st['history_lines']} dicatat sebagai riwayat, {st['receipts_existing']} sudah ada (dilewati).")
        else:
            messages.success(request, f"Impor selesai: {st['po_new']} order baru, {st['lines_new']} baris order baru, "
                                      f"{st['stock_lines']} kedatangan menambah stok, {st['history_lines']} dicatat sebagai riwayat.")
        return redirect("receipt_list")
    if request.method == "POST" and form.is_valid():
        f = form.cleaned_data["file"]
        os.makedirs(_UPLOAD_DIR, exist_ok=True)
        token = uuid.uuid4().hex
        path = os.path.join(_UPLOAD_DIR, token + ".xlsx")
        with open(path, "wb") as out:
            for chunk in f.chunks():
                out.write(chunk)
        cutoff = form.cleaned_data.get("cutoff")
        mode, sj = form.cleaned_data["mode"], form.cleaned_data.get("default_sj") or ""
        wh = form.cleaned_data["warehouse"]
        try:
            if mode == form.ARRIVAL:
                result = excel.import_arrivals(path, request.user, cutoff=cutoff, default_sj=sj, warehouse=wh,
                                               dry_run=True)
            else:
                result = excel.import_workbook(path, request.user, cutoff=cutoff, warehouse=wh, dry_run=True)
        except Exception as e:  # noqa: BLE001 — file rusak/format lain
            os.unlink(path)
            form.add_error("file", f"File tidak bisa diproses: {getattr(e, 'message', e)}")
            result = None
        if result is not None:
            store = request.session.get("receipt_upload", {})
            store[token] = {"path": path, "name": f.name, "cutoff": cutoff.isoformat() if cutoff else "",
                            "wh": wh.pk, "mode": mode, "sj": sj}
            request.session["receipt_upload"] = store
            result["file_name"] = f.name
            result["cutoff"] = cutoff
    return render(request, "purchasing/receipt_upload.html", {"form": form, "result": result, "token": token})


@capability_required("purchase.view")
def upload_template(request):
    """Format kosong Excel DEL ORDER untuk diisi."""
    import openpyxl
    from django.http import HttpResponse
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ORDER 2026"
    ws.append(["", "NO PO", "NO", "TIPE", "QTY", "QTY", "DEL.", "SURAT JALAN", "BOOKINGAN"])
    ws.append(["", "", "", "", "ORD", "DTG", "DATE", "", ""])
    ws.append([1, "JUDUL ORDER - 1 JAN 2027", 1, "6ES7214-1AG40-0XB0", 2, None, None, None, "1PC CUSTOMER-PO"])
    ws2 = wb.create_sheet("MJ-2026")
    ws2.append(["NO", "TIPE", "QTY", "UOM", "DATE", "SURAT JALAN", "U/ CUSTOMER", "SUPP", "NOTE"])
    resp = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="format-del-order.xlsx"'
    wb.save(resp)
    return resp
