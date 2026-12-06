"""Peringatan dini memori server (v1.10.106): lonceng + notifikasi HP ke Owner sebelum ERP melambat.

Tanpa cron: diperiksa saat browser menanyakan jumlah notifikasi (`notif_count`, tiap menit oleh tab ERP yang sedang
tampil), paling sering sekali per menit per proses — jadi hanya berjalan selama ada yang memakai ERP. Proses web yang
dimatikan karena batas memori container (`mem_limit`) tidak terlihat dari sini; itu tercatat di log gunicorn. Yang dibaca `/proc/meminfo` — di dalam container isinya memori VPS, bukan
container. Tidak boleh ikut gagal: semua dibungkus try/except (pola `core/errors.py`).
"""
import datetime as dt
import logging
import time

from django.utils import timezone

log = logging.getLogger(__name__)
MEMINFO = "/proc/meminfo"
WARN_AVAILABLE_PCT = 15     # memori tersedia di bawah ini → peringatan (26-11-2026 ERP macet di 6%)
CHECK_EVERY_SECONDS = 60    # per proses
THROTTLE_MINUTES = 60       # satu peringatan per jam
KIND = "memori"
_last_check = 0.0


def read(path=None):
    """→ {"total", "available", "swap_total", "swap_free"} dalam MB, atau None bila tidak terbaca (mis. Windows)."""
    try:
        with open(path or MEMINFO, encoding="ascii", errors="replace") as f:
            raw = dict(line.split(":", 1) for line in f if ":" in line)
        kb = lambda key: int(raw[key].split()[0])  # noqa: E731
        return {"total": kb("MemTotal") // 1024, "available": kb("MemAvailable") // 1024,
                "swap_total": kb("SwapTotal") // 1024, "swap_free": kb("SwapFree") // 1024}
    except (OSError, KeyError, ValueError, IndexError):
        return None


def low(mem):
    return bool(mem) and mem["total"] > 0 and mem["available"] * 100 < mem["total"] * WARN_AVAILABLE_PCT


def check(now=None, path=None):
    """Kirim peringatan bila memori hampir habis. → True bila peringatan dikirim."""
    global _last_check
    try:
        tick = time.monotonic() if now is None else now
        if _last_check and tick - _last_check < CHECK_EVERY_SECONDS:
            return False
        _last_check = tick
        mem = read(path)
        if not low(mem):
            return False
        from accounts.models import User

        from . import notify
        from .models import Notification
        from .permissions import OWNER
        since = timezone.now() - dt.timedelta(minutes=THROTTLE_MINUTES)
        if Notification.objects.filter(kind=KIND, created_at__gte=since).exists():
            return False
        owners = User.objects.filter(is_active=True, groups__name=OWNER).distinct()
        pct = mem["available"] * 100 // mem["total"]
        swap = mem["swap_total"] - mem["swap_free"]
        sent = notify.send(owners, None, "Memori server hampir habis — ERP bisa melambat", "/",
                           meta=f"tersedia {mem['available']} MB dari {mem['total']} MB ({pct}%)",
                           note=f"Swap terpakai {swap} MB dari {mem['swap_total']} MB. Beri tahu yang mengurus server.",
                           kind=KIND)
        return bool(sent)
    except Exception:  # noqa: BLE001 — pemeriksaan tidak boleh mengganggu halaman
        log.exception("Gagal memeriksa memori server")
        return False
