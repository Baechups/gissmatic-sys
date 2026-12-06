import datetime as dt

from django import forms
from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import sets
from core.exceptions import BusinessError
from core.forms import DateInput, StyledForm
from core.models import CompanySetting
from core.branchscope import check_sale_branch, sales_branch_filter
from core.permissions import can, can_delete_sales_docs, capability_required, require_delete_sales_docs
from core.utils import paginate, parse_date
from sales.models import Sale

from . import services
from .models import Invoice


class InvoiceCreateForm(StyledForm):
    number = forms.CharField(label="Nomor invoice", max_length=30,
                             widget=forms.TextInput(attrs={"placeholder": "Mis. INV/SG/0157/X/26", "autocomplete": "off"}))
    invoice_date = forms.DateField(label="Tanggal invoice", widget=DateInput())
    terms_days = forms.IntegerField(label="Termin (hari)", min_value=0, max_value=365,
                                    help_text="Mis. 0 = tunai, 30, 45, 60. Jatuh tempo dihitung otomatis.")
    due_date = forms.DateField(label="Jatuh tempo", widget=DateInput())
    save_terms = forms.BooleanField(label="Simpan termin ini sebagai default pelanggan", required=False)
    tax_enabled = forms.BooleanField(label="Kenakan PPN", required=False)
    tax_rate = forms.DecimalField(label="Tarif PPN (%)", required=False, min_value=0, max_value=100,
                                  decimal_places=2, max_digits=5)
    bank_info = forms.CharField(label="Rekening tujuan pembayaran", required=False, widget=forms.Textarea(attrs={"rows": 3}))
    payment_notes = forms.CharField(label="Catatan pembayaran", required=False, widget=forms.Textarea(attrs={"rows": 2}))
    use_signature = forms.BooleanField(label="Bubuhkan tanda tangan saya", required=False)
    use_stamp = forms.BooleanField(label="Bubuhkan stempel perusahaan", required=False)
    notes = forms.CharField(label="Catatan lain di invoice", required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, allow_stamp=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not allow_stamp:
            del self.fields["use_stamp"]
        self.fields["terms_days"].widget.attrs.update({"class": "input num", "id": "id_terms_days"})
        self.fields["tax_rate"].widget.attrs.update({"class": "input num", "step": "0.01"})

    def clean(self):
        d = super().clean()
        if d.get("tax_enabled") and not d.get("tax_rate"):
            self.add_error("tax_rate", "Isi tarif PPN, atau hilangkan centang PPN.")
        if d.get("invoice_date") and d.get("due_date") and d["due_date"] < d["invoice_date"]:
            self.add_error("due_date", "Jatuh tempo tidak boleh sebelum tanggal invoice.")
        return d


class TermRow:
    """Invoice termin (Transaksi Project / penjualan bertermin) sebagai baris daftar Invoice (v1.10.62)."""
    is_term = True
    STATUS = {"lunas": "paid", "sebagian": "partial"}

    def __init__(self, term, paid):
        self.term, self.pk, self.sale, self.sale_id = term, term.pk, term.sale, term.sale_id
        self.number, self.invoice_date, self.due_date, self.total = term.number, term.invoice_date, term.due_date, term.total
        self.balance_due = term.total - paid
        self.status_code = ("cancelled" if term.sale.status == Sale.CANCELLED
                            else "paid" if paid >= term.total else "partial" if paid > 0 else "unpaid")


def _term_rows(request, q, status, dfrom, dto):
    from sales.models import SaleTerm
    from sales.project import term_rows
    qs = SaleTerm.objects.exclude(number="").select_related("sale", "sale__branch", "sale__warehouse__branch")
    qs, _ = sales_branch_filter(request, qs, "sale__branch")
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(faktur_number__icontains=q) | Q(sale__number__icontains=q)
                       | Q(sale__customer_name__icontains=q))
    if dfrom:
        qs = qs.filter(invoice_date__gte=dfrom)
    if dto:
        qs = qs.filter(invoice_date__lte=dto)
    terms = list(qs.defer("company_snapshot"))
    paid = {}
    for sale in {t.sale for t in terms}:
        paid.update((r["term"].pk, r["paid"]) for r in term_rows(sale))
    rows = [TermRow(t, paid.get(t.pk, 0)) for t in terms]
    today = timezone.localdate()
    if status == "overdue":
        return [r for r in rows if r.status_code in ("unpaid", "partial") and r.due_date < today]
    return [r for r in rows if r.status_code == status] if status else rows


@capability_required("sales.view")
def invoice_list(request):
    qs = (Invoice.objects.select_related("sale", "sale__branch", "sale__warehouse__branch")
          .defer("company_snapshot"))                        # v1.10.105: berisi gambar tanda tangan/stempel, daftar tidak memakainya
    qs, bctx = sales_branch_filter(request, qs, "sale__branch")
    q = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")
    dfrom, dto = parse_date(request.GET.get("date_from")), parse_date(request.GET.get("date_to"))
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(sale__number__icontains=q) | Q(sale__customer_name__icontains=q))
    if status == "cancelled":
        qs = qs.filter(sale__status=Sale.CANCELLED)
    elif status == "overdue":
        qs = qs.filter(sale__status=Sale.CONFIRMED, due_date__lt=timezone.localdate()).exclude(sale__payment_status=Sale.PAID)
    elif status:
        qs = qs.filter(sale__status=Sale.CONFIRMED, sale__payment_status=status)
    if dfrom:
        qs = qs.filter(invoice_date__gte=dfrom)
    if dto:
        qs = qs.filter(invoice_date__lte=dto)
    # invoice termin ikut tampil (v1.10.62), urut tanggal invoice terbaru
    rows = sorted([*qs, *_term_rows(request, q, status, dfrom, dto)],
                  key=lambda i: (i.invoice_date, getattr(i, "is_term", False), i.pk), reverse=True)
    return render(request, "invoicing/invoice_list.html", {
        "page": paginate(request, rows), "q": q, "status": status, "today": timezone.localdate(),
        "date_from": request.GET.get("date_from", ""), "date_to": request.GET.get("date_to", ""), **bctx,
        "can_delete": can_delete_sales_docs(request.user),
    })


@require_POST
@capability_required("sales.manage")
def invoice_bulk_delete(request):
    """Hapus massal invoice yang belum ada pembayarannya. Hanya Owner, Admin, Super sales; cabang sendiri."""
    from core.branchscope import sales_scope
    from core.utils import safe_next
    require_delete_sales_docs(request.user)
    back = safe_next(request.POST.get("next"), "/invoice/")
    ids = [int(x) for x in request.POST.getlist("ids") if x.isdigit()]
    ids = list(sales_scope(request.user, Invoice.objects.filter(pk__in=ids), "sale__branch").values_list("pk", flat=True))
    if not ids:
        messages.error(request, "Belum ada invoice yang dicentang.")
        return redirect(back)
    n, skipped = services.delete_invoices(ids, request.user)
    if n:
        messages.success(request, f"{n} invoice dihapus. Penjualannya bisa dibuatkan invoice baru (nomor baru).")
    for s in skipped[:10]:
        messages.warning(request, "Tidak dihapus — " + s)
    return redirect(back)


@capability_required("invoice.create")
def invoice_create(request, sale_pk):
    sale = get_object_or_404(Sale, pk=sale_pk)
    check_sale_branch(request.user, sale)
    # invoice per surat jalan (v1.10.61): ?sj=<id>; tanpa sj → 1 SJ dipakai otomatis, belum ada SJ → semua barang
    sjs = list(sale.deliveries.filter(is_void=False).order_by("date", "id"))
    sj_id = request.GET.get("sj") or request.POST.get("sj") or (str(sjs[0].pk) if len(sjs) == 1 else "")
    delivery = next((d for d in sjs if str(d.pk) == sj_id), None)
    existing = ((Invoice.objects.filter(delivery=delivery).first() if delivery else None)
                or Invoice.objects.filter(sale=sale, delivery__isnull=True).first())    # invoice semua barang (lama)
    if existing:
        return redirect("invoice_detail", pk=existing.pk)
    if delivery is None and sjs:
        messages.error(request, "Penjualan ini dikirim dengan beberapa surat jalan — buat invoice dari tiap surat jalan.")
        return redirect("sale_detail", pk=sale.pk)
    if not sale.is_confirmed:
        messages.error(request, "Invoice hanya bisa dibuat dari penjualan yang sudah dikonfirmasi.")
        return redirect("sale_detail", pk=sale.pk)
    today = timezone.localdate()
    inv_date = max(today, sale.date)
    co = CompanySetting.get()
    terms = sale.customer.payment_terms_days if sale.customer.payment_terms_days is not None else co.payment_terms_days
    # Default PPN mengikuti invoice terakhir yang memakai PPN (bila ada)
    last_taxed = Sale.objects.filter(invoices__isnull=False, tax_enabled=True).order_by("-invoices__id").first()
    last_inv = Invoice.objects.select_related("sale").order_by("-id").first()
    allow_stamp = can(request.user, "docs.stamp") and bool(co.stamp_data)
    suggested = services.suggest_number(sale, delivery)
    bank, pay_notes = co.bank_info, co.payment_notes
    form = InvoiceCreateForm(request.POST or None, initial={
        "number": suggested, "invoice_date": inv_date, "terms_days": terms, "due_date": inv_date + dt.timedelta(days=terms),
        "tax_enabled": sale.tax_enabled or bool(last_inv and last_inv.sale.tax_enabled),
        "tax_rate": sale.tax_rate if sale.tax_enabled else (last_taxed.tax_rate if last_taxed else (co.tax_rate or None)),
        "bank_info": bank, "payment_notes": pay_notes,
        "use_signature": bool(request.user.signature_data), "use_stamp": allow_stamp}, allow_stamp=allow_stamp)
    _limit_invoice_date(form, sale)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            inv, created = services.create_invoice(
                sale.pk, request.user, d["invoice_date"], d["due_date"], d.get("notes"),
                tax_enabled=d.get("tax_enabled", False), tax_rate=d.get("tax_rate"),
                terms_days=d.get("terms_days"),
                save_terms_to_customer=d.get("save_terms") and can(request.user, "customers.manage"),
                bank_info=d.get("bank_info"), payment_notes=d.get("payment_notes"),
                use_signature=d.get("use_signature", False), use_stamp=d.get("use_stamp", False), number=d["number"],
                delivery_id=delivery.pk if delivery else None)
            if created:
                messages.success(request, f"Invoice {inv.number} dibuat.")
            else:
                messages.info(request, f"Invoice {inv.number} sudah ada; tidak dibuat ganda.")
            return redirect("invoice_detail", pk=inv.pk)
        except BusinessError as e:
            form.add_error(None, e.message)
    if sale.invoices.exists():          # invoice berikutnya: PPN mengikuti invoice pertama
        form.initial.update(tax_enabled=sale.tax_enabled, tax_rate=sale.tax_rate if sale.tax_enabled else None)
    amt = services._amounts(sale, delivery)
    return render(request, "invoicing/invoice_create.html", {
        "form": form, "sale": sale, "co": co, "lines": sets.merged(services.invoice_lines(sale, delivery), "product_sku", "product_name"),
        "suggested": suggested, "delivery": delivery, "amt": amt, "tax_locked": sale.invoices.exists(),
        "customer_terms": sale.customer.payment_terms_days})


@capability_required("invoice.create")
def invoice_edit(request, pk):
    """Ubah invoice: form sama seperti 'Buat invoice', terisi data invoice ini (penanda tangan & stempel tetap)."""
    inv = get_object_or_404(Invoice.objects.select_related("sale", "sale__customer", "sale__branch", "created_by"), pk=pk)
    sale = inv.sale
    check_sale_branch(request.user, sale)
    if sale.status == Sale.CANCELLED:
        messages.error(request, "Invoice dari penjualan yang dibatalkan tidak bisa diubah.")
        return redirect("invoice_detail", pk=pk)
    co = CompanySetting.get()
    snap = inv.company_snapshot or {}
    form = InvoiceCreateForm(request.POST or None, initial={
        "number": inv.number, "invoice_date": inv.invoice_date, "terms_days": (inv.due_date - inv.invoice_date).days,
        "due_date": inv.due_date, "tax_enabled": sale.tax_enabled, "tax_rate": sale.tax_rate if sale.tax_enabled else None,
        "bank_info": snap.get("bank_info", ""), "payment_notes": snap.get("payment_notes", ""), "notes": inv.notes},
        allow_stamp=False)
    del form.fields["use_signature"]
    _limit_invoice_date(form, sale)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            inv, changed = services.update_invoice(
                inv.pk, request.user, d["number"], d["invoice_date"], d["due_date"], d.get("notes"),
                tax_enabled=d.get("tax_enabled", False), tax_rate=d.get("tax_rate"), terms_days=d.get("terms_days"),
                save_terms_to_customer=d.get("save_terms") and can(request.user, "customers.manage"),
                bank_info=d.get("bank_info"), payment_notes=d.get("payment_notes"))
            if changed:
                messages.success(request, f"Invoice {inv.number} diperbarui.")
            else:
                messages.info(request, "Tidak ada yang berubah.")
            return redirect("invoice_detail", pk=inv.pk)
        except BusinessError as e:
            form.add_error(None, e.message)
    signer = snap.get("signer_name") or (inv.created_by and (inv.created_by.full_name or inv.created_by.username)) or "–"
    return render(request, "invoicing/invoice_create.html", {
        "form": form, "sale": sale, "co": co, "lines": sets.merged(services.invoice_lines(sale, inv.delivery), "product_sku", "product_name"),
        "edit": inv, "signer": signer, "delivery": inv.delivery, "amt": {k: getattr(inv, k) for k in services.AMOUNT_FIELDS},
        "tax_locked": sale.invoices.exclude(pk=inv.pk).exists(),
        "has_stamp": bool(snap.get("stamp")), "customer_terms": sale.customer.payment_terms_days})


def _limit_invoice_date(form, sale):
    """Kalender tanggal invoice mulai dari tanggal paling awal yang boleh; keterangan bila Tgl PO lebih awal (v1.10.84)."""
    from core.templatetags.erp import tgl_panjang
    first = services.earliest_invoice_date(sale)
    form.fields["invoice_date"].widget.attrs["min"] = first.isoformat()
    if first < sale.date:
        form.fields["invoice_date"].help_text = (
            f"Penjualan {tgl_panjang(sale.date)} · Tgl PO {tgl_panjang(first)} — tanggal invoice boleh mulai "
            f"{tgl_panjang(first)} (PO yang telat diinput).")


def _invoice_context(inv, for_pdf=False, screen=False):
    from core.letterhead import letterhead
    sale = inv.sale
    creator = inv.created_by
    ctx = {"inv": inv, "sale": sale, "co": inv.company_snapshot,
           "lines": sets.merged(services.invoice_lines(sale, inv.delivery), "product_sku", "product_name", sets.PRINT_SEP),
           "payments": sale.payments.filter(is_void=False).order_by("date", "id"), "screen": screen,
           "paid": inv.amount_paid, "multi": sale.invoices.count() > 1,
           "city": CompanySetting.get().quotation_city,
           "quotation": getattr(sale, "quotation", None) if hasattr(sale, "quotation") else None,
           "signer_name": (creator.full_name or creator.username) if creator else "",
           "signer_title": creator.signature_title if creator else "",
           "signature": creator.signature_data if creator else ""}
    snap = inv.company_snapshot or {}
    if "signer_name" in snap:  # invoice baru: pakai data yang dibekukan saat invoice dibuat
        ctx["signer_name"], ctx["signer_title"], ctx["signature"] = (
            snap.get("signer_name", ""), snap.get("signer_title", ""), snap.get("signature", ""))
    ctx["stamp"] = snap.get("stamp", "")
    ctx.update(letterhead(for_pdf))
    return ctx


@capability_required("sales.view")
def invoice_detail(request, pk):
    inv = get_object_or_404(Invoice.objects.select_related("sale", "created_by"), pk=pk)
    check_sale_branch(request.user, inv.sale)
    if request.GET.get("pdf"):          # Unduh PDF (v1.10.68), isi sama dengan tampilan di layar
        from django.conf import settings
        from django.template.loader import render_to_string
        from weasyprint import HTML
        html = render_to_string("invoicing/invoice_document.html", _invoice_context(inv, for_pdf=True), request=request)
        resp = HttpResponse(HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf(), content_type="application/pdf")
        name = f"{inv.number} - {inv.sale.customer_name}".replace('"', "").replace("/", "-")[:120]
        resp["Content-Disposition"] = f'{"inline" if request.GET.get("inline") else "attachment"}; filename="{name}.pdf"'
        return resp
    ctx = _invoice_context(inv, screen=True)
    ctx["can_edit"] = inv.sale.status != Sale.CANCELLED and can(request.user, "invoice.create")
    return render(request, "invoicing/invoice_page.html", ctx)


@capability_required("sales.view")
def invoice_xlsx(request, pk):
    """Faktur dalam format Excel cetakan Gissmatic. Hanya membaca data tersimpan; tidak mengubah penjualan atau stok."""
    from .faktur_excel import from_invoice
    inv = get_object_or_404(Invoice.objects.select_related("sale", "sale__customer", "sale__warehouse__branch"), pk=pk)
    check_sale_branch(request.user, inv.sale)
    content = from_invoice(inv)
    resp = HttpResponse(content, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    name = f"{inv.number} - {inv.sale.customer_name}".replace('"', "").replace("/", "-")[:120]
    resp["Content-Disposition"] = f'attachment; filename="{name}.xlsx"'
    return resp


@capability_required("tax.export")
def invoice_coretax(request):
    """Export faktur keluaran (invoice ber-PPN) per masa pajak ke XML impor Coretax DJP."""
    import datetime as dt

    from django.http import HttpResponse

    from core.utils import month_bounds

    from . import coretax
    today = timezone.localdate()
    try:
        y, m = (int(x) for x in request.GET.get("month", "").split("-"))
        dt.date(y, m, 1)
    except (ValueError, TypeError):
        y, m = today.year, today.month
    start, end = month_bounds(y, m)
    qs = (Invoice.objects.filter(invoice_date__range=(start, end), sale__tax_enabled=True)
          .select_related("sale", "sale__customer", "sale__branch").order_by("invoice_date", "number"))
    qs, bctx = sales_branch_filter(request, qs, "sale__branch")
    from sales.models import SaleTerm
    terms, _ = sales_branch_filter(request, SaleTerm.objects.exclude(number="").filter(
        invoice_date__range=(start, end), sale__tax_enabled=True).select_related("sale", "sale__customer", "sale__branch"),
        "sale__branch")
    invoices = sorted(list(qs) + [coretax.TermInvoice(t) for t in terms], key=lambda i: (i.invoice_date, i.number))
    rows = []
    for inv in invoices:
        g, code = coretax.goods(inv) if inv.sale.tax_rate else ([], "")
        rows.append({"inv": inv, "problems": coretax.problems(inv), "dpp": sum((r["base"] for r in g), coretax.ZERO),
                     "vat": sum((r["vat"] for r in g), coretax.ZERO), "code": code,
                     "tin": coretax.tin(inv.sale.customer.npwp)})
    ok = [r for r in rows if not r["problems"]]
    if request.GET.get("download"):
        if not ok:
            messages.error(request, "Tidak ada invoice yang siap diekspor di masa pajak ini.")
        else:
            resp = HttpResponse(coretax.build_xml([r["inv"] for r in ok]), content_type="application/xml")
            resp["Content-Disposition"] = f'attachment; filename="coretax-faktur-{y:04d}-{m:02d}.xml"'
            from core import audit
            audit.log(request.user, "pajak.export_coretax", None, data={"masa": f"{y:04d}-{m:02d}", "jumlah": len(ok)})
            return resp
    from core.models import CompanySetting
    return render(request, "invoicing/coretax.html", {
        "rows": rows, "n_ok": len(ok), "month": f"{y:04d}-{m:02d}", "period": start,
        "seller_ok": bool(coretax.tin(CompanySetting.get().npwp)),
        "tot_dpp": sum((r["dpp"] for r in ok), coretax.ZERO), "tot_vat": sum((r["vat"] for r in ok), coretax.ZERO),
        **bctx})
