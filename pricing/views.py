from decimal import Decimal

from django import forms
from django.contrib import messages
from django.db.models import Q
from django.shortcuts import redirect, render

from core.forms import StyledForm
from core.models import CompanySetting
from core.permissions import can, capability_required
from core.utils import paginate

from . import services
from .models import PriceListItem
from .parsers import PriceListError, parse_file


class PriceUploadForm(StyledForm):
    file = forms.FileField(label="File price list",
                           help_text="PDF PRICE FA (EUR), PDF PRICE LIST CP TERBARU (EUR, kolom P1 terbaru), "
                                     "PDF NET PRICE INOVANCE (Rupiah), Excel PL FA CP, atau CSV.")
    dry_run = forms.BooleanField(label="Cek dulu saja (belum disimpan)", required=False, initial=True)

    def clean_file(self):
        f = self.cleaned_data["file"]
        if f.size > 20 * 1024 * 1024:
            raise forms.ValidationError("Maksimal 20 MB.")
        if not f.name.lower().endswith((".pdf", ".xlsx", ".xlsm", ".csv")):
            raise forms.ValidationError("Gunakan PDF, Excel (.xlsx) atau CSV.")
        return f


def _from_own_page(request):
    """Kurs perusahaan hanya disimpan bila form dikirim dari halaman ERP sendiri (v1.10.88) — link dari luar
    (email/WA/situs lain) hanya menghitung, tidak mengubah kurs."""
    site = request.headers.get("Sec-Fetch-Site")
    if site:
        return site == "same-origin"
    from urllib.parse import urlsplit
    return urlsplit(request.headers.get("Referer", "")).netloc == request.get_host()


@capability_required("pricelist.view")
def pricelist(request):
    co = CompanySetting.get()
    qs = PriceListItem.objects.all()
    q = request.GET.get("q", "").strip()
    brand = request.GET.get("brand", "")
    if q:
        for t in q.split():
            qs = qs.filter(Q(sku__icontains=t) | Q(sku_key__icontains=t.replace("-", "").upper())
                           | Q(description__icontains=t))
    if brand:
        qs = qs.filter(brand=brand)
    from . import levels
    try:
        rate = Decimal(request.GET.get("kurs") or co.eur_rate)
        level = int(request.GET.get("level") or co.default_price_level)
        minus = Decimal(request.GET.get("minus") or co.default_price_minus)
        up = levels.parse_up(request.GET.get("up"))
        up = levels.user_up(request.user, co) if up is None else up
        factor = Decimal(request.GET.get("faktor") or co.price_factor) if level == 0 else \
            levels.level_factor(level, minus, co.price_level_step, up)
    except Exception:  # noqa: BLE001
        rate, level, minus, up = co.eur_rate, 1, Decimal(0), Decimal(0)
        factor = levels.level_factor(1, 0, co.price_level_step)
    rate_saved = False
    can_save_rate = can(request.user, "pricelist.manage")
    if can_save_rate and request.GET.get("kurs") and rate > 0 and rate != co.eur_rate and _from_own_page(request):
        # Kurs disimpan sebagai kurs perusahaan (dipakai lagi setelah logout & jadi default penawaran/penjualan baru)
        from django.utils import timezone

        from core import audit
        old = co.eur_rate
        co.eur_rate = rate.quantize(Decimal("0.01"))
        co.eur_rate_updated_at = timezone.now()
        co.eur_rate_updated_by = request.user
        co.save(update_fields=["eur_rate", "eur_rate_updated_at", "eur_rate_updated_by"])
        audit.log(request.user, "pengaturan.kurs_eur", co, data={"sebelum": str(old), "sesudah": str(co.eur_rate)})
        rate_saved = True
    page = paginate(request, qs, 50)
    for it in page:
        it.sell = services.sell_price(it.price, it.currency, rate, factor, co.price_round_to)
        it.level_price = it.price * factor
    form = PriceUploadForm() if can(request.user, "pricelist.manage") else None
    return render(request, "pricing/list.html", {
        "page": page, "q": q, "brand": brand, "rate": rate, "rate_saved": rate_saved, "can_save_rate": can_save_rate, "factor": factor, "co": co, "form": form,
        "level": str(level), "minus": format(minus.normalize(), "f"), "level_choices": levels.LEVELS,
        "minus_choices": levels.MINUS, "level_label": levels.label(level, minus, up),
        "up": format(up.normalize(), "f").replace(".", ","),
        "brands": PriceListItem.objects.values_list("brand", flat=True).distinct().order_by("brand"),
        "total": PriceListItem.objects.count()})


@capability_required("pricelist.manage")
def pricelist_upload(request):
    form = PriceUploadForm(request.POST or None, request.FILES or None)
    result = None
    if request.method == "POST" and form.is_valid():
        f = form.cleaned_data["file"]
        try:
            rows = parse_file(f, f.name)
            dry = form.cleaned_data.get("dry_run")
            result = services.import_rows(rows, request.user, dry_run=dry)
            result["rows"] = len(rows)
            result["dry_run"] = dry
            result["sample"] = rows[:8]
            result["sources"] = sorted({r["source"] for r in rows})
            if not dry:
                messages.success(request, f"Price list disimpan: {result['created']} baru, {result['updated']} diubah.")
                return redirect("pricelist")
        except PriceListError as e:
            form.add_error("file", str(e))
    return render(request, "pricing/upload.html", {"form": form, "result": result})
