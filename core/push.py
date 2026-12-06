"""Notifikasi push ke HP (v1.10.97): Web Push standar (VAPID) — dipakai aplikasi Android ERP Gissmatic dan browser.

Alur: HP menyalakan saklar di Profil → browser membuat langganan di layanan push-nya (Google/Mozilla/…) →
disimpan di PushSubscription. Saat ada notifikasi lonceng atau chat baru, `notify()` mengirim ke semua HP penerima
SETELAH transaksi tersimpan, di thread terpisah, supaya halaman tidak menunggu layanan push.
Isi kiriman: judul, isi singkat, dan alamat halaman di ERP ini (dibuka saat notifikasi diketuk).
"""
import base64
import json
import logging
import threading
from urllib.parse import urlsplit

from django.db import transaction

from .models import PushKey, PushSubscription

log = logging.getLogger(__name__)

SUBJECT = "https://www.gissmatic.com"
MAX_PER_USER = 8          # HP/browser per user; yang paling lama tidak dipakai dibuang
TIMEOUT = 8               # detik per kiriman
TTL = 60 * 60 * 12        # layanan push menyimpan kiriman selama HP mati/tanpa sinyal
# Hanya layanan push resmi browser: mencegah server ERP disuruh mengirim permintaan ke alamat sembarang.
ALLOWED_HOSTS = ("fcm.googleapis.com", ".push.services.mozilla.com", ".notify.windows.com", ".push.apple.com")


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def key():
    """Kunci VAPID (dibuat sekali)."""
    k = PushKey.objects.order_by("id").first()
    if k is None:
        from cryptography.hazmat.primitives import serialization as s
        from py_vapid import Vapid
        v = Vapid()
        v.generate_keys()
        public = v.public_key.public_bytes(s.Encoding.X962, s.PublicFormat.UncompressedPoint)
        with transaction.atomic():
            k = PushKey.objects.select_for_update().order_by("id").first() or PushKey.objects.create(
                private_pem=v.private_pem().decode(), public_key=_b64(public))
    return k


def public_key():
    return key().public_key


def endpoint_ok(endpoint):
    u = urlsplit(endpoint or "")
    host = (u.hostname or "").lower()
    return u.scheme == "https" and len(endpoint) <= 600 and any(
        host == h or (h.startswith(".") and host.endswith(h)) for h in ALLOWED_HOSTS)


def subscribe(user, endpoint, p256dh, auth, session_key="", user_agent=""):
    """Simpan/perbarui langganan HP ini untuk user (HP yang sama berpindah user = barisnya ikut pindah)."""
    if not endpoint_ok(endpoint) or not p256dh or not auth or len(p256dh) > 120 or len(auth) > 60:
        return None
    sub, _ = PushSubscription.objects.update_or_create(endpoint=endpoint, defaults={
        "user": user, "p256dh": p256dh, "auth": auth, "session_key": session_key or "", "user_agent": user_agent[:200]})
    old = list(PushSubscription.objects.filter(user=user).order_by("-updated_at", "-id").values_list("pk", flat=True)[MAX_PER_USER:])
    if old:
        PushSubscription.objects.filter(pk__in=old).delete()
    return sub


def unsubscribe(user, endpoint):
    return PushSubscription.objects.filter(user=user, endpoint=endpoint).delete()[0]


def forget_session(session_key):
    """User keluar (logout) di HP itu → HP tersebut berhenti menerima notifikasi user ini."""
    if session_key:
        PushSubscription.objects.filter(session_key=session_key).delete()


def deliver(sub_ids, payload):
    """Kirim ke layanan push. Langganan yang sudah mati (404/410) dihapus. Tidak pernah melempar galat."""
    try:
        from py_vapid import Vapid
        from pywebpush import WebPushException, webpush
        subs = list(PushSubscription.objects.filter(pk__in=sub_ids, user__is_active=True))
        if not subs:
            return 0
        vapid = Vapid.from_pem(key().private_pem.encode())
        data, sent = json.dumps(payload, ensure_ascii=False), 0
        for s in subs:
            try:
                webpush({"endpoint": s.endpoint, "keys": {"p256dh": s.p256dh, "auth": s.auth}}, data,
                        vapid_private_key=vapid, vapid_claims={"sub": SUBJECT}, timeout=TIMEOUT, ttl=TTL)
                sent += 1
            except WebPushException as e:
                code = getattr(getattr(e, "response", None), "status_code", None)
                if code in (404, 410):
                    PushSubscription.objects.filter(pk=s.pk).delete()
                else:
                    log.warning("push gagal (%s) untuk langganan %s", code, s.pk)
            except Exception:                                    # jaringan putus, DNS, dll.
                log.warning("push gagal (jaringan) untuk langganan %s", s.pk)
        return sent
    except Exception:
        log.exception("push: galat tak terduga")
        return 0


def _in_background(sub_ids, payload):
    from django.db import connection
    try:
        deliver(sub_ids, payload)
    finally:
        connection.close()


def notify(user_ids, title, body="", url="/", tag=""):
    """Jadwalkan push ke semua HP milik user_ids (setelah transaksi tersimpan). Mengembalikan jumlah HP tujuan."""
    user_ids = list(user_ids)
    if not user_ids:
        return 0
    sub_ids = list(PushSubscription.objects.filter(user_id__in=user_ids, user__is_active=True).values_list("pk", flat=True))
    if not sub_ids:
        return 0
    payload = {"title": title[:120], "body": body[:240], "url": url if url.startswith("/") else "/", "tag": tag[:60]}
    transaction.on_commit(lambda: threading.Thread(target=_in_background, args=(sub_ids, payload), daemon=True).start())
    return len(sub_ids)
