import datetime as dt

from django.core.paginator import Paginator
from django.utils import timezone


PER_PAGE_CHOICES = (10, 25, 50, 100)
# Dokumen cetak & ekspor selalu berbahasa Inggris (tidak lewat katalog terjemahan)
MONTHS = ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def long_date(d):
    """7 December 2026 — tanggal di dokumen cetak."""
    return f"{d.day} {MONTHS[d.month]} {d.year}" if d else "-"


def paginate(request, qs, per_page=25):
    """Paginasi daftar. Jumlah per halaman bisa dipilih user (?per=10/25/50/100) dan diingat di sesi,
    jadi tetap terbawa saat pindah halaman atau memakai filter."""
    raw = request.GET.get("per")
    if raw and raw.isdigit() and int(raw) in PER_PAGE_CHOICES:
        request.session["per_page"] = int(raw)
    chosen = request.session.get("per_page") if hasattr(request, "session") else None
    p = Paginator(qs, chosen if chosen in PER_PAGE_CHOICES else per_page)
    page = p.get_page(request.GET.get("page"))
    page.per_choices = sorted(set(PER_PAGE_CHOICES) | {p.per_page})
    page.links = list(p.get_elided_page_range(page.number, on_each_side=1, on_ends=1))
    return page


def parse_date(value, default=None):
    if not value:
        return default
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return default


def month_bounds(year, month):
    start = dt.date(year, month, 1)
    end = (dt.date(year + (month == 12), month % 12 + 1, 1) - dt.timedelta(days=1))
    return start, end


def date_range_from_request(request, default="month"):
    """Membaca preset (today / month / custom) dan rentang tanggal dari query string."""
    today = timezone.localdate()
    preset = request.GET.get("preset") or default
    if preset == "today":
        return "today", today, today
    if preset == "custom":
        start = parse_date(request.GET.get("date_from"), today.replace(day=1))
        end = parse_date(request.GET.get("date_to"), today)
        if end < start:
            start, end = end, start
        if (end - start).days > 366 * 3:
            start = end - dt.timedelta(days=366 * 3)
        return "custom", start, end
    if preset == "last_month":
        first = today.replace(day=1)
        end = first - dt.timedelta(days=1)
        return "last_month", end.replace(day=1), end
    start, end = month_bounds(today.year, today.month)
    return "month", start, end


def safe_next(value, default="/"):
    """Cegah open-redirect: hanya izinkan path internal (diawali satu '/', bukan '//' atau '/\\')."""
    from django.utils.http import url_has_allowed_host_and_scheme
    v = (value or "").strip()
    if v.startswith("/") and not v.startswith(("//", "/\\")) and url_has_allowed_host_and_scheme(v, allowed_hosts=None):
        return v
    return default
