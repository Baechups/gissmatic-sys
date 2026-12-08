"""Chat antar pengguna (v1.10.90): ruang "Semua" + satu ruang per cabang.

Semua pengguna aktif ikut. Ruang cabang hanya terlihat oleh user cabang itu; Owner/Admin/Super finance melihat semua
ruang (aturan yang sama dengan data penjualan, `branchscope.sales_locked`). Pesan baru diambil berkala oleh
static/js/chat.js — tidak ada notifikasi saat ERP tertutup.
"""
import datetime as dt
import re

from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from django.utils.safestring import mark_safe

from .branchscope import sales_locked
from .models import Branch, ChatMessage, ChatRead
from .permissions import ADMIN, FINANCE, GUDANG, KARYAWAN, OWNER, ROLE_LABELS, SALES, user_roles

ALL = "all"
KEEP = 80            # pesan terakhir yang ditampilkan per ruang
MAX_LEN = 1000
PER_MINUTE = 20      # batas kirim per user per menit
_ROLE_ORDER = [OWNER, ADMIN, FINANCE, SALES, GUDANG, KARYAWAN]
_DOC = re.compile(r"[A-Z0-9][A-Z0-9/\-]{4,38}[A-Z0-9]")


def _short(name):
    """"Cabang Singapore" → "Singapore" (label ruang & keterangan pengirim)."""
    return name[7:] if name.lower().startswith("cabang ") else name


def rooms(user):
    """Ruang yang boleh dibuka user: [{key, label, branch_id}] — "Semua" selalu pertama."""
    bs = Branch.objects.filter(pk=user.branch_id) if sales_locked(user) else Branch.objects.all()
    return [{"key": ALL, "label": "Semua", "branch_id": None}] + [
        {"key": str(b.pk), "label": _short(b.name), "branch_id": b.pk} for b in bs]


def room_for(user, key):
    return next((r for r in rooms(user) if r["key"] == key), None)


def can_moderate(user):
    """Owner/Admin boleh menghapus pesan siapa pun."""
    return bool(user.is_superuser or {OWNER, ADMIN} & user_roles(user))


def unread(user, room_list=None):
    """{key: jumlah pesan orang lain yang belum dibaca} untuk ruang yang boleh dibuka user."""
    room_list = room_list or rooms(user)
    seen = dict(ChatRead.objects.filter(user=user).values_list("room", "last_id"))
    return {r["key"]: ChatMessage.objects.filter(branch_id=r["branch_id"], deleted_at__isnull=True,
                                                 id__gt=seen.get(r["key"], 0)).exclude(user=user).count()
            for r in room_list}


def badge(user):
    return sum(unread(user).values())


def mark_read(user, key, last_id):
    ChatRead.objects.update_or_create(user=user, room=key, defaults={"last_id": last_id})


def _doc_urls(texts):
    """Nomor penjualan / invoice / penawaran di dalam pesan → URL halamannya (hak akses dicek halaman itu sendiri)."""
    found = {t for text in texts for t in _DOC.findall(text) if any(c.isdigit() for c in t) and ("-" in t or "/" in t)}
    if not found:
        return {}
    from invoicing.models import Invoice
    from quotations.models import Quotation
    from sales.models import Sale
    urls = {}
    for model, name in ((Sale, "sale_detail"), (Invoice, "invoice_detail"), (Quotation, "quotation_detail")):
        for pk, number in model.objects.filter(number__in=found).values_list("pk", "number"):
            urls.setdefault(number, reverse(name, args=[pk]))
    return urls


def _html(text, urls):
    def link(m):
        url = urls.get(m.group(0))
        return f'<a class="chat-doc" href="{url}">{m.group(0)}</a>' if url else m.group(0)
    return mark_safe(_DOC.sub(link, escape(text)).replace("\n", "<br>"))   # nomor dokumen tidak berisi karakter HTML


def _day(d, today):
    n = (today - d).days
    return "Hari ini" if n == 0 else "Kemarin" if n == 1 else d.strftime("%d-%m-%Y")


def _role(user, cache):
    if user is None:
        return ""
    if user.pk not in cache:
        r = user_roles(user)
        label = next((ROLE_LABELS[k] for k in _ROLE_ORDER if k in r), "")
        cache[user.pk] = " ".join(x for x in (label, _short(user.branch.name) if user.branch_id else "") if x)
    return cache[user.pk]


def messages(user, room):
    """KEEP pesan terakhir ruang itu, urut lama → baru, siap ditampilkan."""
    qs = ChatMessage.objects.filter(branch_id=room["branch_id"]).select_related("user", "user__branch").order_by("-id")[:KEEP]
    rows = list(qs)[::-1]
    urls = _doc_urls([m.text for m in rows if not m.deleted_at])
    mod, today, roles, out = can_moderate(user), timezone.localdate(), {}, []
    for m in rows:
        at = timezone.localtime(m.created_at)
        gone = bool(m.deleted_at)
        out.append({"id": m.pk, "me": m.user_id == user.pk, "gone": gone,
                    "who": m.user.display_name if m.user else "(pengguna dihapus)", "role": _role(m.user, roles),
                    "html": "" if gone else _html(m.text, urls), "time": at.strftime("%H.%M"), "day": _day(at.date(), today),
                    "can_delete": not gone and (m.user_id == user.pk or mod)})
    return out


def too_fast(user):
    since = timezone.now() - dt.timedelta(minutes=1)
    return ChatMessage.objects.filter(user=user, created_at__gte=since).count() >= PER_MINUTE


def push_new(sender, room, text):
    """v1.10.97: pesan baru → notifikasi ke HP anggota ruang itu (selain pengirim) yang menyalakan notifikasi."""
    from accounts.models import User

    from . import push
    from .models import PushSubscription
    ids = PushSubscription.objects.exclude(user=sender).values_list("user_id", flat=True).distinct()
    users = [u for u in User.objects.filter(pk__in=ids, is_active=True) if room_for(u, room["key"]) is not None]
    return push.notify([u.pk for u in users], f"Chat · {sender.display_name} ({room['label']})",
                       " ".join(text.split())[:160], reverse("dashboard") + "?chat=" + room["key"], tag="chat-" + room["key"])
