from decimal import ROUND_CEILING, Decimal

from django.db import transaction

from core import audit

from .models import PriceListItem
from .parsers import norm_sku


def lookup(skus):
    """{sku_asli: PriceListItem} untuk daftar SKU (pencocokan tanpa spasi/tanda hubung)."""
    keys = {norm_sku(s): s for s in skus if s}
    if not keys:
        return {}
    found = PriceListItem.objects.filter(sku_key__in=list(keys))
    return {keys[i.sku_key]: i for i in found}


def get(sku):
    return PriceListItem.objects.filter(sku_key=norm_sku(sku)).first() if sku else None


def sell_price(p1, currency, eur_rate, factor, round_to=1000):
    """Harga jual = P1 × kurs (bila EUR) × faktor, dibulatkan KE ATAS ke kelipatan round_to."""
    if p1 is None:
        return None
    base = Decimal(p1) * (Decimal(eur_rate) if currency == PriceListItem.EUR else Decimal(1)) * Decimal(factor)
    step = Decimal(round_to or 1)
    return (base / step).quantize(Decimal("1"), rounding=ROUND_CEILING) * step


@transaction.atomic
def import_rows(rows, user=None, dry_run=False):
    """Upsert berdasarkan SKU. Mengembalikan ringkasan."""
    existing = {i.sku_key: i for i in PriceListItem.objects.select_for_update().filter(
        sku_key__in=[norm_sku(r["sku"]) for r in rows])}
    created = updated = unchanged = 0
    seen = set()
    new_objs = []
    for r in rows:
        key = norm_sku(r["sku"])
        if not key or key in seen:
            continue
        seen.add(key)
        vals = {"sku": r["sku"][:60], "brand": (r.get("brand") or "SIEMENS")[:30], "currency": r["currency"],
                "price": r["price"], "moq": str(r.get("moq") or "")[:20], "group_code": str(r.get("group") or "")[:10],
                "coo": str(r.get("coo") or "")[:40], "ex_work": str(r.get("ex_work") or "")[:20],
                "description": (r.get("description") or "")[:200], "note": (r.get("note") or "")[:200],
                "source": (r.get("source") or "")[:120]}
        obj = existing.get(key)
        if obj is None:
            created += 1
            new_objs.append(PriceListItem(sku_key=key, updated_by=user, **vals))
            continue
        if obj.price == vals["price"] and obj.currency == vals["currency"] and obj.source == vals["source"]:
            unchanged += 1
            continue
        updated += 1
        if not dry_run:
            for k, v in vals.items():
                setattr(obj, k, v)
            obj.updated_by = user
            obj.save()
    if not dry_run:
        PriceListItem.objects.bulk_create(new_objs, batch_size=500)
        sources = sorted({r.get("source", "") for r in rows})
        audit.log(user, "pricelist.impor", None, data={"baru": created, "diubah": updated, "sama": unchanged,
                                                       "sumber": sources})
    else:
        transaction.set_rollback(True)
    return {"created": created, "updated": updated, "unchanged": unchanged, "total": len(seen)}
