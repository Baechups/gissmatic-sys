from decimal import Decimal

from django import forms
from django.contrib import messages
from django.db.models import DecimalField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.branchscope import check_sale_branch, sales_scope
from core.exceptions import BusinessError
from core.forms import DateInput, StyledForm
from core.idempotency import new_token, parse_token
from core.letterhead import letterhead
from core.models import CompanySetting, Warehouse
from core.permissions import can, capability_required
from core.utils import paginate
from inventory.models import StockLevel
from sales.models import Sale

from . import services
from .models import Delivery, DeliveryLine, SerialNumber

ZERO = Decimal("0")


MAX_DAYS_AHEAD = 7


class DeliveryHeaderForm(StyledForm):
    token = forms.CharField(widget=forms.HiddenInput, required=False)
    number = forms.CharField(label="No. surat jalan", max_length=30, required=False,
                             help_text="Otomatis GIS(tahun).(bulan)(cabang)-000XXX, urut sendiri per cabang tiap bulan. "
                                       "Boleh diganti; nomor pesanan tidak ikut berubah.")
    date = forms.DateField(label="Tanggal kirim", widget=DateInput())
    warehouse = forms.ModelChoiceField(label="Gudang asal", queryset=Warehouse.objects.filter(is_active=True))
    ship_to_name = forms.CharField(label="Kepada", max_length=200)
    attn = forms.CharField(label="Attn / penerima", max_length=100, required=False)
    phone = forms.CharField(label="Telp", max_length=60, required=False)
    ship_to_address = forms.CharField(label="Alamat kirim", required=False, widget=forms.Textarea(attrs={"rows": 3}))
    customer_po = forms.CharField(label="No. PO customer", max_length=60, required=False)
    vehicle = forms.CharField(label="Kendaraan / ekspedisi", max_length=100, required=False)
    notes = forms.CharField(label="Catatan", required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def clean_date(self):
        d = self.cleaned_data["date"]
        # Boleh untuk pengiriman terjadwal sampai 7 hari ke depan (lebih dari itu kemungkinan salah ketik)
        import datetime as _dt
        if d > timezone.localdate() + _dt.timedelta(days=MAX_DAYS_AHEAD):
            raise forms.ValidationError(f"Tanggal kirim paling lambat {MAX_DAYS_AHEAD} hari ke depan.")
        return d


def _delivered_subquery():
    return Coalesce(Subquery(
        DeliveryLine.objects.filter(sale_line__sale=OuterRef("pk"), delivery__is_void=False)
        .values("sale_line__sale").annotate(s=Sum("qty")).values("s")[:1]),
        Value(ZERO), output_field=DecimalField(max_digits=14, decimal_places=2))


def _ordered_subquery():
    from sales.models import SaleLine
    # jasa Transaksi Project tidak dikirim dengan SJ (v1.10.19) → tidak dihitung di "Belum dikirim"
    return Coalesce(Subquery(SaleLine.objects.filter(sale=OuterRef("pk"))
                             .exclude(sale__kind=Sale.PROJECT, section=SaleLine.SERVICE).values("sale")
                             .annotate(s=Sum("qty")).values("s")[:1]),
                    Value(ZERO), output_field=DecimalField(max_digits=14, decimal_places=2))


def _visible_sale_ids(user):
    """Pesanan yang boleh dilihat user: cabangnya (seperti 'Belum dikirim')."""
    qs = sales_scope(user, Sale.objects.filter(status=Sale.CONFIRMED))
    return set(qs.values_list("pk", flat=True))


def _filter_lines(lines, f, today):
    import datetime as dt
    out = []
    for l in lines:
        if f["kedatangan"] and l.arrival != f["kedatangan"]:
            continue
        if f["kirim"] and l.shipping != f["kirim"]:
            continue
        if f["deadline"] == "lewat" and not (l.deadline and l.deadline < today):
            continue
        if f["deadline"] == "7" and not (l.deadline and l.deadline <= today + dt.timedelta(days=7)):
            continue
        if f["deadline"] == "kosong" and l.deadline:
            continue
        if f["grup"] and str(l.product.category_id or "") != f["grup"]:
            continue
        out.append(l)
    return out


def _po_indent(request, sale_ids):
    """Tab PO Indent (v1.10.34): satu baris per barang, dikelompokkan per PO customer; riwayat & Excel."""
    from inventory.models import Category

    from . import indent
    today = timezone.localdate()
    q = request.GET.get("q", "").strip()
    f = {k: request.GET.get(k, "").strip() for k in ("kedatangan", "kirim", "metode", "deadline", "grup", "siap")}
    history = bool(request.GET.get("riwayat"))
    if history:
        groups = {}
        for l in indent.history(sale_ids):
            groups.setdefault(l.sale_id, indent.Group(l.sale)).lines.append(l)
        groups = list(groups.values())
        total = None
    else:
        groups = indent.board(sale_ids)
        total = sum(len(g.lines) for g in groups)          # angka di tab (sebelum pencarian/filter)
    if q:
        ql = q.lower()
        groups = [g for g in groups if ql in (g.sale.customer_name or "").lower() or ql in (g.sale.customer_po or "").lower()
                  or ql in g.sale.number.lower()]
    if f["metode"]:
        groups = [g for g in groups if g.sale.delivery_method == f["metode"]]
    if not history:
        for g in groups:
            g.all_lines = g.lines
            g.lines = _filter_lines(g.lines, f, today)
        groups = [g for g in groups if g.lines]
        if f["siap"]:
            groups = [g for g in groups if g.can_ship]
    elif f["grup"]:
        for g in groups:
            g.lines = [l for l in g.lines if str(l.product.category_id or "") == f["grup"]]
        groups = [g for g in groups if g.lines]
    if not history:
        from sales.models import SaleLine
        done = {}
        for sl in (SaleLine.objects.filter(sale_id__in=[g.sale.pk for g in groups], product__track_stock=True)
                   .annotate(s=Coalesce(Sum("delivery_lines__qty", filter=Q(delivery_lines__delivery__is_void=False)), ZERO))):
            if sl.s >= sl.qty:
                done[sl.sale_id] = done.get(sl.sale_id, 0) + 1
        for g in groups:
            g.sent_ready = done.get(g.sale.pk, 0)
    groups.sort(key=lambda g: (g.sale.date, g.sale.pk), reverse=history)
    rows = [(g, l) for g in groups for l in g.lines]
    if request.GET.get("export"):
        from core.export import export_table
        headers = ["Customer", "Tgl PO customer", "No. PO customer", "No. pesanan", "Tipe barang", "Nama barang", "Qty",
                   "Satuan", "Harga satuan", "Subtotal", "Deadline", "Prioritas", "Grup barang", "Tgl draft indent", "No. PO KJ",
                   "Status barang", "Status kedatangan", "Qty sudah datang", "Qty sudah dikirim", "Qty sisa",
                   "Metode pengiriman", "Status pengiriman"]
        data = [[g.sale.customer_name, g.sale.customer_po_date or g.sale.date, g.sale.customer_po, g.sale.number,
                 l.product_sku, l.product_name, l.qty, l.unit, l.unit_price, l.subtotal, l.deadline,
                 "" if getattr(l, "taken", False) else (l.indent_priority or ""),
                 l.product.category.name if l.product.category else "", l.draft_date, l.kj_number,
                 l.get_supply_display() if l.supply else ("Indent" if l.eff_supply == "indent" else "Ready stock"),
                 l.arrival_label, l.arrived if l.arrived is not None else "", l.sent, l.rem,
                 g.sale.get_delivery_method_display(), l.ship_label] for g, l in rows]
        return export_table("po-indent" + ("-riwayat" if history else ""), headers, data, request.GET.get("export"),
                            "PO Indent")
    shortage = {}
    if not history:
        for g in groups:
            for l in getattr(g, "all_lines", g.lines):
                w = l.rem - l.avail
                if w > 0:
                    s = shortage.setdefault((l.product_id, l.sale.warehouse_id), {
                        "sku": l.product_sku, "name": l.product_name, "unit": l.unit, "warehouse": l.sale.warehouse,
                        "stock": l.stock, "waiting": ZERO, "sales": []})
                    s["waiting"] += w
                    if g.sale.number not in s["sales"]:
                        s["sales"].append(g.sale.number)
    params = request.GET.copy()
    params.pop("export", None)
    from sales.models import Sale as S
    return {"groups": groups, "history": history, "indent_count": total if total is not None else _indent_count(sale_ids), "f": f, "today": today, "q": q,
            "filtered": bool(q or any(f.values())), "export_qs": params.urlencode(),
            "ready_groups": sum(1 for g in groups if not history and g.can_ship),
            "late_count": sum(1 for _, l in rows if not history and l.deadline and l.deadline < today),
            "arrival_choices": [(k, v) for k, v in indent.ARRIVAL_LABELS.items()],
            "ship_choices": [(indent.SHIP_NONE, indent.SHIP_LABELS[indent.SHIP_NONE]),
                             (indent.SHIP_PART, indent.SHIP_LABELS[indent.SHIP_PART])],
            "method_choices": S.DELIVERY_METHOD_CHOICES,
            "categories": Category.objects.filter(pk__in={l.product.category_id for _, l in rows} | (
                {int(f["grup"])} if f["grup"].isdigit() else set())).order_by("name"),
            "shortage": sorted(shortage.values(), key=lambda s: (-s["waiting"], s["sku"])),
            "can_edit": can(request.user, "sales.manage") or can(request.user, "purchase.manage")}


def _indent_count(sale_ids):
    from . import indent
    return sum(len(g.lines) for g in indent.board(sale_ids))


@capability_required("delivery.manage")
def delivery_list(request):
    tab = request.GET.get("tab", "pending")
    q = request.GET.get("q", "").strip()
    sale_ids = _visible_sale_ids(request.user)
    if tab == "indent":
        ctx = _po_indent(request, sale_ids)
        if not isinstance(ctx, dict):
            return ctx                                       # unduhan Excel
        ctx["tab"] = tab
        return render(request, "delivery/list.html", ctx)
    indent_count = _indent_count(sale_ids)
    if tab == "pending":
        qs = (sales_scope(request.user, Sale.objects.filter(status=Sale.CONFIRMED)).annotate(ordered=_ordered_subquery(), sent=_delivered_subquery())
              .select_related("warehouse"))
        from django.db.models import F
        qs = qs.filter(sent__lt=F("ordered"), service_only=False).order_by("date", "id")   # jasa: tanpa SJ
        if q:
            qs = qs.filter(Q(number__icontains=q) | Q(customer_name__icontains=q) | Q(customer_po__icontains=q)
                           | Q(lines__product_sku__icontains=q)).distinct()
        return render(request, "delivery/list.html", {"tab": tab, "q": q, "page": paginate(request, qs),
                                                      "indent_count": indent_count})
    qs = sales_scope(request.user, Delivery.objects.select_related("sale", "warehouse"), "sale__branch")
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(ship_to_name__icontains=q) | Q(sale__number__icontains=q)
                       | Q(customer_po__icontains=q) | Q(lines__serial_numbers__icontains=q)
                       | Q(lines__product_sku__icontains=q)).distinct()
    return render(request, "delivery/list.html", {"tab": tab, "q": q, "page": paginate(request, qs),
                                                  "indent_count": indent_count})


@capability_required("delivery.manage")
def delivery_create(request, sale_pk):
    sale = get_object_or_404(Sale.objects.select_related("customer", "warehouse"), pk=sale_pk)
    check_sale_branch(request.user, sale)
    if sale.status != Sale.CONFIRMED:
        messages.error(request, "Surat jalan hanya untuk penjualan yang sudah dikonfirmasi.")
        return redirect("delivery_list")
    if sale.service_only:
        messages.error(request, "Penjualan jasa memakai Berita Acara, bukan surat jalan. Matikan mode jasa dulu bila "
                                "memang ada barang yang dikirim.")
        return redirect("sale_detail", pk=sale.pk)
    from sales.terms import unpaid_cbd
    cbd = unpaid_cbd(sale)
    if cbd and request.method != "POST":     # CBD belum lunas → cukup diingatkan, tidak diblokir (v1.10.60)
        messages.warning(request, f"Termin {', '.join(t.label for t in cbd)} (CBD — bayar sebelum kirim) belum lunas. "
                                  "Pastikan pembayarannya sudah diterima sebelum barang dikirim.")
    rows = services.outstanding_lines(sale)
    sent_sn = services.delivered_serials(sale)
    header = DeliveryHeaderForm(request.POST or None, initial={
        "number": services.suggest_number(sale),
        "date": timezone.localdate(), "warehouse": sale.warehouse, "ship_to_name": sale.customer.doc_name,
        "ship_to_address": sale.customer_address, "phone": sale.customer_phone, "attn": sale.customer.contact_person,
        "customer_po": sale.customer_po, "token": new_token()})
    header.fields["warehouse"].queryset = Warehouse.objects.filter(is_active=True)
    wh_id = request.POST.get("warehouse") or sale.warehouse_id
    stock = {lv.product_id: lv.qty for lv in StockLevel.objects.filter(warehouse_id=wh_id,
                                                                       product__in=[l.product_id for l, _, _ in rows])}
    # PO Indent (v1.10.34): qty tersedia untuk pesanan ini (barang indent yang belum datang tidak bisa dikirim)
    from .indent import sale_availability
    wh = Warehouse.objects.filter(pk=wh_id).first() if str(wh_id).isdigit() else None
    avail_map = sale_availability(sale, wh or sale.warehouse)
    items = []
    for l, sent, rem in rows:
        pending_sn = [s for s in l.serial_numbers.splitlines() if s and s not in sent_sn.get(l.pk, [])]
        avail = min(avail_map.get(l.pk, rem), rem) if l.product.track_stock else rem
        w = max(rem - avail, ZERO)                      # yang menunggu barang: qty kirim awal = yang tersedia saja
        items.append({"line": l, "sent": sent, "rem": rem, "stock": stock.get(l.product_id, ZERO),
                      "legacy": services.stock_taken_at_confirm(l), "waiting": w, "avail": avail,
                      "qty": request.POST.get(f"qty-{l.pk}", _plain(avail) if rem > 0 else ""),
                      "sn": request.POST.get(f"sn-{l.pk}", "\n".join(pending_sn))})
    if request.method == "POST" and header.is_valid():
        h = header.cleaned_data
        lines = [{"sale_line": it["line"], "qty": _dec(it["qty"]), "serial_numbers": it["sn"]} for it in items if it["rem"] > 0]
        try:
            d, created = services.create_delivery(request.user, sale.pk, h, lines, parse_token(h.get("token")))
            messages.success(request, f"Surat jalan {d.number} dibuat. Stok {d.warehouse.name} berkurang."
                             if created else f"Surat jalan {d.number} sudah dibuat sebelumnya.")
            return redirect("delivery_detail", pk=d.pk)
        except BusinessError as e:
            header.add_error(None, e.message)
    open_items = [it for it in items if it["rem"] > 0]
    return render(request, "delivery/form.html", {"sale": sale, "header": header, "items": items,
                                                  "waiting_count": sum(1 for it in open_items if it["waiting"]),
                                                  "complete_method": sale.delivery_method == Sale.COMPLETE_SHIP,
                                                  "complete_ready": all(not it["waiting"] for it in open_items),
                                                  "service_lines": [l for l in sale.lines.all() if not services.ships(sale, l)]})


@capability_required("delivery.manage")
def delivery_edit(request, pk):
    """Ubah surat jalan: form sama seperti 'Surat jalan baru', nomor tetap, gudang asal dikunci."""
    d = get_object_or_404(Delivery.objects.select_related("sale", "sale__customer", "warehouse"), pk=pk)
    check_sale_branch(request.user, d.sale)
    if d.is_void:
        messages.error(request, "Surat jalan yang sudah dibatalkan tidak bisa diubah.")
        return redirect("delivery_detail", pk=pk)
    sale = d.sale
    header = DeliveryHeaderForm(request.POST or None, initial={
        "number": d.number, "date": d.date, "warehouse": d.warehouse, "ship_to_name": d.ship_to_name, "ship_to_address": d.ship_to_address,
        "phone": d.phone, "attn": d.attn, "customer_po": d.customer_po, "vehicle": d.vehicle, "notes": d.notes})
    header.fields["warehouse"].disabled = True
    header.fields["warehouse"].help_text = "Tidak bisa diubah. Bila gudang salah, batalkan lalu buat surat jalan baru."
    mine = {dl.sale_line_id: dl for dl in d.lines.all()}
    done = services.delivered_map(sale)
    stock = {lv.product_id: lv.qty for lv in StockLevel.objects.filter(warehouse=d.warehouse,
                                                                       product__in=[l.product_id for l in sale.lines.all()])}
    items = []
    for l in sale.lines.select_related("product"):
        if not services.ships(sale, l) and l.pk not in mine:       # jasa project tidak ikut SJ
            continue
        cur = mine[l.pk].qty if l.pk in mine else ZERO
        other = (done.get(l.pk) or ZERO) - cur
        rem = max(l.qty - other, ZERO)                    # maksimum yang boleh ada di surat jalan ini
        items.append({"line": l, "sent": other, "rem": rem, "stock": stock.get(l.product_id, ZERO) + cur,
                      "legacy": services.stock_taken_at_confirm(l),
                      "qty": request.POST.get(f"qty-{l.pk}", _plain(cur) if cur else "0"),
                      "sn": request.POST.get(f"sn-{l.pk}", mine[l.pk].serial_numbers if l.pk in mine else "")})
    if request.method == "POST" and header.is_valid():
        h = header.cleaned_data
        lines = [{"sale_line": it["line"], "qty": _dec(it["qty"]), "serial_numbers": it["sn"]} for it in items
                 if it["rem"] > 0 or it["line"].pk in mine]
        try:
            services.update_delivery(request.user, d.pk, h, lines)
            d.refresh_from_db(fields=["number"])
            messages.success(request, f"Surat jalan {d.number} diperbarui. Stok {d.warehouse.name} disesuaikan bila qty berubah.")
            return redirect("delivery_detail", pk=d.pk)
        except BusinessError as e:
            header.add_error(None, e.message)
    return render(request, "delivery/form.html", {"sale": sale, "header": header, "items": items, "edit": d})


def _plain(d):
    return str(d.quantize(Decimal(1))) if d == d.to_integral() else str(d.normalize())


def _dec(v):
    try:
        return Decimal(str(v).replace(",", ".")) if str(v).strip() else ZERO
    except Exception:  # noqa: BLE001
        return ZERO


def _doc_context(d, for_pdf=False, screen=False):
    ctx = {"d": d, "lines": d.lines.all(), "screen": screen, "co": CompanySetting.get()}
    ctx.update(letterhead(for_pdf))
    return ctx


@capability_required("delivery.manage")
def delivery_detail(request, pk):
    d = get_object_or_404(Delivery.objects.select_related("sale", "warehouse", "created_by"), pk=pk)
    check_sale_branch(request.user, d.sale)
    ctx = _doc_context(d, screen=True)
    ctx["can_sales"] = can(request.user, "sales.manage")
    return render(request, "delivery/detail.html", ctx)


@capability_required("delivery.manage")
def delivery_pdf(request, pk):
    """Surat jalan sebagai PDF (isi sama dengan tampilan di layar) — praktis untuk dikirim lewat WA/email."""
    from django.conf import settings
    from django.template.loader import render_to_string
    d = get_object_or_404(Delivery.objects.select_related("sale", "warehouse", "created_by"), pk=pk)
    check_sale_branch(request.user, d.sale)
    html = render_to_string("delivery/document.html", _doc_context(d, for_pdf=True), request=request)
    from weasyprint import HTML
    pdf = HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf()
    name = f"{d.number} - {d.ship_to_name}".replace('"', "").replace("/", "-")[:120]
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'{"inline" if request.GET.get("inline") else "attachment"}; filename="{name}.pdf"'
    return resp


@capability_required("delivery.manage")
def delivery_xlsx(request, pk):
    """Surat jalan (SURAT PENGANTAR) dalam format Excel cetakan Gissmatic — dicetak dari Excel agar pas ukuran kertas."""
    from .sj_excel import from_delivery
    d = get_object_or_404(Delivery.objects.select_related("sale", "sale__customer", "warehouse__branch"), pk=pk)
    check_sale_branch(request.user, d.sale)
    data = from_delivery(d)
    resp = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    name = f"{d.number} - {d.ship_to_name}".replace('"', "").replace("/", "-")[:120]
    resp["Content-Disposition"] = f'attachment; filename="{name}.xlsx"'
    return resp


@require_POST
@capability_required("delivery.manage")
def delivery_void(request, pk):
    check_sale_branch(request.user, get_object_or_404(Delivery.objects.select_related("sale"), pk=pk).sale)
    try:
        d, changed = services.void_delivery(pk, request.user, request.POST.get("reason"))
        messages.success(request, f"Surat jalan {d.number} dibatalkan; stok dikembalikan." if changed else "Sudah dibatalkan.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("delivery_detail", pk=pk)


@require_POST
@capability_required("delivery.manage")
def sale_serials(request, pk):
    sale = get_object_or_404(Sale, pk=pk)
    check_sale_branch(request.user, sale)
    data = {l.pk: request.POST.get(f"sn-{l.pk}", "") for l in sale.lines.all() if f"sn-{l.pk}" in request.POST}
    try:
        n = services.update_sale_serials(pk, request.user, data)
        messages.success(request, f"Serial number disimpan ({n} baris berubah).")
    except BusinessError as e:
        messages.error(request, e.message)
    from core.utils import safe_next
    nxt = safe_next(request.POST.get("next"), "")
    if nxt:
        return redirect(nxt)
    return redirect("sale_detail", pk=pk) if can(request.user, "sales.manage") else redirect("delivery_create", sale_pk=pk)


@capability_required("delivery.manage")
def warranty(request):
    sn = request.GET.get("sn", "").strip()
    co = CompanySetting.get()
    results, pending = [], []
    if len(sn) >= 3:
        for s in (SerialNumber.objects.filter(serial__icontains=sn)
                  .select_related("product", "customer", "sale", "delivery_line__delivery")[:100]):
            results.append(s)
        from sales.models import SaleLine
        pending = (SaleLine.objects.filter(serial_numbers__icontains=sn, sale__status=Sale.CONFIRMED)
                   .select_related("sale")[:50])
    today = timezone.localdate()
    for s in results:
        s.until = _add_months(s.delivered_on, co.warranty_months)
        s.valid = s.is_active and s.until >= today
    return render(request, "delivery/warranty.html", {"sn": sn, "results": results, "pending": pending, "co": co})


def _add_months(d, months):
    import calendar
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


class IndentLineForm(StyledForm):
    deadline = forms.DateField(label="Deadline", required=False, widget=DateInput())
    supply = forms.ChoiceField(label="Status barang", choices=[("ready", "Ready stock"), ("indent", "Indent")])
    indent_po_line = forms.ChoiceField(label="Order indent (draft indent · No. PO KJ)", required=False)
    indent_priority = forms.IntegerField(label="Prioritas jatah barang datang", required=False, min_value=1,
                                         max_value=999, help_text="1 = dapat paling dulu. Kosong = urut tanggal "
                                         "penjualan. Berlaku untuk barang yang sama di gudang yang sama.")


def indent_line_edit(request, pk):
    """PO Indent (v1.10.34): marketing mengisi deadline, status barang, dan order (Order List) tempat barang dipesan."""
    from django.core.exceptions import PermissionDenied

    from core import audit
    from purchasing.models import PurchaseOrderLine
    from sales.models import SaleLine
    if not (can(request.user, "sales.manage") or can(request.user, "purchase.manage")):
        raise PermissionDenied
    line = get_object_or_404(SaleLine.objects.select_related("sale", "product", "indent_po_line__po"), pk=pk)
    check_sale_branch(request.user, line.sale)
    if line.sale.id not in _visible_sale_ids(request.user):
        raise PermissionDenied("Pesanan ini tidak bisa Anda buka.")
    cands = list(PurchaseOrderLine.objects.filter(type_code__iexact=line.product_sku, is_cancelled=False)
                 .select_related("po").order_by("-po__order_date", "-po_id", "id")[:40])
    if line.indent_po_line_id and line.indent_po_line not in cands:
        cands.insert(0, line.indent_po_line)

    def label(pl):
        po = pl.po
        return " · ".join(x for x in [f"{po.order_date:%d-%m-%Y}" if po.order_date else "", po.title or po.number,
                                      f"No. PO {po.reference}" if po.reference else po.number,
                                      f"qty {pl.qty_ordered.normalize():f}, datang {pl.qty_received.normalize():f}"] if x)
    form = IndentLineForm(request.POST or None, initial={
        "deadline": line.deadline, "supply": line.supply or "indent", "indent_po_line": line.indent_po_line_id or "",
        "indent_priority": line.indent_priority})
    form.fields["indent_po_line"].choices = [("", "— belum dihubungkan —")] + [(str(pl.pk), label(pl)) for pl in cands]
    back = f"{reverse('delivery_list')}?tab=indent"
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        before = {"deadline": str(line.deadline or ""), "status": line.supply, "order": line.indent_po_line_id,
                  "prioritas": line.indent_priority}
        line.deadline = d["deadline"]
        line.supply = d["supply"]
        line.indent_po_line_id = int(d["indent_po_line"]) if d["indent_po_line"] else None
        line.indent_priority = d["indent_priority"]
        line.save(update_fields=["deadline", "supply", "indent_po_line", "indent_priority"])
        audit.log(request.user, "penjualan.po_indent_ubah", line.sale, data={
            "barang": line.product_sku, "sebelum": before,
            "sesudah": {"deadline": str(line.deadline or ""), "status": line.supply, "order": line.indent_po_line_id,
                        "prioritas": line.indent_priority}})
        messages.success(request, f"{line.product_sku} ({line.sale.number}) diperbarui.")
        return redirect(back)
    from .indent import queue
    q, reserved = queue(line)
    return render(request, "delivery/indent_line_form.html", {"form": form, "line": line, "back": back,
                                                              "no_cands": not cands, "queue": q, "reserved": reserved})
