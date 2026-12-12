from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, F, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import audit, sets
from core.exceptions import BusinessError
from core.export import export_table
from core.idempotency import new_token, parse_token
from core.models import CompanySetting, Warehouse
from core.branchscope import check_sale_branch, sales_branch_filter, sales_scope
from core.permissions import can, can_delete_sales, capability_required, require, require_delete_sales
from core.money import format_money, sgd_expr, to_decimal
from core.utils import paginate, parse_date
from pricing import levels
from inventory.models import Product, StockLevel

from . import services
from .forms import CustomerForm, PaymentForm, SaleHeaderForm, SaleLineFormSet
from .models import Customer, CustomerContact, Payment, Sale, SalePOFile, item_q

# ------------------------------------------------------------------ Pelanggan


def _plain_dec(d):
    """17300.00 → '17300', 1.3000 → '1.3' (isian form lebih rapi)."""
    if d is None:
        return None
    s = format(d, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


@capability_required("sales.view")
def customer_list(request):
    qs = Customer.objects.all()
    q = request.GET.get("q", "").strip()
    status = request.GET.get("status", "active")
    if q:
        # Kontak lewat subquery, bukan join: join ke kontak melipatgandakan Sum piutang di bawah.
        by_contact = CustomerContact.objects.filter(name__icontains=q).values("customer")
        qs = qs.filter(Q(name__icontains=q) | Q(phone__icontains=q) | Q(email__icontains=q) | Q(contact_person__icontains=q)
                       | Q(letter_name__icontains=q) | Q(city__icontains=q) | Q(pk__in=by_contact))
    if status == "active":
        qs = qs.filter(is_active=True)
    elif status == "inactive":
        qs = qs.filter(is_active=False)
    n_contacts = (CustomerContact.objects.filter(customer=OuterRef("pk")).values("customer")
                  .annotate(n=Count("pk")).values("n"))
    # order_by wajib: Meta.ordering tidak dipakai Django pada query ber-agregat (GROUP BY).
    qs = qs.annotate(receivable=Sum(F("sales__total") - F("sales__amount_paid"),
                                    filter=Q(sales__status=Sale.CONFIRMED, sales__kind=Sale.ITEM)),
                     n_contacts=Coalesce(Subquery(n_contacts), 0)).order_by("name", "pk")
    if request.GET.get("export"):
        rows = [(c.name, c.letter_name, c.contact_person, c.city, c.phone, c.email, c.address, c.payment_terms_days,
                 c.receivable or 0, "Aktif" if c.is_active else "Nonaktif") for c in qs]
        return export_table("pelanggan", ["Nama", "Nama di surat", "Kontak", "Kota", "Telepon", "Email", "Alamat",
                                          "Termin (hari)", "Piutang", "Status"], rows,
                            request.GET.get("export"), "Pelanggan")
    return render(request, "sales/customer_list.html", {"page": paginate(request, qs), "q": q, "status": status})


@capability_required("customers.manage")
def customer_form(request, pk=None):
    obj = get_object_or_404(Customer, pk=pk) if pk else None
    from django.db import transaction

    from .contacts import ensure_primary
    from .forms import ContactFormSet
    fields = ["name", "letter_name", "contact_person", "city", "phone", "email", "address", "payment_terms_days",
              "is_active", "uen", "billing_name"]
    before = {f: str(getattr(obj, f)) for f in fields} if obj else None
    if before is not None:
        before["kontak"] = [c.name for c in obj.contacts.all()]
    form = CustomerForm(request.POST or None, instance=obj)
    contacts = ContactFormSet(request.POST or None, instance=obj or Customer(), prefix="contacts")
    if not request.method == "POST" and not (obj and obj.contacts.exists()):
        contacts.extra = 1
    if request.method == "POST" and form.is_valid() and contacts.is_valid():
        with transaction.atomic():
            c = form.save()
            contacts.instance = c
            saved = [x for x in contacts.save(commit=False)]
            for x in contacts.deleted_objects:
                x.delete()
            primary_seen = c.contacts.exclude(pk__in=[x.pk for x in saved if x.pk]).filter(is_primary=True).exists()
            for x in saved:
                if x.is_primary and primary_seen:
                    x.is_primary = False   # hanya satu kontak utama
                primary_seen = primary_seen or x.is_primary
                x.customer = c
                x.save()
            if not c.contacts.exists():
                c.contact_person = ""
                c.save(update_fields=["contact_person", "updated_at"])
            ensure_primary(c)
            if obj:
                services.sync_doc_name(c)
        audit.log(request.user, "pelanggan.ubah" if obj else "pelanggan.buat", c,
                  data={"sebelum": before, "sesudah": {**{f: str(getattr(c, f)) for f in fields},
                                                       "kontak": [x.name for x in c.contacts.all()]}})
        messages.success(request, f"Pelanggan {c.name} disimpan.")
        from core.utils import safe_next
        nxt = safe_next(request.GET.get("next"), "")
        if nxt:
            return redirect(f"{nxt}{'&' if '?' in nxt else '?'}customer={c.pk}")
        return redirect("customer_detail", pk=c.pk)
    return render(request, "sales/customer_form.html", {"form": form, "obj": obj, "contacts": contacts})


@capability_required("sales.view")
def customer_detail(request, pk):
    from core.branchscope import sales_scope

    from . import receivables as ar
    c = get_object_or_404(Customer, pk=pk)
    scope = sales_scope(request.user, Sale.objects.items())
    sales = scope.filter(customer=c).select_related("warehouse")
    confirmed = sales.filter(status=Sale.CONFIRMED)
    agg = confirmed.aggregate(total=Sum("total"), paid=Sum("amount_paid"))
    ar_rows, ar_tot = ar.statement(c, scope)
    from returns.services import customer_credit
    return render(request, "sales/customer_detail.html", {"credit": customer_credit(c),
        "c": c, "page": paginate(request, sales, 15), "ar_rows": ar_rows, "ar_tot": ar_tot, "buckets": ar.BUCKETS,
        "total": agg["total"] or 0, "paid": agg["paid"] or 0, "receivable": (agg["total"] or 0) - (agg["paid"] or 0),
    })


@require_POST
@capability_required("customers.manage")
def customer_delete(request, pk):
    """Hapus pelanggan salah input (v1.10.64) — hanya yang belum punya transaksi (penawaran, penjualan, retur,
    klaim, SN). Sudah ada transaksi → ditolak (FK PROTECT); sarankan Nonaktif."""
    from django.db.models import ProtectedError
    c = get_object_or_404(Customer, pk=pk)
    data = {"nama": c.name, "nama_invoice": c.billing_name, "uen": c.uen, "kota": c.city}
    try:
        c.delete()
    except ProtectedError:
        messages.error(request, f"Pelanggan {data['nama']} tidak bisa dihapus karena sudah punya transaksi "
                                "(penawaran/penjualan/retur/klaim). Ubah jadi Nonaktif saja.")
        return redirect("customer_detail", pk=pk)
    audit.log(request.user, "pelanggan.hapus", None, data={"id": pk, **data}, object_type="sales.customer")
    messages.success(request, f"Pelanggan {data['nama']} dihapus.")
    return redirect("customer_list")


@capability_required("customers.manage")
def customer_import(request):
    """Impor pelanggan dari Excel: unggah → pratinjau (baru/diubah/sama) → simpan."""
    import uuid

    from . import customer_import as ci
    store = request.session.get("customer_import", {})
    if request.method == "POST" and request.POST.get("confirm"):
        data = store.get(request.POST["confirm"])
        if not data:
            messages.error(request, "Data pratinjau sudah tidak ada. Unggah ulang file Excel.")
            return redirect("customer_import")
        created, updated, n_contacts = ci.apply(data["rows"], request.user, overwrite=data["overwrite"])
        store.pop(request.POST["confirm"], None)
        request.session.modified = True
        messages.success(request, f"Impor pelanggan selesai: {created} pelanggan baru, {updated} diperbarui, "
                                  f"{n_contacts} kontak (Attn) ditambahkan.")
        return redirect("customer_list")
    preview, token, overwrite = None, None, bool(request.POST.get("overwrite"))
    if request.method == "POST":
        f = request.FILES.get("file")
        if not f:
            messages.error(request, "Pilih file Excel terlebih dahulu.")
        elif f.size > 5 * 1024 * 1024:
            messages.error(request, "Ukuran file maksimal 5 MB.")
        else:
            try:
                rows = ci.read_rows(f)
                preview = ci.plan(rows, overwrite)
                token = uuid.uuid4().hex
                request.session["customer_import"] = {token: {"rows": rows, "overwrite": overwrite}}
            except BusinessError as e:
                messages.error(request, e.message)
    counts = {a: sum(1 for p in preview or [] if p["action"] == a) for a in ("baru", "ubah", "sama")}
    return render(request, "sales/customer_import.html", {"preview": preview, "token": token, "overwrite": overwrite,
                                                          "counts": counts, "labels": ci.LABELS})


# ------------------------------------------------------------------ Penjualan


@capability_required("sales.view")
def sale_list(request):
    qs = Sale.objects.items().select_related("customer", "warehouse", "salesperson", "branch").prefetch_related("invoices")
    qs, bctx = sales_branch_filter(request, qs)
    q = request.GET.get("q", "").strip()
    sp = request.GET.get("sales", "")
    if sp:
        qs = qs.filter(salesperson_id=sp)
    status = request.GET.get("status", "")
    pay = request.GET.get("payment", "")
    dfrom, dto = parse_date(request.GET.get("date_from")), parse_date(request.GET.get("date_to"))
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(customer_name__icontains=q) | Q(customer_po__icontains=q)
                       | Q(invoices__number__icontains=q)).distinct()
    if status:
        qs = qs.filter(status=status)
    if pay:
        qs = qs.filter(payment_status=pay, status=Sale.CONFIRMED)
    if dfrom:
        qs = qs.filter(date__gte=dfrom)
    if dto:
        qs = qs.filter(date__lte=dto)
    return render(request, "sales/sale_list.html", {
        "page": paginate(request, qs), "q": q, "status": status, "payment": pay,
        "date_from": request.GET.get("date_from", ""), "date_to": request.GET.get("date_to", ""),
        "statuses": Sale.STATUS_CHOICES, "payments": Sale.PAYMENT_CHOICES,
        "sp": sp, "salespeople": _salespeople(request.user), **bctx, "can_delete": can_delete_sales(request.user),
        "can_delete_cancelled": can_delete_sales(request.user),
        "is_mgr": True, "today": timezone.localdate(),   # export: semua sales cabang bisa dipilih
    })


@require_POST
@capability_required("sales.manage")
def sale_renumber(request, pk):
    """Ganti nomor penjualan yang sudah dikonfirmasi (selama belum ada invoice)."""
    sale = get_object_or_404(Sale, pk=pk)
    check_sale_branch(request.user, sale)
    try:
        s = services.renumber(sale.pk, request.user, request.POST.get("number"))
        messages.success(request, f"Nomor penjualan diganti menjadi {s.number}.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("sale_detail", pk=pk)


@capability_required("sales.view")
def sale_export(request):
    """Export hasil penjualan per hari/bulan/tahun (Excel/PDF). Sales: miliknya; Owner/Admin: semua/per sales."""
    from django.http import HttpResponse

    from . import export_report as ex
    try:
        f = ex.resolve(request)
    except BusinessError as e:
        messages.error(request, e.message)
        return redirect("sale_list")
    data = ex.collect(f)
    if f["fmt"] == "pdf":
        content, ctype, ext = ex.to_pdf(f, data, request.user), "application/pdf", "pdf"
    else:
        content, ext = ex.to_xlsx(f, data), "xlsx"
        ctype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    audit.log(request.user, "penjualan.export", None, object_type="sales.export",
              data={"periode": f["label"], "sales": f["who_label"], "cabang": f["branch_label"] or "Semua", "format": ext, "jumlah": data["grand"]["n"]})
    resp = HttpResponse(content, content_type=ctype)
    resp["Content-Disposition"] = f'attachment; filename="{f["filename"]}.{ext}"'
    return resp


def _salespeople(user=None):
    from accounts.models import User
    from core.branchscope import sales_scope
    qs = Sale.objects.exclude(salesperson=None)
    if user is not None:
        qs = sales_scope(user, qs)            # hanya sales yang punya penjualan di cabang yang boleh dilihat
    ids = set(qs.values_list("salesperson", flat=True))
    return User.objects.filter(pk__in=ids).order_by("full_name", "username")


def _product_info(products, with_price=True):
    """{SKU: {id, sku, name, unit, stock:{warehouse_id: qty}, pl:{p1,cur,...}}} — hanya untuk barang yang diminta."""
    from pricing import services as pricing
    data = {p.sku.upper(): {"id": p.pk, "sku": p.sku, "name": p.name, "unit": p.unit, "stock": {},
                            "nonstock": not p.track_stock, "note": p.stock_note} for p in products}
    by_id = {p.pk: p.sku.upper() for p in products}
    levels = StockLevel.objects.filter(product__in=products)
    for lv in levels:
        data[by_id[lv.product_id]]["stock"][str(lv.warehouse_id)] = str(lv.qty)
    from inventory.booking import booked_map
    for (pid, wid), q in booked_map([p for p in products if p.pk]).items():
        if pid in by_id:
            data[by_id[pid]].setdefault("booked", {})[str(wid)] = str(q)
    from delivery.indent import indent_demand            # stok yang datang = jatah pesanan indent lama (v1.10.40)
    for (pid, wid), q in indent_demand([p.pk for p in products if p.pk], {lv.warehouse_id for lv in levels}).items():
        if pid in by_id:
            data[by_id[pid]].setdefault("indent", {})[str(wid)] = str(q)
    if with_price:
        for sku, it in pricing.lookup(list(data)).items():
            data[sku]["pl"] = it.as_json()
    return data


def _pricelist_only(q, exclude_keys, limit):
    """Type di price list yang belum ada di katalog (untuk barang indent)."""
    from pricing.models import PriceListItem
    from pricing.parsers import norm_sku
    if not q or limit <= 0:
        return []
    qs = PriceListItem.objects.filter(sku_key__startswith=norm_sku(q.split()[0])).exclude(sku_key__in=exclude_keys)
    return [{"id": None, "sku": it.sku, "name": it.description or "", "unit": "pcs", "stock": {}, "new": True,
             "pl": it.as_json()} for it in qs.order_by("sku_key")[:limit]]


def _line_products(request, sale, extra_skus=()):
    """Barang yang sudah ada di baris (draft tersimpan, isian POST, atau isian dari QTT) agar info stok tampil."""
    skus = {s.upper() for s in extra_skus if s}
    if sale:
        skus |= set(sale.lines.values_list("product__sku", flat=True))
    if request.method == "POST":
        skus |= {v.strip().upper() for k, v in request.POST.items() if k.endswith("-product") and v.strip()}
    if not skus:
        return Product.objects.none()
    q = Q()
    for s in skus:
        q |= Q(sku__iexact=s)
    return Product.objects.filter(q)


@capability_required("sales.manage")
def product_search(request):
    """Pencarian barang untuk form penjualan (maks. 20 hasil)."""
    from django.http import JsonResponse
    q = request.GET.get("q", "").strip()
    qs = Product.objects.filter(is_active=True)
    if q:
        terms = q.split()
        for t in terms:
            qs = qs.filter(Q(sku__icontains=t) | Q(name__icontains=t))
        # SKU yang diawali kata kunci tampil lebih dulu
        starts = list(qs.filter(sku__istartswith=terms[0]).order_by("sku")[:20])
        rest = list(qs.exclude(pk__in=[p.pk for p in starts]).order_by("sku")[: 20 - len(starts)])
        items = starts + rest
    else:
        items = list(qs.order_by("sku")[:20])
    with_price = can(request.user, "pricelist.view")
    info = _product_info(items, with_price)
    results = [info[p.sku.upper()] for p in items]
    if with_price and len(results) < 20:
        from pricing.parsers import norm_sku
        results += _pricelist_only(q, [norm_sku(p.sku) for p in items], 20 - len(results))
    return JsonResponse({"results": results})


def _default_warehouse(user):
    """Gudang cabang user, selain itu gudang aktif pertama."""
    branch_id = getattr(user, "branch_id", None)
    if branch_id:
        wh = Warehouse.objects.filter(is_active=True, branch_id=branch_id).first()
        if wh:
            return wh
    # Tanpa cabang: gudang aktif dengan stok terbanyak
    return (Warehouse.objects.filter(is_active=True).annotate(total=Sum("levels__qty"))
            .order_by(F("total").desc(nulls_last=True), "code").first())


@capability_required("sales.manage")
def sale_form(request, pk=None):
    """Form penjualan barang gaya Quotation Desk. POST tanpa penanda desk=1 (klien/tes lama) → form lama."""
    if request.method == "POST" and request.POST.get("desk") != "1":
        return _legacy_sale_form(request, pk)
    sale = get_object_or_404(Sale, pk=pk) if pk else None
    if sale:
        check_sale_branch(request.user, sale)
    if sale and sale.kind == Sale.PROJECT:
        return redirect("ptx_form", pk=sale.pk)
    if sale and not sale.is_draft:
        messages.error(request, "Penjualan yang sudah dikonfirmasi/dibatalkan tidak bisa diedit.")
        return redirect("sale_detail", pk=sale.pk)
    from .forms import SaleDeskHeaderForm, SaleDeskLineFormSet
    co = CompanySetting.get()
    extra_ids = list(sale.lines.values_list("product_id", flat=True)) if sale else []
    h_initial, l_initial = _desk_initial(request, sale, co)
    header = SaleDeskHeaderForm(request.POST or None, initial=h_initial, current_customer=sale.customer if sale else None,
                                allow_salesperson=can(request.user, "users.manage"),
                                quotation_qs=None if sale else _qtt_queryset(request.user))
    lines = SaleDeskLineFormSet(request.POST or None, initial=l_initial, prefix="lines",
                                form_kwargs={"extra_products": extra_ids})
    from .project_views import _posted_terms
    posted_terms = _posted_terms(request.POST) if request.method == "POST" else None
    if request.method == "POST":
        if header.is_valid() and lines.is_valid():
            h = dict(header.cleaned_data)
            src_q = h.pop("quotation", None)
            if src_q is not None and "salesperson" not in h:
                h["salesperson"] = src_q.created_by
            rows = []
            for i, f in enumerate(lines.forms):
                d = f.cleaned_data
                if not d or d.get("DELETE") or not d.get("product_obj"):
                    continue
                desc = (d.get("description") or "").strip()
                rows.append((i, {"product": d["product_obj"], "type_code": d.get("type_code"), "qty": d["qty"],
                                 "unit_price": d.get("unit_price"), "discount_percent": Decimal("0"),
                                 "list_price": d.get("list_price"), "list_currency": d.get("list_currency") or "",
                                 "name": desc[:500] or None, "delivery_note": d.get("stock_note") or "",
                                 "set_of": d.get("set_of"), "ship_per_unit": d.get("ship_per_unit")}))
            line_data = sets.group(rows)
            try:
                from types import SimpleNamespace
                from django.db import transaction
                from quotations.services import price_lines
                price_lines(SimpleNamespace(currency=h["currency"], margin_percent=h["margin_percent"],
                                            discount_percent=h["discount_percent"],
                                            eur_rate=h.get("eur_rate") or co.eur_rate,
                                            usd_rate=h.get("usd_rate") or co.usd_rate), line_data)
                with transaction.atomic():
                    saved, _ = services.save_draft(request.user, h, line_data, sale=sale,
                                                   idempotency_key=parse_token(h.get("token")) if not sale else None,
                                                   terms=posted_terms)
                    if src_q is not None:
                        from quotations import services as qsv
                        qsv.link_sale(src_q.pk, saved, request.user)
                if request.POST.get("action") == "confirm":
                    require(request.user, "sales.manage")
                    try:
                        saved, _ = services.confirm_sale(saved.pk, request.user)
                        messages.success(request, f"Pesanan {saved.number} dikonfirmasi. {services.confirm_note(saved)}")
                    except BusinessError as e:
                        messages.error(request, f"Draft {saved.number} tersimpan, tetapi belum bisa dikonfirmasi: {e.message}")
                else:
                    messages.success(request, f"Draft {saved.number} disimpan. Stok belum berubah sampai dikonfirmasi.")
                return redirect("sale_detail", pk=saved.pk)
            except BusinessError as e:
                header.add_error(None, e.message)
        else:
            messages.error(request, "Periksa kembali isian yang ditandai merah.")
    from quotations.views import INCOTERMS, PAY_TERMS, _customer_info, _warehouse_codes
    from . import terms as item_terms
    return render(request, "sales/sale_form.html", {
        "header": header, "lines": lines, "sale": sale, "cs": co, "settings": co,
        "wh_codes": _warehouse_codes(request.user), "cust_info": _customer_info(),
        "pay_terms": PAY_TERMS, "incoterms": INCOTERMS, "can_save_rates": can(request.user, "pricelist.manage"),
        "desk_logo": co.logo.url if co.logo and co.logo.name else "",
        "drafts": list(sales_scope(request.user, Sale.objects.filter(status=Sale.DRAFT, kind=Sale.ITEM))
                       .order_by("-id").only("pk", "number", "customer_name")[:15]),
        "recent": list(sales_scope(request.user, Sale.objects.filter(kind=Sale.ITEM).exclude(status=Sale.DRAFT))
                       .order_by("-id").only("pk", "number", "customer_name")[:20]),
        "terms_data": posted_terms if posted_terms is not None else (
            [{"label": t.label, "percent": t.percent, "condition": t.condition, "due_days": t.due_days}
             for t in sale.terms.all()] if sale else []),
        "term_presets": item_terms.presets(co.payment_terms_days), "term_conditions": item_terms.CONDITIONS,
    })


def _desk_initial(request, sale, co):
    """Isian awal form penjualan gaya Quotation Desk → (header, baris)."""
    user = request.user
    if sale:
        h = {"number": sale.number, "date": sale.date, "customer": sale.customer, "warehouse": sale.warehouse,
             "customer_name": sale.customer_name, "address": sale.customer_address, "attn": sale.attn,
             "email": sale.customer_email, "phone": sale.customer_phone, "customer_po": sale.customer_po,
             "customer_po_date": sale.customer_po_date, "service_only": sale.service_only, "notes": sale.notes,
             "gst_on": "1" if sale.tax_enabled else "0", "currency": sale.currency,
             "eur_rate": _plain_dec(sale.eur_rate or co.eur_rate), "usd_rate": _plain_dec(sale.usd_rate or co.usd_rate),
             "payment_term": sale.payment_term, "incoterms": sale.incoterms,
             "margin_percent": _plain_dec(sale.margin_percent) if sale.margin_percent is not None else "",
             "discount_percent": _plain_dec(sale.discount_percent) if sale.discount_percent else "",
             "prepared_by": sale.prepared_by, "salesperson": sale.salesperson_id,
             "shipping_cost": _plain_dec(sale.shipping_cost or 0)}
        s_lines = list(sale.lines.all())
        rows = []
        for l in s_lines:
            price = l.unit_price
            if l.discount_amount and l.qty:      # diskon per baris (form lama) → harga bersih
                price = round(l.line_total / l.qty, 2)
            rows.append({"product": l.product.sku, "type_code": l.product_sku, "description": l.product_name,
                         "qty": l.qty, "unit_price": price, "stock_note": l.delivery_note,
                         "list_price": l.list_price, "list_currency": l.list_currency,
                         "ship_per_unit": _plain_dec(l.ship_per_unit) if l.ship_per_unit else ""})
        return h, sets.initial(s_lines, rows)
    h = {"number": services.suggest_number(getattr(user, "branch_id", None), code=getattr(user, "sales_code", "")),
         "date": timezone.localdate(), "token": new_token(), "warehouse": _default_warehouse(user),
         "gst_on": "1", "currency": "SGD",
         "eur_rate": _plain_dec(co.eur_rate), "usd_rate": _plain_dec(co.usd_rate), "payment_term": "COD",
         "incoterms": "DAP Singapore", "margin_percent": "20", "prepared_by": user.full_name or user.username,
         "shipping_cost": 0, "price_factor": _plain_dec(co.price_factor), "price_level": co.default_price_level,
         "price_minus": _plain_dec(co.default_price_minus), "price_up": _plain_dec(levels.user_up(user, co))}
    if request.GET.get("customer"):
        h["customer"] = request.GET["customer"]
    rows = [{}]
    qtt = request.GET.get("qtt", "")
    if qtt.isdigit() and request.method != "POST":
        q = _qtt_queryset(user).filter(pk=int(qtt)).first()
        if q is None:
            messages.error(request, "Penawaran tidak ditemukan, sudah dijadikan penjualan, atau bukan cabang Anda.")
        else:
            from quotations.services import marketing_code
            h.update({"customer": q.customer_id, "quotation": q.pk, "salesperson": q.created_by_id,
                      "number": services.suggest_number(getattr(q.created_by, "branch_id", None) or q.branch_id,
                                                        code=marketing_code(q.number) or getattr(q.created_by, "sales_code", "")),
                      "customer_name": q.customer_name, "address": q.address, "attn": q.attn, "email": q.email,
                      "phone": q.phone, "customer_po": q.customer_ref, "gst_on": "1" if q.gst_on else "0",
                      "currency": q.currency, "eur_rate": _plain_dec(q.eur_rate or co.eur_rate),
                      "usd_rate": _plain_dec(q.usd_rate or co.usd_rate), "payment_term": q.payment_term,
                      "incoterms": q.incoterms, "prepared_by": q.prepared_by or h["prepared_by"],
                      "margin_percent": _plain_dec(q.margin_percent) if q.margin_percent is not None else "",
                      "discount_percent": _plain_dec(q.discount_percent) if q.discount_percent else "",
                      "notes": q.remarks or f"Dari penawaran {q.number}"})
            q_lines = list(q.lines.select_related("product"))
            rows = sets.initial(q_lines, [{"product": l.product.sku if l.product else "", "type_code": l.type_code,
                                           "description": l.description, "qty": l.qty, "unit_price": l.unit_price,
                                           "stock_note": l.stock_note, "list_price": l.list_price,
                                           "list_currency": l.list_currency,
                                           "ship_per_unit": _plain_dec(l.ship_per_unit) if l.ship_per_unit else ""}
                                          for l in q_lines]) or [{}]
            messages.info(request, f"Isian diambil dari penawaran {q.number}. Periksa lalu simpan.")
    return h, rows


def _legacy_sale_form(request, pk=None):
    sale = get_object_or_404(Sale, pk=pk) if pk else None
    if sale:
        check_sale_branch(request.user, sale)
    if sale and sale.kind == Sale.PROJECT:
        return redirect("ptx_form", pk=sale.pk)
    if sale and not sale.is_draft:
        messages.error(request, "Penjualan yang sudah dikonfirmasi/dibatalkan tidak bisa diedit.")
        return redirect("sale_detail", pk=sale.pk)
    extra_ids = list(sale.lines.values_list("product_id", flat=True)) if sale else []
    settings_obj = CompanySetting.get()
    if sale:
        h_initial = {"number": sale.number, "date": sale.date, "customer": sale.customer, "warehouse": sale.warehouse,
                     "customer_po": sale.customer_po, "customer_po_date": sale.customer_po_date,
                     "service_only": sale.service_only, "tax_enabled": sale.tax_enabled, "notes": sale.notes,
                     "eur_rate": _plain_dec(sale.eur_rate or settings_obj.eur_rate),
                     "price_factor": _plain_dec(sale.price_factor if sale.price_factor is not None else settings_obj.price_factor),
                     "price_level": sale.price_level or settings_obj.default_price_level,
                     "price_minus": _plain_dec(sale.price_minus if sale.price_minus is not None else settings_obj.default_price_minus),
                     "price_up": _plain_dec(sale.price_up if sale.price_up is not None else settings_obj.default_price_up),
                     "shipping_cost": _plain_dec(sale.shipping_cost or 0), "delivery_method": sale.delivery_method,
                     "indent_deadline": next((l.deadline for l in sale.lines.all() if l.deadline), None)}
        s_lines = list(sale.lines.all())
        l_initial = [{"product": l.product.sku, "qty": l.qty, "unit_price": l.unit_price, "supply": l.supply,
                      "discount_percent": l.discount_percent, "list_price": l.list_price,
                      "discount_type": "amt" if l.discount_fixed else "pct",
                      "discount_nominal": _plain_dec(l.discount_amount) if l.discount_fixed else "",
                      "list_currency": l.list_currency, "price_factor": _plain_dec(l.price_factor),
                      "price_level": l.price_level if l.price_level else "",
                      "price_minus": _plain_dec(l.price_minus) if l.price_minus is not None else "",
                      "price_up": _plain_dec(l.price_up) if l.price_up is not None else "",
                      "ship_per_unit": _plain_dec(l.ship_per_unit) if l.ship_per_unit else "",
                      "serial_numbers": l.serial_numbers} for l in s_lines]
        sets.initial(s_lines, l_initial)
    else:
        h_initial = {"number": services.suggest_number(getattr(request.user, "branch_id", None),
                                                       code=getattr(request.user, "sales_code", "")),
                     "date": timezone.localdate(), "tax_enabled": settings_obj.tax_default_on, "token": new_token(),
                     "warehouse": _default_warehouse(request.user), "eur_rate": _plain_dec(settings_obj.eur_rate),
                     "price_factor": _plain_dec(settings_obj.price_factor), "shipping_cost": 0,
                     "price_level": settings_obj.default_price_level,
                     "price_minus": _plain_dec(settings_obj.default_price_minus),
                     "price_up": _plain_dec(levels.user_up(request.user, settings_obj))}
        if request.GET.get("customer"):
            h_initial["customer"] = request.GET["customer"]
        l_initial = [{}]
        qtt = request.GET.get("qtt", "")
        if qtt.isdigit() and request.method != "POST":
            q = _qtt_queryset(request.user).filter(pk=int(qtt)).first()
            if q is None:
                messages.error(request, "Penawaran tidak ditemukan, sudah dijadikan penjualan, atau bukan cabang Anda.")
            else:
                hq, lq, skipped = _prefill_from_quotation(q, settings_obj)
                h_initial.update(hq)
                l_initial = lq or [{}]
                if skipped:
                    messages.warning(request, "Barang di luar katalog & price list dilewati: " + ", ".join(skipped))
                messages.info(request, f"Isian diambil dari penawaran {q.number}. Periksa lalu simpan.")
    if sale:
        h_initial["salesperson"] = sale.salesperson_id
    header = SaleHeaderForm(request.POST or None, initial=h_initial, current_customer=sale.customer if sale else None,
                            allow_salesperson=can(request.user, "users.manage"),
                            quotation_qs=None if sale else _qtt_queryset(request.user))
    lines = SaleLineFormSet(request.POST or None, initial=l_initial, prefix="lines",
                            form_kwargs={"extra_products": extra_ids})
    from . import terms as item_terms
    from .project_views import _posted_terms
    posted_terms = _posted_terms(request.POST) if request.method == "POST" else None
    if request.method == "POST":
        if header.is_valid() and lines.is_valid():
            h = dict(header.cleaned_data)
            src_q = h.pop("quotation", None)
            if src_q is not None:                    # penjualan ikut mata uang penawarannya
                h["currency"], h["usd_rate"] = src_q.currency, src_q.usd_rate
            if src_q is not None and "salesperson" not in h:
                h["salesperson"] = src_q.created_by   # sama seperti 'Jadikan penjualan': Sales = pembuat QTT
            line_data = sets.group([(i, f.cleaned_data) for i, f in enumerate(lines.forms)
                                    if f.cleaned_data and not f.cleaned_data.get("DELETE")])
            try:
                from django.db import transaction
                with transaction.atomic():
                    saved, _ = services.save_draft(request.user, h, line_data, sale=sale,
                                                   idempotency_key=parse_token(h.get("token")) if not sale else None,
                                                   terms=posted_terms)
                    if src_q is not None:
                        from quotations import services as qsv
                        qsv.link_sale(src_q.pk, saved, request.user)
                if request.POST.get("action") == "confirm":
                    require(request.user, "sales.manage")
                    try:
                        saved, _ = services.confirm_sale(saved.pk, request.user)
                        messages.success(request, f"Pesanan {saved.number} dikonfirmasi. {services.confirm_note(saved)}")
                    except BusinessError as e:
                        messages.error(request, f"Draft {saved.number} tersimpan, tetapi belum bisa dikonfirmasi: {e.message}")
                else:
                    messages.success(request, f"Draft {saved.number} disimpan. Stok belum berubah sampai dikonfirmasi.")
                return redirect("sale_detail", pk=saved.pk)
            except BusinessError as e:
                header.add_error(None, e.message)
        else:
            messages.error(request, "Periksa kembali isian yang ditandai merah.")
    return render(request, "sales/sale_form.html", {
        "header": header, "lines": lines, "sale": sale, "products_data": _product_info(_line_products(request, sale, [l.get("product") for l in l_initial if isinstance(l.get("product"), str)]),
                                      can(request.user, "pricelist.view")),
        "settings": settings_obj,
        "desk_logo": settings_obj.logo.url if settings_obj.logo and settings_obj.logo.name else "",
        "drafts": list(sales_scope(request.user, Sale.objects.filter(status=Sale.DRAFT, kind=Sale.ITEM))
                       .order_by("-id").only("pk", "number", "customer_name")[:15]),
        "recent": list(sales_scope(request.user, Sale.objects.filter(kind=Sale.ITEM).exclude(status=Sale.DRAFT))
                       .order_by("-id").only("pk", "number", "customer_name")[:20]),
        # Ongkir per transaksi (lama) hanya tampil bila masih terisi; selebihnya ongkir diisi per barang
        "show_header_ship": bool(to_decimal(header["shipping_cost"].value())),
        # termin pembayaran DP / pelunasan (v1.10.60)
        "terms_data": posted_terms if posted_terms is not None else (
            [{"label": t.label, "percent": t.percent, "condition": t.condition, "due_days": t.due_days}
             for t in sale.terms.all()] if sale else []),
        "term_presets": item_terms.presets(settings_obj.payment_terms_days), "term_conditions": item_terms.CONDITIONS,
    })


def _qtt_queryset(user):
    """Penawaran yang bisa dijadikan penjualan: belum jadi penjualan, tidak ditolak.
    Owner/Admin: semua. Selain itu: hanya penawaran cabangnya."""
    from core.branchscope import sales_scope
    from quotations.models import Quotation

    qs = (Quotation.objects.filter(sale__isnull=True, kind=Quotation.ITEM).exclude(status=Quotation.REJECTED))
    return sales_scope(user, qs).order_by("-created_at", "-id")


def _prefill_from_quotation(q, settings_obj):
    """Isian awal form penjualan dari penawaran → (header, lines, dilewati)."""
    from pricing import services as pricing
    from quotations.services import marketing_code
    h = {"customer": q.customer_id, "quotation": q.pk, "salesperson": q.created_by_id,
         "number": services.suggest_number(getattr(q.created_by, "branch_id", None) or q.branch_id,
                                           code=marketing_code(q.number) or getattr(q.created_by, "sales_code", "")),
         "eur_rate": _plain_dec(q.eur_rate or settings_obj.eur_rate),
         "price_level": q.price_level or settings_obj.default_price_level,
         "price_minus": _plain_dec(q.price_minus if q.price_minus is not None else settings_obj.default_price_minus),
         "price_up": _plain_dec(q.price_up if q.price_up is not None else settings_obj.default_price_up),
         "price_factor": _plain_dec(q.price_factor if q.price_factor is not None else settings_obj.price_factor),
         "shipping_cost": _plain_dec(q.shipping_cost or 0), "notes": f"Dari penawaran {q.number}",
         "tax_enabled": q.gst_on}
    lines, skipped, kept = [], [], []
    for l in q.lines.select_related("product"):
        sku = l.product.sku if l.product else None
        if not sku:
            from inventory.catalog import pick
            p = pick(l.type_code)
            sku = p.sku if p else (pricing.get(l.type_code.strip()).sku if pricing.get(l.type_code.strip()) else None)
        free_name = ""
        if not sku:
            sku = " ".join(l.type_code.split())[:60]       # barang bebas → jadi barang non-stok saat disimpan
            free_name = (l.description or "").strip()[:500]
            if not sku:
                skipped.append(l.description[:30] or "(tanpa type)")
                continue
        jasa = l.section == l.SERVICE or services.looks_like_service(l.type_code, l.description)
        lines.append({"product": sku, "free_name": free_name, "free_kind": "jasa" if jasa else "barang", "qty": l.qty, "unit_price": l.unit_price, "discount_percent": 0,
                      "list_price": l.list_price, "list_currency": l.list_currency,
                      "price_factor": _plain_dec(l.price_factor), "price_level": l.price_level or "",
                      "price_minus": _plain_dec(l.price_minus) if l.price_minus is not None else "",
                      "price_up": _plain_dec(l.price_up) if l.price_up is not None else "",
                      "ship_per_unit": _plain_dec(l.ship_per_unit) if l.ship_per_unit else ""})
        kept.append(l)
    return h, sets.initial(kept, lines), skipped


@capability_required("sales.view")
def sale_detail(request, pk):
    sale = get_object_or_404(Sale.objects.select_related("customer", "warehouse", "created_by", "confirmed_by",
                                                         "cancelled_by", "copied_from"), pk=pk)
    check_sale_branch(request.user, sale)
    if sale.kind == Sale.PROJECT:                          # Transaksi Project punya halaman sendiri (v1.10.19)
        return redirect("ptx_detail", pk=sale.pk)
    from inventory.models import StockMovement
    movements = (StockMovement.objects.filter(Q(sale_line__sale=sale) | Q(delivery_line__delivery__sale=sale))
                  .select_related("product", "created_by"))
    from delivery import services as dsv
    from invoicing.models import Invoice
    invoices = list(Invoice.objects.filter(sale=sale).select_related("delivery").order_by("invoice_date", "id"))
    invoice = invoices[0] if invoices else None
    from . import project as project_terms
    sent = dsv.delivered_map(sale)
    from .export_report import pricing_label
    lines = list(sale.lines.all())
    for l in lines:
        l.sent = sent.get(l.pk) or 0
        l.sn_list = [s for s in l.serial_numbers.splitlines() if s]
        l.pricing = pricing_label(l, sale, l)   # sama dengan kolom Pricing di export penjualan
    return render(request, "sales/sale_detail.html", {
        "sale": sale, "lines": lines, "has_pricing": any(l.list_price for l in lines), "payments": sale.payments.select_related("created_by", "voided_by"),
        "movements": movements, "invoice": invoice, "deliveries": sale.deliveries.select_related("invoice", "warehouse"),
        # invoice per surat jalan (v1.10.61)
        "invoices": invoices, "whole_invoice": next((i for i in invoices if i.delivery_id is None), None),
        "active_sj": sum(1 for d in sale.deliveries.all() if not d.is_void),
        "delivery_status": dsv.delivery_status(sale), "can_deliver": can(request.user, "delivery.manage"),
        "can_cancel": can(request.user, "sales.cancel"), "can_void": can(request.user, "payments.void"),
        "can_delete": can_delete_sales(request.user),
        "returns": sale.returns.all(), "can_return": can(request.user, "returns.manage"),
        "pay_token": new_token(), "today": timezone.localdate(),
        "rows": project_terms.term_rows(sale), "can_invoice": can(request.user, "invoice.create"),   # termin (v1.10.60)
    })


@require_POST
@capability_required("sales.manage")
def sale_confirm(request, pk):
    check_sale_branch(request.user, get_object_or_404(Sale, pk=pk))
    try:
        sale, changed = services.confirm_sale(pk, request.user)
        if changed:
            messages.success(request, f"Pesanan {sale.number} dikonfirmasi. {services.confirm_note(sale)}")
        else:
            messages.info(request, f"Penjualan {sale.number} sudah dikonfirmasi sebelumnya. Tidak ada perubahan stok.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("sale_detail", pk=pk)


@require_POST
@capability_required("sales.cancel")
def sale_cancel(request, pk):
    check_sale_branch(request.user, get_object_or_404(Sale, pk=pk))
    try:
        sale, changed = services.cancel_sale(pk, request.user, request.POST.get("reason"))
        if changed:
            messages.success(request, f"Penjualan {sale.number} dibatalkan.")
        else:
            messages.info(request, "Penjualan ini sudah dibatalkan sebelumnya.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("sale_detail", pk=pk)


@require_POST
@capability_required("sales.manage")
def sale_delete(request, pk):
    require_delete_sales(request.user)
    sale = Sale.objects.filter(pk=pk).first()
    if sale:
        check_sale_branch(request.user, sale)
    try:
        number = services.delete_draft(pk, request.user)
        messages.success(request, f"Draft {number} dihapus.")
        return redirect("sale_list")
    except BusinessError as e:
        messages.error(request, e.message)
        return redirect("sale_detail", pk=pk)
    except Sale.DoesNotExist:
        messages.info(request, "Draft sudah tidak ada.")
        return redirect("sale_list")


@require_POST
@capability_required("sales.manage")
def sale_bulk_delete(request):
    """Hapus massal penjualan draft & yang dibatalkan (dicentang di daftar); cabang sendiri kecuali Owner/Admin."""
    from core.branchscope import sales_scope
    from core.utils import safe_next
    require_delete_sales(request.user)
    back = safe_next(request.POST.get("next"), "/penjualan/")
    ids = [int(x) for x in request.POST.getlist("ids") if x.isdigit()]
    ids = list(sales_scope(request.user, Sale.objects.items().filter(pk__in=ids)).values_list("pk", flat=True))
    if not ids:
        messages.error(request, "Belum ada penjualan yang dicentang.")
        return redirect(back)
    n, skipped = services.delete_drafts(ids, request.user, allow_cancelled=True)
    if n:
        messages.success(request, f"{n} penjualan dihapus.")
    for s in skipped[:10]:
        messages.warning(request, "Tidak dihapus — " + s)
    return redirect(back)


@require_POST
@capability_required("sales.manage")
def sale_copy(request, pk):
    src = get_object_or_404(Sale, pk=pk)
    check_sale_branch(request.user, src)
    if src.kind == Sale.PROJECT:
        messages.error(request, "Transaksi project tidak bisa disalin ke penjualan biasa.")
        return redirect("ptx_detail", pk=pk)
    try:
        new = services.copy_to_draft(pk, request.user)
        messages.success(request, f"Draft baru {new.number} dibuat dari salinan. Periksa lalu konfirmasi.")
        return redirect("sale_form", pk=new.pk)
    except BusinessError as e:
        messages.error(request, e.message)
        return redirect("sale_detail", pk=pk)


# ------------------------------------------------------------------ Dokumen PO pelanggan

PO_ALLOWED_EXT = {"pdf", "jpg", "jpeg", "png"}
PO_ALLOWED_TYPES = {"application/pdf", "image/jpeg", "image/png"}
PO_MAX_BYTES = 10 * 1024 * 1024  # 10 MB


@require_POST
@capability_required("sales.manage")
def sale_po_upload(request, pk):
    sale = get_object_or_404(Sale, pk=pk)
    check_sale_branch(request.user, sale)
    f = request.FILES.get("po_file")
    if not f:
        messages.error(request, "Pilih file PO terlebih dahulu.")
        return redirect("sale_detail", pk=pk)
    name = (f.name or "")[:200]
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    ctype = (f.content_type or "").lower()
    if ext not in PO_ALLOWED_EXT or (ctype and ctype not in PO_ALLOWED_TYPES):
        messages.error(request, "Format file harus PDF, JPG, atau PNG.")
        return redirect("sale_detail", pk=pk)
    if f.size and f.size > PO_MAX_BYTES:
        messages.error(request, "Ukuran file maksimal 10 MB.")
        return redirect("sale_detail", pk=pk)
    with transaction.atomic():
        SalePOFile.store(sale, f.read(), name, ctype or "application/octet-stream")
    audit.log(request.user, "penjualan.po_unggah", sale, data={"file": name},
              reason=f"Unggah dokumen PO {sale.number}")
    messages.success(request, "Dokumen PO berhasil diunggah.")
    return redirect("sale_detail", pk=pk)


@capability_required("sales.view")
def sale_po_download(request, pk):
    from django.http import Http404, HttpResponse
    sale = get_object_or_404(Sale, pk=pk)
    check_sale_branch(request.user, sale)
    data = SalePOFile.read(sale)
    if not data:
        raise Http404("Tidak ada dokumen PO.")
    resp = HttpResponse(data, content_type=sale.po_file_type or "application/octet-stream")
    # nama file berasal dari unggahan user → buang tanda kutip, garis miring terbalik & ganti baris
    fname = "".join(ch for ch in (sale.po_file_name or f"PO-{sale.number}") if ch not in '"\\\r\n')
    resp["Content-Disposition"] = f'inline; filename="{fname}"'
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@require_POST
@capability_required("sales.manage")
def sale_po_remove(request, pk):
    sale = get_object_or_404(Sale, pk=pk)
    check_sale_branch(request.user, sale)
    if sale.po_file_name or SalePOFile.objects.filter(sale=sale).exists():
        old = sale.po_file_name
        with transaction.atomic():
            SalePOFile.store(sale, None, "", "")
        audit.log(request.user, "penjualan.po_hapus", sale, data={"file": old},
                  reason=f"Hapus dokumen PO {sale.number}")
        messages.success(request, "Dokumen PO dihapus.")
    return redirect("sale_detail", pk=pk)


# ------------------------------------------------------------------ Pembayaran


@capability_required("payments.add")
def payment_add(request, pk):
    sale = get_object_or_404(Sale, pk=pk)
    check_sale_branch(request.user, sale)
    if not sale.is_confirmed:
        messages.error(request, "Pembayaran hanya untuk penjualan yang sudah dikonfirmasi.")
        return redirect("sale_detail", pk=pk)
    from returns.services import customer_credit
    credit = customer_credit(sale.customer)
    amount = sale.balance_due
    if sale.terms.exists():                               # termin (project / DP barang): usul nominal = invoice termin yang belum dibayar
        from . import project
        amount = project.summary(sale)["unpaid_invoiced"] or amount
    form = PaymentForm(request.POST or None, balance=sale.balance_due, credit=credit,
                       initial={"date": timezone.localdate(), "amount": amount, "token": new_token()})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            p, created = services.add_payment(sale.pk, request.user, d["date"], d["amount"], d["method"],
                                              d.get("reference"), d.get("notes"), parse_token(d["token"]))
            if created:
                messages.success(request, f"Pembayaran {format_money(p.amount, currency=sale.currency)} dicatat.")
            else:
                messages.info(request, "Pembayaran ini sudah tercatat sebelumnya (tidak dicatat ganda).")
            return redirect("sale_detail", pk=pk)
        except BusinessError as e:
            form.add_error(None, e.message)
    return render(request, "sales/payment_form.html", {"form": form, "sale": sale, "credit": credit})


@require_POST
@capability_required("payments.void")
def payment_void(request, pk):
    p = get_object_or_404(Payment.objects.select_related("sale"), pk=pk)
    check_sale_branch(request.user, p.sale)
    try:
        _, changed = services.void_payment(pk, request.user, request.POST.get("reason"))
        messages.success(request, "Pembayaran dibatalkan (void)." if changed else "Pembayaran sudah dibatalkan sebelumnya.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("sale_detail", pk=p.sale_id)


@capability_required("sales.view")
def payment_list(request):
    qs = Payment.objects.filter(item_q("sale__")).select_related("sale", "sale__branch", "created_by")
    qs, bctx = sales_branch_filter(request, qs, "sale__branch")
    q = request.GET.get("q", "").strip()
    dfrom, dto = parse_date(request.GET.get("date_from")), parse_date(request.GET.get("date_to"))
    method = request.GET.get("method", "")
    show_void = request.GET.get("void", "")
    if q:
        qs = qs.filter(Q(sale__number__icontains=q) | Q(sale__customer_name__icontains=q) | Q(reference__icontains=q))
    if dfrom:
        qs = qs.filter(date__gte=dfrom)
    if dto:
        qs = qs.filter(date__lte=dto)
    if method:
        qs = qs.filter(method=method)
    if not show_void:
        qs = qs.filter(is_void=False)
    total = qs.filter(is_void=False).aggregate(s=Sum(sgd_expr("amount", "sale__")))["s"] or 0   # gabungan → S$
    if request.GET.get("export"):
        rows = [(p.date, p.sale.number, p.sale.customer_name, p.sale.branch.name if p.sale.branch else "",
                 p.get_method_display(), p.reference, p.sale.currency, p.amount,
                 "Void" if p.is_void else "Aktif", p.created_by.username if p.created_by else "") for p in qs]
        return export_table("pembayaran", ["Tanggal", "No. penjualan", "Pelanggan", "Cabang", "Metode", "Referensi", "Mata uang", "Nominal",
                                           "Status", "Dicatat oleh"], rows, request.GET.get("export"), "Pembayaran")
    return render(request, "sales/payment_list.html", {
        "page": paginate(request, qs), "q": q, "total": total, "method": method, "void": show_void,
        "date_from": request.GET.get("date_from", ""), "date_to": request.GET.get("date_to", ""),
        "methods": Payment.METHOD_CHOICES, **bctx,
    })


@require_POST
@capability_required("sales.manage")
def sale_po_info(request, pk):
    sale = get_object_or_404(Sale, pk=pk)
    check_sale_branch(request.user, sale)
    from core.utils import parse_date
    try:
        services.set_po_info(sale.pk, request.user, request.POST.get("customer_po", ""),
                             parse_date(request.POST.get("customer_po_date")))
        messages.success(request, "No. PO & Tgl PO disimpan.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("sale_detail", pk=pk)


@require_POST
@capability_required("sales.manage")
def sale_service(request, pk):
    """Aktif/nonaktifkan mode jasa (Berita Acara, tanpa surat jalan)."""
    sale = get_object_or_404(Sale, pk=pk)
    check_sale_branch(request.user, sale)
    from core.utils import parse_date
    try:
        on = request.POST.get("on") == "1"
        services.set_service(sale.pk, request.user, on, request.POST.get("ba_number", ""),
                             parse_date(request.POST.get("ba_date")))
        messages.success(request, "Mode jasa aktif: pakai Berita Acara + Invoice, tanpa surat jalan." if on
                         else "Mode jasa dimatikan — penjualan kembali memakai surat jalan.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("sale_detail", pk=pk)


@capability_required("sales.view")
def sale_berita_acara(request, pk):
    """Berita Acara (serah terima pekerjaan jasa) sebagai PDF."""
    from django.conf import settings
    from django.http import HttpResponse
    from django.template.loader import render_to_string

    from core.letterhead import letterhead
    sale = get_object_or_404(Sale.objects.select_related("customer", "salesperson", "created_by"), pk=pk)
    check_sale_branch(request.user, sale)
    if sale.status != Sale.CONFIRMED or not sale.service_only:
        messages.error(request, "Berita Acara hanya untuk penjualan jasa yang sudah dikonfirmasi.")
        return redirect("sale_detail", pk=pk)
    ctx = {"sale": sale, "lines": sale.lines.all(), "co": CompanySetting.get(),
           "ba_number": sale.ba_number or sale.number, "ba_date": sale.ba_date or timezone.localdate(),
           "signer": sale.salesperson or sale.created_by}
    ctx.update(letterhead(True))
    html = render_to_string("sales/berita_acara.html", ctx, request=request)
    from weasyprint import HTML
    pdf = HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf()
    name = f"BA {ctx['ba_number']} - {sale.customer_name}".replace('"', "").replace("/", "-")[:120]
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'{"inline" if request.GET.get("inline") else "attachment"}; filename="{name}.pdf"'
    return resp
