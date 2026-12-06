"""Finance: Kas Besar/Kas Kecil per cabang, PO resmi ke supplier, dan tagihan (supplier & rutin)."""
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

ZERO = Decimal("0")


class Attachment(models.Model):
    """Bukti (foto nota / PDF tagihan) — disimpan di DB, hanya bisa diunduh lewat halaman ber-login."""
    file_name = models.CharField("Nama file", max_length=200, blank=True)
    file_type = models.CharField(max_length=100, blank=True)
    file_data = models.BinaryField(null=True, blank=True, editable=False)

    class Meta:
        abstract = True

    @property
    def has_file(self):
        return bool(self.file_name)


class CashEntry(Attachment):
    BESAR, KECIL = "besar", "kecil"
    BOOK_CHOICES = [(BESAR, "Kas Besar"), (KECIL, "Kas Kecil")]
    CATEGORY_CHOICES = [
        ("penerimaan", "Penerimaan pelanggan"), ("tagihan_supplier", "Tagihan supplier"),
        ("tagihan_rutin", "Tagihan rutin / biaya"), ("transfer", "Transfer kas"), ("gaji", "Gaji & tunjangan"),
        ("operasional", "Operasional"), ("transport", "Transport & ongkir"), ("pajak", "Pajak"),
        ("modal", "Setoran / modal"), ("lain", "Lain-lain"),
    ]
    CATEGORY_LABELS = dict(CATEGORY_CHOICES)

    branch = models.ForeignKey("core.Branch", on_delete=models.PROTECT, related_name="+", verbose_name="Cabang")
    book = models.CharField("Buku kas", max_length=10, choices=BOOK_CHOICES, db_index=True)
    date = models.DateField("Tanggal", db_index=True)
    description = models.CharField("Keterangan", max_length=255)
    category = models.CharField("Kategori", max_length=20, choices=CATEGORY_CHOICES, default="lain")
    reference = models.CharField("No. bukti / referensi", max_length=100, blank=True)
    amount_in = models.DecimalField("Masuk", max_digits=18, decimal_places=2, default=ZERO)
    amount_out = models.DecimalField("Keluar", max_digits=18, decimal_places=2, default=ZERO)
    transfer_key = models.UUIDField(null=True, blank=True, db_index=True)  # pasangan transfer Kas Besar ↔ Kas Kecil
    is_void = models.BooleanField("Dibatalkan", default=False)
    void_reason = models.CharField(max_length=255, blank=True)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    voided_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]
        verbose_name = "Transaksi kas"
        constraints = [
            models.CheckConstraint(condition=Q(amount_in__gte=0) & Q(amount_out__gte=0), name="cash_amount_non_negative"),
            models.CheckConstraint(condition=Q(amount_in__gt=0) | Q(amount_out__gt=0), name="cash_amount_not_zero"),
        ]

    def __str__(self):
        return f"{self.get_book_display()} {self.branch.code} {self.date} {self.description}"

    @property
    def category_label(self):
        return self.CATEGORY_LABELS.get(self.category, self.category)


class SupplierPO(models.Model):
    """PO resmi berharga ke supplier/principal (beda dengan Order List di purchasing)."""
    OPEN, CANCELLED = "open", "cancelled"
    STATUS_CHOICES = [(OPEN, "Aktif"), (CANCELLED, "Dibatalkan")]

    # GIS{ddmmyyyy}-{cabang}-{urut}; urutan per supplier + tanggal + cabang (v1.10.37) → bisa sama antar supplier,
    # jadi bukan identitas unik: yang unik supplier + nomor (dicek di services.save_po), rujukan data memakai id
    number = models.CharField("PO No", max_length=40, db_index=True)
    branch = models.ForeignKey("core.Branch", on_delete=models.PROTECT, related_name="+", verbose_name="Cabang")
    date = models.DateField("Tanggal PO", db_index=True)
    subject = models.CharField("Subject", max_length=120, default="Purchase Order")
    supplier = models.CharField("Supplier", max_length=120, db_index=True)
    supplier_attn = models.CharField("Attn", max_length=120, blank=True)
    supplier_phone = models.CharField("Phone No", max_length=60, blank=True)
    supplier_fax = models.CharField("Fax No", max_length=60, blank=True)
    franco = models.CharField("Franco", max_length=60, blank=True)
    price_includes_tax = models.BooleanField("Harga sudah termasuk PPN", default=False)
    note_box = models.TextField("NOTE TERBARU", blank=True)
    signature_data = models.TextField(blank=True)   # salinan tanda tangan yang menyetujui (v1.10.32)
    stamp_data = models.TextField(blank=True)       # salinan stempel perusahaan
    # v1.10.32: PO dibuat marketing → dicek & disetujui Finance/Admin dulu, baru PDF bisa diunduh
    WAITING, APPROVED, REJECTED = "waiting", "approved", "rejected"
    APPROVAL_CHOICES = [(WAITING, "Menunggu approval"), (APPROVED, "Disetujui"), (REJECTED, "Ditolak")]
    approval_status = models.CharField("Approval", max_length=10, choices=APPROVAL_CHOICES, default=WAITING,
                                       db_index=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    reject_reason = models.CharField("Alasan ditolak", max_length=255, blank=True)
    supplier_address = models.TextField("Alamat supplier", blank=True)
    delivery_to = models.TextField("Kirim ke", blank=True)
    payment_term = models.CharField("Pembayaran", max_length=200, blank=True)
    delivery_term = models.CharField("Waktu kirim", max_length=200, blank=True)
    notes = models.TextField("Catatan", blank=True)
    tax_enabled = models.BooleanField("Kenakan PPN", default=True)
    tax_rate = models.DecimalField("PPN (%)", max_digits=5, decimal_places=2, default=Decimal("11"))
    subtotal = models.DecimalField(max_digits=18, decimal_places=2, default=ZERO)
    tax_amount = models.DecimalField(max_digits=18, decimal_places=2, default=ZERO)
    total = models.DecimalField(max_digits=18, decimal_places=2, default=ZERO)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=OPEN, db_index=True)
    signer_name = models.CharField("Penanda tangan", max_length=120, blank=True)
    signer_title = models.CharField("Jabatan", max_length=120, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date", "-id"]
        verbose_name = "PO supplier"

    def __str__(self):
        return f"{self.number} · {self.supplier}"      # nomor bisa sama antar supplier (v1.10.37)

    @property
    def is_cancelled(self):
        return self.status == self.CANCELLED

    @property
    def is_approved(self):
        return self.approval_status == self.APPROVED


class SupplierPOLine(models.Model):
    po = models.ForeignKey(SupplierPO, on_delete=models.CASCADE, related_name="lines")
    position = models.PositiveIntegerField(default=0)
    product = models.ForeignKey("inventory.Product", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    type_code = models.CharField("Tipe", max_length=60)
    description = models.TextField("Deskripsi", blank=True)
    qty = models.DecimalField("Qty", max_digits=14, decimal_places=2)
    uom = models.CharField("Satuan", max_length=20, default="PC")
    unit_price = models.DecimalField("Harga", max_digits=18, decimal_places=2)
    line_total = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        ordering = ["po_id", "position", "id"]
        constraints = [models.CheckConstraint(condition=Q(qty__gt=0), name="suppo_line_qty_positive")]


class Bill(Attachment):
    """Tagihan yang harus dibayar: dari supplier (hutang) atau rutin (listrik, sewa, BPJS, pajak, ...)."""
    SUPPLIER, ROUTINE = "supplier", "rutin"
    KIND_CHOICES = [(SUPPLIER, "Supplier"), (ROUTINE, "Rutin / biaya")]
    ROUTINE_CATEGORIES = [("listrik", "Listrik"), ("air", "Air"), ("internet", "Internet & telepon"), ("sewa", "Sewa"),
                          ("bpjs", "BPJS"), ("pajak", "Pajak"), ("asuransi", "Asuransi"), ("lain", "Lain-lain")]
    UNPAID, PARTIAL, PAID = "unpaid", "partial", "paid"

    kind = models.CharField("Jenis", max_length=10, choices=KIND_CHOICES, default=SUPPLIER, db_index=True)
    branch = models.ForeignKey("core.Branch", on_delete=models.PROTECT, related_name="+", verbose_name="Cabang")
    vendor = models.CharField("Dari (supplier / penagih)", max_length=120, db_index=True)
    category = models.CharField("Kategori", max_length=20, blank=True)
    number = models.CharField("No. tagihan / periode", max_length=100, blank=True)
    date = models.DateField("Tanggal tagihan")
    due_date = models.DateField("Jatuh tempo", db_index=True)
    amount = models.DecimalField("Nominal", max_digits=18, decimal_places=2)
    amount_paid = models.DecimalField(max_digits=18, decimal_places=2, default=ZERO)
    po = models.ForeignKey(SupplierPO, null=True, blank=True, on_delete=models.SET_NULL, related_name="bills",
                           verbose_name="PO supplier")
    notes = models.TextField("Catatan", blank=True)
    is_void = models.BooleanField("Dibatalkan", default=False)
    void_reason = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["due_date", "id"]
        verbose_name = "Tagihan"
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="bill_amount_positive"),
            models.CheckConstraint(condition=Q(amount_paid__gte=0) & Q(amount_paid__lte=models.F("amount")),
                                   name="bill_paid_within_amount"),
        ]

    def __str__(self):
        return f"{self.vendor} {self.number}".strip()

    @property
    def balance(self):
        return self.amount - self.amount_paid

    @property
    def status(self):
        if self.amount_paid >= self.amount:
            return self.PAID
        return self.PARTIAL if self.amount_paid > 0 else self.UNPAID

    @property
    def category_label(self):
        return dict(self.ROUTINE_CATEGORIES).get(self.category, self.category)

    @property
    def days_to_due(self):
        """Sisa hari ke jatuh tempo (negatif = sudah lewat). None bila lunas/batal."""
        if self.is_void or self.status == self.PAID:
            return None
        return (self.due_date - timezone.localdate()).days


class BillPayment(models.Model):
    bill = models.ForeignKey(Bill, on_delete=models.PROTECT, related_name="payments")
    date = models.DateField("Tanggal bayar")
    amount = models.DecimalField("Nominal", max_digits=18, decimal_places=2)
    cash_entry = models.OneToOneField(CashEntry, on_delete=models.PROTECT, related_name="bill_payment")
    notes = models.CharField("Catatan", max_length=255, blank=True)
    is_void = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="billpay_amount_positive")]
