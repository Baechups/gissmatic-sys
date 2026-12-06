"""Error tak terduga (500) di produksi (v1.10.88): dicatat di Audit Log + lonceng Owner, supaya tidak hanya ada di log container.

Dipanggil dari LoginRequiredMiddleware.process_exception. Tidak boleh ikut gagal: semua dibungkus try/except.
"""
import datetime as dt
import logging

from django.core.exceptions import PermissionDenied, SuspiciousOperation
from django.http import Http404
from django.utils import timezone

log = logging.getLogger(__name__)
IGNORED = (Http404, PermissionDenied, SuspiciousOperation)
THROTTLE_MINUTES = 60      # satu lonceng per halaman per jam (Audit Log tetap mencatat semuanya)


def report(request, exc):
    if isinstance(exc, IGNORED):
        return
    try:
        from django.urls import reverse

        from accounts.models import User

        from . import audit, notify
        from .models import Notification
        from .permissions import OWNER
        user = getattr(request, "user", None)
        path = request.path[:200]
        what = f"{type(exc).__name__}: {exc}"[:300]
        audit.log(user, "sistem.error", data={"halaman": path, "metode": request.method, "error": what})
        title = f"Error di {path}"[:200]
        since = timezone.now() - dt.timedelta(minutes=THROTTLE_MINUTES)
        if Notification.objects.filter(kind="error", title=title, created_at__gte=since).exists():
            return
        owners = User.objects.filter(is_active=True, groups__name=OWNER).distinct()
        who = getattr(user, "username", "") or "tanpa login"
        notify.send(owners, None, title, reverse("audit_list") + "?action=sistem.error", meta=f"dibuka oleh {who}",
                    note=what[:250], kind="error")
    except Exception:  # noqa: BLE001 — pelaporan error tidak boleh menimbulkan error baru
        log.exception("Gagal mencatat error %s", getattr(request, "path", ""))
