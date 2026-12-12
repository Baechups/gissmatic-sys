import datetime as dt
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction


class Branch(models.Model):
    code = models.CharField("Kode", max_length=10, unique=True)
    name = models.CharField("Nama cabang", max_length=100)
    address = models.TextField("Alamat", blank=True)

    class Meta:
        ordering = ["code"]
        verbose_name = "Cabang"

    def __str__(self):
        return self.name

    @classmethod
    def only(cls):
        """Cabang satu-satunya (instalasi satu cabang), atau None bila ada beberapa / belum ada."""
        rows = list(cls.objects.all()[:2])
        return rows[0] if len(rows) == 1 else None


class Warehouse(models.Model):
    code = models.CharField("Kode", max_length=10, unique=True)
    name = models.CharField("Nama gudang", max_length=100)
    branch = models.ForeignKey(Branch, on_delete=models.PROTECT, related_name="warehouses", verbose_name="Cabang")
    is_active = models.BooleanField("Aktif", default=True)

    class Meta:
        ordering = ["code"]
        verbose_name = "Gudang"

    def __str__(self):
        return self.name


def logo_upload_to(instance, filename):
    ext = filename.rsplit(".", 1)[-1].lower()
    stamp = dt.datetime.now().strftime("%Y%m%d%H%M%S")
    return f"company/logo-{stamp}.{ext}"


class CompanySetting(models.Model):
    """Pengaturan perusahaan (satu baris, pk=1)."""

    name = models.CharField("Nama perusahaan", max_length=150, default="Gissmatic Automatisierung Pte Ltd")
    address = models.TextField("Alamat", blank=True)
    phone = models.CharField("Telepon", max_length=50, blank=True)
    email = models.EmailField("Email", blank=True)
    website = models.CharField("Website", max_length=100, blank=True)
    uen = models.CharField("UEN", max_length=20, blank=True, help_text="Nomor registrasi perusahaan (ACRA).")
    gst_reg_no = models.CharField("GST Reg. No.", max_length=20, blank=True,
                                  help_text="Wajib dicetak di tax invoice. Kosongkan bila perusahaan belum terdaftar GST.")
    logo = models.ImageField("Logo", upload_to=logo_upload_to, blank=True)
    bank_info = models.TextField(
        "Rekening perusahaan (default di invoice)", blank=True,
        help_text="Contoh: Bank ABC · 123-456-7890 · a.n. Gissmatic Automatisierung Pte Ltd",
    )
    payment_notes = models.TextField("Catatan pembayaran (default di invoice)", blank=True)
    letterhead_header = models.ImageField("Kop surat (gambar atas)", upload_to="company/", blank=True,
                                         help_text="Kosongkan untuk memakai kop bawaan Gissmatic.")
    letterhead_footer = models.ImageField("Footer surat (gambar bawah)", upload_to="company/", blank=True)
    doc_badges = models.ImageField("Lencana partner di dokumen", upload_to="company/", blank=True,
                                   help_text="Gambar lencana/sertifikat (mis. distributor resmi) di kepala dokumen cetak, "
                                             "di antara logo dan judul.")
    quotation_next_number = models.PositiveIntegerField("Nomor penawaran berikutnya", default=1)
    quotation_city = models.CharField("Kota di surat", max_length=50, default="Singapore")
    stamp_data = models.TextField("Stempel perusahaan", blank=True)
    eur_rate = models.DecimalField("Kurs EUR (S$)", max_digits=12, decimal_places=4, default=Decimal("1.45"),
                                   help_text="Default kurs saat membuat penawaran/penjualan; bisa diubah per dokumen.")
    usd_rate = models.DecimalField("Kurs EUR → USD", max_digits=12, decimal_places=4, default=Decimal("1.15"),
                                   help_text="US$ per 1 EUR; dipakai penawaran bermata uang USD.")
    eur_rate_updated_at = models.DateTimeField("Kurs terakhir diubah", null=True, blank=True)
    eur_rate_updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                            related_name="+", verbose_name="Kurs diubah oleh")
    price_factor = models.DecimalField("Faktor manual default", max_digits=8, decimal_places=4, default=Decimal("1"),
                                       validators=[MinValueValidator(Decimal("0"))],
                                       help_text="Dipakai bila level harga dipilih 'Manual'.")
    price_level_step = models.DecimalField("Selisih antar level P (%)", max_digits=5, decimal_places=2, default=Decimal("5"),
                                           validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("50"))],
                                           help_text="P2 = P1 − 5%, P3 = P2 − 5%, dst. (bertingkat).")
    default_price_level = models.PositiveSmallIntegerField("Level P default", default=1)
    default_price_minus = models.DecimalField("Minus default (%)", max_digits=5, decimal_places=2, default=Decimal("0"))
    default_price_up = models.DecimalField("Up default (%)", max_digits=6, decimal_places=2, default=Decimal("0"),
                                           help_text="Kenaikan P1 sebelum diberi level/minus (mis. saat ada kenaikan harga).")
    price_round_to = models.DecimalField("Pembulatan harga ke atas (S$)", max_digits=10, decimal_places=2, default=Decimal("1"),
                                                 help_text="Harga hasil P1 × kurs × faktor dibulatkan ke atas ke kelipatan ini.")
    warranty_months = models.PositiveIntegerField("Masa garansi (bulan)", default=12)
    receipt_stock_cutoff = models.DateField(
        "Batas tanggal stok awal", null=True, blank=True,
        help_text="Kedatangan barang (dari Excel) bertanggal sampai hari ini dianggap SUDAH termasuk stok awal, "
                  "jadi hanya dicatat sebagai riwayat tanpa menambah stok.")  # PNG transparan (data URI), tidak publik
    tax_name = models.CharField("Nama pajak", max_length=30, default="GST")
    tax_rate = models.DecimalField(
        "Tarif pajak (%)", max_digits=5, decimal_places=2, default=Decimal("9"),
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("100"))],
        help_text="Diisi sesuai ketentuan yang berlaku. Tarif disalin ke setiap transaksi saat disimpan.",
    )
    tax_default_on = models.BooleanField("Pajak aktif secara default di penjualan baru", default=False)
    payment_terms_days = models.PositiveIntegerField("Jatuh tempo default (hari)", default=30)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Pengaturan perusahaan"

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        return self.name


class DocumentSequence(models.Model):
    """Penomoran dokumen per prefix & periode (YYYYMM), aman terhadap permintaan bersamaan."""

    prefix = models.CharField(max_length=10)
    period = models.CharField(max_length=6)
    last_number = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["prefix", "period"], name="uniq_docseq_prefix_period")]

    @classmethod
    def next_number(cls, prefix, date):
        """Harus dipanggil di dalam transaction.atomic(). Mengunci baris sequence."""
        if not transaction.get_connection().in_atomic_block:
            raise RuntimeError("next_number harus dipanggil di dalam transaksi")
        period = date.strftime("%Y%m")
        seq, _ = cls.objects.select_for_update().get_or_create(prefix=prefix, period=period)
        seq.last_number += 1
        seq.save(update_fields=["last_number"])
        return f"{prefix}-{period}-{seq.last_number:04d}"

    @classmethod
    def lock(cls, prefix, date):
        """Antrean untuk nomor yang dihitung dari data (mis. POGIS / SJ per cabang per bulan): kunci baris (prefix, bulan)
        sampai transaksi selesai, agar dua permintaan bersamaan tidak mendapat nomor yang sama."""
        if not transaction.get_connection().in_atomic_block:
            raise RuntimeError("lock harus dipanggil di dalam transaksi")
        cls.objects.select_for_update().get_or_create(prefix=prefix[:10], period=date.strftime("%Y%m"))


class AuditLog(models.Model):
    created_at = models.DateTimeField("Waktu", auto_now_add=True, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", verbose_name="Pengguna",
    )
    username = models.CharField(max_length=150, blank=True)
    action = models.CharField("Aksi", max_length=60, db_index=True)
    object_type = models.CharField("Objek", max_length=60, blank=True, db_index=True)
    object_id = models.CharField(max_length=40, blank=True)
    object_repr = models.CharField(max_length=200, blank=True)
    data = models.JSONField(default=dict, blank=True)
    reason = models.TextField("Alasan", blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Audit log"

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.username} {self.action}"


class SubmissionToken(models.Model):
    """Token sekali pakai dari formulir untuk mencegah pencatatan ganda (klik berulang)."""

    key = models.UUIDField(primary_key=True)
    created_at = models.DateTimeField(auto_now_add=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    ref = models.CharField(max_length=100, blank=True)


class Notification(models.Model):
    """Notifikasi lonceng per user (v1.10.7) — saat ini dari Transfer Antar Cabang. Dibaca = read_at terisi.
    Tombol Kirim / Terima di panel dihitung dari status permintaan saat panel dibuka (core/notify.py)."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    kind = models.CharField(max_length=20, default="transfer")
    title = models.CharField(max_length=200)
    meta = models.CharField(max_length=200, blank=True)
    note = models.CharField(max_length=250, blank=True)
    url = models.CharField(max_length=300)
    object_type = models.CharField(max_length=60, blank=True)
    object_id = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["user", "read_at"], name="notif_user_unread")]
        verbose_name = "Notifikasi"

    def __str__(self):
        return self.title


class ChatMessage(models.Model):
    """Pesan chat (v1.10.90, core/chat.py). branch kosong = ruang "Semua"; terisi = ruang cabang itu.
    Dihapus = isi dikosongkan + deleted_at terisi (barisnya tinggal sebagai penanda "Pesan dihapus")."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="chat_messages")
    branch = models.ForeignKey(Branch, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    text = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["id"]
        indexes = [models.Index(fields=["branch", "id"], name="chat_room_id")]
        verbose_name = "Pesan chat"

    def __str__(self):
        return f"chat #{self.pk}"


class ChatRead(models.Model):
    """Pesan terakhir yang sudah dilihat user di satu ruang (room = "all" atau id cabang) → angka belum dibaca."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    room = models.CharField(max_length=12)
    last_id = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "room"], name="chat_read_user_room")]


class PushKey(models.Model):
    """Sepasang kunci VAPID untuk notifikasi push (v1.10.97, core/push.py) — satu baris, dibuat otomatis saat pertama
    dipakai. Kunci privat hanya untuk menandatangani kiriman ke layanan push; tidak pernah dikirim ke browser."""
    private_pem = models.TextField()
    public_key = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)


class PushSubscription(models.Model):
    """Satu HP/browser yang menyalakan "Notifikasi di HP ini" (v1.10.97). Baris dihapus saat user keluar (logout),
    saklar dimatikan, atau layanan push melaporkan langganan sudah tidak berlaku."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_subscriptions")
    endpoint = models.CharField(max_length=600, unique=True)
    p256dh = models.CharField(max_length=120)
    auth = models.CharField(max_length=60)
    session_key = models.CharField(max_length=40, blank=True, db_index=True)
    user_agent = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Langganan notifikasi push"
