import datetime as dt
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.db.models import F, Q, Sum
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.branchscope import check_sale_branch, sales_locked, sales_scope
from core.exceptions import BusinessError
from core.letterhead import letterhead
from core.models import Branch, CompanySetting
from core.money import sgd_expr
from core.permissions import can, capability_required
from core.utils import month_bounds, paginate, safe_next

from . import services
from .forms import BillForm, BillPayForm, CashEntryForm, POHeaderForm, POLineFormSet, TransferForm
from .models import ZERO, Bill, BillPayment, CashEntry, SupplierPO

BOOKS = dict(CashEntry.BOOK_CHOICES)


def _branches(user):
    """Finance biasa hanya cabangnya sendiri; Super finance / Owner / Admin semua cabang."""
    return Branch.objects.filter(pk=user.branch_id) if sales_locked(user) else Branch.objects.all()


def _default_branch(request):
    if sales_locked(request.user):
        if not request.user.branch_id:
            raise PermissionDenied("Akun Anda belum punya cabang. Hubungi Admin.")
        return request.user.branch
    pk = request.GET.get("branch") or request.POST.get("branch")
    b = Branch.objects.filter(pk=pk).first() if str(pk or "").isdigit() else None
    return b or getattr(request.user, "branch", None) or Branch.objects.first()


def _month(request):
    today = timezone.localdate()
    try:
        y, m = (int(x) for x in request.GET.get("month", "").split("-"))
        dt.date(y, m, 1)
    except (ValueError, TypeError):
        y, m = today.year, today.month
    return y, m


def _file_response(obj, fallback):
    if not obj.file_data:
        raise Http404("Tidak ada lampiran.")
    resp = HttpResponse(bytes(obj.file_data), content_type=obj.file_type or "application/octet-stream")
    resp["Content-Disposition"] = f'inline; filename="{(obj.file_name or fallback).replace(chr(34), "")}"'
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


# ------------------------------------------------------------------ Kas Besar / Kas Kecil

@capability_required("finance.manage")
def cash_book(request, book):
    if book not in BOOKS:
        raise Http404
    branch = _default_branch(request)
    y, m = _month(request)
    start, end = month_bounds(y, m)
    opening = services.balance(branch, book, before=start)
    rows = list(CashEntry.objects.filter(branch=branch, book=book, date__range=(start, end))
                .select_related("created_by", "bill_payment").defer("file_data", "created_by__signature_data")
                .order_by("date", "id"))                     # v1.10.105: bukti (foto/PDF) hanya dimuat saat dibuka
    run = opening
    tin = tout = ZERO
    for e in rows:
        if not e.is_void:
            run += e.amount_in - e.amount_out
            tin += e.amount_in
            tout += e.amount_out
        e.running = run
    if request.GET.get("export") == "xlsx":
        return _cash_xlsx(branch, book, y, m, opening, rows, run)
    today = timezone.localdate()
    other = CashEntry.KECIL if book == CashEntry.BESAR else CashEntry.BESAR
    return render(request, "finance/cash_book.html", {
        "book": book, "book_label": BOOKS[book], "other_book": other, "other_label": BOOKS[other],
        "branch": branch, "branches": _branches(request.user), "month": f"{y:04d}-{m:02d}", "period": start,
        "opening": opening, "closing": run, "total_in": tin, "total_out": tout, "rows": rows[::-1],
        "now_balance": services.balance(branch, book),
        "form": CashEntryForm(initial={"date": today}), "tform": TransferForm(initial={"date": today}),
    })


def _cash_xlsx(branch, book, y, m, opening, rows, closing):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = f"{BOOKS[book]} {branch.code}"[:31]
    ws.append([f"{BOOKS[book]} {branch.name} — {m:02d}/{y}"])
    ws["A1"].font = Font(bold=True)
    ws.append([])
    ws.append(["Tanggal", "Keterangan", "Kategori", "No. bukti", "Masuk", "Keluar", "Saldo", "Status"])
    ws.append(["", "Saldo awal", "", "", None, None, float(opening), ""])
    for e in rows:
        ws.append([e.date, e.description, e.category_label, e.reference, float(e.amount_in) or None,
                   float(e.amount_out) or None, float(e.running), "Dibatalkan" if e.is_void else ""])
        ws.cell(ws.max_row, 1).number_format = "DD-MM-YYYY"
    ws.append(["", "Saldo akhir", "", "", None, None, float(closing), ""])
    for row in ws.iter_rows(min_row=4, min_col=5, max_col=7):
        for c in row:
            c.number_format = "#,##0.00"
    for col, w in zip("ABCDEFGH", (12, 48, 22, 16, 15, 15, 16, 12)):
        ws.column_dimensions[col].width = w
    from io import BytesIO
    buf = BytesIO()
    wb.save(buf)
    resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{BOOKS[book]} {branch.code} {y}-{m:02d}.xlsx"'
    return resp


@require_POST
@capability_required("finance.manage")
def cash_add(request, book):
    if book not in BOOKS:
        raise Http404
    branch = _default_branch(request)
    form = CashEntryForm(request.POST, request.FILES)
    back = safe_next(request.POST.get("next"), f"/finance/kas/{book}/")
    if not form.is_valid():
        messages.error(request, "Periksa isian: " + "; ".join(f"{form.fields[k].label}: {v[0]}" for k, v in form.errors.items()))
        return redirect(back)
    d = form.cleaned_data
    amt = d["amount"]
    try:
        services.add_cash(request.user, {
            "branch": branch, "book": book, "date": d["date"], "description": d["description"], "category": d["category"],
            "reference": d["reference"], "amount_in": amt if d["direction"] == form.IN else 0,
            "amount_out": amt if d["direction"] == form.OUT else 0}, request.FILES.get("file"))
        messages.success(request, f"{BOOKS[book]} {branch.code}: transaksi dicatat.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect(back)


@require_POST
@capability_required("finance.manage")
def cash_transfer(request, book):
    if book not in BOOKS:
        raise Http404
    branch = _default_branch(request)
    other = CashEntry.KECIL if book == CashEntry.BESAR else CashEntry.BESAR
    form = TransferForm(request.POST)
    back = safe_next(request.POST.get("next"), f"/finance/kas/{book}/")
    if form.is_valid():
        try:
            services.transfer(request.user, branch, form.cleaned_data["date"], form.cleaned_data["amount"], book, other,
                              form.cleaned_data["description"])
            messages.success(request, f"Dana dipindah dari {BOOKS[book]} ke {BOOKS[other]} {branch.code}.")
        except BusinessError as e:
            messages.error(request, e.message)
    else:
        messages.error(request, "Isi tanggal dan nominal transfer.")
    return redirect(back)


@require_POST
@capability_required("finance.manage")
def cash_void(request, pk):
    e = get_object_or_404(CashEntry, pk=pk)
    check_sale_branch(request.user, e)
    try:
        services.void_cash(request.user, pk, request.POST.get("reason"))
        messages.success(request, "Transaksi kas dibatalkan.")
    except BusinessError as ex:
        messages.error(request, ex.message)
    return redirect(safe_next(request.POST.get("next"), f"/finance/kas/{e.book}/"))


@capability_required("finance.manage")
def cash_file(request, pk):
    e = get_object_or_404(CashEntry, pk=pk)
    check_sale_branch(request.user, e)
    return _file_response(e, f"bukti-kas-{pk}")


# ------------------------------------------------------------------ Pembelian & PO supplier

@capability_required("supplier_po.view")
def purchase_overview(request):
    """Menu Pembelian → PO Supplier (v1.10.32: semua marketing; hutang supplier hanya untuk Finance)."""
    # v1.10.39: PO supplier terbuka untuk semua cabang (lihat, buat, ubah, setujui); hutang & tagihan tetap per cabang
    qs = SupplierPO.objects.select_related("branch", "created_by", "approved_by")
    q = request.GET.get("q", "").strip()
    branch = request.GET.get("branch", "")
    status = request.GET.get("status", "")
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(supplier__icontains=q) | Q(lines__type_code__icontains=q)).distinct()
    if branch.isdigit():
        qs = qs.filter(branch_id=branch)
    if status == SupplierPO.CANCELLED:
        qs = qs.filter(status=status)
    elif status in dict(SupplierPO.APPROVAL_CHOICES):
        qs = qs.filter(status=SupplierPO.OPEN, approval_status=status)
    ctx = {"page": paginate(request, qs), "q": q, "branch": branch, "status": status, "branches": Branch.objects.all(),
           "statuses": SupplierPO.APPROVAL_CHOICES + [(SupplierPO.CANCELLED, "Dibatalkan")],
           "is_finance": can(request.user, "finance.manage"), "can_manage": can(request.user, "supplier_po.manage")}
    if ctx["is_finance"]:
        today = timezone.localdate()
        month_total = (SupplierPO.objects.filter(
            status=SupplierPO.OPEN, approval_status=SupplierPO.APPROVED, date__year=today.year, date__month=today.month)
            .aggregate(s=Sum("total"))["s"] or ZERO)
        debts = services.supplier_debts(sales_scope(request.user, services.open_bills()))
        ctx.update(month_total=month_total, debts=debts[:8], debt_total=sum((d[1] for d in debts), ZERO),
                   overdue=sales_scope(request.user, services.open_bills()).filter(kind=Bill.SUPPLIER,
                                                                                  due_date__lt=today).count())
    return render(request, "finance/purchase.html", ctx)


def _suppliers(user=None):
    names = set(SupplierPO.objects.values_list("supplier", flat=True).distinct()[:300])
    if user is None or can(user, "finance.manage"):      # nama vendor tagihan (rutin dll.) hanya untuk Finance
        names |= set(Bill.objects.values_list("vendor", flat=True).distinct()[:300])
    return sorted(n for n in names if n)


@capability_required("supplier_po.manage")
def po_form(request, pk=None):
    po = get_object_or_404(SupplierPO, pk=pk) if pk else None
    if po and po.is_cancelled:
        messages.error(request, "PO yang dibatalkan tidak bisa diubah.")
        return redirect("supplier_po_detail", pk=po.pk)
    PF = POHeaderForm
    if po:
        h_init = {k: getattr(po, k) for k in PF.base_fields if hasattr(po, k)}
        h_init.update(branch=po.branch_id,
                      price_mode=PF.NONE if not po.tax_enabled else (PF.INCL if po.price_includes_tax else PF.EXCL))
        l_init = [{"type_code": l.type_code, "description": l.description, "qty": l.qty, "uom": l.uom,
                   # harga tersimpan 2 desimal (1200000.00) → bulat agar lolos isian harga (tanpa desimal) saat diubah
                   "unit_price": l.unit_price.quantize(Decimal("1"))} for l in po.lines.all()]
    else:
        u = request.user
        br = Branch.objects.filter(pk=getattr(u, "branch_id", None)).first() or Branch.objects.order_by("code").last()
        today = timezone.localdate()
        h_init = {"branch": br.pk if br else None, "date": today, "price_mode": PF.EXCL, "tax_rate": CompanySetting.get().tax_rate or Decimal("9"),
                  "number": "", "subject": "Purchase Order",
                  "franco": CompanySetting.get().quotation_city, "delivery_to": services.default_delivery_address(),
                  "note_box": services.current_po_note()}
        l_init = [{"uom": "PC"}]
    header = POHeaderForm(request.POST or None, initial=h_init)
    lines = POLineFormSet(request.POST or None, initial=l_init, prefix="lines")
    # cabang PO = cabang pembuat (nomor ikut cabang itu); user tanpa cabang (Owner/Admin) memilih
    header.fields["branch"].queryset = (Branch.objects.filter(pk=request.user.branch_id)
                                        if request.user.branch_id and not po else Branch.objects.all())
    if po:
        header.fields["number"].disabled = True          # nomor tersimpan tidak berubah saat diubah (v1.10.37)
    else:
        header.fields["number"].widget.attrs["placeholder"] = "Otomatis saat disimpan"
    if request.method == "POST":
        if header.is_valid() and lines.is_valid():
            data = [f.cleaned_data for f in lines.forms if f.cleaned_data and not f.cleaned_data.get("DELETE")]
            try:
                saved = services.save_po(request.user, header.cleaned_data, data, po=po)
                messages.success(request, f"PO {saved.number} disimpan." + (
                    "" if saved.is_approved else " Menunggu approval Finance — PDF bisa diunduh setelah disetujui."))
                return redirect("supplier_po_detail", pk=saved.pk)
            except BusinessError as e:
                header.add_error(None, e.message)
        else:
            messages.error(request, "Periksa kembali isian yang ditandai merah.")
    return render(request, "finance/po_form.html", {
        "po": po, "header": header, "lines": lines, "suppliers": _suppliers(request.user),
        "self_approve": services.can_approve(request.user, po),
        "po_js": {"contacts": services.supplier_contacts(),
                  "branches": {str(b.pk): b.code for b in Branch.objects.all()}}})


def _po_doc(po, for_pdf=False, screen=False):
    lines = list(po.lines.all())
    ctx = {"po": po, "lines": lines, "screen": screen, "note_rows": services.note_rows(po.note_box),
           "pad_rows": range(max(0, 6 - len(lines)))}     # baris kosong seperti contoh PO (tabel minimal 7 baris)
    ctx.update(letterhead(for_pdf))
    return ctx


@capability_required("supplier_po.view")
def po_detail(request, pk):
    po = get_object_or_404(SupplierPO.objects.select_related("branch", "created_by", "approved_by"), pk=pk)
    ctx = _po_doc(po, screen=True)
    ctx.update(bills=po.bills.all(), is_finance=can(request.user, "finance.manage"),
               can_pay=can(request.user, "finance.manage") and _branches(request.user).filter(pk=po.branch_id).exists(),
               can_approve=services.can_approve(request.user, po), can_manage=can(request.user, "supplier_po.manage"))
    return render(request, "finance/po_detail.html", ctx)


@require_POST
@capability_required("supplier_po.approve")
def po_approve(request, pk):
    po = get_object_or_404(SupplierPO, pk=pk)
    try:
        services.approve_po(request.user, pk)
        messages.success(request, f"PO {po.number} disetujui — pembuatnya sudah bisa mengunduh PDF.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("supplier_po_detail", pk=pk)


@require_POST
@capability_required("supplier_po.approve")
def po_reject(request, pk):
    po = get_object_or_404(SupplierPO, pk=pk)
    try:
        services.reject_po(request.user, pk, request.POST.get("reason", ""))
        messages.success(request, f"PO {po.number} ditolak — pembuatnya diberi tahu.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("supplier_po_detail", pk=pk)


@capability_required("supplier_po.view")
def po_pdf(request, pk):
    po = get_object_or_404(SupplierPO, pk=pk)
    if not po.is_approved:
        messages.error(request, "PDF PO bisa diunduh setelah PO disetujui Finance.")
        return redirect("supplier_po_detail", pk=pk)
    html = render_to_string("finance/po_document.html", _po_doc(po, for_pdf=True), request=request)
    from weasyprint import HTML
    pdf = HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf()
    name = f"{po.number.replace('/', '-')} - {po.supplier}".replace('"', "")[:120]
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'{"inline" if request.GET.get("inline") else "attachment"}; filename="{name}.pdf"'
    return resp


@require_POST
@capability_required("supplier_po.manage")
def po_cancel(request, pk):
    get_object_or_404(SupplierPO, pk=pk)
    try:
        services.cancel_po(request.user, pk, request.POST.get("reason", ""))
        messages.success(request, "PO dibatalkan.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("supplier_po_detail", pk=pk)


# ------------------------------------------------------------------ Tagihan

@capability_required("finance.manage")
def bill_list(request):
    qs = sales_scope(request.user, Bill.objects.select_related("branch", "po")
                     .defer("file_data", "po__signature_data", "po__stamp_data"))        # v1.10.105
    kind = request.GET.get("kind", "")
    status = request.GET.get("status", "open")
    branch = request.GET.get("branch", "")
    q = request.GET.get("q", "").strip()
    today = timezone.localdate()
    if kind in (Bill.SUPPLIER, Bill.ROUTINE):
        qs = qs.filter(kind=kind)
    if branch.isdigit():
        qs = qs.filter(branch_id=branch)
    if q:
        qs = qs.filter(Q(vendor__icontains=q) | Q(number__icontains=q) | Q(po__number__icontains=q))
    if status == "open":
        qs = qs.filter(is_void=False, amount_paid__lt=F("amount"))
    elif status == "overdue":
        qs = qs.filter(is_void=False, amount_paid__lt=F("amount"), due_date__lt=today)
    elif status == "paid":
        qs = qs.filter(is_void=False, amount_paid__gte=F("amount")).order_by("-due_date")
    elif status == "void":
        qs = qs.filter(is_void=True)
    ob = sales_scope(request.user, services.open_bills())
    week = today + dt.timedelta(days=7)
    return render(request, "finance/bill_list.html", {
        "page": paginate(request, qs), "kind": kind, "status": status, "branch": branch, "q": q,
        "branches": _branches(request.user), "today": today,
        "sum_open": ob.aggregate(s=Sum(F("amount") - F("amount_paid")))["s"] or ZERO,
        "sum_overdue": ob.filter(due_date__lt=today).aggregate(s=Sum(F("amount") - F("amount_paid")))["s"] or ZERO,
        "sum_week": ob.filter(due_date__range=(today, week)).aggregate(s=Sum(F("amount") - F("amount_paid")))["s"] or ZERO,
    })


@capability_required("finance.manage")
def bill_create(request):
    po_qs = SupplierPO.objects.filter(status=SupplierPO.OPEN, approval_status=SupplierPO.APPROVED,
                                      branch__in=_branches(request.user))    # tagihan dari PO = cabang PO itu
    po = po_qs.filter(pk=request.GET.get("po")).first() if str(request.GET.get("po", "")).isdigit() else None
    today = timezone.localdate()
    init = {"kind": Bill.SUPPLIER, "branch": getattr(request.user, "branch_id", None), "date": today,
            "due_date": today + dt.timedelta(days=30)}
    if request.GET.get("kind") == Bill.ROUTINE:
        init.update(kind=Bill.ROUTINE, due_date=today + dt.timedelta(days=7))
    if po:
        init.update(kind=Bill.SUPPLIER, branch=po.branch_id, vendor=po.supplier, po=po.pk,
                    amount=int(po.total))
    form = BillForm(request.POST or None, request.FILES or None, initial=init)
    form.fields["branch"].queryset = _branches(request.user)
    form.fields["po"].queryset = po_qs
    if request.method == "POST" and form.is_valid():
        try:
            b = services.create_bill(request.user, form.cleaned_data, request.FILES.get("file"))
            messages.success(request, f"Tagihan {b.vendor} dicatat.")
            return redirect("bill_detail", pk=b.pk)
        except BusinessError as e:
            form.add_error(None, e.message)
    return render(request, "finance/bill_form.html", {"form": form, "suppliers": _suppliers()})


@capability_required("finance.manage")
def bill_detail(request, pk):
    b = get_object_or_404(Bill.objects.select_related("branch", "po", "created_by"), pk=pk)
    check_sale_branch(request.user, b)
    form = BillPayForm(request.POST or None, initial={"date": timezone.localdate(), "amount": int(b.balance),
                                                      "book": CashEntry.BESAR})
    if request.method == "POST":
        if form.is_valid():
            d = form.cleaned_data
            try:
                services.pay_bill(request.user, b.pk, d["date"], d["amount"], d["book"], d["notes"])
                messages.success(request, f"Pembayaran dicatat dan masuk {BOOKS[d['book']]} {b.branch.code} sebagai kas keluar.")
                return redirect("bill_detail", pk=b.pk)
            except BusinessError as e:
                form.add_error(None, e.message)
    return render(request, "finance/bill_detail.html", {
        "b": b, "form": form, "payments": b.payments.select_related("cash_entry", "created_by"),
        "cash_now": {k: services.balance(b.branch, k) for k in BOOKS}})


@require_POST
@capability_required("finance.manage")
def bill_payment_void(request, pk):
    p = get_object_or_404(BillPayment.objects.select_related("bill"), pk=pk)
    check_sale_branch(request.user, p.bill)
    services.void_payment(request.user, pk, request.POST.get("reason", ""))
    messages.success(request, "Pembayaran dibatalkan; kas keluarnya ikut dibatalkan.")
    return redirect("bill_detail", pk=p.bill_id)


@require_POST
@capability_required("finance.manage")
def bill_void(request, pk):
    check_sale_branch(request.user, get_object_or_404(Bill, pk=pk))
    try:
        services.void_bill(request.user, pk, request.POST.get("reason", ""))
        messages.success(request, "Tagihan dibatalkan.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("bill_detail", pk=pk)


@capability_required("finance.manage")
def bill_file(request, pk):
    b = get_object_or_404(Bill, pk=pk)
    check_sale_branch(request.user, b)
    return _file_response(b, f"tagihan-{pk}")


# ------------------------------------------------------------------ Ringkasan penjualan & nilai stok

@capability_required("finance.manage")
def sales_overview(request):
    from invoicing.models import Invoice
    from sales.models import Payment, Sale, item_q
    from sales.receivables import due_by_due_date
    y, m = _month(request)
    start, end = month_bounds(y, m)
    today = timezone.localdate()
    confirmed = Sale.objects.items().filter(status=Sale.CONFIRMED)      # Transaksi Project punya ringkasan sendiri
    unpaid = confirmed.exclude(payment_status=Sale.PAID)
    rows = []
    locked = sales_locked(request.user)
    for b in list(_branches(request.user)) + ([] if locked else [None]):
        bf = {"branch": b} if b else {"branch__isnull": True}
        omzet = confirmed.filter(date__range=(start, end), **bf).aggregate(s=Sum(sgd_expr("total")))["s"] or ZERO
        recv = (Payment.objects.filter(item_q("sale__"), is_void=False, date__range=(start, end),
                                       **{f"sale__{k}": v for k, v in bf.items()})
                .exclude(method__in=Payment.NON_CASH)
                .aggregate(s=Sum(sgd_expr("amount", "sale__")))["s"] or ZERO)
        ar = unpaid.filter(**bf).aggregate(s=Sum(sgd_expr(F("total") - F("amount_paid"))))["s"] or ZERO
        late = due_by_due_date(unpaid.filter(**bf), today, hi=today - dt.timedelta(days=1))[0]
        if b or omzet or recv or ar:
            rows.append({"branch": b, "omzet": omzet, "recv": recv, "ar": ar, "late": late})
    tot = {k: sum((r[k] for r in rows), ZERO) for k in ("omzet", "recv", "ar", "late")}
    overdue = [i for i in (sales_scope(request.user, Invoice.objects, "sale__branch").select_related("sale", "sale__branch")
                           .filter(sale__status=Sale.CONFIRMED, due_date__lt=today).exclude(sale__payment_status=Sale.PAID)
                           .order_by("due_date")[:60]) if i.balance_due > 0][:20]     # per invoice (v1.10.61)
    return render(request, "finance/sales.html", {"rows": rows, "tot": tot, "overdue": overdue, "today": today,
                                                  "month": f"{y:04d}-{m:02d}", "period": start})


@capability_required("finance.manage")
def stock_value(request):
    from inventory.models import Product, StockLevel
    q = request.GET.get("q", "").strip()
    levels = StockLevel.objects.filter(qty__gt=0)
    if sales_locked(request.user):
        levels = levels.filter(warehouse__branch_id=request.user.branch_id)
    qty = {r["product_id"]: r["q"] for r in levels.values("product_id").annotate(q=Sum("qty"))}
    prices = services.last_buy_prices()
    products = Product.objects.filter(pk__in=qty.keys()).order_by("sku")
    if q:
        for t in q.split():
            products = products.filter(Q(sku__icontains=t) | Q(name__icontains=t))
    rows, total, no_price = [], ZERO, 0
    for p in products:
        n = qty[p.pk]
        price = prices.get(p.pk)
        value = (n * price[0]) if price else None
        if value is not None:
            total += value
        else:
            no_price += 1
        rows.append({"p": p, "qty": n, "price": price, "value": value})
    if request.GET.get("sort") == "value":
        rows.sort(key=lambda r: -(r["value"] or 0))
    return render(request, "finance/stock.html", {
        "rows": rows[:500], "n_rows": len(rows), "total": total, "no_price": no_price, "q": q,
        "sort": request.GET.get("sort", "")})
