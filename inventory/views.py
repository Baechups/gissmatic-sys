import os
import tempfile
import uuid

from django.contrib import messages
from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import audit
from core.exceptions import BusinessError
from core.export import export_table
from core.idempotency import DuplicateSubmission, claim, new_token, parse_token
from core.models import Warehouse
from core.permissions import can, capability_required
from core.utils import paginate, parse_date

from . import services, sold
from .forms import MOVEMENT_KINDS, CategoryForm, MovementForm, ProductForm
from .models import Category, Product, StockLevel, StockMovement


def _product(request, pk, **kw):
    return get_object_or_404(Product.objects.select_related("category"), pk=pk, **kw)


@capability_required("stock.view")
def product_list(request):
    qs = Product.objects.select_related("category")
    q = request.GET.get("q", "").strip()
    cat = request.GET.get("category", "")
    status = request.GET.get("status", "active")
    low = request.GET.get("low", "")
    if q:
        qs = qs.filter(Q(sku__icontains=q) | Q(name__icontains=q) | Q(description__icontains=q))
    if cat:
        qs = qs.filter(category_id=cat)
    if status == "nonstock":
        qs = qs.filter(track_stock=False)
    else:
        qs = qs.filter(track_stock=True)
    if status == "active":
        qs = qs.filter(is_active=True)
    elif status == "inactive":
        qs = qs.filter(is_active=False)
    nonstock_hits = []
    if q and status != "nonstock":      # barang non-stok tidak tampil di sini → beri tahu bila ada yang cocok (v1.10.14)
        nonstock_hits = list(Product.objects.filter(track_stock=False).filter(
            Q(sku__icontains=q) | Q(name__icontains=q) | Q(description__icontains=q)).order_by("sku").values_list("sku", flat=True)[:6])
    all_wh = list(Warehouse.objects.filter(is_active=True))
    # Filter gudang: kosong = semua gudang (semua kolom); dipilih = fokus 1 gudang
    gudang = request.GET.get("gudang", "")
    sel_wh = next((w for w in all_wh if str(w.pk) == gudang), None)
    warehouses = [sel_wh] if sel_wh else all_wh   # kolom yang ditampilkan
    show_all = request.GET.get("all", "")
    if low:
        qs = qs.filter(min_stock__gt=0, levels__qty__lte=F("min_stock"), levels__warehouse__in=warehouses).distinct()
    if sel_wh and not show_all and not low:
        # Fokus satu gudang: hanya barang yang ada stok / pernah bergerak di gudang itu
        qs = qs.filter(Q(levels__warehouse=sel_wh, levels__qty__gt=0)
                       | Q(movements__warehouse=sel_wh)).distinct()
    period = request.GET.get("sold") if request.GET.get("sold") in dict(sold.PERIODS) else sold.DEFAULT
    qs = sold.annotate(qs, period)               # kolom Terjual (v1.10.70)
    sort = request.GET.get("sort", "")
    if sort == "sold":
        qs = qs.order_by("-sold", "sku")
    if request.GET.get("export"):
        products = list(qs)
        matrix = services.stock_matrix(products, warehouses)
        rows = []
        for p in products:
            per = [matrix.get(p.pk, {}).get(w.pk, 0) for w in warehouses]
            rows.append([p.sku, p.name, p.category.name if p.category else "", p.unit, *per, sum(per), p.sold,
                         p.min_stock, "Aktif" if p.is_active else "Nonaktif", p.stock_note])
        headers = ["SKU", "Nama", "Kategori", "Satuan", *[f"Stok {w.name}" for w in warehouses], "Total stok",
                   sold.label(period), "Min. stok (per gudang)", "Status", "Catatan gudang"]
        from . import outflow
        return export_table("stok-barang", headers, rows,
                            request.GET.get("export"), "Stok",
                            extra_sheets=[("Pengurangan", outflow.HEADERS, outflow.rows(products, warehouses))])
    page = paginate(request, qs)
    can_delete = can(request.user, "stock.delete")
    if can_delete:
        from .deletion import blockers
        why = blockers(list(page))
        for p in page:
            p.delete_block = why[p.pk]
    matrix = services.stock_matrix(list(page), warehouses)
    from .booking import booked_map
    booked = booked_map(list(page), warehouses)
    for p in page:
        p.stock = [(w, matrix.get(p.pk, {}).get(w.pk, 0), booked.get((p.pk, w.pk))) for w in warehouses]
        p.total_stock = sum(x[1] for x in p.stock)
        p.any_low = p.min_stock > 0 and any(x[1] <= p.min_stock for x in p.stock)
    can_manage = can(request.user, "stock.manage")
    return render(request, "inventory/product_list.html", {
        "update_mode": can_manage and request.GET.get("update") == "1", "back_url": _without_update(request),
        "here": request.get_full_path(), "nonstock_hits": nonstock_hits, "can_delete": can_delete,
        "page": page, "q": q, "category": cat, "status": status, "low": low, "show_all": show_all,
        "categories": Category.objects.all(), "warehouses": warehouses,
        "all_warehouses": all_wh, "gudang": gudang, "sel_wh": sel_wh,
        "sold_periods": sold.PERIODS, "sold_period": period, "sold_label": sold.label(period), "sort": sort,
        "can_manage": can_manage,
    })


def _without_update(request):
    """URL halaman ini tanpa ?update=1 (kembali dari mode Update stok)."""
    params = request.GET.copy()
    params.pop("update", None)
    return request.path + ("?" + params.urlencode() if params else "")


@capability_required("stock.manage")
def product_form(request, pk=None):
    obj = _product(request, pk) if pk else None
    # Tambah barang dengan SKU yang sudah ada sebagai barang non-stok (dari penjualan/penawaran) + dicentang
    # "Jadikan barang stok" → barang itu yang diperbarui & dijadikan barang stok (v1.10.14)
    takeover = None
    if request.method == "POST" and not obj and request.POST.get("takeover") == "1":
        sku = request.POST.get("sku", "").strip()
        takeover = Product.objects.filter(sku__iexact=sku, track_stock=False).first() if sku else None
    target = obj or takeover
    was_nonstock = bool(target and not target.track_stock)
    fields = ["sku", "name", "category", "unit", "min_stock", "stock_note", "track_stock", "is_active"]
    before = {f: str(getattr(target, f)) for f in fields} if target else None
    form = ProductForm(request.POST or None, instance=target)
    if takeover:
        form.fields.pop("track_stock", None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            p = form.save()
            if takeover and not p.track_stock:
                p.track_stock = True
                p.save(update_fields=["track_stock"])
            services.ensure_levels(p)
            after = {f: str(getattr(p, f)) for f in fields}
            action = "barang.ubah" if obj else ("barang.jadi_stok" if takeover else "barang.buat")
            audit.log(request.user, action, p, data={"sebelum": before, "sesudah": after})
        if was_nonstock and p.track_stock:
            messages.success(request, f"{p.sku} (sebelumnya barang non-stok dari penjualan/penawaran) sekarang barang stok.")
        else:
            messages.success(request, f"Barang {p.sku} disimpan.")
        if not obj or (was_nonstock and p.track_stock):
            messages.info(request, "Catat stok awal barang ini melalui tombol 'Stok awal'.")
        from django.urls import reverse
        return redirect(reverse("product_detail", args=[p.pk]))
    return render(request, "inventory/product_form.html", {"form": form, "obj": obj})


@require_POST
@capability_required("stock.manage")
def product_note(request, pk):
    """Ubah catatan gudang langsung dari daftar Barang & Stok (v1.10.13)."""
    from django.urls import reverse

    from core.utils import safe_next
    p = _product(request, pk)
    before = p.stock_note
    p.stock_note = " ".join(request.POST.get("stock_note", "").split())[:200]
    if p.stock_note != before:
        p.save(update_fields=["stock_note", "updated_at"])
        audit.log(request.user, "barang.catatan", p, data={"sebelum": before, "sesudah": p.stock_note})
        messages.success(request, f"Catatan gudang {p.sku} " + ("disimpan." if p.stock_note else "dihapus."))
    return redirect(safe_next(request.POST.get("next"), reverse("product_list")))


def _delete_ctx(user, p):
    if not can(user, "stock.delete"):
        return {"can_delete": False}
    from .deletion import blockers
    return {"can_delete": True, "delete_block": blockers([p])[p.pk]}


def _delete_messages(request, deleted, skipped):
    def names(xs):
        return ", ".join(xs[:10]) + (f" dan {len(xs) - 10} lainnya" if len(xs) > 10 else "")
    if deleted:
        messages.success(request, f"{len(deleted)} barang dihapus: {names(deleted)}.")
    if skipped:
        messages.warning(request, f"{len(skipped)} barang dilewati: " + names([f"{sku} ({why})" for sku, why in skipped])
                         + ". Barang yang sudah punya stok/riwayat tidak bisa dihapus — nonaktifkan lewat Ubah data.")


@require_POST
@capability_required("stock.delete")
def product_bulk_delete(request):
    """Hapus massal barang yang dicentang di daftar Barang & Stok (v1.10.15)."""
    from django.urls import reverse

    from core.utils import safe_next

    from .deletion import delete_products
    ids = [int(x) for x in request.POST.getlist("ids") if x.isdigit()][:500]
    deleted, skipped = delete_products(ids, request.user)
    _delete_messages(request, deleted, skipped)
    return redirect(safe_next(request.POST.get("next"), reverse("product_list")))


@require_POST
@capability_required("stock.delete")
def product_delete(request, pk):
    """Hapus satu barang dari halaman detail (v1.10.15)."""
    from django.urls import reverse

    from .deletion import delete_products
    p = _product(request, pk)
    deleted, skipped = delete_products([p.pk], request.user)
    _delete_messages(request, deleted, skipped)
    if deleted:
        return redirect(reverse("product_list"))
    return redirect(reverse("product_detail", args=[pk]))


def _sold_customers(request, p):
    """Tabel Terjual ke pelanggan di detail barang (v1.10.71); ?cust=month|year|all."""
    period = request.GET.get("cust") if request.GET.get("cust") in dict(sold.CUSTOMER_PERIODS) else sold.DEFAULT
    rows = sold.by_customer(p, period, request.user)
    return {"cust_rows": rows, "cust_period": period, "cust_periods": sold.CUSTOMER_PERIODS,
            "cust_total": {"qty": sum(r["qty"] for r in rows), "n": sum(r["n"] for r in rows),
                           "amount": sum(r["amount"] for r in rows)}}


@capability_required("stock.view")
def product_detail(request, pk):
    p = _product(request, pk)
    services.ensure_levels(p)
    levels = (StockLevel.objects.filter(product=p).select_related("warehouse")
              .order_by("warehouse__code"))
    movements = StockMovement.objects.filter(product=p).select_related("warehouse", "created_by", "sale_line__sale",
                                                                       "receipt_line")
    can_manage = can(request.user, "stock.manage")
    from .booking import active as active_bookings
    from .booking import booked_map, can_book
    bookings = list(active_bookings().filter(product=p).select_related("warehouse", "quotation", "sale", "created_by", "receipt_line__receipt"))
    booked = booked_map([p])
    for lv in levels:
        lv.booked = booked.get((p.pk, lv.warehouse_id))
        lv.available = lv.qty - (lv.booked or 0)
    for b in bookings:
        b.can_release = can_book(request.user, b.warehouse)
    book_whs = sorted((lv for lv in levels if p.track_stock and can_book(request.user, lv.warehouse)),
                      key=lambda lv: (-lv.available, lv.warehouse.code))   # stok terbanyak dulu
    import datetime as _dt

    from core.branchscope import sales_locked

    # nomor penjualan di riwayat/booking hanya jadi link bila user boleh membukanya (cabang lain → teks saja, bukan 403)
    lock = request.user.branch_id if sales_locked(request.user) else None
    can_sales = can(request.user, "sales.view")
    def opens(sale):
        return bool(sale) and can_sales and (lock is None or sale.branch_id == lock)
    page = paginate(request, movements, 20)
    page.object_list = list(page.object_list)
    for m in page.object_list:
        m.sale_link = opens(m.sale_line.sale if m.sale_line_id else None)
    for b in bookings:
        b.sale_link = opens(b.sale)
    return render(request, "inventory/product_detail.html", {
        "p": p, "levels": levels, "page": page, "bookings": bookings,
        "sold": sold.summary(p), "year": timezone.localdate().year, **_sold_customers(request, p),
        "book_whs": book_whs, "book_until": timezone.localdate() + _dt.timedelta(days=7),
        "update_mode": can_manage and request.GET.get("update") == "1", "back_url": _without_update(request),
        "can_manage": can_manage, **_delete_ctx(request.user, p),
    })


@require_POST
@capability_required("stock.view")
def product_booking(request, pk):
    """Booking stok manual dari detail barang (untuk siapa, qty, gudang, berlaku s/d)."""
    from decimal import Decimal, InvalidOperation

    from .booking import book_manual
    p = _product(request, pk)
    wh = get_object_or_404(Warehouse, pk=request.POST.get("warehouse") or 0)
    back = f"/barang/{p.pk}/"
    try:
        qty = Decimal((request.POST.get("qty") or "0").replace(",", "."))
    except InvalidOperation:
        messages.error(request, "Qty tidak valid.")
        return redirect(back)
    try:
        b = book_manual(request.user, p, wh, qty, request.POST.get("for_whom"), parse_date(request.POST.get("valid_until")))
        messages.success(request, f"{b.qty.normalize()} {p.unit} {p.sku} dibooking untuk {b.customer_name} "
                         f"di {wh.name} s/d {b.valid_until:%d-%m-%Y}.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect(back)


@require_POST
@capability_required("stock.view")
def booking_release(request, pk):
    from .booking import release_one
    from .models import StockBooking
    b = get_object_or_404(StockBooking.objects.select_related("warehouse"), pk=pk)
    release_one(request.user, b.pk)
    messages.success(request, "Booking dilepas — stok kembali tersedia.")
    from core.utils import safe_next
    return redirect(safe_next(request.POST.get("next"), f"/barang/{b.product_id}/"))


@require_POST
@capability_required("stock.manage")
def stock_update(request):
    """Update stok dari daftar Barang & Stok / detail barang: qty diganti dengan angka baru (bukan ditambah).
    Field: q-<barang>-<gudang> = qty baru, old-<barang>-<gudang> = qty saat halaman dibuka."""
    from decimal import Decimal, InvalidOperation

    from core.utils import safe_next
    whs = {w.pk: w for w in Warehouse.objects.all()}
    wanted = []
    for key, val in request.POST.items():
        parts = key.split("-")
        if len(parts) != 3 or parts[0] != "q" or not (parts[1].isdigit() and parts[2].isdigit()):
            continue
        val = (val or "").strip().replace(",", ".")
        old = (request.POST.get(f"old-{parts[1]}-{parts[2]}") or "").strip()
        if val == "" or val == old:
            continue
        try:
            new_q, old_q = Decimal(val), (Decimal(old) if old else None)
        except InvalidOperation:
            messages.error(request, f"Angka stok tidak valid: {val}")
            return redirect(safe_next(request.POST.get("next"), "/barang/"))
        if int(parts[2]) in whs and old_q != new_q:
            wanted.append((int(parts[1]), int(parts[2]), old_q, new_q))
    products = Product.objects.in_bulk({w[0] for w in wanted})
    changes = [(products[p], whs[w], o, n) for p, w, o, n in wanted if p in products]
    back = safe_next(request.POST.get("next"), "/barang/")
    if not changes:
        messages.info(request, "Tidak ada stok yang diubah.")
        return redirect(back)
    try:
        done, skipped = services.set_counts(request.user, changes, request.POST.get("reason"))
    except BusinessError as e:
        messages.error(request, e.message)
        return redirect(back)
    if done:
        messages.success(request, f"Stok diperbarui ({done} perubahan). Selisihnya tercatat di Riwayat Pergerakan.")
    if skipped:
        messages.warning(request, "Dilewati karena stok sudah berubah sejak halaman dibuka, cek lalu ulangi: "
                         + "; ".join(skipped))
    return redirect(back)


@capability_required("stock.manage")
def movement_new(request, kind):
    if kind not in MOVEMENT_KINDS:
        messages.error(request, "Jenis pergerakan tidak dikenal.")
        return redirect("product_list")
    initial = {"token": new_token()}
    if request.GET.get("product"):
        initial["product"] = request.GET["product"]
    if request.GET.get("warehouse"):
        initial["warehouse"] = request.GET["warehouse"]
    form = MovementForm(request.POST or None, kind=kind, initial=initial)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        u = request.user
        try:
            with transaction.atomic():
                claim(parse_token(d["token"]), u, ref=f"stok.{kind}")
                p, wh = d["product"], d["warehouse"]
                if kind == "opening":
                    services.record_opening(p, wh, d["qty"], u, d.get("reason"))
                elif kind == "in":
                    services.stock_in(p, wh, d["qty"], u, d.get("reference"), d.get("reason"))
                elif kind == "out":
                    services.stock_out(p, wh, d["qty"], u, d.get("reference"), d.get("reason"))
                elif kind == "adjust":
                    services.adjust_to_count(p, wh, d["qty"], u, d.get("reason"), d.get("reference"))
                elif kind == "transfer":
                    services.transfer(p, wh, d["to_warehouse"], d["qty"], u, d.get("reason"), d.get("reference"))
            messages.success(request, f"{MOVEMENT_KINDS[kind]} untuk {p.sku} berhasil dicatat.")
            from django.urls import reverse
            if request.POST.get("again"):
                return redirect(reverse("movement_new", args=[kind]))
            return redirect(reverse("product_detail", args=[p.pk]))
        except DuplicateSubmission as e:
            messages.info(request, f"{e} Tidak ada pencatatan ganda.")
            return redirect("product_detail", pk=d["product"].pk)
        except BusinessError as e:
            form.add_error(None, e.message)  # token belum terpakai (transaksi dibatalkan)
    # informasi stok saat ini untuk ditampilkan di form
    levels = {}
    for lv in StockLevel.objects.select_related("warehouse").filter(product__is_active=True):
        levels.setdefault(str(lv.product_id), {})[str(lv.warehouse_id)] = str(lv.qty)
    return render(request, "inventory/movement_form.html", {
        "form": form, "kind": kind, "title": MOVEMENT_KINDS[kind], "levels": levels,
    })


@capability_required("stock.view")
def movement_list(request):
    qs = StockMovement.objects.select_related("product", "warehouse", "created_by")
    q = request.GET.get("q", "").strip()
    wh = request.GET.get("warehouse", "")
    mtype = request.GET.get("type", "")
    dfrom = parse_date(request.GET.get("date_from"))
    dto = parse_date(request.GET.get("date_to"))
    if q:
        qs = qs.filter(Q(product__sku__icontains=q) | Q(product__name__icontains=q) | Q(reference__icontains=q))
    if wh:
        qs = qs.filter(warehouse_id=wh)
    if mtype:
        qs = qs.filter(movement_type=mtype)
    if dfrom:
        qs = qs.filter(created_at__date__gte=dfrom)
    if dto:
        qs = qs.filter(created_at__date__lte=dto)
    if request.GET.get("export"):
        rows = [(m.created_at, m.product.sku, m.product.name, m.warehouse.name, m.get_movement_type_display(),
                 m.qty_change, m.balance_after, m.product.unit, m.reference, m.reason,
                 m.created_by.username if m.created_by else "") for m in qs[:20000]]
        return export_table("pergerakan-stok", ["Waktu", "SKU", "Nama", "Gudang", "Jenis", "Perubahan", "Saldo setelah",
                                                "Satuan", "Referensi", "Alasan", "Dicatat oleh"], rows,
                            request.GET.get("export"), "Pergerakan")
    return render(request, "inventory/movement_list.html", {
        "page": paginate(request, qs, 30), "q": q, "warehouse": wh, "type": mtype,
        "date_from": request.GET.get("date_from", ""), "date_to": request.GET.get("date_to", ""),
        "warehouses": Warehouse.objects.all(), "types": StockMovement.TYPE_CHOICES,
    })


@capability_required("stock.manage")
def category_list(request):
    from django.db.models import Count
    from django.urls import reverse
    form = CategoryForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        c = form.save()
        audit.log(request.user, "barang.kategori_buat", c)
        messages.success(request, f"Kategori {c.name} ditambahkan.")
        return redirect(reverse("category_list"))
    cats = Category.objects.annotate(n=Count("product", distinct=True))
    return render(request, "inventory/category_list.html", {"form": form, "categories": cats})


@capability_required("stock.view")
def low_stock(request):
    return render(request, "inventory/low_stock.html", {
        "levels": services.low_stock_levels()})


# ---- Ganti deskripsi barang massal (Excel/CSV) ----
_DESC_DIR = os.path.join(tempfile.gettempdir(), "gissmatic-uploads")


@capability_required("stock.manage")
def product_desc_template(request):
    """Excel daftar barang (yang ada stok, atau semua dengan ?all=1) untuk diisi kolom Deskripsi baru."""
    import openpyxl
    from django.http import HttpResponse
    from openpyxl.styles import Font, PatternFill
    qs = Product.objects.select_related("category").order_by("sku")
    if not request.GET.get("all"):
        qs = qs.filter(levels__qty__gt=0).distinct()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "DESKRIPSI"
    ws.append(["SKU", "Nama sekarang", "Kategori", "Deskripsi baru"])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="0F3D34")
    for p in qs:
        ws.append([p.sku, p.name, p.category.name if p.category else "", ""])
    for col, w in zip("ABCD", (24, 50, 22, 90)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    resp = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="deskripsi-barang.xlsx"'
    wb.save(resp)
    return resp


@capability_required("stock.manage")
def product_desc_upload(request):
    from django.urls import reverse

    from . import descupdate
    back = reverse("product_list")
    result, token, error = None, None, ""
    store = request.session.get("desc_upload", {})
    if request.method == "POST" and request.POST.get("confirm"):
        token = request.POST["confirm"]
        info = store.get(token)
        if not info or not os.path.exists(info["path"]):
            messages.error(request, "File sementara sudah tidak ada. Unggah ulang.")
            return redirect(reverse("product_desc_upload"))
        pairs, _ = descupdate.parse(info["path"], info["name"])
        n = descupdate.apply(descupdate.plan(pairs)["changes"], request.user)
        os.unlink(info["path"])
        store.pop(token, None)
        request.session["desc_upload"] = store
        messages.success(request, f"Deskripsi {n} barang diperbarui. Kode barang (SKU) tidak berubah.")
        return redirect(back)
    if request.method == "POST":
        f = request.FILES.get("file")
        if not f or not f.name.lower().endswith((".xlsx", ".xlsm", ".csv")):
            error = "Pilih file Excel (.xlsx) atau CSV."
        elif f.size > 20 * 1024 * 1024:
            error = "Maksimal 20 MB."
        else:
            os.makedirs(_DESC_DIR, exist_ok=True)
            token = uuid.uuid4().hex
            ext = os.path.splitext(f.name)[1].lower()
            ext = ext if ext in (".xlsx", ".xlsm", ".csv") else ".xlsx"
            path = os.path.join(_DESC_DIR, "desc-" + token + ext)
            with open(path, "wb") as out:
                for chunk in f.chunks():
                    out.write(chunk)
            try:
                pairs, warnings = descupdate.parse(path, f.name)
                result = descupdate.plan(pairs)
                result["warnings"] = warnings
                result["file_name"] = f.name
                result["preview"] = result["changes"][:200]
                store[token] = {"path": path, "name": f.name}
                request.session["desc_upload"] = store
            except Exception as e:  # noqa: BLE001
                os.unlink(path)
                error = f"File tidak bisa dibaca: {e}"
                result, token = None, None
    return render(request, "inventory/desc_upload.html", {"result": result, "token": token, "error": error,
                                                          "back": back})


@capability_required("stock.manage")
def stock_update_template(request):
    """Format update stok: SKU, Nama, Satuan, Stok sekarang di gudang terpilih — edit kolom Stok lalu upload lagi."""
    if not (request.GET.get("gudang") or "").isdigit():   # diklik sebelum memilih gudang → kembali, bukan 404
        from django.urls import reverse

        messages.error(request, "Pilih gudang dulu, lalu klik Unduh format.")
        return redirect(reverse("stock_import") + "?mode=update")
    wh = get_object_or_404(Warehouse, pk=request.GET.get("gudang"))
    levels = (StockLevel.objects.filter(warehouse=wh, product__is_active=True).select_related("product")
              .order_by("product__sku"))
    rows = [[lv.product.sku, lv.product.name, lv.product.unit, lv.qty] for lv in levels]
    return export_table(f"update-stok-{wh.code.lower()}", ["SKU", "Nama", "Satuan", "Stok"], rows, "xlsx",
                        f"Stok {wh.name}")


@capability_required("stock.manage")
def stock_import(request):
    """Impor stok awal dari Excel/CSV (web). Pilih gudang tujuan; pratinjau → simpan."""
    import os
    import uuid

    from django.urls import reverse

    from . import stockimport
    wh_list = list(Warehouse.objects.filter(is_active=True))
    back = reverse("product_list")
    result, token, error = None, None, ""
    store = request.session.get("stock_import", {})
    mode = "update" if (request.POST.get("mode") or request.GET.get("mode")) == "update" else "awal"
    if request.method == "POST" and request.POST.get("confirm"):
        token = request.POST["confirm"]
        info = store.get(token)
        wh = next((w for w in wh_list if str(w.pk) == request.POST.get("gudang")), None)
        if not info or not os.path.exists(info["path"]) or wh is None:
            messages.error(request, "Sesi impor kedaluwarsa atau gudang tidak dipilih. Unggah ulang.")
            return redirect(reverse("stock_import"))
        rows, _ = stockimport.parse(info["path"], info["name"])
        if info.get("mode") == "update":
            done, skipped, created = stockimport.apply_update(rows, wh, request.user, info.get("snapshot") or {},
                                                              request.POST.get("reason", "").strip())
            os.unlink(info["path"])
            store.pop(token, None)
            request.session["stock_import"] = store
            messages.success(request, f"Update stok {wh.name} selesai: {done} stok diganti"
                             + (f", {created} barang baru dibuat" if created else "") + ".")
            if skipped:
                messages.warning(request, "Dilewati karena stok berubah sejak dicek, ulangi untuk barang ini: "
                                 + "; ".join(skipped[:20]))
            return redirect(reverse("product_list") + f"?gudang={wh.pk}")
        st = stockimport.apply(rows, wh, request.user, reason=f"Impor stok awal {wh.name}")
        os.unlink(info["path"])
        store.pop(token, None)
        request.session["stock_import"] = store
        messages.success(request, f"Impor selesai ke {wh.name}: {st['baru']} barang baru, "
                         f"{st['stok_dicatat']} stok dicatat, {st['stok_dilewati']} dilewati (sudah ada stok).")
        return redirect(reverse("product_list") + f"?gudang={wh.pk}")
    if request.method == "POST":
        f = request.FILES.get("file")
        wh = next((w for w in wh_list if str(w.pk) == request.POST.get("gudang")), None)
        if not f or not f.name.lower().endswith((".xlsx", ".xlsm", ".xls", ".csv")):
            error = "Pilih file Excel (.xlsx/.xls) atau CSV."
        elif wh is None:
            error = "Pilih gudang tujuan dulu."
        elif f.size > 20 * 1024 * 1024:
            error = "Maksimal 20 MB."
        else:
            os.makedirs(_DESC_DIR, exist_ok=True)
            token = uuid.uuid4().hex
            ext = os.path.splitext(f.name)[1].lower()
            ext = ext if ext in (".xlsx", ".xlsm", ".xls", ".csv") else ".xlsx"
            path = os.path.join(_DESC_DIR, "stok-" + token + ext)
            with open(path, "wb") as out:
                for chunk in f.chunks():
                    out.write(chunk)
            try:
                rows, warnings = stockimport.parse(path, f.name)
                if mode == "update":
                    result = stockimport.plan_update(rows, wh)
                    snapshot = {c["sku"].upper(): str(c["cur"]) for c in result["changes"]}
                else:
                    result, snapshot = stockimport.plan(rows, wh), None
                result["warnings"] = warnings
                result["file_name"] = f.name
                result["wh"] = wh
                store[token] = {"path": path, "name": f.name, "mode": mode, "snapshot": snapshot}
                request.session["stock_import"] = store
            except Exception as e:  # noqa: BLE001
                os.unlink(path)
                error = f"File tidak bisa dibaca: {e}"
                result, token = None, None
    return render(request, "inventory/stock_import.html", {
        "result": result, "token": token, "error": error, "back": back, "mode": mode,
        "warehouses": wh_list, "sel_wh_id": request.POST.get("gudang", "")})


@require_POST
@capability_required("stock.manage")
def product_locations(request, pk):
    """Simpan kolom Lokasi rak di tabel Stok per gudang (detail barang). Field: loc-<gudang>."""
    p = _product(request, pk)
    levels = StockLevel.objects.filter(product=p).select_related("warehouse", "product")
    changed = sum(services.set_location(request.user, lv, request.POST[f"loc-{lv.warehouse_id}"])
                  for lv in levels if f"loc-{lv.warehouse_id}" in request.POST)
    if changed:
        messages.success(request, f"Lokasi rak {p.sku} tersimpan.")
    else:
        messages.info(request, "Lokasi rak tidak berubah.")
    return redirect(reverse("product_detail", args=[p.pk]))
