"""PO Indent & pengiriman parsial (v1.10.34).

Setiap baris pesanan terkonfirmasi yang belum terkirim semua mendapat jatah stok fisik gudang pesanannya:
stok tercatat + sisa kirim yang stoknya sudah dipotong saat konfirmasi, dibagikan ke pesanan urut tanggal (yang
lama didahulukan) — sama dengan tab "Menunggu barang" sebelumnya. Jatah itu = qty yang *tersedia* untuk dikirim.

Status kedatangan (ready / indent belum datang / datang sebagian / datang lengkap) dipisah dari status pengiriman
(belum dikirim / dikirim sebagian / terkirim). Surat jalan tetap dibuat lewat tombol (delivery.services), dibatasi
qty sisa dan qty tersedia; PO "tunggu lengkap" baru bisa dibuatkan SJ setelah semua sisa barang tersedia."""
from decimal import Decimal

from django.db.models import Q, Sum
from django.db.models.functions import Coalesce

from inventory.models import StockLevel, StockMovement
from sales.models import Sale, SaleLine

ZERO = Decimal("0")

# status kedatangan
ARR_READY, ARR_SHORT, ARR_NONE, ARR_PART, ARR_FULL = "ready", "short", "none", "part", "full"
ARRIVAL_LABELS = {ARR_READY: "Ready — belum dikirim", ARR_SHORT: "Ready — stok kurang", ARR_NONE: "Indent — belum datang",
                  ARR_PART: "Indent — datang sebagian", ARR_FULL: "Indent — sudah datang lengkap"}
ARRIVAL_BADGE = {ARR_READY: "b-ok", ARR_SHORT: "b-warn", ARR_NONE: "b-err", ARR_PART: "b-warn", ARR_FULL: "b-ok"}
# status pengiriman
SHIP_NONE, SHIP_PART, SHIP_DONE = "none", "part", "done"
SHIP_LABELS = {SHIP_NONE: "Belum dikirim", SHIP_PART: "Dikirim sebagian", SHIP_DONE: "Terkirim"}
SHIP_BADGE = {SHIP_NONE: "b-grey", SHIP_PART: "b-info", SHIP_DONE: "b-ok"}


def _open_lines(extra=Q()):
    return (SaleLine.objects.filter(sale__status=Sale.CONFIRMED, sale__service_only=False, product__track_stock=True)
            .filter(extra)
            .exclude(sale__kind=Sale.PROJECT, section=SaleLine.SERVICE)
            .select_related("sale", "sale__warehouse", "sale__customer", "sale__salesperson", "product",
                            "product__category", "indent_po_line__po")
            .defer("sale__salesperson__signature_data")     # v1.10.105: gambar tanda tangan tidak ikut per baris
            .annotate(sent=Coalesce(Sum("delivery_lines__qty", filter=Q(delivery_lines__delivery__is_void=False)), ZERO))
            .order_by("sale__date", "sale__id", "id"))


def _taken(lines):
    """id baris yang stoknya dipotong saat konfirmasi (pergerakan Penjualan yang belum dibatalkan) = barang ready."""
    taken = {lid for lid, in StockMovement.objects.filter(sale_line__in=lines, movement_type=StockMovement.SALE)
             .values_list("sale_line_id")}
    return taken - {lid for lid, in StockMovement.objects.filter(sale_line__in=lines,
                                                                 movement_type=StockMovement.SALE_CANCEL)
                    .values_list("sale_line_id")}


def indent_demand(product_ids, warehouse_ids):
    """{(barang, gudang): sisa kirim pesanan terkonfirmasi yang stoknya belum dipotong (indent)}. Sejak v1.10.40 indent
    tidak mengurangi stok, jadi barang yang datang = jatah pesanan ini dulu: stok bebas pesanan baru = stok − nilai ini."""
    lines = [l for l in _open_lines(Q(product_id__in=product_ids, sale__warehouse_id__in=warehouse_ids))
             if l.qty > l.sent]
    taken, out = _taken(lines), {}
    for l in lines:
        if l.pk not in taken:
            k = (l.product_id, l.sale.warehouse_id)
            out[k] = out.get(k, ZERO) + l.qty - l.sent
    return out


def queue_key(l):
    """Urutan antrean baris indent: prioritas (kosong di belakang), lalu tanggal penjualan."""
    return (l.indent_priority is None, l.indent_priority or 0, l.sale.date, l.sale_id, l.pk)


def queue(line):
    """→ (antrean baris indent barang & gudang yang sama dengan `line` urut jatah, `line` sudah dicadangkan?) — untuk
    form ubah PO Indent. Dicadangkan = stoknya dipotong saat konfirmasi (ready / pesanan sebelum v1.10.40)."""
    lines, _ = allocate()
    same = [l for l in lines if l.product_id == line.product_id and l.sale.warehouse_id == line.sale.warehouse_id]
    return [l for l in same if not l.taken], any(l.pk == line.pk and l.taken for l in same)


def allocate():
    """→ (baris belum terkirim semua [SaleLine + .sent .rem .avail .stock], sisa stok bebas {(barang, gudang): qty}).
    Dihitung untuk semua cabang agar urutan antar pesanan benar — saring per cabang user di view."""
    lines = [l for l in _open_lines() if l.qty > l.sent]
    if not lines:
        return [], {}
    taken = _taken(lines)
    keys = {(l.product_id, l.sale.warehouse_id) for l in lines}
    level = {(p, w): q for p, w, q in StockLevel.objects.filter(product_id__in={k[0] for k in keys},
                                                                 warehouse_id__in={k[1] for k in keys})
             .values_list("product_id", "warehouse_id", "qty")}
    physical = {k: level.get(k, ZERO) for k in keys}
    for l in lines:
        l.rem = l.qty - l.sent
        if l.pk in taken:                       # stok sudah dipotong saat konfirmasi → masih fisik di gudang
            physical[(l.product_id, l.sale.warehouse_id)] += l.rem
    # v1.10.40: baris yang stoknya dipotong saat konfirmasi (barang ready) dapat jatah dulu — stoknya sudah
    # dicadangkan; sisa stok fisik baru dibagi ke baris indent (tidak memotong stok saat konfirmasi): yang diberi
    # prioritas oleh marketing (1, 2, …) dulu, lalu tanpa prioritas — sama-sama urut tanggal penjualan
    indents = sorted((l for l in lines if l.pk not in taken), key=queue_key)
    for group in ([l for l in lines if l.pk in taken], indents):
        for l in group:
            l.taken = l.pk in taken
            k = (l.product_id, l.sale.warehouse_id)
            l.avail = min(l.rem, max(physical[k], ZERO))
            physical[k] -= l.avail
            l.stock = level.get(k, ZERO)
    return lines, {k: max(v, ZERO) for k, v in physical.items()}


def supply_of(l):
    """Ready / indent seperti diinput marketing; pesanan lama (kosong) → indent bila stok tidak mencukupi."""
    if l.supply:
        return l.supply
    return SaleLine.READY if getattr(l, "avail", l.qty) >= getattr(l, "rem", l.qty) else SaleLine.INDENT


def arrival_of(l):
    rem, avail = getattr(l, "rem", ZERO), getattr(l, "avail", ZERO)
    if supply_of(l) == SaleLine.READY:
        return ARR_READY if avail >= rem else ARR_SHORT
    arrived = min(l.qty, l.sent + avail)
    if arrived >= l.qty:
        return ARR_FULL
    return ARR_PART if arrived > 0 else ARR_NONE


def shipping_of(l):
    if l.sent >= l.qty:
        return SHIP_DONE
    return SHIP_PART if l.sent > 0 else SHIP_NONE


def decorate(l):
    l.eff_supply = supply_of(l)
    l.arrival = arrival_of(l)
    l.shipping = shipping_of(l)
    l.arrived = min(l.qty, l.sent + getattr(l, "avail", ZERO)) if l.eff_supply == SaleLine.INDENT else None
    l.arrival_label, l.arrival_badge = ARRIVAL_LABELS[l.arrival], ARRIVAL_BADGE[l.arrival]
    l.ship_label, l.ship_badge = SHIP_LABELS[l.shipping], SHIP_BADGE[l.shipping]
    po = l.indent_po_line.po if l.indent_po_line_id else None
    l.draft_date = po.order_date if po else None
    l.kj_number = (po.reference or po.number) if po else ""
    l.subtotal = l.line_total
    return l


class Group:
    """Satu PO customer (pesanan) di tab PO Indent."""

    def __init__(self, sale):
        self.sale, self.lines = sale, []

    @property
    def complete_method(self):
        return self.sale.delivery_method == Sale.COMPLETE_SHIP

    @property
    def ready_all(self):
        return all(l.avail >= l.rem for l in self.lines)

    @property
    def ship_qty(self):
        return sum((l.avail for l in self.lines), ZERO)

    @property
    def can_ship(self):
        """Tombol Buat SJ: tunggu lengkap → semua sisa tersedia; parsial → ada qty tersedia."""
        return self.ready_all if self.complete_method else self.ship_qty > 0


def board(sale_ids=None):
    """Tab PO Indent: pesanan yang masih punya barang indent belum terkirim → [Group] (urut tanggal PO).
    Di dalam grup: semua barang yang belum terkirim (barang ready yang ditahan ikut tampil)."""
    lines, _ = allocate()
    groups = {}
    for l in lines:
        if sale_ids is not None and l.sale_id not in sale_ids:
            continue
        decorate(l)
        groups.setdefault(l.sale_id, Group(l.sale)).lines.append(l)
    out = [g for g in groups.values() if any(l.eff_supply == SaleLine.INDENT for l in g.lines)]
    for g in out:
        if g.complete_method:
            for l in g.lines:
                if l.arrival == ARR_READY:
                    l.arrival_label = "Ready — menunggu pesanan lengkap" if not g.ready_all else "Ready — siap kirim"
    return out


def history(sale_ids=None):
    """Riwayat: barang indent (atau pesanan tunggu lengkap) yang sudah terkirim semua — terbaru dulu."""
    held = Sale.objects.filter(delivery_method=Sale.COMPLETE_SHIP, lines__supply=SaleLine.INDENT).values("pk")
    qs = (SaleLine.objects.filter(sale__status=Sale.CONFIRMED, product__track_stock=True)
          .filter(Q(supply=SaleLine.INDENT) | Q(sale_id__in=held))
          .select_related("sale", "product", "product__category", "indent_po_line__po")
          .annotate(sent=Coalesce(Sum("delivery_lines__qty", filter=Q(delivery_lines__delivery__is_void=False)), ZERO))
          .order_by("-sale__date", "-sale__id", "id"))
    if sale_ids is not None:
        qs = qs.filter(sale_id__in=sale_ids)
    out = []
    for l in qs:
        if l.sent >= l.qty:
            l.rem, l.avail = ZERO, ZERO
            out.append(decorate(l))
    return out


def sale_availability(sale, warehouse=None):
    """{sale_line_id: qty tersedia untuk dikirim} untuk satu pesanan. Gudang lain dari gudang pesanan → sisa stok
    bebas gudang itu (setelah jatah pesanan-pesanan gudang itu)."""
    lines, free = allocate()
    mine = {l.pk: l for l in lines if l.sale_id == sale.pk}
    if warehouse is None or warehouse.pk == sale.warehouse_id:
        return {pk: l.avail for pk, l in mine.items()}
    out = {}
    for pk, l in mine.items():
        k = (l.product_id, warehouse.pk)
        if k not in free:
            lvl = StockLevel.objects.filter(product_id=l.product_id, warehouse=warehouse).values_list("qty", flat=True).first()
            free[k] = max(lvl or ZERO, ZERO)
        out[pk] = min(l.rem, free[k])
        free[k] -= out[pk]
    return out
