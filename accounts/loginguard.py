"""Batas login gagal (v1.10.26): cegah tebak kata sandi berulang.

- 5 kali salah untuk nama pengguna yang sama dalam 15 menit → nama itu dikunci 15 menit (sejak gagal terakhir);
- 20 kali salah dari IP yang sama dalam 15 menit → IP itu ditolak 15 menit.
Percobaan gagal dicatat di Audit Log (aksi "pengguna.gagal_masuk", username yang dicoba + IP), jadi bisa dipantau
Owner dan tetap berlaku di semua worker Gunicorn tanpa cache tambahan."""
from datetime import timedelta

from django.utils import timezone

from core import audit
from core.models import AuditLog

ACTION = "pengguna.gagal_masuk"
WINDOW = timedelta(minutes=15)
MAX_PER_USER = 5
MAX_PER_IP = 20


def _norm(username):
    return (username or "").strip().lower()[:150]


def record_failure(request, username):
    AuditLog.objects.create(username=_norm(username), action=ACTION, ip_address=audit._client_ip(request))


def blocked(request, username):
    """→ menit tersisa bila nama pengguna/IP ini sedang dikunci, selain itu 0."""
    since = timezone.now() - WINDOW
    recent = AuditLog.objects.filter(action=ACTION, created_at__gte=since)
    name, ip = _norm(username), audit._client_ip(request)
    last = None
    if name:
        by_user = recent.filter(username=name)
        ok = AuditLog.objects.filter(action="pengguna.masuk", username__iexact=name, created_at__gte=since) \
            .order_by("-created_at").values_list("created_at", flat=True).first()
        if ok:   # login berhasil menghapus hitungan gagal sebelumnya untuk nama itu
            by_user = by_user.filter(created_at__gt=ok)
        if by_user.count() >= MAX_PER_USER:
            last = by_user.order_by("-created_at").values_list("created_at", flat=True).first()
    if last is None and ip:
        by_ip = recent.filter(ip_address=ip)
        if by_ip.count() >= MAX_PER_IP:
            last = by_ip.order_by("-created_at").values_list("created_at", flat=True).first()
    if last is None:
        return 0
    left = (last + WINDOW - timezone.now()).total_seconds()
    return max(1, int(left // 60) + 1)
