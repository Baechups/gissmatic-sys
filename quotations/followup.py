"""Pengingat follow up penawaran: H-1 dan hari terakhir masa berlaku (validity).

Berlaku s/d = tanggal penawaran + jumlah hari di isian Validity ("3 (tiga) hari." → +3 hari).
Hanya penawaran Draft/Terkirim yang belum jadi penjualan. Sales: miliknya sendiri; Owner/Admin: semua (per aturan cabang).
"""
import datetime as dt
import re

from django.utils import timezone

from core.branchscope import sales_locked, sales_scope

from .models import Quotation

_UNIT_DAYS = {"hari": 1, "day": 1, "days": 1, "minggu": 7, "week": 7, "weeks": 7, "bulan": 30, "month": 30, "months": 30}
_VALIDITY = re.compile(r"(\d+)\s*(?:\([^)]*\)\s*)?(hari|days?|minggu|weeks?|bulan|months?)", re.I)
LOOKBACK_DAYS = 120   # penawaran lebih lama dari ini tidak dihitung lagi


def validity_days(text):
    """'3 (tiga) hari.' → 3, '1 minggu' → 7, '14 days' → 14; tanpa angka hari → None."""
    m = _VALIDITY.search(text or "")
    if not m:
        return None
    return int(m.group(1)) * _UNIT_DAYS[m.group(2).lower()]


def valid_until(q):
    n = validity_days(q.validity)
    return q.date + dt.timedelta(days=n) if n is not None and q.date else None


def state(until, today=None):
    """'besok' (H-1), 'hari_ini', 'lewat', atau None (masih lama / tanpa validity)."""
    if not until:
        return None
    left = (until - (today or timezone.localdate())).days
    return {1: "besok", 0: "hari_ini"}.get(left, "lewat" if left < 0 else None)


def open_quotations(user, mine=True):
    today = timezone.localdate()
    qs = (Quotation.objects.filter(status__in=[Quotation.DRAFT, Quotation.SENT], sale__isnull=True,
                                   date__gte=today - dt.timedelta(days=LOOKBACK_DAYS))
          .select_related("customer").defer("signature_data", "stamp_data"))     # v1.10.105: gambar tidak dipakai di sini
    if mine and sales_locked(user):
        qs = qs.filter(created_by=user)   # pengingat (badge/dashboard): Sales hanya penawarannya sendiri
    return sales_scope(user, qs)


def due(user, kind=None, mine=True):
    """Penawaran yang perlu di-follow up (H-1 / hari terakhir), urut batas paling dekat.
    mine=False: semua penawaran cabang (filter daftar), bukan hanya milik user."""
    today = timezone.localdate()
    qs = open_quotations(user, mine=mine)
    if kind:
        qs = qs.filter(kind=kind)
    out = []
    for q in qs:
        q.valid_until = valid_until(q)
        q.followup = state(q.valid_until, today)
        if q.followup in ("besok", "hari_ini"):
            out.append(q)
    return sorted(out, key=lambda q: (q.valid_until, q.number))


def counts(user):
    items = due(user)
    return {"item": sum(1 for q in items if q.kind == Quotation.ITEM),
            "project": sum(1 for q in items if q.kind == Quotation.PROJECT)}


def annotate(rows, today=None):
    """Isi q.valid_until & q.followup untuk baris daftar penawaran."""
    today = today or timezone.localdate()
    for q in rows:
        q.valid_until = valid_until(q)
        q.followup = state(q.valid_until, today) if q.status in (Quotation.DRAFT, Quotation.SENT) and not q.sale_id else None
    return rows
