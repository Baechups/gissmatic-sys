from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q

from inventory.models import Product
from sales.models import Customer, Sale

ROMAN = ["", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"]

DEFAULT_INTRO = ("Bersama ini kami ajukan penawaran {brand} sesuai dengan permintaan Bapak/Ibu. "
                 "Adapun penawaran kami selengkapnya adalah sebagai berikut:")
DEFAULT_CLOSING = ("Dengan support engineering dan after sales service kami, "
                   "kami harap penawaran ini sesuai dengan kebutuhan Bapak/Ibu "
                   "dan kami dapat bekerjasama lebih baik.")


class Quotation(models.Model):
    DRAFT, SENT, ACCEPTED, REJECTED = "draft", "sent", "accepted", "rejected"
    STATUS_CHOICES = [(DRAFT, "Draft"), (SENT, "Terkirim"), (ACCEPTED, "Disetujui"), (REJECTED, "Ditolak / batal")]
    ITEM, PROJECT = "item", "project"
    KIND_CHOICES = [(ITEM, "Penawaran barang"), (PROJECT, "Penawaran project")]

    # Penawaran project: urutan nomor QTT sama, isi = material + jasa, surat mencetak total Material/Jasa
    kind = models.CharField("Jenis", max_length=10, choices=KIND_CHOICES, default=ITEM, db_index=True)
    project_title = models.CharField("Judul project", max_length=200, blank=True)
    cc = models.CharField("CC", max_length=100, blank=True)
    sf_percent = models.DecimalField("SF (%)", max_digits=5, decimal_places=2, default=Decimal("2.5"))
    round_to = models.PositiveIntegerField("Bulatkan ke (S$)", default=100)
    material_cost = models.DecimalField("Material (hitungan)", max_digits=18, decimal_places=2, default=Decimal("0"))
    service_cost = models.DecimalField("Jasa (hitungan)", max_digits=18, decimal_places=2, default=Decimal("0"))
    material_price = models.DecimalField("Material dicetak", max_digits=18, decimal_places=2, default=Decimal("0"))
    service_price = models.DecimalField("Jasa dicetak", max_digits=18, decimal_places=2, default=Decimal("0"))
    print_line_prices = models.BooleanField("Cetak harga per baris", default=False)
    scope = models.TextField("Scope pekerjaan (satu per baris)", blank=True)
    notes = models.TextField("Catatan lain (satu per baris)", blank=True)
    # Penawaran multi-panel (v1.10.109): [{"name", "material_price", "service_price"}] — harga dicetak per panel;
    # kosong = satu kelompok (cara lama). Baris menunjuk panelnya lewat QuotationLine.panel (indeks daftar ini).
    panels = models.JSONField("Panel", default=list, blank=True)

    number = models.CharField("Nomor", max_length=40, unique=True)
    seq = models.PositiveIntegerField(db_index=True)
    rev = models.PositiveSmallIntegerField("Revisi ke-", default=0)   # 0 = asli, 1 = R1, 2 = R2, ...
    date = models.DateField("Tanggal", db_index=True)
    status = models.CharField("Status", max_length=10, choices=STATUS_CHOICES, default=DRAFT, db_index=True)

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="quotations", verbose_name="Pelanggan")
    customer_name = models.CharField("Nama pelanggan di surat", max_length=200)
    attn = models.CharField("Attn", max_length=255, blank=True)
    phone = models.CharField("Telp", max_length=60, blank=True)
    email = models.CharField("Email", max_length=150, blank=True)
    location = models.CharField("Kota pelanggan", max_length=100, blank=True)
    lamp = models.CharField("Lampiran", max_length=60, blank=True, default="-")
    subject = models.CharField("Hal", max_length=100, default="Quotation")

    brand = models.CharField("Merek", max_length=60, default="SIEMENS")
    intro = models.TextField("Kalimat pembuka")
    price_term = models.CharField("Harga", max_length=200, blank=True)
    payment_term = models.CharField("Pembayaran", max_length=200, blank=True)
    payment_note = models.CharField("Keterangan pembayaran", max_length=200, blank=True)
    delivery_term = models.CharField("Delivery", max_length=200, blank=True)
    extra_terms = models.TextField("Syarat lain (satu per baris)", blank=True)
    validity = models.CharField("Validity", max_length=100, blank=True)
    closing = models.TextField("Kalimat penutup", blank=True)
    show_grand_total = models.BooleanField("Tampilkan baris total", default=True)

    city = models.CharField("Kota surat", max_length=50, default="Singapore")
    signer_name = models.CharField("Nama penanda tangan", max_length=100)
    signer_title = models.CharField("Jabatan", max_length=100, blank=True)
    sales_code = models.CharField(max_length=5, blank=True)
    signature_data = models.TextField(blank=True)  # salinan tanda tangan saat dokumen dibuat
    stamp_data = models.TextField(blank=True)  # salinan stempel perusahaan saat dibubuhkan

    subtotal = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0"))
    shipping_cost = models.DecimalField("Ongkos kirim", max_digits=18, decimal_places=2, default=Decimal("0"))
    # Mata uang penawaran (dari jenis pelanggan): lokal = SGD, overseas = EUR. Semua harga penawaran dalam mata uang ini.
    currency = models.CharField("Mata uang", max_length=3, choices=[("SGD", "SGD"), ("EUR", "EUR"), ("USD", "USD")],
                                default="SGD")
    eur_rate = models.DecimalField("Kurs EUR", max_digits=12, decimal_places=4, null=True, blank=True)
    usd_rate = models.DecimalField("Kurs EUR → USD", max_digits=12, decimal_places=4, null=True, blank=True)
    # Commercial terms (form "Quotation Desk"): lokasi pelanggan menentukan GST; harga jual = harga dasar ÷ (1 − margin)
    gst_on = models.BooleanField("Kenakan GST (pelanggan Singapore)", default=True)
    tax_rate = models.DecimalField("Tarif GST (%)", max_digits=5, decimal_places=2, default=Decimal("9"))
    margin_percent = models.DecimalField("Margin (%)", max_digits=5, decimal_places=2, null=True, blank=True)
    discount_percent = models.DecimalField("Diskon tambahan (%)", max_digits=5, decimal_places=2, default=Decimal("0"))
    incoterms = models.CharField("Incoterms", max_length=60, blank=True)
    validity_days = models.PositiveSmallIntegerField("Validity (hari)", null=True, blank=True)
    customer_ref = models.CharField("Customer reference / RFQ no.", max_length=80, blank=True)
    prepared_by = models.CharField("Prepared by", max_length=100, blank=True)
    remarks = models.TextField("Remarks", blank=True)
    address = models.TextField("Alamat pelanggan di surat", blank=True)
    price_factor = models.DecimalField("Faktor pengali", max_digits=14, decimal_places=8, null=True, blank=True)
    price_level = models.PositiveSmallIntegerField("Level P", null=True, blank=True)  # 0 = faktor manual
    price_minus = models.DecimalField("Minus (%)", max_digits=5, decimal_places=2, null=True, blank=True)
    price_up = models.DecimalField("Up (%)", max_digits=6, decimal_places=2, null=True, blank=True)
    sale = models.OneToOneField(Sale, null=True, blank=True, on_delete=models.SET_NULL, related_name="quotation")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    branch = models.ForeignKey("core.Branch", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                               verbose_name="Cabang")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    idempotency_key = models.UUIDField(null=True, blank=True, unique=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Penawaran"
        constraints = [models.UniqueConstraint(fields=["seq", "rev"], name="quotation_seq_rev_unique")]

    def __str__(self):
        return self.number

    @property
    def grand_total(self):
        return self.subtotal + self.shipping_cost

    @property
    def sgd_rate(self):
        from core.money import sgd_rate
        return sgd_rate(self.currency, self.eur_rate, self.usd_rate)

    @property
    def tax_amount(self):
        from core.money import round_money
        return round_money(self.grand_total * self.tax_rate / 100) if self.gst_on else Decimal("0")

    @property
    def total_incl_tax(self):
        return self.grand_total + self.tax_amount

    @property
    def valid_until_date(self):
        import datetime as dt
        return self.date + dt.timedelta(days=self.validity_days) if self.validity_days and self.date else None

    @property
    def address_lines(self):
        return [t.strip() for t in (self.address or "").splitlines() if t.strip()]

    @property
    def remarks_list(self):
        return [t.strip() for t in (self.remarks or "").splitlines() if t.strip()]

    @property
    def extra_terms_list(self):
        return [t.strip() for t in self.extra_terms.splitlines() if t.strip()]

    @property
    def is_project(self):
        return self.kind == self.PROJECT

    @property
    def project_total(self):
        return self.material_price + self.service_price

    @property
    def scope_list(self):
        return [t.strip().lstrip("-").strip() for t in self.scope.splitlines() if t.strip()]

    @property
    def notes_list(self):
        """Catatan bernomor; baris diawali '-' jadi sub-butir catatan di atasnya → [(teks, [sub...])]."""
        out = []
        for raw in self.notes.splitlines():
            t = raw.strip()
            if not t:
                continue
            if t.startswith("-") and out:
                out[-1][1].append(t.lstrip("-").strip())
            else:
                out.append((t.lstrip("-").strip(), []))
        return out


class QuotationLine(models.Model):
    quotation = models.ForeignKey(Quotation, on_delete=models.CASCADE, related_name="lines")
    position = models.PositiveIntegerField(default=0)
    product = models.ForeignKey(Product, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    type_code = models.CharField("Type", max_length=60)
    description = models.TextField("Deskripsi", blank=True)
    qty = models.DecimalField("Qty", max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    uom = models.CharField("Uom", max_length=20, default="PC")
    unit_price = models.DecimalField("@Price", max_digits=18, decimal_places=2)
    line_total = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0"))
    stock_note = models.CharField("Stock / delivery", max_length=60, blank=True)
    list_price = models.DecimalField("P1", max_digits=18, decimal_places=4, null=True, blank=True)
    list_currency = models.CharField(max_length=3, blank=True)
    price_factor = models.DecimalField("Faktor", max_digits=14, decimal_places=8, null=True, blank=True)
    price_level = models.PositiveSmallIntegerField("Level P", null=True, blank=True)  # kosong = ikut atas, 0 = manual
    price_minus = models.DecimalField("Minus (%)", max_digits=5, decimal_places=2, null=True, blank=True)
    price_up = models.DecimalField("Up (%)", max_digits=6, decimal_places=2, null=True, blank=True)
    # Ongkir per 1 pc — internal; sudah termasuk di unit_price, tidak dicetak terpisah
    ship_per_unit = models.DecimalField("Ongkir / pc", max_digits=18, decimal_places=2, default=Decimal("0"))
    MATERIAL, SERVICE = "material", "service"
    section = models.CharField("Bagian", max_length=10, choices=[(MATERIAL, "Material"), (SERVICE, "Jasa")], default=MATERIAL)
    brand = models.CharField("Brand", max_length=60, blank=True)
    # Barang 1 set (v1.10.56): komponen = baris biasa (qty = qty set × per_set, harga 0) milik baris set di atasnya;
    # di cetakan digabung ke baris set (core/sets.py)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE, related_name="parts")
    per_set = models.DecimalField("Qty per set", max_digits=14, decimal_places=2, null=True, blank=True)
    panel = models.PositiveSmallIntegerField("Panel", null=True, blank=True)     # indeks Quotation.panels

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.CheckConstraint(condition=Q(qty__gt=0), name="qline_qty_positive"),
            models.CheckConstraint(condition=Q(unit_price__gte=0), name="qline_price_non_negative"),
        ]


class QuotationAttachment(models.Model):
    """Lampiran penawaran (penawaran vendor, gambar, PO pelanggan). Disimpan di DB, bukan /media publik."""
    quotation = models.ForeignKey(Quotation, on_delete=models.CASCADE, related_name="attachments")
    name = models.CharField("Nama file", max_length=200)
    content_type = models.CharField(max_length=100, blank=True)
    size = models.PositiveIntegerField(default=0)
    data = models.BinaryField(editable=False)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        verbose_name = "Lampiran penawaran"


class QuotationAutosave(models.Model):
    """Isian penawaran baru yang belum disimpan (draft otomatis). Belum punya nomor QTT — nomor baru diambil
    saat user menekan Simpan, jadi draft yang dibuang tidak membuat nomor loncat."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    kind = models.CharField(max_length=10, choices=Quotation.KIND_CHOICES, default=Quotation.ITEM)
    data = models.JSONField(default=dict)          # isian form apa adanya: {nama_field: nilai | [nilai]}
    customer_name = models.CharField(max_length=200, blank=True)
    attn = models.CharField(max_length=255, blank=True)
    n_lines = models.PositiveSmallIntegerField(default=0)
    # Kunci acak per halaman form (dibuat static/js/autosave.js) — simpanan beruntun dari halaman yang sama
    # selalu memperbarui draft yang sama walau id belum sempat diterima browser (mencegah draft dobel)
    client_key = models.CharField(max_length=40, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        verbose_name = "Draft otomatis penawaran"
