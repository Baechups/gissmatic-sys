"""Barang keluar untuk customer siapa (sheet "Pengurangan" di export stok)."""
from decimal import Decimal

from .models import StockMovement

ZERO = Decimal("0")
HEADERS = ["Tanggal", "SKU", "Nama", "Gudang", "Customer / untuk", "No. penjualan", "No. PO", "Tgl PO", "Qty",
           "Status", "Sales / dibuat oleh"]


def _who(u):
    return (u.full_name or u.username) if u else ""


def rows(products, warehouses):
    """Pengurangan stok aktif per customer: penjualan dikonfirmasi (stok dipotong saat konfirmasi), surat jalan
    lama (stok dipotong di SJ, sebelum v1.9.88) yang belum dibatalkan, lalu booking aktif."""
    from delivery.models import DeliveryLine
    from sales.models import Sale

    from .booking import active

    out = []
    sale_mv = (StockMovement.objects.filter(product__in=products, warehouse__in=warehouses,
                                            movement_type=StockMovement.SALE, sale_line__sale__status=Sale.CONFIRMED)
               .select_related("product", "warehouse", "sale_line__sale__salesperson", "sale_line__sale__created_by"))
    lines = [m.sale_line_id for m in sale_mv]
    sent = {}
    for dl in DeliveryLine.objects.filter(sale_line_id__in=lines, delivery__is_void=False).values("sale_line_id", "qty"):
        sent[dl["sale_line_id"]] = sent.get(dl["sale_line_id"], ZERO) + dl["qty"]
    for m in sale_mv:
        s, sl = m.sale_line.sale, m.sale_line
        d = sent.get(sl.pk, ZERO)
        status = "Sudah SJ" if d >= sl.qty else ("Sebagian SJ" if d > 0 else "Belum SJ")
        out.append([s.date, m.product.sku, m.product.name, m.warehouse.name, s.customer_name, s.number,
                    s.customer_po, s.customer_po_date, m.qty_change, status, _who(s.salesperson or s.created_by)])
    old = (StockMovement.objects.filter(product__in=products, warehouse__in=warehouses,
                                        movement_type=StockMovement.DELIVERY, delivery_line__delivery__is_void=False)
           .select_related("product", "warehouse", "delivery_line__delivery__sale__salesperson",
                           "delivery_line__delivery__sale__created_by"))
    for m in old:
        dv = m.delivery_line.delivery
        s = dv.sale
        out.append([dv.date, m.product.sku, m.product.name, m.warehouse.name, s.customer_name, s.number,
                    s.customer_po, s.customer_po_date, m.qty_change, f"Sudah SJ ({dv.number})",
                    _who(s.salesperson or s.created_by)])
    out.sort(key=lambda r: (r[0], r[5]), reverse=True)
    for b in (active().filter(product__in=products, warehouse__in=warehouses)
              .select_related("product", "warehouse", "created_by", "sale").order_by("valid_until")):
        out.append([b.created_at.date(), b.product.sku, b.product.name, b.warehouse.name,
                    "Booking: " + (b.customer_name or "-"), b.sale.number if b.sale else "", "", None, -b.qty,
                    f"Booking s/d {b.valid_until:%d-%m-%Y}", _who(b.created_by)])
    return out
