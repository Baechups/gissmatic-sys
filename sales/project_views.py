"""Menu Transaksi Project (v1.10.19): daftar + ringkasan piutang sendiri, form (BOQ material + jasa, nilai sesuai PO,
termin), detail, invoice per termin (halaman / PDF / Excel), BAST jasa. Konfirmasi, batal, surat jalan & pembayaran
memakai URL penjualan yang sudah ada (sale_detail mengalihkan transaksi project ke halaman ini)."""
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import sets
from core.branchscope import check_sale_branch, sales_branch_filter
from core.exceptions import BusinessError
from core.forms import DateInput, StyledForm
from core.idempotency import new_token, parse_token
from core.models import CompanySetting, Warehouse
from core.money import round_money, to_decimal, to_sgd
from core.permissions import can, capability_required
from core.utils import paginate, parse_date
from invoicing.services import earliest_invoice_date

from . import project
from . import services
from .models import Customer, Sale, SaleLine, SaleTerm

ZERO = Decimal("0")


def _get(pk):
    return get_object_or_404(Sale.objects.projects().select_related("customer", "warehouse", "branch", "salesperson"),
                             pk=pk)


def _term(pk):
    """Termin Transaksi Project atau penjualan barang (v1.10.60) — halaman invoice termin dipakai bersama."""
    return get_object_or_404(SaleTerm.objects.select_related("sale", "sale__customer"), pk=pk)


def _detail(sale):
    return reverse("ptx_detail" if sale.kind == Sale.PROJECT else "sale_detail", args=[sale.pk])


# ------------------------------------------------------------------ daftar

@capability_required("sales.view")
def ptx_list(request):
    qs, bctx = sales_branch_filter(request, Sale.objects.projects().select_related("customer", "branch", "salesperson"))
    q = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(customer_name__icontains=q) | Q(customer__name__icontains=q)
                       | Q(project_title__icontains=q) | Q(customer_po__icontains=q) | Q(terms__number__icontains=q)).distinct()
    if status in dict(Sale.STATUS_CHOICES):
        qs = qs.filter(status=status)
    today = timezone.localdate()
    totals = {"contract": ZERO, "not_invoiced": ZERO, "unpaid": ZERO, "late": ZERO, "n": 0}
    for s in qs.filter(status=Sale.CONFIRMED).prefetch_related("terms"):
        sm = project.summary(s)
        totals["n"] += 1
        sgd = lambda v: to_sgd(v, s.currency, s.sgd_rate)      # noqa: E731 — kartu ringkasan gabungan dalam S$
        totals["contract"] += sgd(s.total)
        totals["not_invoiced"] += sgd(sm["not_invoiced"])
        totals["unpaid"] += sgd(sm["unpaid_invoiced"])
        totals["late"] += sgd(sum((r["term"].total - r["paid"] for r in project.term_rows(s, today) if r["status"] == "telat"), ZERO))
    page = paginate(request, qs.order_by("-date", "-id"))
    for s in page:
        s.sm = project.summary(s) if s.status != Sale.DRAFT else None
    return render(request, "sales/ptx_list.html", {"page": page, "q": q, "status": status, "totals": totals,
                                                   "statuses": Sale.STATUS_CHOICES, **bctx})


# ------------------------------------------------------------------ form

class ProjectHeaderForm(StyledForm):
    token = forms.CharField(widget=forms.HiddenInput, required=False)
    quotation = forms.IntegerField(widget=forms.HiddenInput, required=False)
    customer = forms.ModelChoiceField(label="Pelanggan", queryset=Customer.objects.filter(is_active=True))
    attn = forms.CharField(label="Attn", max_length=255, required=False)
    project_title = forms.CharField(label="Judul project", max_length=200)
    customer_po = forms.CharField(label="No. PO pelanggan", max_length=60, required=False)
    customer_po_date = forms.DateField(label="Tgl PO", required=False, widget=DateInput())
    number = forms.CharField(label="Nomor", max_length=30, required=False,
                             help_text="Kosongkan = otomatis seperti penjualan (POGIS…).")
    date = forms.DateField(label="Tanggal", widget=DateInput())
    warehouse = forms.ModelChoiceField(label="Gudang (material)", queryset=Warehouse.objects.filter(is_active=True))
    material_value = forms.DecimalField(label="Nilai PO material", max_digits=18, decimal_places=2, required=False,
                                        min_value=Decimal("0"))
    service_value = forms.DecimalField(label="Nilai PO jasa", max_digits=18, decimal_places=2, required=False,
                                       min_value=Decimal("0"))
    tax_enabled = forms.BooleanField(label="Kenakan GST", required=False)
    tax_rate = forms.DecimalField(label="Tarif GST (%)", max_digits=5, decimal_places=2, required=False)
    notes = forms.CharField(label="Catatan", required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, allow_salesperson=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["customer"].widget.attrs.update({"data-search": "Type a customer name…"})
        if allow_salesperson:
            from accounts.models import User
            f = forms.ModelChoiceField(label="Sales", required=False, help_text="Kosongkan = Anda sendiri.",
                                       queryset=User.objects.filter(is_active=True).order_by("full_name", "username"))
            f.label_from_instance = lambda u: u.display_name
            f.widget.attrs["class"] = "input"
            self.fields["salesperson"] = f
        for k in ("material_value", "service_value", "tax_rate"):
            self.fields[k].widget.attrs.update({"class": "input num", "step": "any"})


def _plain(d):
    if d in (None, ""):
        return ""
    d = Decimal(d)
    return format(d.quantize(Decimal(1)) if d == d.to_integral() else d.normalize(), "f")


def _posted_lines(post):
    rows = []
    for sec, p in ((SaleLine.MATERIAL, "m"), (SaleLine.SERVICE, "s")):
        names = post.getlist(f"{p}_name")
        codes = post.getlist(f"{p}_code") if sec == SaleLine.MATERIAL else [""] * len(names)
        qtys, units, prices = post.getlist(f"{p}_qty"), post.getlist(f"{p}_unit"), post.getlist(f"{p}_price")
        brands = post.getlist(f"{p}_brand") if sec == SaleLine.MATERIAL else [""] * len(names)
        supplies = post.getlist(f"{p}_supply") if sec == SaleLine.MATERIAL else [""] * len(names)
        set_flags = post.getlist(f"{p}_set") if sec == SaleLine.MATERIAL else [""] * len(names)   # "1" = komponen set
        for i, name in enumerate(names):
            code = codes[i] if i < len(codes) else ""
            if not (name.strip() or code.strip()):
                continue
            rows.append({"section": sec, "code": code, "name": name, "qty": to_decimal(qtys[i] if i < len(qtys) else "1"),
                         "unit": units[i] if i < len(units) else "", "brand": brands[i] if i < len(brands) else "",
                         "supply": supplies[i] if i < len(supplies) else "",
                         "calc_price": to_decimal(prices[i]) if i < len(prices) and prices[i].strip() else None})
            if i < len(set_flags) and set_flags[i] == "1":
                rows[-1]["per_set"] = rows[-1]["qty"]
    return rows


def _posted_terms(post):
    labels = post.getlist("t_label")
    out = []
    for i, label in enumerate(labels):
        get = lambda k: (post.getlist(k)[i] if i < len(post.getlist(k)) else "")
        if not label.strip() and not get("t_pct").strip():
            continue
        out.append({"label": label, "basis": get("t_basis") or SaleTerm.TOTAL, "percent": to_decimal(get("t_pct")),
                    "condition": get("t_cond"), "due_days": int(to_decimal(get("t_days") or "30"))})
    return out


def _lines_json(rows):
    return [{"section": r["section"], "code": r.get("code", ""), "name": r.get("name", ""), "qty": _plain(r.get("qty")),
             "unit": (r.get("unit") or "").upper(), "brand": r.get("brand", ""), "price": _plain(r.get("calc_price")),
             "supply": r.get("supply", ""), "set": 1 if r.get("per_set") not in (None, "") else 0}
            for r in rows]


def _initial_from_quotation(q):
    lines = sets.copy(q.lines.all(), lambda l: {
        "section": SaleLine.SERVICE if l.section == l.SERVICE else SaleLine.MATERIAL,
        "code": l.type_code if l.section != l.SERVICE else "", "name": " ".join((l.description or "").split()),
        "qty": l.qty, "unit": l.uom, "brand": l.brand, "calc_price": l.unit_price,
        **({"panel": l.panel if l.panel is not None and l.panel < len(q.panels) else 0} if q.panels else {})})
    for r in lines:
        if r.get("per_set") is not None:
            r["qty"] = r["per_set"]
    if q.panels:
        # Multi-panel (v1.10.109): nilai Material/Jasa transaksi = jumlah semua panel dan dibagi ke baris menurut
        # calc_price — skalakan per panel (harga dicetak ÷ hitungan) supaya tiap panel mendapat nilai dicetaknya
        from quotations import project as qproject
        # (harga dicetak 0 → bobot 0; hitungan 0 tetapi harga dicetak diisi → dibagi rata menurut qty)
        scale, flat = {}, {}
        for i, p in enumerate(qproject.panel_view(q)):
            for sec, cost, price in ((SaleLine.MATERIAL, p["material_cost"], p["material_price"]),
                                     (SaleLine.SERVICE, p["service_cost"], p["service_price"])):
                if cost:
                    scale[(i, sec)] = price / cost
                elif price:
                    qty = sum((r["qty"] for r in lines if r["panel"] == i and r["section"] == sec
                               and r.get("per_set") is None), Decimal(0))
                    if qty:
                        flat[(i, sec)] = price / qty
        for r in lines:
            key = (r.pop("panel"), r["section"])
            if key in scale:
                r["calc_price"] = round_money(r["calc_price"] * scale[key])
            elif key in flat and r.get("per_set") is None:
                r["calc_price"] = round_money(flat[key])
    h = {"customer": q.customer_id, "attn": q.attn, "project_title": q.project_title, "quotation": q.pk,
         "material_value": _plain(q.material_price) if q.material_price else "",
         "service_value": _plain(q.service_price) if q.service_price else ""}
    return h, lines


@capability_required("sales.manage")
def ptx_form(request, pk=None):
    sale = _get(pk) if pk else None
    if sale:
        check_sale_branch(request.user, sale)
        if not sale.is_draft:
            messages.error(request, "Transaksi project yang sudah dikonfirmasi/dibatalkan tidak bisa diubah.")
            return redirect("ptx_detail", pk=sale.pk)
    co = CompanySetting.get()
    from .views import _default_warehouse
    quotation = None
    if sale:
        h_init = {"customer": sale.customer_id, "attn": sale.attn, "project_title": sale.project_title,
                  "customer_po": sale.customer_po, "customer_po_date": sale.customer_po_date, "number": sale.number,
                  "date": sale.date, "warehouse": sale.warehouse_id, "notes": sale.notes, "tax_enabled": sale.tax_enabled,
                  "tax_rate": _plain(sale.tax_rate) if sale.tax_enabled else _plain(co.tax_rate),
                  "salesperson": sale.salesperson_id}
        mat, svc = project.section_values(sale)
        h_init.update(material_value=_plain(mat) if mat else "", service_value=_plain(svc) if svc else "")
        l_init = [{"section": l.section or SaleLine.MATERIAL, "code": l.product_sku if l.section != SaleLine.SERVICE else "",
                   "name": l.product_name, "qty": l.qty, "unit": l.unit, "brand": l.brand, "calc_price": l.calc_price,
                   "supply": l.supply, "per_set": l.per_set if l.parent_id else None}
                  for l in sale.lines.all()]
        for r in l_init:
            if r["per_set"] is not None:
                r["qty"] = r["per_set"]
        t_init = [{"label": t.label, "basis": t.basis, "percent": _plain(t.percent), "condition": t.condition,
                   "due_days": t.due_days} for t in sale.terms.all()]
    else:
        h_init = {"date": timezone.localdate(), "warehouse": _default_warehouse(request.user), "token": new_token(),
                  "tax_enabled": True, "tax_rate": _plain(co.tax_rate or 9)}
        l_init, t_init = [], []
        qtt = request.GET.get("qtt", "")
        if qtt.isdigit() and request.method != "POST":
            from core.branchscope import sales_scope
            from quotations.models import Quotation
            quotation = sales_scope(request.user, Quotation.objects.filter(kind=Quotation.PROJECT, sale__isnull=True)
                                    .exclude(status=Quotation.REJECTED)).filter(pk=int(qtt)).first()
            if quotation is None:
                messages.error(request, "Penawaran project tidak ditemukan, sudah jadi transaksi, atau bukan cabang Anda.")
            else:
                hq, l_init = _initial_from_quotation(quotation)
                h_init.update(hq)
                messages.info(request, f"Isian diambil dari penawaran project {quotation.number}. Atur termin lalu simpan.")
    header = ProjectHeaderForm(request.POST or None, initial=h_init, allow_salesperson=can(request.user, "users.manage"))
    lines, terms = l_init, t_init
    if request.method == "POST":
        lines, terms = _posted_lines(request.POST), _posted_terms(request.POST)
        if header.is_valid():
            h = dict(header.cleaned_data)
            qid = h.pop("quotation", None)
            if qid and not sale:
                from quotations.models import Quotation
                h["quotation"] = Quotation.objects.filter(pk=qid, kind=Quotation.PROJECT, sale__isnull=True).first()
            try:
                saved, created, warnings = project.save_project(
                    request.user, h, lines, terms, sale=sale,
                    idempotency_key=parse_token(h.get("token")) if not sale else None)
                for w in warnings:
                    messages.warning(request, w)
                if request.POST.get("action") == "confirm":
                    try:
                        saved, _ = services.confirm_sale(saved.pk, request.user)
                        messages.success(request, f"Transaksi project {saved.number} dikonfirmasi. "
                                                  f"{services.confirm_note(saved)}")
                    except BusinessError as e:
                        messages.error(request, f"Draft {saved.number} tersimpan, tetapi belum bisa dikonfirmasi: {e.message}")
                else:
                    messages.success(request, f"Draft transaksi project {saved.number} disimpan.")
                return redirect("ptx_detail", pk=saved.pk)
            except BusinessError as e:
                header.add_error(None, e.message)
        else:
            messages.error(request, "Periksa kembali isian yang ditandai merah.")
    if quotation is None and header["quotation"].value():
        from quotations.models import Quotation
        quotation = Quotation.objects.filter(pk=header["quotation"].value()).first()
    presets = {k: {"name": v[0], "terms": [{"label": a, "basis": b, "percent": c, "condition": d, "due_days": e}
                                           for a, b, c, d, e in v[1]]} for k, v in project.PRESETS.items()}
    qtts = []
    if not sale:
        from core.branchscope import sales_scope
        from quotations.models import Quotation
        qtts = list(sales_scope(request.user, Quotation.objects.filter(kind=Quotation.PROJECT, sale__isnull=True)
                                .exclude(status=Quotation.REJECTED)).order_by("-created_at", "-id")[:300])
    from quotations.views import _logo_url
    return render(request, "sales/ptx_form.html", {
        "header": header, "sale": sale, "quotation": quotation, "qtts": qtts,
        "lines_data": _lines_json(lines), "terms_data": [{**t, "percent": _plain(t["percent"])} for t in terms],
        "presets": presets, "bases": [list(b) for b in SaleTerm.BASIS_CHOICES],
        "cs": CompanySetting.get(), "desk_logo": _logo_url(),
    })


# ------------------------------------------------------------------ detail

@capability_required("sales.view")
def ptx_detail(request, pk):
    sale = _get(pk)
    check_sale_branch(request.user, sale)
    from delivery import services as dsv
    sent = dsv.delivered_map(sale)
    lines = list(sale.lines.select_related("product"))
    for l in lines:
        l.sent = sent.get(l.pk) or ZERO
    from inventory.models import StockMovement
    signer = project.bast_signer(sale)
    return render(request, "sales/ptx_detail.html", {
        "sale": sale, "sm": project.summary(sale), "rows": project.term_rows(sale), "ba_signer": signer,
        "mat_lines": [l for l in lines if l.section != SaleLine.SERVICE],
        "svc_lines": [l for l in lines if l.section == SaleLine.SERVICE],
        "deliveries": sale.deliveries.all(), "delivery_status": dsv.delivery_status(sale),
        "payments": sale.payments.select_related("created_by", "voided_by"),
        "movements": StockMovement.objects.filter(sale_line__sale=sale).select_related("product", "created_by"),
        "quotation": getattr(sale, "quotation", None) if hasattr(sale, "quotation") else None,
        "can_deliver": can(request.user, "delivery.manage"), "can_cancel": can(request.user, "sales.cancel"),
        "can_void": can(request.user, "payments.void"), "can_invoice": can(request.user, "invoice.create"),
        "today": timezone.localdate(),
    })


@require_POST
@capability_required("sales.manage")
def ptx_delete(request, pk):
    sale = _get(pk)
    check_sale_branch(request.user, sale)
    try:
        number = services.delete_draft(sale.pk, request.user)
        messages.success(request, f"Draft transaksi project {number} dihapus.")
        return redirect("ptx_list")
    except BusinessError as e:
        messages.error(request, e.message)
        return redirect("ptx_detail", pk=pk)


@require_POST
@capability_required("sales.manage")
def ptx_copy(request, pk):
    src = _get(pk)
    check_sale_branch(request.user, src)
    try:
        new, warnings = project.copy_project(src.pk, request.user)
    except BusinessError as e:
        messages.error(request, e.message)
        return redirect("ptx_detail", pk=pk)
    for w in warnings:
        messages.warning(request, w)
    messages.success(request, f"Draft baru {new.number} dibuat dari salinan {src.number}. Periksa lalu konfirmasi.")
    return redirect("ptx_form", pk=new.pk)


# ------------------------------------------------------------------ invoice termin

@capability_required("invoice.create")
def ptx_term_invoice(request, pk):
    term = _term(pk)
    sale = term.sale
    check_sale_branch(request.user, sale)
    if term.is_invoiced:
        return redirect("ptx_term_doc", pk=term.pk)
    if request.method == "POST":
        try:
            d = parse_date(request.POST.get("invoice_date")) or timezone.localdate()
            term.due_days = int(to_decimal(request.POST.get("due_days") or term.due_days))
            term.save(update_fields=["due_days"])
            retax = sale.kind == Sale.ITEM and "tax_rate" in request.POST
            t, _ = project.invoice_term(term.pk, request.user, d, request.POST.get("number", ""),
                                        request.POST.get("notes", ""), use_signature=bool(request.POST.get("use_signature")),
                                        faktur_number=request.POST.get("faktur_number", ""),
                                        tax_enabled=bool(request.POST.get("tax_enabled")) if retax else None,
                                        tax_rate=to_decimal(request.POST.get("tax_rate")) if retax else None)
            messages.success(request, f"Invoice {t.number} dibuat untuk termin {t.label}.")
            return redirect("ptx_term_doc", pk=t.pk)
        except BusinessError as e:
            messages.error(request, e.message)
    sj = sale.deliveries.filter(is_void=False).order_by("date", "id").values_list("number", flat=True).first()
    return render(request, "sales/ptx_term_invoice.html", {
        "term": term, "sale": sale, "today": timezone.localdate(), "first_date": earliest_invoice_date(sale), "bast_missing": term.needs_bast and not sale.ba_number,
        "has_signature": bool(request.user.signature_data), "detail_url": _detail(sale),
        "is_project": sale.kind == Sale.PROJECT, "faktur_default": sj or "",
        "can_retax": sale.kind == Sale.ITEM and not sale.terms.exclude(number="").exists(),
        "tax_rate": sale.tax_rate if sale.tax_enabled else CompanySetting.get().tax_rate})


@capability_required("invoice.create")
def ptx_term_edit(request, pk):
    """Ubah invoice termin (v1.10.62): form sama seperti buat invoice termin, terisi data invoice ini."""
    term = _term(pk)
    sale = term.sale
    check_sale_branch(request.user, sale)
    if not term.is_invoiced:
        return redirect(_detail(sale))
    if sale.status == Sale.CANCELLED:
        return redirect("ptx_term_doc", pk=term.pk)
    if request.method == "POST":
        try:
            t, changed = project.update_term_invoice(
                term.pk, request.user, request.POST.get("number", ""),
                parse_date(request.POST.get("invoice_date")) or term.invoice_date,
                int(to_decimal(request.POST.get("due_days") or term.due_days)), request.POST.get("notes", ""),
                request.POST.get("faktur_number", ""), use_signature=bool(request.POST.get("use_signature")))
            if changed:
                messages.success(request, f"Invoice {t.number} diperbarui.")
            else:
                messages.info(request, "Tidak ada yang berubah.")
            return redirect("ptx_term_doc", pk=t.pk)
        except BusinessError as e:
            messages.error(request, e.message)
    snap = term.company_snapshot or {}
    return render(request, "sales/ptx_term_invoice.html", {
        "term": term, "sale": sale, "edit": True, "today": term.invoice_date, "first_date": earliest_invoice_date(sale),
        "detail_url": reverse("ptx_term_doc", args=[term.pk]), "signed": bool(snap.get("signature")),
        "has_signature": bool(snap.get("signature") or request.user.signature_data),
        "is_project": sale.kind == Sale.PROJECT, "faktur_default": term.faktur_number})


def _term_context(term, for_pdf=False, screen=False):
    from core.letterhead import letterhead
    sale = term.sale
    snap = term.company_snapshot or {}
    ctx = {"term": term, "sale": sale, "terms": list(sale.terms.all()), "co": snap, "screen": screen,
           "city": CompanySetting.get().quotation_city, "signer_name": snap.get("signer_name", ""),
           "signer_title": snap.get("signer_title", ""), "signature": snap.get("signature", ""),
           "rate": sale.tax_rate if sale.tax_enabled else None, "detail_url": _detail(sale),
           "can_edit": sale.status != Sale.CANCELLED,
           "base_value": dict(zip((SaleTerm.MATERIAL, SaleTerm.SERVICE), project.section_values(sale))).get(
               term.basis, sale.taxable_amount)}
    ctx.update(letterhead(for_pdf))
    return ctx


@capability_required("sales.view")
def ptx_term_doc(request, pk):
    term = _term(pk)
    check_sale_branch(request.user, term.sale)
    if not term.is_invoiced:
        return redirect(_detail(term.sale))
    if request.GET.get("pdf"):
        from django.conf import settings
        from django.template.loader import render_to_string
        from weasyprint import HTML
        html = render_to_string("sales/ptx_invoice_document.html", _term_context(term, for_pdf=True), request=request)
        resp = HttpResponse(HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf(), content_type="application/pdf")
        name = f"{term.number} - {term.sale.customer_name}".replace('"', "").replace("/", "-")[:120]
        resp["Content-Disposition"] = f'{"inline" if request.GET.get("inline") else "attachment"}; filename="{name}.pdf"'
        return resp
    return render(request, "sales/ptx_invoice_page.html", _term_context(term, screen=True))


def term_faktur_rows(term):
    """Satu baris faktur untuk invoice termin (cetakan Excel)."""
    s = term.sale
    return f"{term.label} - {s.project_title or ('PO ' + s.customer_po if s.customer_po else s.number)}"[:250]


@capability_required("sales.view")
def ptx_term_xlsx(request, pk):
    from pathlib import Path

    from django.conf import settings

    from delivery.sj_excel import city_of
    from invoicing.faktur_excel import build, tax_fields
    term = _term(pk)
    sale = term.sale
    check_sale_branch(request.user, sale)
    if not term.is_invoiced:
        return redirect(_detail(sale))
    data = {"number": term.number, "sj_no": "-", "date": term.invoice_date, "city": city_of(sale.warehouse),
            "to_name": sale.customer_name, "to_address": sale.customer_address, "po": sale.customer_po,
            "payment": term.condition or "-",
            "lines": [{"qty": Decimal("1"), "unit": "LOT", "sku": term_faktur_rows(term), "price": term.dpp, "amount": term.dpp}],
            "extra": [], "subtotal": term.dpp,
            "total": term.total, **tax_fields(sale, term.tax_amount)}
    if sale.kind == Sale.ITEM:                  # penjualan barang (v1.10.60): semua barang + baris termin, NO = no. faktur
        from . import terms
        data = terms.faktur_data(term)
    elif term.faktur_number:
        data["number"] = term.faktur_number
    resp = HttpResponse(build(Path(settings.BASE_DIR) / "core" / "xlsx" / "faktur.xlsx", data),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    name = f"{term.number} - {sale.customer_name}".replace('"', "").replace("/", "-")[:120]
    resp["Content-Disposition"] = f'attachment; filename="{name}.xlsx"'
    return resp


@require_POST
@capability_required("sales.cancel")
def ptx_term_cancel(request, pk):
    term = _term(pk)
    check_sale_branch(request.user, term.sale)
    try:
        number = term.number
        project.cancel_term_invoice(term.pk, request.user, request.POST.get("reason"))
        messages.success(request, f"Invoice {number} dibatalkan; termin {term.label} bisa ditagih ulang.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect(_detail(term.sale))


# ------------------------------------------------------------------ BAST jasa

@require_POST
@capability_required("delivery.manage")
def ptx_bast(request, pk):
    sale = _get(pk)
    check_sale_branch(request.user, sale)
    try:
        s = project.set_bast(sale.pk, request.user, request.POST.get("ba_number", ""),
                             parse_date(request.POST.get("ba_date")) or timezone.localdate(),
                             request.POST.get("ba_signer_name"), request.POST.get("ba_signer_title"))
        messages.success(request, f"BAST {s.ba_number} disimpan." if s.ba_number else "No. BAST dikosongkan.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("ptx_detail", pk=pk)


def _bast_ctx(request, pk):
    """Isi BAST jasa (PDF & Word): nomor (kosong = no. transaksi), kota cabang, penanda tangan."""
    sale = _get(pk)
    check_sale_branch(request.user, sale)
    co = CompanySetting.get()
    signer_name, signer_title = project.bast_signer(sale)
    ba_number = sale.ba_number or sale.number
    return {"sale": sale, "co": co, "ba_number": ba_number, "ba_city": project.bast_city(sale, co),
            "signer_name": signer_name, "signer_title": signer_title,
            "filename": f"BAST {ba_number} - {sale.customer_name}".replace('"', "").replace("/", "-")[:120]}


@capability_required("sales.view")
def ptx_bast_pdf(request, pk):
    from django.conf import settings
    from django.template.loader import render_to_string

    from core.letterhead import letterhead
    ctx = _bast_ctx(request, pk)
    ctx.update(letterhead(True))
    html = render_to_string("sales/ptx_berita_acara.html", ctx, request=request)
    from weasyprint import HTML
    pdf = HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf()
    name = ctx["filename"]
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'{"inline" if request.GET.get("inline") else "attachment"}; filename="{name}.pdf"'
    return resp


@capability_required("sales.view")
def ptx_bast_docx(request, pk):
    """BAST jasa sebagai Word (.docx) — diedit sendiri sebelum dicetak (v1.10.55)."""
    from .bast_docx import build
    ctx = _bast_ctx(request, pk)
    data = build(ctx["sale"], ctx["co"], ctx["ba_number"], ctx["ba_city"], ctx["signer_name"], ctx["signer_title"])
    resp = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    resp["Content-Disposition"] = f'attachment; filename="{ctx["filename"]}.docx"'
    return resp
