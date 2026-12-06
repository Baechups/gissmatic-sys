"""Notifikasi lonceng (v1.10.7): dibuat oleh kejadian Transfer Antar Cabang, dibaca lewat panel lonceng
(templates/partials/notif_panel.html + static/js/notif.js). Tab "Umum" dihitung langsung: piutang & stok rendah."""
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from .models import Notification
from .permissions import ADMIN, GUDANG, OWNER, SALES, can

PANEL_LIMIT = 20
COLORS = ["#c2412d", "#1f6b5e", "#7a5af8", "#b7791f", "#2f6fb0", "#a23b72"]


def branch_people(wh):
    """Penerima untuk gudang ini: Sales & Gudang cabangnya + Owner/Admin."""
    from accounts.models import User
    users = list(User.objects.filter(is_active=True).filter(
        Q(groups__name__in=[SALES, GUDANG], branch_id=wh.branch_id) | Q(groups__name__in=[OWNER, ADMIN]) | Q(is_superuser=True))
        .distinct())
    return users


def send(users, actor, title, url, meta="", note="", obj=None, kind="transfer"):
    """Satu notifikasi per penerima (pelaku sendiri tidak diberi tahu)."""
    actor = actor if actor is not None and getattr(actor, "pk", None) else None
    rows = [Notification(user=u, actor=actor, kind=kind, title=title[:200], meta=meta[:200], note=note[:250], url=url[:300],
                         object_type=obj._meta.label_lower if obj is not None else "",
                         object_id=obj.pk if obj is not None else None)
            for u in {u.pk: u for u in users}.values() if actor is None or u.pk != actor.pk]
    Notification.objects.bulk_create(rows)
    if rows:                                                     # v1.10.97: ikut dikirim ke HP yang menyalakan notifikasi
        from . import push
        push.notify([r.user_id for r in rows], title, " · ".join(x for x in (meta, note) if x), url, tag=f"{kind}-{obj.pk}" if obj is not None else kind)
    return len(rows)


def unread(user):
    return Notification.objects.filter(user=user, read_at__isnull=True)


def mark_all_read(user):
    return unread(user).update(read_at=timezone.now())


def piutang_today(user):
    if not can(user, "reports.sales"):
        return 0
    from sales.receivables import reminder_count
    return reminder_count(user)


def badge(user):
    """Angka di lonceng: notifikasi belum dibaca + piutang yang perlu ditagih hari ini + booking yang mau habis."""
    from inventory.booking import expiring
    return unread(user).count() + piutang_today(user) + len(expiring(user))


def when(t, now=None):
    now = now or timezone.now()
    s = (now - t).total_seconds()
    lt = timezone.localtime(t)
    if s < 60:
        return "baru saja"
    if s < 3600:
        return f"{int(s // 60)} menit lalu"
    if lt.date() == timezone.localdate(now):
        return f"{int(s // 3600)} jam lalu"
    if (timezone.localdate(now) - lt.date()).days == 1:
        return f"Kemarin {lt:%H:%M}"
    return f"{lt:%d-%m-%Y %H:%M}"


def panel_items(user):
    """Notifikasi terbaru user ini."""
    items = list(Notification.objects.filter(user=user).select_related("actor")[:PANEL_LIMIT])
    now = timezone.now()
    for n in items:
        name = n.actor.display_name if n.actor else "Sistem"
        n.initial, n.color, n.when = name[:1].upper(), COLORS[(n.actor_id or 0) % len(COLORS)], when(n.created_at, now)
    return items


def general_items(user):
    """Tab "Umum": pengingat booking stok yang mau habis, piutang hari ini & stok rendah (tidak disimpan, dihitung
    saat panel dibuka)."""
    from inventory.booking import expiring
    out = []
    today = timezone.localdate()
    for b in expiring(user, today):
        left = (b.valid_until - today).days
        when_ = "hari ini" if left == 0 else ("besok" if left == 1 else f"{left} hari lagi")
        src = b.quotation.number if b.quotation_id else "booking manual"
        out.append({"title": f"Booking {b.product.sku} habis {when_}" + (f" ({b.valid_until:%d-%m-%Y})" if left else ""),
                    "meta": f"{b.qty.normalize():f} {b.product.unit} · {b.customer_name or '–'} · {src} · {b.warehouse.name}",
                    # booking penawaran → halaman booking penawaran (perpanjang/lepas); lainnya → detail barang
                    "url": reverse("quotation_booking", args=[b.quotation_id])
                    if b.quotation_id and can(user, "sales.manage") else reverse("product_detail", args=[b.product_id]),
                    "icon": "i-alert", "color": COLORS[0] if left == 0 else COLORS[3]})
    n = piutang_today(user)
    if n:
        out.append({"title": f"{n} piutang perlu ditagih hari ini", "meta": "H-3, hari jatuh tempo, atau telat bayar",
                    "url": reverse("reminders"), "icon": "i-card", "color": COLORS[0]})
    if can(user, "stock.view"):
        from inventory.services import low_stock_levels
        low = low_stock_levels().count()
        if low:
            out.append({"title": f"{low} barang di bawah stok minimum", "meta": "Stok rendah gudang",
                        "url": reverse("low_stock"), "icon": "i-alert", "color": COLORS[3]})
    return out
