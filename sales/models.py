from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q

from core.models import Warehouse
from inventory.models import Product


class Customer(models.Model):
    # Jenis pelanggan menentukan mata uang dokumennya: lokal = SGD, overseas = EUR (penawaran, penjualan, invoice).
    LOCAL, OVERSEAS = "local", "overseas"
    MARKET_CHOICES = [(LOCAL, "Lokal (SGD)"), (OVERSEAS, "Overseas (EUR)")]
    name = models.CharField("Nama pelanggan", max_length=200)
    market = models.CharField("Jenis pelanggan", max_length=10, choices=MARKET_CHOICES, default=LOCAL,
                              help_text="Lokal: dokumen dalam S$. Overseas: penawaran, penjualan & invoice dalam EUR.")
    phone = models.CharField("Nomor telepon", max_length=50, blank=True)
    address = models.TextField("Alamat")
    email = models.EmailField("Email", blank=True)
    contact_person = models.CharField("Nama kontak", max_length=100, blank=True)
    letter_name = models.CharField("Nama di surat", max_length=200, blank=True,
                                   help_text="Nama yang dicetak di penawaran, mis. PT. BINA INDONESIA. Kosong = nama pelanggan.")
    city = models.CharField("Kota", max_length=100, blank=True, help_text="Dicetak di penawaran, mis. SINGAPORE")
    uen = models.CharField("UEN", max_length=20, blank=True, help_text="Nomor registrasi perusahaan pelanggan (opsional)")
    billing_name = models.CharField("Nama di invoice", max_length=200, blank=True, help_text="Dicetak di surat jalan & invoice. Kosong = nama di surat / nama pelanggan")
    payment_terms_days = models.PositiveIntegerField(
        "Termin pembayaran (hari)", null=True, blank=True,
        help_text="Jatuh tempo default untuk pelanggan ini, mis. 30, 45, 60. Kosongkan untuk memakai default perusahaan.")
    is_active = models.BooleanField("Aktif", default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Pelanggan"

    def __str__(self):
        return self.name

    @property
    def doc_name(self):
        """Nama di surat jalan & invoice (v1.10.64): nama di invoice → nama di surat → nama pelanggan."""
        return (self.billing_name or self.letter_name or self.name).strip()

    @property
    def currency(self):
        """Mata uang dokumen baru untuk pelanggan ini: overseas = EUR, lokal = SGD."""
        return "EUR" if self.market == self.OVERSEAS else "SGD"


class CustomerContact(models.Model):
    """Orang yang bisa dituju (Attn) di penawaran. Satu PT boleh banyak kontak; satu kontak utama."""
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name="contacts")
    name = models.CharField("Nama (Attn)", max_length=100)
    position = models.CharField("Bagian / jabatan", max_length=100, blank=True)
    phone = models.CharField("HP / Telp", max_length=50, blank=True)
    email = models.EmailField("Email", blank=True)
    is_primary = models.BooleanField("Utama", default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_primary", "name", "id"]
        verbose_name = "Kontak pelanggan"

    def __str__(self):
        return self.name


class SaleQuerySet(models.QuerySet):
    def items(self):
        """Penjualan biasa — Transaksi Project (v1.10.19) terpisah dari daftar, piutang, laporan & dashboard penjualan."""
        return self.filter(item_q())

    def projects(self):
        return self.filter(kind=Sale.PROJECT)


def item_q(prefix=""):
    """Filter penjualan biasa; prefix "sale__" untuk Payment/Invoice/SaleLine."""
    return Q(**{f"{prefix}kind": Sale.ITEM})


class Sale(models.Model):
    DRAFT, CONFIRMED, CANCELLED = "draft", "confirmed", "cancelled"
    ITEM, PROJECT = "item", "project"
    KIND_CHOICES = [(ITEM, "Penjualan"), (PROJECT, "Transaksi project")]
    STATUS_CHOICES = [(DRAFT, "Draft"), (CONFIRMED, "Dikonfirmasi"), (CANCELLED, "Dibatalkan")]
    UNPAID, PARTIAL, PAID = "unpaid", "partial", "paid"
    PAYMENT_CHOICES = [(UNPAID, "Belum dibayar"), (PARTIAL, "Sebagian dibayar"), (PAID, "Lunas")]

    number = models.CharField("Nomor", max_length=30, unique=True)
    date = models.DateField("Tanggal", db_index=True)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="sales", verbose_name="Pelanggan")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="sales", verbose_name="Gudang")
    status = models.CharField("Status", max_length=12, choices=STATUS_CHOICES, default=DRAFT, db_index=True)
    payment_status = models.CharField("Status bayar", max_length=12, choices=PAYMENT_CHOICES, default=UNPAID, db_index=True)

    # Snapshot pelanggan (dibekukan saat konfirmasi)
    customer_name = models.CharField(max_length=200)
    customer_phone = models.CharField(max_length=50, blank=True)
    customer_address = models.TextField(blank=True)
    customer_email = models.CharField(max_length=254, blank=True)

    tax_enabled = models.BooleanField("Kenakan pajak", default=False)
    tax_name = models.CharField(max_length=30, blank=True)
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0"))

    subtotal = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0"))
    discount_total = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0"))
    shipping_cost = models.DecimalField("Ongkos kirim", max_digits=18, decimal_places=2, default=Decimal("0"),
                                        validators=[MinValueValidator(Decimal("0"))])
    # Mata uang dokumen (dari jenis pelanggan saat draft disimpan): semua nominal penjualan ini — baris, total,
    # pembayaran, invoice, termin, retur — dalam mata uang ini. Penjualan EUR wajib punya eur_rate (konversi laporan S$).
    currency = models.CharField("Mata uang", max_length=3, choices=[("SGD", "SGD"), ("EUR", "EUR"), ("USD", "USD")],
                                default="SGD", db_index=True)
    eur_rate = models.DecimalField("Kurs EUR", max_digits=12, decimal_places=4, null=True, blank=True)
    usd_rate = models.DecimalField("Kurs EUR → USD", max_digits=12, decimal_places=4, null=True, blank=True)
    # S$ per 1 unit mata uang dokumen (EUR: eur_rate; USD: eur_rate ÷ usd_rate) — konversi laporan gabungan ke S$
    sgd_rate = models.DecimalField("Kurs ke S$", max_digits=14, decimal_places=6, null=True, blank=True)
    price_factor = models.DecimalField("Faktor pengali", max_digits=14, decimal_places=8, null=True, blank=True)
    price_level = models.PositiveSmallIntegerField("Level P", null=True, blank=True)  # 0 = faktor manual
    price_minus = models.DecimalField("Minus (%)", max_digits=5, decimal_places=2, null=True, blank=True)
    price_up = models.DecimalField("Up (%)", max_digits=6, decimal_places=2, null=True, blank=True)
    taxable_amount = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0"))
    tax_amount = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0"))
    total = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0"))
    amount_paid = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0"))

    customer_po = models.CharField("No. PO pelanggan", max_length=60, blank=True)
    customer_po_date = models.DateField("Tgl PO", null=True, blank=True)
    # Penjualan jasa: tidak memakai surat jalan (tidak masuk "Belum dikirim"); dokumennya Berita Acara + Invoice
    service_only = models.BooleanField("Jasa — Berita Acara, tanpa surat jalan", default=False)
    ba_number = models.CharField("No. Berita Acara", max_length=40, blank=True)
    ba_date = models.DateField("Tgl Berita Acara", null=True, blank=True)
    ba_signer_name = models.CharField("Penanda tangan BAST", max_length=80, blank=True)    # v1.10.51 "Diserahkan Oleh"
    ba_signer_title = models.CharField("Jabatan penanda tangan BAST", max_length=60, blank=True)
    # Dokumen PO pelanggan (disimpan di DB, hanya bisa diunduh lewat halaman ber-login). Isi filenya di tabel
    # tersendiri `SalePOFile` (v1.10.105) — jangan taruh data biner di Sale: Sale ikut dimuat lewat
    # select_related("sale") di ratusan tempat, sehingga file sampai 10 MB terbawa ke setiap baris.
    po_file_name = models.CharField("Nama file PO", max_length=200, blank=True)
    po_file_type = models.CharField(max_length=100, blank=True)
    notes = models.TextField("Catatan", blank=True)
    idempotency_key = models.UUIDField(null=True, blank=True, unique=True)
    copied_from = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="copies")

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    branch = models.ForeignKey("core.Branch", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                               verbose_name="Cabang")
    salesperson = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="sales_handled", verbose_name="Sales")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.TextField(blank=True)
    # Transaksi Project (v1.10.19): material (BOQ) + jasa, nilai sesuai PO, termin dengan invoice per termin, BAST jasa
    # (ba_number/ba_date). Menu sendiri — tidak ikut daftar/piutang/laporan penjualan biasa (Sale.objects.items()).
    kind = models.CharField("Jenis", max_length=10, choices=KIND_CHOICES, default=ITEM, db_index=True)
    # PO Indent (v1.10.34): pesanan berisi barang ready + indent → kirim parsial (ready dulu) atau tunggu lengkap
    PARTIAL_SHIP, COMPLETE_SHIP = "partial", "complete"
    DELIVERY_METHOD_CHOICES = [(PARTIAL_SHIP, "Kirim parsial"), (COMPLETE_SHIP, "Tunggu lengkap")]
    delivery_method = models.CharField("Metode pengiriman", max_length=10, choices=DELIVERY_METHOD_CHOICES,
                                       default=PARTIAL_SHIP)
    project_title = models.CharField("Judul project", max_length=200, blank=True)
    attn = models.CharField("Attn", max_length=255, blank=True)
    # Commercial terms (form gaya Quotation Desk)
    payment_term = models.CharField("Payment terms", max_length=100, blank=True)
    incoterms = models.CharField("Incoterms", max_length=60, blank=True)
    margin_percent = models.DecimalField("Margin (%)", max_digits=5, decimal_places=2, null=True, blank=True)
    discount_percent = models.DecimalField("Diskon tambahan (%)", max_digits=5, decimal_places=2, null=True, blank=True)
    prepared_by = models.CharField("Prepared by", max_length=100, blank=True)

    objects = SaleQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Penjualan"
        constraints = [
            models.CheckConstraint(condition=Q(amount_paid__gte=0), name="sale_paid_non_negative"),
            models.CheckConstraint(condition=Q(amount_paid__lte=models.F("total")), name="sale_paid_lte_total"),
        ]

    def __str__(self):
        return self.number

    @property
    def balance_due(self):
        return self.total - self.amount_paid

    @property
    def is_eur(self):
        return self.currency == "EUR"

    @property
    def is_foreign(self):
        """Bukan S$ → dokumen mencetak padanan S$."""
        return self.currency != "SGD"

    @property
    def currency_fixed(self):
        """Penjualan dari penawaran: mata uang ikut penawarannya, tidak berganti saat pelanggan diganti di form."""
        return hasattr(self, "quotation")

    @property
    def total_sgd(self):
        """Total dalam S$ (penjualan EUR × kurs dokumen) — untuk laporan gabungan."""
        from core.money import to_sgd
        return to_sgd(self.total, self.currency, self.sgd_rate)

    @property
    def is_draft(self):
        return self.status == self.DRAFT

    @property
    def is_confirmed(self):
        return self.status == self.CONFIRMED

    @property
    def is_cancelled(self):
        return self.status == self.CANCELLED

    @property
    def invoice(self):
        """Invoice pertama (sejak v1.10.61 penjualan bisa punya beberapa invoice — satu per surat jalan; daftar lengkap:
        `invoices`). Tidak ada → NoInvoice (Invoice.DoesNotExist + AttributeError), sama seperti relasi 1-1 dulu."""
        invs = sorted(self.invoices.all(), key=lambda i: (i.invoice_date, i.pk))
        if not invs:
            from invoicing.models import NoInvoice
            raise NoInvoice("Penjualan belum punya invoice.")
        return invs[0]

    @property
    def open_invoice(self):
        """Invoice terlama yang belum lunas (dasar jatuh tempo, kolom Telat & umur piutang), atau None."""
        if self.status != self.CONFIRMED or self.payment_status == self.PAID:
            return None
        from invoicing.services import allocations
        paid = allocations(self)
        return next((i for i in sorted(self.invoices.all(), key=lambda i: (i.invoice_date, i.pk))
                     if paid.get(i.pk, 0) < i.total), None)

    @property
    def days_late(self):
        """Jumlah hari telat bayar: hari sejak jatuh tempo invoice terlama yang belum lunas bila penjualan
        dikonfirmasi, belum lunas, dan sudah lewat tanggal jatuh tempo.
        None bila tidak ada invoice/jatuh tempo, sudah lunas, batal, atau belum jatuh tempo."""
        from django.utils import timezone
        inv = self.open_invoice
        if not inv or not inv.due_date:
            return None
        delta = (timezone.localdate() - inv.due_date).days
        return delta if delta > 0 else None


class SalePOFile(models.Model):
    """Isi file PO pelanggan (v1.10.105). Dipisah dari Sale agar hanya dimuat saat diunduh; nama & tipe tetap di Sale."""
    sale = models.OneToOneField(Sale, on_delete=models.CASCADE, primary_key=True, related_name="po_file")
    data = models.BinaryField(editable=False)

    @classmethod
    def read(cls, sale):
        """→ bytes isi file PO penjualan ini, atau None."""
        data = cls.objects.filter(sale=sale).values_list("data", flat=True).first()
        return None if data is None else bytes(data)

    @classmethod
    def store(cls, sale, data, name, ctype):
        """Simpan/ganti file PO (data None = hapus). Nama & tipe ikut diperbarui di Sale."""
        if data is None:
            cls.objects.filter(sale=sale).delete()
            name = ctype = ""
        else:
            cls.objects.update_or_create(sale=sale, defaults={"data": data})
        sale.po_file_name, sale.po_file_type = name, ctype
        sale.save(update_fields=["po_file_name", "po_file_type", "updated_at"])


class SaleLine(models.Model):
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="lines")
    position = models.PositiveIntegerField(default=0)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="sale_lines", verbose_name="Barang")
    product_sku = models.CharField(max_length=60)
    product_name = models.CharField(max_length=500)
    unit = models.CharField(max_length=20)
    qty = models.DecimalField("Qty", max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    unit_price = models.DecimalField("Harga satuan", max_digits=18, decimal_places=2, validators=[MinValueValidator(Decimal("0"))])
    discount_percent = models.DecimalField(
        "Diskon %", max_digits=5, decimal_places=2, default=Decimal("0"),
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("100"))],
    )
    gross_amount = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0"))
    discount_amount = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0"))
    # v1.10.99: True = diskon diketik sebagai rupiah per baris (discount_amount = angka itu; discount_percent hanya
    # hasil hitung untuk laporan). False = diskon persen seperti sebelumnya.
    discount_fixed = models.BooleanField("Diskon nominal", default=False)
    line_total = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0"))
    # Dasar perhitungan harga (P1 × kurs × faktor) — hanya catatan, harga final tetap unit_price
    list_price = models.DecimalField("P1", max_digits=18, decimal_places=4, null=True, blank=True)
    list_currency = models.CharField(max_length=3, blank=True)
    price_factor = models.DecimalField("Faktor", max_digits=14, decimal_places=8, null=True, blank=True)
    price_level = models.PositiveSmallIntegerField("Level P", null=True, blank=True)  # kosong = ikut atas, 0 = manual
    price_minus = models.DecimalField("Minus (%)", max_digits=5, decimal_places=2, null=True, blank=True)
    price_up = models.DecimalField("Up (%)", max_digits=6, decimal_places=2, null=True, blank=True)
    # Ongkir per 1 pc — internal, sudah termasuk di unit_price (tidak dicetak terpisah)
    ship_per_unit = models.DecimalField("Ongkir / pc", max_digits=18, decimal_places=2, default=Decimal("0"))
    serial_numbers = models.TextField("Serial number", blank=True, help_text="Satu per baris")
    # Transaksi project: bagian material/jasa, harga hitungan internal yang diketik (harga jual disesuaikan ke nilai PO), brand
    MATERIAL, SERVICE = "material", "service"
    section = models.CharField("Bagian", max_length=10, blank=True, choices=[(MATERIAL, "Material"), (SERVICE, "Jasa")])
    calc_price = models.DecimalField("Harga hitungan", max_digits=18, decimal_places=2, null=True, blank=True)
    brand = models.CharField("Brand", max_length=60, blank=True)
    # PO Indent (v1.10.34): status barang saat PO diinput (kosong = pesanan lama → ditentukan dari stok),
    # deadline dari marketing, dan baris Order List (draft indent / No. PO KJ) tempat barang ini dipesan
    READY, INDENT = "ready", "indent"
    SUPPLY_CHOICES = [(READY, "Ready stock"), (INDENT, "Indent")]
    supply = models.CharField("Status barang", max_length=10, choices=SUPPLY_CHOICES, blank=True)
    delivery_note = models.CharField("Estimated delivery time", max_length=60, blank=True)
    deadline = models.DateField("Deadline", null=True, blank=True)
    indent_po_line = models.ForeignKey("purchasing.PurchaseOrderLine", null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name="sale_lines", verbose_name="Order indent")
    # v1.10.40: urutan jatah barang indent yang datang, diatur marketing (1 = paling dulu; kosong = urut tanggal)
    indent_priority = models.PositiveSmallIntegerField("Prioritas indent", null=True, blank=True)
    # Barang 1 set (v1.10.56): komponen = baris biasa (stok, ready/indent, SJ sendiri; qty = qty set × per_set,
    # harga 0) milik baris set di atasnya; di invoice/faktur digabung ke baris set (core/sets.py)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE, related_name="parts")
    per_set = models.DecimalField("Qty per set", max_digits=14, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.CheckConstraint(condition=Q(qty__gt=0), name="saleline_qty_positive"),
            models.CheckConstraint(condition=Q(unit_price__gte=0), name="saleline_price_non_negative"),
            models.CheckConstraint(condition=Q(discount_percent__gte=0) & Q(discount_percent__lte=100), name="saleline_discount_range"),
        ]

    def __str__(self):
        return f"{self.sale.number} {self.product_sku}"


class Payment(models.Model):
    TRANSFER, CASH, GIRO, OTHER = "transfer", "cash", "giro", "other"
    RETUR, CREDIT = "retur", "kredit"       # bukan uang masuk: nota kredit retur & pemakaian saldo kredit pelanggan
    METHOD_CHOICES = [(TRANSFER, "Transfer bank"), (CASH, "Tunai"), (GIRO, "Giro / Cek"), (OTHER, "Lainnya"),
                      (CREDIT, "Saldo kredit pelanggan"), (RETUR, "Nota kredit (retur)")]
    NON_CASH = (RETUR, CREDIT)

    sale = models.ForeignKey(Sale, on_delete=models.PROTECT, related_name="payments", verbose_name="Penjualan")
    date = models.DateField("Tanggal bayar", db_index=True)
    amount = models.DecimalField("Nominal", max_digits=18, decimal_places=2)
    method = models.CharField("Metode", max_length=12, choices=METHOD_CHOICES, default=TRANSFER)
    reference = models.CharField("Referensi", max_length=100, blank=True)
    notes = models.CharField("Catatan", max_length=255, blank=True)
    idempotency_key = models.UUIDField(null=True, blank=True, unique=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    is_void = models.BooleanField("Dibatalkan", default=False)
    void_reason = models.TextField(blank=True)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    voided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-date", "-id"]
        verbose_name = "Pembayaran"
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="payment_amount_positive")]

    def __str__(self):
        return f"{self.sale.number} {self.date} {self.amount}"

    @property
    def currency(self):
        return self.sale.currency


class SaleTerm(models.Model):
    """Termin pembayaran Transaksi Project (v1.10.19) dan penjualan barang (DP / pelunasan, v1.10.60, `sales/terms.py`).
    Tiap termin ditagih dengan invoice sendiri (nomor dari urutan INV yang sama dengan invoice biasa, GST per termin).
    DPP & GST dihitung saat transaksi disimpan; termin terakhir tiap bagian menampung sisa pembulatan supaya jumlah
    termin = nilai kontrak."""
    MATERIAL, SERVICE, TOTAL = "material", "service", "total"
    BASIS_CHOICES = [(MATERIAL, "Material"), (SERVICE, "Jasa"), (TOTAL, "Total")]

    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="terms")
    position = models.PositiveSmallIntegerField(default=0)
    label = models.CharField("Termin", max_length=80)
    basis = models.CharField("Dari", max_length=10, choices=BASIS_CHOICES, default=TOTAL)
    percent = models.DecimalField("%", max_digits=5, decimal_places=2,
                                  validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(Decimal("100"))])
    condition = models.CharField("Syarat tagih", max_length=120, blank=True)
    due_days = models.PositiveSmallIntegerField("Tempo (hari)", default=30)
    dpp = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0"))
    tax_amount = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0"))
    # invoice termin (kosong = belum ditagih)
    number = models.CharField("No. invoice", max_length=30, blank=True)
    invoice_date = models.DateField("Tanggal invoice", null=True, blank=True)
    due_date = models.DateField("Jatuh tempo", null=True, blank=True)
    invoice_notes = models.TextField("Catatan invoice", blank=True)
    faktur_number = models.CharField("No. faktur", max_length=40, blank=True)   # NO di faktur Excel, diisi sendiri (v1.10.60)
    company_snapshot = models.JSONField(default=dict, blank=True)
    invoiced_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    invoiced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["position", "id"]
        verbose_name = "Termin project"
        constraints = [models.UniqueConstraint(fields=["number"], condition=~Q(number=""), name="saleterm_number_unique")]

    def __str__(self):
        return f"{self.sale.number} T{self.position + 1}"

    @property
    def currency(self):
        return self.sale.currency

    @property
    def total(self):
        return self.dpp + self.tax_amount

    @property
    def is_invoiced(self):
        return bool(self.number)

    @property
    def needs_bast(self):
        cond = self.condition.lower()          # "After handover certificate" (bawaan) atau ketikan "BAST"
        return "bast" in cond or "handover" in cond
