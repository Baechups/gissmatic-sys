from django.conf import settings
from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import sets
from core.branchscope import check_sale_branch, sales_branch_filter, sales_scope
from core.exceptions import BusinessError
from core.idempotency import new_token, parse_token
from core.letterhead import letterhead
from core.models import CompanySetting, Warehouse
from core.permissions import can, capability_required
from core.utils import paginate, parse_date
from pricing import levels
from sales.models import Customer
from sales.views import _default_warehouse

from . import autosave, services
from .forms import QuotationHeaderForm, QuotationLineFormSet
from .models import DEFAULT_CLOSING, DEFAULT_INTRO, Quotation


def _plain_dec(d):
    """17300.00 → '17300', 1.3000 → '1.3' (isian form lebih rapi)."""
    if d is None:
        return None
    s = format(d, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _check(user, q):
    """Cabang (sales_scope)."""
    check_sale_branch(user, q)


def _defaults(user):
    """Isian awal: ambil dari penawaran terakhir user ini, atau teks baku dari contoh perusahaan."""
    co = CompanySetting.get()
    # Penawaran yang TERAKHIR DISIMPAN user ini (buat/ubah/revisi) → kalimat penutup dll. ikut perubahan terbaru
    last = Quotation.objects.filter(created_by=user).order_by("-updated_at", "-id").first()
    base = {
        "date": timezone.localdate(), "subject": "Quotation", "lamp": "-", "brand": "SIEMENS",
        "intro": DEFAULT_INTRO, "closing": DEFAULT_CLOSING, "city": co.quotation_city,
        "price_term": "Net price, Franco ... and excluding 9% GST",
        "payment_term": "Max. 30 days after delivery.", "payment_note": "Payment by TT, full amount",
        "delivery_term": "Ready (subject to prior sale).",
        "extra_terms": "This quotation covers goods only.", "validity": "3 (three) days.",
        "show_grand_total": True,
        "signer_name": user.full_name or user.username, "signer_title": user.signature_title,
        "sales_code": user.sales_code, "use_signature": bool(user.signature_data),
        "use_stamp": _stamp_allowed(user), "eur_rate": _plain_dec(co.eur_rate), "price_factor": _plain_dec(co.price_factor),
        "price_level": co.default_price_level, "price_minus": _plain_dec(co.default_price_minus),
        "price_up": _plain_dec(levels.user_up(user, co)),
        "shipping_cost": 0,
        # commercial terms (form Quotation Desk)
        "gst_on": "1", "currency": "SGD", "usd_rate": _plain_dec(co.usd_rate), "incoterms": "DAP Singapore",
        "validity_days": 30, "margin_percent": "20", "discount_percent": "",
        "prepared_by": user.full_name or user.username,
    }
    base["payment_term"] = "COD"
    if last and last.margin_percent is not None:      # penawaran gaya baru terakhir user ini → bawaan berikutnya
        base.update({"incoterms": last.incoterms, "validity_days": last.validity_days or 30,
                     "margin_percent": _plain_dec(last.margin_percent), "prepared_by": last.prepared_by or base["prepared_by"]})
    if last:
        for f in ["brand", "intro", "payment_term", "payment_note", "delivery_term", "extra_terms", "validity",
                  "closing", "city", "show_grand_total", "signer_title"]:
            base[f] = getattr(last, f)
        if last.margin_percent is None:
            base["payment_term"] = "COD"
        base["price_term"] = last.price_term.replace(f"Franco {last.location}", "Franco ...") if last.location else last.price_term
    return base


def _stamp_allowed(user):
    return can(user, "docs.stamp") and bool(CompanySetting.get().stamp_data)


def _makers(ids):
    from accounts.models import User
    return User.objects.filter(pk__in=set(i for i in ids if i)).order_by("full_name", "username")


def _next_preview(user):
    return services.format_number(services.peek_seq(), timezone.localdate(), user.sales_code)


TERM_FIELDS = ["location", "price_term", "payment_term", "payment_note", "delivery_term", "extra_terms", "validity"]
STANDARD_TERMS = {"location": "", "price_term": "Net price, Franco ... and excluding 9% GST",
                  "payment_term": "Max. 30 days after delivery.", "payment_note": "Payment by TT, full amount",
                  "delivery_term": "Ready (subject to prior sale).",
                  "extra_terms": "This quotation covers goods only.", "validity": "3 (three) days."}


def _customer_info():
    """Data pelanggan untuk form penawaran + 'ingatan' syarat dari penawaran terakhir PT itu
    dan termin pembayaran (hari) dari data pelanggan / default perusahaan."""
    co = CompanySetting.get()
    standard = STANDARD_TERMS
    # penawaran yang TERAKHIR DISIMPAN (buat/ubah) untuk tiap PT → perubahan syarat saat edit ikut teringat
    last = {r["customer_id"]: r for r in Quotation.objects
            .order_by("customer_id", "-updated_at", "-id")
            .distinct("customer_id").values("customer_id", *TERM_FIELDS)}
    out = {}
    for c in Customer.objects.filter(is_active=True).prefetch_related("contacts"):
        info = {"name": c.letter_name or c.name, "phone": "" if c.phone == "-" else c.phone, "email": c.email,
                "attn": c.contact_person, "city": c.city, "address": "" if c.address == "-" else c.address,
                "overseas": c.market == Customer.OVERSEAS,
                "contacts": [{"name": k.name, "position": k.position, "phone": k.phone, "email": k.email}
                             for k in c.contacts.all()],
                "days": c.payment_terms_days or co.payment_terms_days}
        # PT yang pernah ditawari → syarat penawaran terakhirnya; PT baru → syarat standar + kota dari data pelanggan
        info["terms"] = {f: last[c.pk][f] or "" for f in TERM_FIELDS} if c.pk in last else dict(standard)
        if not info["terms"].get("location"):
            info["terms"]["location"] = c.city
        info["known"] = c.pk in last
        out[str(c.pk)] = info
    return out


def _warehouse_codes(user=None):
    """{id: {code: kode cabang, label: kode cabang}}."""
    qs = Warehouse.objects.select_related("branch").filter(is_active=True)
    return {str(w.pk): {"code": w.branch.code, "label": w.branch.code} for w in qs}


@capability_required("sales.view")
def quotation_list(request):
    qs = Quotation.objects.filter(kind=Quotation.ITEM).select_related("customer", "sale", "created_by", "branch")
    qs, bctx = sales_branch_filter(request, qs)
    q = request.GET.get("q", "").strip()
    maker = request.GET.get("maker", "")
    if maker:
        qs = qs.filter(created_by_id=maker)
    status = request.GET.get("status", "")
    dfrom, dto = parse_date(request.GET.get("date_from")), parse_date(request.GET.get("date_to"))
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(customer_name__icontains=q) | Q(attn__icontains=q)
                       | Q(lines__type_code__icontains=q)).distinct()
    if status:
        qs = qs.filter(status=status)
    if dfrom:
        qs = qs.filter(date__gte=dfrom)
    if dto:
        qs = qs.filter(date__lte=dto)
    from . import followup
    fu = request.GET.get("followup", "")
    if fu:
        qs = qs.filter(pk__in=[x.pk for x in followup.due(request.user, Quotation.ITEM, mine=False)])
    fmt = request.GET.get("export")
    if fmt in ("xlsx", "pdf"):
        from . import export
        from accounts.models import User
        mk = User.objects.filter(pk=maker).first() if maker.isdigit() else None
        br = next((b for b in bctx["branches"] if str(b.pk) == bctx.get("branch")), None)
        data = export.build(request, qs.select_related("sale"), "Laporan Penawaran", [
            ("Cari", q), ("Status", dict(Quotation.STATUS_CHOICES).get(status, "")),
            ("Cabang", br.name if br else ("Belum ada cabang" if bctx.get("branch") == "none" else "")),
            ("Dibuat oleh", (mk.get_full_name() or mk.username) if mk else ""),
            ("Follow up", "perlu follow up" if fu else "")])
        stamp = timezone.localtime().strftime("%Y%m%d-%H%M")
        return export.response(fmt, data, f"penawaran-{stamp}")
    page = paginate(request, qs)
    followup.annotate(page.object_list)
    from django.db.models import Max, Sum as _Sum

    from inventory import booking
    bk = {r["quotation_id"]: r for r in booking.active().filter(quotation__in=page.object_list)
          .values("quotation_id").annotate(q=_Sum("qty"), until=Max("valid_until"))}
    for x in page.object_list:
        x.booking = bk.get(x.pk)
    from .models import QuotationAutosave
    return render(request, "quotations/list.html", {
        "autosaves": _autosaves(request.user)[:10],
        "page": page, "q": q, "status": status, "statuses": Quotation.STATUS_CHOICES, "followup": fu,
        "maker": maker, "makers": _makers(sales_scope(request.user, Quotation.objects.filter(kind=Quotation.ITEM))
                                       .values_list("created_by", flat=True)),
        "date_from": request.GET.get("date_from", ""), "date_to": request.GET.get("date_to", ""), **bctx,
        "can_delete": can(request.user, "sales.manage"), "delete_any": can(request.user, "quotations.delete_any")})


def _autosaves(user):
    from .models import QuotationAutosave
    return QuotationAutosave.objects.filter(user=user, kind=Quotation.ITEM)


@capability_required("sales.manage")
def quotation_form(request, pk=None):
    quo = get_object_or_404(Quotation, pk=pk) if pk else None
    if quo:
        _check(request.user, quo)
    if quo and quo.is_project:
        return redirect("project_form", pk=quo.pk)
    if quo and quo.sale_id:
        messages.error(request, "Penawaran ini sudah dijadikan penjualan. Gunakan 'Revisi' untuk membuat versi baru.")
        return redirect("quotation_detail", pk=quo.pk)
    if quo:
        h_init = {f: getattr(quo, f) for f in services.HEADER_FIELDS}
        h_init["customer"] = quo.customer_id
        h_init["use_signature"] = bool(quo.signature_data)
        h_init["number"] = quo.number
        h_init["use_stamp"] = bool(quo.stamp_data)
        co = CompanySetting.get()
        h_init["eur_rate"] = _plain_dec(h_init["eur_rate"] if h_init.get("eur_rate") is not None else co.eur_rate)
        h_init["shipping_cost"] = _plain_dec(h_init.get("shipping_cost") or 0)
        if h_init.get("price_factor") is None:
            h_init["price_factor"] = co.price_factor
        h_init["price_factor"] = _plain_dec(h_init["price_factor"])
        if not h_init.get("price_level"):  # None / 0 (dulu "Manual") → level default
            h_init["price_level"] = co.default_price_level
        h_init["price_minus"] = _plain_dec(h_init.get("price_minus") if h_init.get("price_minus") is not None
                                           else co.default_price_minus)
        h_init["price_up"] = _plain_dec(h_init.get("price_up") if h_init.get("price_up") is not None else co.default_price_up)
        h_init["gst_on"] = "1" if quo.gst_on else "0"
        h_init["usd_rate"] = _plain_dec(quo.usd_rate if quo.usd_rate is not None else co.usd_rate)
        h_init["margin_percent"] = _plain_dec(quo.margin_percent) if quo.margin_percent is not None else ""
        h_init["discount_percent"] = _plain_dec(quo.discount_percent) if quo.discount_percent else ""
        h_init["validity_days"] = quo.validity_days or ""
        q_lines = list(quo.lines.select_related("product"))
        l_init = [{"product": l.product.sku if l.product else "", "type_code": l.type_code,
                   "description": l.description, "qty": l.qty, "uom": l.uom, "unit_price": l.unit_price,
                   "stock_note": l.stock_note, "list_price": l.list_price, "list_currency": l.list_currency,
                   "price_factor": _plain_dec(l.price_factor),
                   "price_level": l.price_level if l.price_level else "",
                   "price_minus": _plain_dec(l.price_minus) if l.price_minus is not None else "",
                   "price_up": _plain_dec(l.price_up) if l.price_up is not None else "",
                   "ship_per_unit": _plain_dec(l.ship_per_unit) if l.ship_per_unit else ""}
                  for l in q_lines]
        sets.initial(q_lines, l_init)
    else:
        h_init = _defaults(request.user)
        h_init["token"] = new_token()
        h_init["number"] = h_init["number_auto"] = _next_preview(request.user)
        if request.GET.get("customer"):
            h_init["customer"] = request.GET["customer"]
        l_init = [{"uom": "PC"}]
        restored = _restore_autosave(request, Quotation.ITEM, QuotationHeaderForm, h_init)
        if restored is not None:
            l_init = restored or l_init
    allow_stamp = _stamp_allowed(request.user) or bool(quo and quo.stamp_data and can(request.user, "docs.stamp"))
    header = QuotationHeaderForm(request.POST or None, initial=h_init, editing=bool(quo), allow_stamp=allow_stamp)
    lines = QuotationLineFormSet(request.POST or None, initial=l_init, prefix="lines")
    if request.method == "POST":
        if header.is_valid() and lines.is_valid():
            h = dict(header.cleaned_data)
            if not h.get("customer_name"):
                h["customer_name"] = h["customer"].name
            for f in LETTER_FIELDS if request.POST.get("desk") else ():   # form baru tanpa isian surat lama → nilai tersimpan / bawaan
                if f not in request.POST:
                    h[f] = h_init.get(f) if h_init.get(f) is not None else ""
            if request.POST.get("desk") and "validity_days" in h:
                h["validity"] = f"{h['validity_days']} days"
            line_data = sets.group([(i, f.cleaned_data) for i, f in enumerate(lines.forms)
                                    if f.cleaned_data and not f.cleaned_data.get("DELETE")])
            typed = " ".join((h.get("number") or "").split())
            manual = typed if typed and typed != (h.get("number_auto") or "") else None   # sama dgn usulan = otomatis
            try:
                saved, created = services.save_quotation(
                    request.user, h, line_data, quotation=quo, sales_code=h.get("sales_code", ""),
                    idempotency_key=parse_token(h.get("token")) if not quo else None, number=manual)
                from sales.contacts import sync_from_quotation
                sync_from_quotation(saved.customer, saved.attn, h.get("new_contacts"))
                autosave.finish(request.user, request.POST.get("autosave_id"))
                messages.success(request, f"Penawaran {saved.number} disimpan.")
                return redirect("quotation_detail", pk=saved.pk)
            except BusinessError as e:
                header.add_error(None, e.message)
        else:
            messages.error(request, "Periksa kembali isian yang ditandai merah.")
    return render(request, "quotations/form.html", {
        "header": header, "lines": lines, "quo": quo, "wh_codes": _warehouse_codes(request.user),
        "cust_info": _customer_info(),
        "cs": CompanySetting.get(), "pay_terms": PAY_TERMS, "incoterms": INCOTERMS,
        "desk_logo": _logo_url(), "drafts": list(_autosaves(request.user)[:20]),
        "recent": list(sales_scope(request.user, Quotation.objects.filter(kind=Quotation.ITEM))
                      .order_by("-updated_at", "-id").only("pk", "number", "customer_name")[:30]),
        "can_save_rates": can(request.user, "pricelist.manage"),
        "next_preview": None if quo else _next_preview(request.user),
        "autosave_id": request.POST.get("autosave_id") or h_init.get("_autosave_id", ""),
    })


def _logo_url():
    co = CompanySetting.get()
    return co.logo.url if co.logo and co.logo.name else ""


PAY_TERMS = ["COD", "7 Days", "14 Days", "30 Days", "45 Days", "60 Days", "90 Days", "Advance Payment",
             "50% Advance, 50% Before Delivery"]
INCOTERMS = ["DAP Singapore", "EXW Singapore", "FCA Singapore", "CIF", "CIP", "DDP", "FOB"]
LETTER_FIELDS = ["subject", "brand", "intro", "city", "signer_name", "signer_title", "lamp", "price_term",
                 "payment_note", "delivery_term", "extra_terms", "closing", "show_grand_total", "location"]


@require_POST
@capability_required("pricelist.manage")
def save_rates(request):
    """Tombol "Save as defaults" di form penawaran: kurs bawaan EUR → SGD dan EUR → USD."""
    from decimal import Decimal, InvalidOperation
    from django.http import JsonResponse
    from core import audit
    co = CompanySetting.get()
    try:
        eur = Decimal(request.POST.get("eur_rate") or "0").quantize(Decimal("0.0001"))
        usd = Decimal(request.POST.get("usd_rate") or "0").quantize(Decimal("0.0001"))
    except InvalidOperation:
        eur = usd = Decimal(0)
    if eur <= 0 or usd <= 0:
        return JsonResponse({"ok": False, "error": "Kurs harus lebih dari 0."}, status=400)
    old = (co.eur_rate, co.usd_rate)
    co.eur_rate, co.usd_rate = eur, usd
    co.eur_rate_updated_at, co.eur_rate_updated_by = timezone.now(), request.user
    co.save(update_fields=["eur_rate", "usd_rate", "eur_rate_updated_at", "eur_rate_updated_by"])
    audit.log(request.user, "pengaturan.kurs_eur", co, data={"sebelum": [str(x) for x in old], "sesudah": [str(eur), str(usd)]})
    return JsonResponse({"ok": True})


def _restore_autosave(request, kind, form_class, h_init):
    """?autosave=<id> → isi h_init dari draft otomatis milik user; kembalikan initial baris (None = tidak ada)."""
    from .models import QuotationAutosave
    pk = request.GET.get("autosave", "")
    obj = QuotationAutosave.objects.filter(pk=pk, user=request.user, kind=kind).first() if pk.isdigit() else None
    if not obj:
        return None
    h, lines = autosave.initial(obj, form_class)
    h_init.update(h)
    h_init["_autosave_id"] = obj.pk
    return lines


@require_POST
@capability_required("sales.manage")
def autosave_save(request):
    """Simpan diam-diam isian form penawaran baru (dipanggil oleh static/js/autosave.js)."""
    from django.http import JsonResponse
    kind = request.POST.get("kind")
    if kind not in (Quotation.ITEM, Quotation.PROJECT):
        return JsonResponse({"id": None}, status=400)
    obj = autosave.save(request.user, kind, request.POST, request.POST.get("autosave_id"))
    if not obj:
        return JsonResponse({"id": None})
    return JsonResponse({"id": obj.pk, "saved_at": timezone.localtime(obj.updated_at).strftime("%H:%M")})


@require_POST
@capability_required("sales.manage")
def autosave_discard(request, pk):
    from core.utils import safe_next
    autosave.finish(request.user, str(pk))
    messages.info(request, "Draft otomatis dibuang.")
    return redirect(safe_next(request.POST.get("next"), "/penawaran/"))


def doc_terms(q):
    """Butir TERMS & CONDITIONS di cetakan: catatan penawaran, lalu syarat baku (penawaran gaya baru) atau
    syarat yang diketik di penawaran lama."""
    co = CompanySetting.get()
    if q.margin_percent is None and (q.extra_terms_list or q.payment_note or q.delivery_term):
        old = ([q.payment_note] if q.payment_note else []) + q.extra_terms_list
        return q.remarks_list + old
    return q.remarks_list + [
        f"Warranty: {co.warranty_months} months from date of delivery.",
        "No cancellation is accepted after order confirmation.",
        f"Prices are based on current {q.brand or 'manufacturer'} list prices and are subject to change should "
        f"{q.brand or 'the manufacturer'} adjust its list prices before order confirmation.",
        f"Country of Origin is subject to change depending on the {q.brand or 'manufacturer'} factory from which "
        "the item is delivered.",
    ]


def _doc_context(q, for_pdf=False, screen=False):
    from .docprice import document_lines
    lines, doc_total = document_lines(q)   # ongkir dimasukkan ke harga barang (tidak tampil ke pelanggan)
    ctx = {"q": q, "lines": lines, "doc_total": doc_total, "screen": screen,
           "intro_text": q.intro.replace("{brand}", q.brand), "doc_terms": doc_terms(q)}
    ctx.update(letterhead(for_pdf))
    return ctx


@capability_required("sales.view")
def quotation_detail(request, pk):
    q = get_object_or_404(Quotation.objects.select_related("customer", "sale", "created_by"), pk=pk)
    _check(request.user, q)
    if q.is_project:
        return redirect("project_detail", pk=q.pk)
    ctx = _doc_context(q, screen=True)
    ctx["ship_lines"] = [l for l in q.lines.all() if l.ship_per_unit]
    ctx["next_rev"] = services.next_revision(q)[0]
    ctx["warehouses"] = Warehouse.objects.filter(is_active=True)
    ctx["default_wh"] = _default_warehouse(request.user)
    from inventory import booking
    ctx["booked_n"] = booking.active().filter(quotation=q).count()
    return render(request, "quotations/detail.html", ctx)


def _booking_warehouses(user):
    from core.branchscope import sales_locked
    qs = Warehouse.objects.filter(is_active=True).select_related("branch").order_by("code")
    return qs.filter(branch_id=user.branch_id) if sales_locked(user) else qs


@capability_required("sales.manage")
def quotation_booking(request, pk):
    """Booking stok untuk penawaran: cadangkan qty di satu gudang (stok fisik tidak berubah)."""
    import datetime as dt

    from inventory import booking

    from . import followup
    q = get_object_or_404(Quotation.objects.select_related("customer", "sale", "created_by", "branch"), pk=pk)
    _check(request.user, q)
    whs = list(_booking_warehouses(request.user))
    current = list(booking.for_quotation(q))
    wh = next((w for w in whs if str(w.pk) == (request.POST.get("warehouse") or request.GET.get("gudang") or "")), None)
    wh = wh or (current[0].warehouse if current and current[0].warehouse in whs else None) \
        or next((w for w in whs if w.branch_id == q.branch_id), None) or (whs[0] if whs else None)
    until = followup.valid_until(q) or (timezone.localdate() + dt.timedelta(days=7))
    if current:
        until = current[0].valid_until
    if request.method == "POST" and wh is not None:
        from decimal import Decimal, InvalidOperation
        valid = parse_date(request.POST.get("valid_until")) or until
        qtys = {}
        for k, v in request.POST.items():
            if k.startswith("qty-") and k[4:].isdigit():
                try:
                    qtys[int(k[4:])] = Decimal((v or "0").replace(",", ".") or "0")
                except InvalidOperation:
                    messages.error(request, f"Qty tidak valid: {v}")
                    return redirect("quotation_booking", pk=q.pk)
        try:
            made = booking.book(request.user, q, wh, qtys, valid)
            messages.success(request, f"Booking disimpan di {wh.name}: {len(made)} barang, berlaku s/d {valid:%d-%m-%Y}."
                             if made else "Tidak ada barang yang dibooking.")
            return redirect("quotation_booking", pk=q.pk)
        except BusinessError as e:
            messages.error(request, e.message)
    rows = booking.plan(q, wh) if wh else []
    return render(request, "quotations/booking.html", {
        "q": q, "rows": rows, "wh": wh, "warehouses": whs, "current": current, "valid_until": until,
        "free_lines": [l for l in q.lines.all() if not l.product_id or not l.product.track_stock]})


@require_POST
@capability_required("sales.manage")
def quotation_booking_release(request, pk):
    from inventory import booking
    q = get_object_or_404(Quotation, pk=pk)
    _check(request.user, q)
    if q.sale_id:
        booking.release_sale(q.sale, "Dilepas manual")
    booking.release_quotation(q, request.user, "Dilepas manual")
    messages.success(request, "Booking dilepas — stok kembali tersedia untuk sales lain.")
    return redirect("quotation_booking", pk=q.pk)


@capability_required("sales.view")
def quotation_pdf(request, pk):
    q = get_object_or_404(Quotation, pk=pk)
    _check(request.user, q)
    if q.is_project:
        return redirect("project_pdf", pk=q.pk)
    html = render_to_string("quotations/document.html", _doc_context(q, for_pdf=True), request=request)
    from weasyprint import HTML
    pdf = HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf()
    safe = q.number.replace("/", "-")
    name = f"{safe} - {q.customer_name}".replace('"', "")[:120]
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'{"inline" if request.GET.get("inline") else "attachment"}; filename="{name}.pdf"'
    return resp


@capability_required("sales.view")
def quotation_xlsx(request, pk):
    """Excel kalkulasi internal penawaran komponen (v1.10.86) — harga dasar, level, FP, @Price; untuk nego."""
    import io

    from . import calc_excel
    q = get_object_or_404(Quotation, pk=pk)
    _check(request.user, q)
    if q.is_project:
        return redirect("project_xlsx", pk=q.pk)
    buf = io.BytesIO()
    calc_excel.workbook(q).save(buf)
    name = f"Kalkulasi {q.number.replace('/', '-')} - {q.customer_name}".replace('"', "")[:150]
    resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{name}.xlsx"'
    return resp


@require_POST
@capability_required("sales.manage")
def quotation_bulk_delete(request):
    ids = [int(x) for x in request.POST.getlist("ids") if x.isdigit()]
    from core.utils import safe_next
    back = safe_next(request.POST.get("next"), "/penawaran/")
    if not ids:
        messages.error(request, "Belum ada penawaran yang dicentang.")
        return redirect(back)
    mine = set(sales_scope(request.user, Quotation.objects.filter(pk__in=ids)).values_list("pk", flat=True))
    other = len(set(ids) - mine)
    ids = [i for i in ids if i in mine]
    if other:
        messages.warning(request, f"{other} penawaran cabang lain tidak dihapus.")
    n, skipped = services.delete_quotations(ids, request.user)
    if n:
        messages.success(request, f"{n} penawaran dihapus.")
    for s in skipped[:10]:
        messages.warning(request, "Tidak dihapus — " + s)
    return redirect(back)


@require_POST
@capability_required("sales.manage")
def quotation_status(request, pk):
    _check(request.user, get_object_or_404(Quotation, pk=pk))
    status = request.POST.get("status")
    if status not in dict(Quotation.STATUS_CHOICES):
        messages.error(request, "Status tidak dikenal.")
    else:
        try:
            q = services.set_status(pk, status, request.user)
            messages.success(request, f"Status {q.number}: {q.get_status_display()}.")
        except BusinessError as e:
            messages.error(request, e.message)
    return redirect("quotation_detail", pk=pk)


@require_POST
@capability_required("sales.manage")
def quotation_convert(request, pk):
    _check(request.user, get_object_or_404(Quotation, pk=pk))
    wh = get_object_or_404(Warehouse, pk=request.POST.get("warehouse"))
    try:
        sale, skipped, created = services.convert_to_sale(pk, request.user, wh)
        if created:
            msg = f"Draft penjualan {sale.number} dibuat dari penawaran. Periksa lalu konfirmasi."
            if skipped:
                msg += f" {len(skipped)} baris tidak disalin karena barangnya belum ada di katalog: {', '.join(skipped)}."
                messages.warning(request, msg)
            else:
                messages.success(request, msg)
        else:
            messages.info(request, f"Penawaran ini sudah menjadi penjualan {sale.number}.")
        return redirect("sale_detail", pk=sale.pk)
    except BusinessError as e:
        messages.error(request, e.message)
        return redirect("quotation_detail", pk=pk)


@require_POST
@capability_required("sales.manage")
def quotation_revise(request, pk):
    _check(request.user, get_object_or_404(Quotation, pk=pk))
    try:
        q = services.revise(pk, request.user)
    except BusinessError as e:
        messages.error(request, e.message)
        return redirect("quotation_detail", pk=pk)
    messages.success(request, f"Revisi {q.number} dibuat. Penawaran asal tetap tersimpan. Silakan ubah isi revisinya.")
    return redirect("project_form" if q.is_project else "quotation_form", pk=q.pk)


@capability_required("sales.view")
def quotation_recap(request):
    """Rekap Penawaran (v1.10.103): barang yang ditawarkan dalam satu rentang tanggal, per barang & per penawaran.
    Batas cabang sama dengan daftar penawaran."""
    import datetime as dt

    from . import recap
    today = timezone.localdate()
    first_prev = (today.replace(day=1) - dt.timedelta(days=1)).replace(day=1)      # bawaan: awal bulan lalu s/d hari ini
    dfrom = parse_date(request.GET.get("date_from"), first_prev)
    dto = parse_date(request.GET.get("date_to"), today)
    if dfrom > dto:
        dfrom, dto = dto, dfrom
    status = request.GET.get("status", "")
    if status not in dict(recap.GROUPS):
        status = ""
    q = request.GET.get("q", "").strip()
    tab = "items" if request.GET.get("tab") == "items" else "customers"       # v1.10.104: bawaan per pelanggan
    only = " ".join(request.GET.get("type", "").split())
    in_range = Quotation.objects.filter(date__gte=dfrom, date__lte=dto)
    visible, bctx = sales_branch_filter(request, in_range)
    data = recap.build(in_range, status=status, q=q, visible=visible, type_code=only)
    if request.GET.get("export") == "xlsx":
        br = next((b for b in bctx["branches"] if str(b.pk) == bctx.get("branch")), None)
        content = recap.to_xlsx(data, f"{dfrom:%d-%m-%Y} s/d {dto:%d-%m-%Y}", [
            ("Status", recap.LABEL.get(status, "")), ("Cari", q), ("Type", only),
            ("Cabang", br.name if br else ("Belum ada cabang" if bctx.get("branch") == "none" else ""))],
            request.user.get_full_name() or request.user.username)
        resp = HttpResponse(content, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        resp["Content-Disposition"] = f'attachment; filename="rekap-penawaran-{dfrom:%Y%m%d}-{dto:%Y%m%d}.xlsx"'
        return resp
    page = paginate(request, data["items"], per_page=50) if tab == "items" else paginate(request, data["customers"])
    return render(request, "quotations/recap.html", {
        "page": page, "tab": tab, "date_from": dfrom, "date_to": dto, "status": status, "groups": recap.GROUPS, "q": q, "only": only,
        "n_quotes": data["n_quotes"], "n_items": len(data["items"]), "n_customers": len(data["customers"]), "totals": data["totals"], **bctx})
