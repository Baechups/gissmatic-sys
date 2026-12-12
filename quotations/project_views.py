"""Menu Penawaran Project: daftar, form kalkulasi (material + jasa), surat, Excel kalkulasi, lampiran."""
from django.conf import settings
from django.contrib import messages
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import audit, sets
from core.branchscope import check_sale_branch, sales_branch_filter, sales_scope
from core.exceptions import BusinessError
from core.idempotency import new_token, parse_token
from core.letterhead import letterhead
from core.models import CompanySetting
from core.permissions import can, capability_required
from core.utils import paginate, parse_date
from pricing import levels

from . import project, services
from .forms import ProjectHeaderForm, ProjectLineFormSet, ProjectPanelFormSet
from .models import Quotation, QuotationAttachment, QuotationLine
from .views import (_customer_info, _logo_url, _makers, _next_preview, _plain_dec, _restore_autosave, _stamp_allowed,
                    _warehouse_codes)

ATTACH_EXT = {"pdf", "jpg", "jpeg", "png", "xlsx", "xls", "doc", "docx"}
# Tipe file ditentukan dari ekstensi, bukan dari kiriman browser (v1.10.88): file HTML bernama .pdf tidak boleh
# dijalankan sebagai halaman di sesi user lain. Hanya PDF & gambar yang dibuka di tab; lainnya diunduh.
ATTACH_TYPES = {"pdf": "application/pdf", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
                "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xls": "application/vnd.ms-excel",
                "doc": "application/msword",
                "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
ATTACH_INLINE = {"pdf", "jpg", "jpeg", "png"}


def _attach_ext(name):
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""
ATTACH_MAX = 10 * 1024 * 1024


def _projects():
    return Quotation.objects.filter(kind=Quotation.PROJECT)


@capability_required("sales.view")
def project_list(request):
    qs = _projects().select_related("customer", "created_by", "branch")
    qs, bctx = sales_branch_filter(request, qs)
    q = request.GET.get("q", "").strip()
    maker, status = request.GET.get("maker", ""), request.GET.get("status", "")
    dfrom, dto = parse_date(request.GET.get("date_from")), parse_date(request.GET.get("date_to"))
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(customer_name__icontains=q) | Q(project_title__icontains=q)
                       | Q(attn__icontains=q) | Q(lines__type_code__icontains=q)
                       | Q(lines__description__icontains=q)).distinct()
    if maker:
        qs = qs.filter(created_by_id=maker)
    if status:
        qs = qs.filter(status=status)
    if dfrom:
        qs = qs.filter(date__gte=dfrom)
    if dto:
        qs = qs.filter(date__lte=dto)
    from . import followup
    fu = request.GET.get("followup", "")
    if fu:
        qs = qs.filter(pk__in=[x.pk for x in followup.due(request.user, Quotation.PROJECT, mine=False)])
    page = paginate(request, qs)
    followup.annotate(page.object_list)
    from .models import QuotationAutosave
    return render(request, "quotations/project_list.html", {
        "autosaves": QuotationAutosave.objects.filter(user=request.user, kind=Quotation.PROJECT)[:10],
        "page": page, "q": q, "status": status, "statuses": Quotation.STATUS_CHOICES, "followup": fu,
        "maker": maker, "makers": _makers(sales_scope(request.user, _projects()).values_list("created_by", flat=True)),
        "date_from": request.GET.get("date_from", ""), "date_to": request.GET.get("date_to", ""), **bctx,
        "delete_any": can(request.user, "quotations.delete_any")})


def _line_initial(l):
    return {"product": l.product.sku if l.product else "", "type_code": l.type_code, "description": l.description,
            "qty": l.qty, "uom": l.uom, "brand": l.brand, "section": l.section, "stock_note": l.stock_note,
            "unit_price": l.unit_price, "list_price": _plain_dec(l.list_price), "list_currency": l.list_currency or "SGD",
            "price_level": "" if l.price_level is None else str(l.price_level),
            "price_factor": _plain_dec(l.price_factor)}


@capability_required("sales.manage")
def project_form(request, pk=None):
    quo = get_object_or_404(_projects(), pk=pk) if pk else None
    if quo:
        check_sale_branch(request.user, quo)
    if quo and quo.sale_id:
        messages.error(request, "Penawaran ini sudah dijadikan transaksi project. Gunakan 'Revisi' untuk membuat versi baru.")
        return redirect("project_detail", pk=quo.pk)
    co = CompanySetting.get()
    if quo:
        h_init = {f: getattr(quo, f) for f in services.HEADER_FIELDS}
        h_init.update(customer=quo.customer_id, number=quo.number, use_signature=bool(quo.signature_data),
                      use_stamp=bool(quo.stamp_data),
                      eur_rate=_plain_dec(quo.eur_rate if quo.eur_rate is not None else co.eur_rate),
                      price_level=quo.price_level or co.default_price_level,
                      price_minus=_plain_dec(quo.price_minus if quo.price_minus is not None else co.default_price_minus),
                      price_up=_plain_dec(quo.price_up if quo.price_up is not None else co.default_price_up),
                      sf_percent=_plain_dec(quo.sf_percent), material_price=_plain_dec(quo.material_price),
                      service_price=_plain_dec(quo.service_price))
        q_lines = list(quo.lines.select_related("product"))
        l_init = sets.initial(q_lines, [_line_initial(l) for l in q_lines])
        if quo.panels:
            from decimal import Decimal
            p_init = [{"name": p.get("name", ""), "material_price": _plain_dec(Decimal(p.get("material_price") or 0)),
                       "service_price": _plain_dec(Decimal(p.get("service_price") or 0))} for p in quo.panels]
            for l, r in zip(q_lines, l_init):
                r["panel"] = l.panel if l.panel is not None and l.panel < len(p_init) else 0
        else:
            p_init = [{"name": "", "material_price": h_init["material_price"], "service_price": h_init["service_price"]}]
    else:
        u = request.user
        h_init = project.defaults(u)
        h_init.update(date=timezone.localdate(), signer_name=u.full_name or u.username,
                      signer_title=h_init.get("signer_title") or u.signature_title, sales_code=u.sales_code,
                      use_signature=bool(u.signature_data), use_stamp=_stamp_allowed(u),
                      eur_rate=_plain_dec(co.eur_rate), price_level=co.default_price_level,
                      price_minus=_plain_dec(co.default_price_minus), price_up=_plain_dec(levels.user_up(u, co)),
                      sf_percent=_plain_dec(h_init["sf_percent"]), token=new_token())
        h_init["number"] = h_init["number_auto"] = _next_preview(u)
        if request.GET.get("customer"):
            h_init["customer"] = request.GET["customer"]
        l_init = [{"section": "material", "uom": "PC", "list_currency": "SGD"},
                  {"section": "service", "uom": "LOT", "list_currency": "SGD", "price_level": "0", "price_factor": "1"}]
        p_init = [{"name": ""}]
        restored = _restore_autosave(request, Quotation.PROJECT, ProjectHeaderForm, h_init)
        if restored is not None:
            from . import autosave
            # draft sebelum v1.10.109 belum punya panel: harga dicetak yang diketik ada di isian header
            p_init = autosave.panels(request.user, h_init["_autosave_id"], restored) or [
                {"name": "", "material_price": h_init.get("material_price", ""),
                 "service_price": h_init.get("service_price", "")}]
            l_init = restored or l_init
    allow_stamp = _stamp_allowed(request.user) or bool(quo and quo.stamp_data and can(request.user, "docs.stamp"))
    header = ProjectHeaderForm(request.POST or None, initial=h_init, editing=bool(quo), allow_stamp=allow_stamp)
    lines = ProjectLineFormSet(request.POST or None, initial=l_init, prefix="lines")
    # Form di browser selalu mengirim formset panel; kiriman tanpa itu = satu kelompok, harga dari header
    with_panels = request.method == "POST" and "panels-TOTAL_FORMS" in request.POST
    panels = ProjectPanelFormSet(request.POST if with_panels else None, initial=p_init, prefix="panels")
    if request.method == "POST":
        if header.is_valid() and lines.is_valid() and (not with_panels or panels.is_valid()):
            h = dict(header.cleaned_data)
            h["customer_name"] = h.get("customer_name") or h["customer"].name
            line_data = sets.group([(i, f.cleaned_data) for i, f in enumerate(lines.forms)
                                    if f.cleaned_data and not f.cleaned_data.get("DELETE")])
            typed = " ".join((h.get("number") or "").split())
            manual = typed if typed and typed != (h.get("number_auto") or "") else None
            try:
                panel_data = None
                if with_panels:
                    panel_data, line_data, single = project.normalize_panels(
                        [(i, f.cleaned_data) for i, f in enumerate(panels.forms)
                         if f.cleaned_data is not None and not f.cleaned_data.get("DELETE")], line_data)
                    if single:
                        h["material_price"], h["service_price"] = single["material_price"], single["service_price"]
                h, line_data = project.prepare(h, line_data, panel_data)
                saved, _ = services.save_quotation(
                    request.user, h, line_data, quotation=quo, sales_code=h.get("sales_code", ""),
                    idempotency_key=parse_token(h.get("token")) if not quo else None, number=manual)
                from sales.contacts import sync_from_quotation
                sync_from_quotation(saved.customer, saved.attn, h.get("new_contacts"))
                from . import autosave
                autosave.finish(request.user, request.POST.get("autosave_id"))
                messages.success(request, f"Penawaran project {saved.number} disimpan.")
                return redirect("project_detail", pk=saved.pk)
            except BusinessError as e:
                header.add_error(None, e.message)
        else:
            messages.error(request, "Periksa kembali isian yang ditandai merah.")
    if not panels.forms:      # kiriman tanpa satu pun form panel: tampilkan lagi satu panel kosong, bukan error 500
        panels = ProjectPanelFormSet(initial=[{"name": ""}], prefix="panels")
    blocks = [{"form": pf, "mat_forms": [], "svc_forms": []} for pf in panels.forms]
    for f in lines.forms:
        idx = str(f["panel"].value() if f["panel"].value() is not None else "")
        n = int(idx) if idx.isascii() and idx.isdigit() else 0
        block = blocks[n] if n < len(blocks) else blocks[0]
        block["svc_forms" if f["section"].value() == "service" else "mat_forms"].append(f)
    return render(request, "quotations/project_form.html", {
        "header": header, "lines": lines, "quo": quo, "co": co, "cust_info": _customer_info(),
        "wh_codes": _warehouse_codes(request.user), "panels": panels, "blocks": blocks,
        "autosave_id": request.POST.get("autosave_id") or h_init.get("_autosave_id", ""),
        "cs": co, "desk_logo": _logo_url(),
        "recent": sales_scope(request.user, Quotation.objects.filter(kind=Quotation.PROJECT)).only("pk", "number", "customer_name")
                  .order_by("-created_at", "-id")[:30],
    })


def _doc_context(q, for_pdf=False, screen=False):
    # barang 1 set: komponen digabung ke baris set (v1.10.56); surat multi-panel mencetak kolom Type → satu kode per baris
    lines = sets.merged(q.lines.all(), sep=sets.PRINT_SEP if q.panels else " + ")
    ctx = {"q": q, "screen": screen, "intro_text": q.intro.replace("{brand}", q.brand),
           "panels": project.panel_view(q, lines),
           "mat_lines": [l for l in lines if l.section != QuotationLine.SERVICE],
           "svc_lines": [l for l in lines if l.section == QuotationLine.SERVICE]}
    ctx.update(letterhead(for_pdf))
    return ctx


@capability_required("sales.view")
def project_detail(request, pk):
    q = get_object_or_404(_projects().select_related("customer", "created_by", "branch", "sale"), pk=pk)
    check_sale_branch(request.user, q)
    ctx = _doc_context(q, screen=True)
    ctx["next_rev"] = services.next_revision(q)[0]
    ctx["attachments"] = q.attachments.defer("data").select_related("uploaded_by")
    ctx["sf_material"] = q.material_cost * (1 + q.sf_percent / 100)
    ctx["sf_service"] = q.service_cost * (1 + q.sf_percent / 100)
    return render(request, "quotations/project_detail.html", ctx)


@capability_required("sales.view")
def project_pdf(request, pk):
    q = get_object_or_404(_projects(), pk=pk)
    check_sale_branch(request.user, q)
    html = render_to_string("quotations/project_document.html", _doc_context(q, for_pdf=True), request=request)
    from weasyprint import HTML
    pdf = HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf()
    name = f"{q.number.replace('/', '-')} - {q.customer_name} - {q.project_title}".replace('"', "")[:150]
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'{"inline" if request.GET.get("inline") else "attachment"}; filename="{name}.pdf"'
    return resp


@capability_required("sales.view")
def project_xlsx(request, pk):
    import io
    q = get_object_or_404(_projects(), pk=pk)
    check_sale_branch(request.user, q)
    buf = io.BytesIO()
    project.calc_workbook(q).save(buf)
    name = f"Kalkulasi {q.number.replace('/', '-')} - {q.project_title}".replace('"', "")[:150]
    resp = HttpResponse(buf.getvalue(),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{name}.xlsx"'
    return resp


@require_POST
@capability_required("sales.manage")
def project_revise(request, pk):
    check_sale_branch(request.user, get_object_or_404(_projects(), pk=pk))
    try:
        q = services.revise(pk, request.user)
    except BusinessError as e:
        messages.error(request, e.message)
        return redirect("project_detail", pk=pk)
    messages.success(request, f"Revisi {q.number} dibuat. Penawaran asal tetap tersimpan. Silakan ubah isi revisinya.")
    return redirect("project_form", pk=q.pk)


@require_POST
@capability_required("sales.manage")
def project_status(request, pk):
    check_sale_branch(request.user, get_object_or_404(_projects(), pk=pk))
    status = request.POST.get("status")
    if status not in dict(Quotation.STATUS_CHOICES):
        messages.error(request, "Status tidak dikenal.")
    else:
        try:
            q = services.set_status(pk, status, request.user)
            messages.success(request, f"Status {q.number}: {q.get_status_display()}.")
        except BusinessError as e:
            messages.error(request, e.message)
    return redirect("project_detail", pk=pk)


@require_POST
@capability_required("sales.manage")
def project_attach_upload(request, pk):
    q = get_object_or_404(_projects(), pk=pk)
    check_sale_branch(request.user, q)
    files = request.FILES.getlist("files")
    if not files:
        messages.error(request, "Pilih file terlebih dahulu.")
    for f in files:
        name = (f.name or "lampiran")[:200]
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext not in ATTACH_EXT:
            messages.error(request, f"{name}: format harus PDF, gambar (JPG/PNG), Excel, atau Word.")
            continue
        if f.size and f.size > ATTACH_MAX:
            messages.error(request, f"{name}: ukuran maksimal 10 MB.")
            continue
        a = QuotationAttachment.objects.create(quotation=q, name=name, size=f.size or 0, data=f.read(),
                                               content_type=ATTACH_TYPES[ext],
                                               uploaded_by=request.user)
        audit.log(request.user, "penawaran.lampiran_unggah", q, data={"file": a.name})
        messages.success(request, f"Lampiran {name} diunggah.")
    return redirect("project_detail", pk=pk)


@capability_required("sales.view")
def project_attach_download(request, pk, att):
    a = get_object_or_404(QuotationAttachment.objects.select_related("quotation"), pk=att, quotation_id=pk)
    check_sale_branch(request.user, a.quotation)
    if not a.data:
        raise Http404("File kosong.")
    ext = _attach_ext(a.name)      # lampiran lama menyimpan tipe kiriman browser → abaikan, pakai ekstensi
    resp = HttpResponse(bytes(a.data), content_type=ATTACH_TYPES.get(ext, "application/octet-stream"))
    how = "inline" if ext in ATTACH_INLINE else "attachment"
    safe = "".join(ch for ch in a.name if ch not in '"\\\r\n')
    resp["Content-Disposition"] = f'{how}; filename="{safe}"'
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@require_POST
@capability_required("sales.manage")
def project_attach_delete(request, pk, att):
    a = get_object_or_404(QuotationAttachment.objects.select_related("quotation"), pk=att, quotation_id=pk)
    check_sale_branch(request.user, a.quotation)
    if not can(request.user, "quotations.delete_any") and a.uploaded_by_id != request.user.pk \
            and a.quotation.created_by_id != request.user.pk:
        messages.error(request, "Hanya pengunggah, pembuat penawaran, Admin, atau Owner yang bisa menghapus lampiran.")
        return redirect("project_detail", pk=pk)
    audit.log(request.user, "penawaran.lampiran_hapus", a.quotation, data={"file": a.name})
    a.delete()
    messages.success(request, f"Lampiran {a.name} dihapus.")
    return redirect("project_detail", pk=pk)
