from decimal import Decimal

from django import forms
from django.forms import BaseFormSet, formset_factory
from django.utils import timezone

from core.forms import DateInput, StyledForm, StyledModelForm
from core.models import Warehouse
from inventory.models import Product

from .models import Customer, CustomerContact, Payment


class CustomerForm(StyledModelForm):
    class Meta:
        model = Customer
        fields = ["name", "market", "letter_name", "city", "phone", "email", "address", "payment_terms_days", "is_active",
                  "uen", "billing_name"]
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["market"].required = False      # kosong = tetap / Lokal

    def clean_market(self):
        """Jenis pelanggan = mata uang dokumennya. Setelah ada penawaran/penjualan tidak boleh diganti, supaya
        piutang, saldo kredit & laporan pelanggan ini tetap dalam satu mata uang."""
        market = self.cleaned_data.get("market") or self.instance.market or Customer.LOCAL
        c = self.instance
        if c.pk and market != Customer.objects.filter(pk=c.pk).values_list("market", flat=True).first():
            if c.sales.exists() or c.quotations.exists():
                raise forms.ValidationError("Jenis pelanggan tidak bisa diganti karena sudah ada penawaran/penjualan "
                                            "dalam mata uang lama. Buat data pelanggan baru untuk mata uang lain.")
        return market

    def clean_phone(self):
        phone = self.cleaned_data["phone"].strip()
        if phone in ("", "-"):
            return phone
        digits = [c for c in phone if c.isdigit()]
        if len(digits) < 6:
            raise forms.ValidationError("Nomor telepon tidak valid.")
        return phone



class ContactForm(StyledModelForm):
    class Meta:
        model = CustomerContact
        fields = ["name", "position", "phone", "email", "is_primary"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["is_primary"].widget.attrs.update({"class": "js-primary"})
        self.fields["name"].widget.attrs.update({"placeholder": "mis. Ibu Intan"})


ContactFormSet = forms.inlineformset_factory(Customer, CustomerContact, form=ContactForm, extra=0, can_delete=True)

class SaleHeaderForm(StyledForm):
    token = forms.CharField(widget=forms.HiddenInput, required=False)
    number = forms.CharField(label="Nomor penjualan", max_length=30, required=False,
                             help_text="Otomatis GIS(tahun).(bulan)(cabang)-000XXX, urut per bulan — boleh diganti. Nomor ini juga jadi nomor surat jalan.")
    date = forms.DateField(label="Tanggal", widget=DateInput())
    customer = forms.ModelChoiceField(label="Pelanggan", queryset=Customer.objects.filter(is_active=True),
                                      widget=forms.Select(attrs={"data-search": "Ketik nama pelanggan…"}))
    warehouse = forms.ModelChoiceField(label="Gudang (sumber stok)", queryset=Warehouse.objects.filter(is_active=True))
    customer_po = forms.CharField(label="No. PO pelanggan", required=False, max_length=60)
    customer_po_date = forms.DateField(label="Tgl PO", required=False, widget=DateInput())
    service_only = forms.BooleanField(label="Jasa — pakai Berita Acara, tanpa surat jalan", required=False,
                                      help_text="Otomatis aktif bila semua baris barang non-stok (jasa).")
    notes = forms.CharField(label="Catatan", required=False, widget=forms.Textarea(attrs={"rows": 2}))
    eur_rate = forms.DecimalField(label="Kurs EUR (S$)", max_digits=12, decimal_places=4, min_value=Decimal("0.0001"), required=False)
    price_factor = forms.DecimalField(label="Faktor pengali", max_digits=14, decimal_places=8, min_value=Decimal("0"), required=False,
                                      help_text="Dipakai bila level harga = Manual.")
    shipping_cost = forms.DecimalField(label="Ongkos kirim (S$)", max_digits=18, decimal_places=2, min_value=Decimal("0"),
                                       required=False, initial=Decimal("0"))
    # PO Indent (v1.10.34): pesanan berisi barang indent
    delivery_method = forms.ChoiceField(label="Pengiriman", required=False, widget=forms.RadioSelect, initial="partial",
                                        choices=[("partial", "Kirim parsial — barang ready dikirim dulu"),
                                                 ("complete", "Tunggu lengkap — kirim semua sekaligus")])
    indent_deadline = forms.DateField(label="Deadline barang indent", required=False, widget=DateInput(),
                                      help_text="Bisa diubah per barang di tab PO Indent (menu Surat Jalan).")

    def __init__(self, *args, current_customer=None, allow_salesperson=False, quotation_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        if quotation_qs is not None:
            # Penjualan baru dari penawaran (QTT): memilih → form terisi otomatis; saat disimpan QTT ditautkan
            f = forms.ModelChoiceField(label="Dari penawaran (QTT)", required=False, queryset=quotation_qs,
                                       help_text="Opsional. Pilih QTT → pelanggan & barang terisi otomatis dari penawaran.")
            f.label_from_instance = lambda q: (f"{q.number} · {q.customer_name} · "
                                               f"{'€' if q.currency == 'EUR' else 'S$'} {q.grand_total:,.2f}")
            f.widget.attrs.update({"data-search": "Ketik no. QTT / nama pelanggan…", "data-nav-param": "qtt"})
            self.fields["quotation"] = f
        if allow_salesperson:
            from accounts.models import User
            self.fields["salesperson"] = forms.ModelChoiceField(
                label="Sales (pembuat)", required=False, queryset=User.objects.filter(is_active=True).order_by("full_name", "username"),
                help_text="Kosongkan = Anda sendiri.")
            self.fields["salesperson"].label_from_instance = lambda u: u.display_name
            self.fields["salesperson"].widget.attrs.update({"class": "input select"})
        self.fields["eur_rate"].widget.attrs.update({"class": "input num", "step": "0.0001", "id": "id_eur_rate"})
        self.fields["price_factor"].widget.attrs.update({"class": "input num", "step": "any", "id": "id_price_factor"})
        from pricing import levels
        levels.header_fields(self)
        self.fields["shipping_cost"].widget.attrs.update({"class": "input num", "step": "0.01", "id": "id_shipping_cost"})
        if current_customer is not None and not current_customer.is_active:
            self.fields["customer"].queryset = Customer.objects.filter(pk=current_customer.pk) | Customer.objects.filter(is_active=True)

    def clean_date(self):
        d = self.cleaned_data["date"]
        if d > timezone.localdate():
            raise forms.ValidationError("Tanggal penjualan tidak boleh di masa depan.")
        return d


class SaleLineForm(StyledForm):
    product = forms.CharField(label="Barang", max_length=60,
                              error_messages={"required": "Pilih barang (ketik SKU atau nama)."})
    qty = forms.DecimalField(label="Qty", max_digits=14, decimal_places=2, min_value=Decimal("0.01"),
                             error_messages={"min_value": "Qty harus lebih dari 0."})
    unit_price = forms.DecimalField(label="Harga satuan", max_digits=18, decimal_places=2, min_value=Decimal("0"),
                                    required=False)
    # Barang 1 set (v1.10.56): indeks form baris set → baris ini komponen (qty = per set, harga ikut set)
    set_of = forms.IntegerField(required=False, min_value=0, widget=forms.HiddenInput(attrs={"class": "js-set-of"}))
    discount_percent = forms.DecimalField(label="Diskon %", max_digits=5, decimal_places=2, min_value=Decimal("0"),
                                          max_value=Decimal("100"), required=False, initial=Decimal("0"))
    # v1.10.99: diskon bisa persen (bawaan) atau rupiah per baris
    discount_type = forms.ChoiceField(label="Jenis diskon", choices=[("pct", "%"), ("amt", "S$")], required=False, initial="pct")
    discount_nominal = forms.DecimalField(label="Diskon S$", max_digits=18, decimal_places=2, min_value=Decimal("0"),
                                          required=False, error_messages={"min_value": "Diskon tidak boleh minus."})
    list_price = forms.DecimalField(label="P1", max_digits=18, decimal_places=4, min_value=Decimal("0"), required=False)
    list_currency = forms.ChoiceField(choices=[("SGD", "S$"), ("EUR", "€")], required=False)
    price_factor = forms.DecimalField(label="Faktor", max_digits=14, decimal_places=8, min_value=Decimal("0"), required=False)
    ship_per_unit = forms.DecimalField(label="Ongkir / pc", max_digits=18, decimal_places=2, min_value=Decimal("0"),
                                       required=False, error_messages={"min_value": "Ongkir tidak boleh minus."})
    free_name = forms.CharField(label="Nama barang", max_length=500, required=False)
    free_kind = forms.ChoiceField(label="Jenis", required=False, initial="barang", widget=forms.RadioSelect,
                                  choices=[("barang", "Barang — masuk stok, dikirim dengan surat jalan"),
                                           ("jasa", "Jasa / biaya — tanpa stok & surat jalan")])
    serial_numbers = forms.CharField(label="Serial number", required=False, widget=forms.Textarea(attrs={"rows": 1}))
    # PO Indent (v1.10.34): terisi otomatis dari stok gudang (JS), bisa diganti marketing
    supply = forms.ChoiceField(label="Status barang", required=False,
                               choices=[("", "Otomatis"), ("ready", "Ready stock"), ("indent", "Indent")])

    def __init__(self, *args, extra_products=None, **kwargs):
        self.extra_products = set(extra_products or [])
        super().__init__(*args, **kwargs)
        self.fields["product"].widget.attrs.update({
            "class": "input js-product", "autocomplete": "off", "placeholder": "Ketik SKU / nama barang",
            "spellcheck": "false"})
        self.fields["qty"].widget.attrs.update({"class": "input js-qty num", "step": "0.01"})
        self.fields["unit_price"].widget.attrs.update({"class": "input js-price num", "step": "0.01", "placeholder": "Isi harga"})
        self.fields["discount_percent"].widget.attrs.update({"class": "input js-disc num", "step": "0.01"})
        self.fields["discount_type"].widget.attrs.update({"class": "input js-disc-type", "aria-label": "Jenis diskon"})
        self.fields["discount_nominal"].widget.attrs.update({"class": "input js-disc-amt num", "step": "0.01", "placeholder": "S$",
                                                             "aria-label": "Diskon rupiah"})
        self.fields["list_price"].widget.attrs.update({"class": "input num js-p1", "step": "any", "placeholder": "P1"})
        self.fields["list_currency"].widget.attrs.update({"class": "input js-cur"})
        self.fields["price_factor"].widget.attrs.update({"class": "input js-factor num", "step": "any", "placeholder": "faktor"})
        self.fields["ship_per_unit"].widget.attrs.update({"class": "input num js-ship", "step": "0.01", "placeholder": "Ongkir / pc (S$)"})
        from pricing import levels
        levels.line_fields(self)
        self.fields["serial_numbers"].widget.attrs.update({"class": "input js-sn", "placeholder": "SN (opsional, satu per baris)"})
        self.fields["free_name"].widget.attrs.update({"class": "input js-free-name", "placeholder": "Nama barang (tercetak di invoice & SJ)"})
        self.fields["free_kind"].widget.attrs["class"] = "js-free-kind"      # radio, bukan kotak isian
        self.fields["supply"].widget.attrs.update({"class": "input js-supply", "title": "Ready stock / Indent"})

    def clean_serial_numbers(self):
        return clean_serials(self.cleaned_data.get("serial_numbers"))

    def clean(self):
        d = super().clean()
        if d.get("discount_type") == "amt":             # diskon rupiah: persen dihitung layanan
            d["discount_nominal"] = d.get("discount_nominal") or Decimal("0")
            d["discount_percent"] = Decimal("0")
        else:
            d["discount_nominal"] = None
        if d.get("set_of") is None and not d.get("DELETE"):
            if d.get("unit_price") is None:
                self.add_error("unit_price", "Harga satuan wajib diisi.")
            elif d["unit_price"] < 1:
                self.add_error("unit_price", "Harga satuan harus lebih dari 0.")
        p = d.get("product")
        if p is not None and p.pk is None and getattr(p, "free", False):
            if (d.get("free_name") or "").strip():
                p.name = d["free_name"].strip()[:500]
            from .services import looks_like_service
            kind = d.get("free_kind") or ("jasa" if looks_like_service(p.sku, p.name) else "barang")
            p.track_stock = kind != "jasa"      # v1.10.12: barang brand lain = barang stok (bukan jasa)
        sns = d.get("serial_numbers") or ""
        if sns and d.get("qty") and len(sns.splitlines()) > d["qty"]:
            self.add_error("serial_numbers", "Jumlah serial number melebihi qty.")
        return d

    def clean_product(self):
        from inventory.catalog import pick
        sku = self.cleaned_data["product"].strip()
        p = pick(sku)
        if p is None:
            # Belum ada di katalog tapi ada di price list → barang baru dibuat saat disimpan (mis. barang indent)
            from pricing import services as pricing
            pl = pricing.get(sku)
            if pl:
                return Product(sku=pl.sku, name=(pl.description or pl.sku)[:500], unit="pcs")
            if len(sku) > 60:
                raise forms.ValidationError("Kode barang maksimal 60 karakter.")
            # Di luar katalog & price list → barang baru; Barang (stok) atau Jasa/biaya dipilih di clean()
            p = Product(sku=" ".join(sku.split()), name=sku[:500], unit="pcs", track_stock=False)
            p.free = True
            return p
        if not p.is_active and p.pk not in self.extra_products:
            raise forms.ValidationError(f"Barang {p.sku} tidak aktif.")
        return p


class SaleDeskHeaderForm(SaleHeaderForm):
    """Form penjualan gaya Quotation Desk: isian & commercial terms sama dengan form penawaran barang."""
    customer_name = forms.CharField(label="Company name", max_length=200)
    address = forms.CharField(label="Address", required=False, widget=forms.Textarea(attrs={
        "rows": 3, "placeholder": "Street, building\nPostal code, country"}))
    attn = forms.CharField(label="Contact person", max_length=255, required=False)
    email = forms.CharField(label="Email", max_length=254, required=False)
    phone = forms.CharField(label="Phone", max_length=50, required=False)
    gst_on = forms.TypedChoiceField(label="Customer location", required=False, coerce=lambda v: v == "1", empty_value=None,
                                    choices=[("1", "Singapore"), ("0", "Overseas")], widget=forms.RadioSelect)
    currency = forms.ChoiceField(label="Currency", choices=[("SGD", "SGD"), ("EUR", "EUR"), ("USD", "USD")])
    usd_rate = forms.DecimalField(label="1 EUR → USD", max_digits=12, decimal_places=4, min_value=Decimal("0.0001"),
                                  required=False)
    payment_term = forms.CharField(label="Payment terms", max_length=100, required=False)
    incoterms = forms.CharField(label="Incoterms", max_length=60, required=False)
    margin_percent = forms.DecimalField(label="Margin (on selling price)", max_digits=5, decimal_places=2,
                                        min_value=Decimal("0"), max_value=Decimal("99.99"), required=False)
    discount_percent = forms.DecimalField(label="Additional Discount (optional)", max_digits=5, decimal_places=2,
                                          min_value=Decimal("0"), max_value=Decimal("100"), required=False)
    prepared_by = forms.CharField(label="Prepared by", max_length=100, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        f = self.fields
        f["customer"].widget.attrs["data-search"] = "Load saved customer…"
        f["notes"].label = "Remarks (optional)"
        f["notes"].widget.attrs["rows"] = 3
        f["customer_po"].label = "Customer PO / reference no."
        for name, cls in (("usd_rate", "num"), ("margin_percent", "num js-margin"), ("discount_percent", "num js-disc")):
            f[name].widget.attrs["class"] = "input " + cls
        f["usd_rate"].widget.attrs["step"] = "0.0001"
        f["discount_percent"].widget.attrs["placeholder"] = "0"
        f["incoterms"].widget.attrs["list"] = "incoterms-list"
        f["eur_rate"].label = "1 EUR → SGD"

    def clean(self):
        d = super().clean()
        d["tax_enabled"] = bool(d.get("gst_on"))
        if d.get("discount_percent") is None:
            d["discount_percent"] = Decimal("0")
        if d.get("margin_percent") is None:
            d["margin_percent"] = Decimal("0")
        return d


class SaleDeskLineForm(StyledForm):
    """Baris gaya Quotation Desk (nama isian sama dengan form penawaran → static/js/quotation.js)."""
    product = forms.CharField(required=False)
    type_code = forms.CharField(label="Part number", max_length=60,
                                error_messages={"required": "Isi part number (SKU) atau pilih barang."})
    description = forms.CharField(label="Description", required=False, widget=forms.Textarea(attrs={"rows": 3}))
    qty = forms.DecimalField(label="Qty", max_digits=14, decimal_places=2, min_value=Decimal("0.01"),
                             error_messages={"min_value": "Qty harus lebih dari 0."})
    uom = forms.CharField(max_length=20, required=False, initial="PC")
    unit_price = forms.DecimalField(label="Unit price", max_digits=18, decimal_places=2, min_value=Decimal("0"), required=False)
    set_of = forms.IntegerField(required=False, min_value=0, widget=forms.HiddenInput(attrs={"class": "js-set-of"}))
    stock_note = forms.CharField(label="Estimated delivery time", max_length=60, required=False)
    list_price = forms.DecimalField(max_digits=18, decimal_places=4, min_value=Decimal("0"), required=False)
    list_currency = forms.ChoiceField(choices=[("", "-"), ("SGD", "S$"), ("EUR", "€"), ("USD", "US$")], required=False)
    price_factor = forms.DecimalField(max_digits=14, decimal_places=8, min_value=Decimal("0"), required=False)
    ship_per_unit = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0"), required=False)

    def __init__(self, *args, extra_products=None, **kwargs):
        self.extra_products = set(extra_products or [])
        super().__init__(*args, **kwargs)
        f = self.fields
        f["product"].widget = forms.HiddenInput(attrs={"class": "js-qp"})
        f["type_code"].widget.attrs.update({"class": "input js-type", "autocomplete": "off", "placeholder": "Part number (MLFB)"})
        f["description"].widget.attrs.update({"class": "input js-desc", "rows": 2, "placeholder": "Description"})
        f["qty"].widget.attrs.update({"class": "input num js-qty", "step": "0.01"})
        f["uom"].widget.attrs.update({"class": "input js-uom"})
        f["unit_price"].widget.attrs.update({"class": "input num js-price", "step": "0.01", "placeholder": "auto"})
        f["stock_note"].widget.attrs.update({"class": "input js-stock", "placeholder": "from stock"})
        from pricing import levels
        levels.line_fields(self)

    def clean(self):
        d = super().clean()
        sku = (d.get("type_code") or "").strip()
        if not sku or d.get("DELETE"):
            return d
        try:
            p = SaleLineForm.clean_product(self._as_line(sku))
        except forms.ValidationError as e:
            self.add_error("type_code", e)
            return d
        desc = (d.get("description") or "").strip()
        if p.pk is None:
            if desc:
                p.name = desc[:500]
            if getattr(p, "free", False):
                from .services import looks_like_service
                p.track_stock = not looks_like_service(p.sku, p.name)
        d["product_obj"] = p
        return d

    def _as_line(self, sku):
        class _L:  # cukup untuk SaleLineForm.clean_product
            pass
        o = _L()
        o.cleaned_data = {"product": sku}
        o.extra_products = self.extra_products
        return o


def clean_serials(text):
    """Rapikan daftar SN: satu per baris (koma/titik koma juga dipisah), tanpa duplikat."""
    import re
    out = []
    for s in re.split(r"[\n,;]+", text or ""):
        s = s.strip()
        if s and s not in out:
            out.append(s[:60])
    return "\n".join(out)


class BaseLineFormSet(BaseFormSet):
    def clean(self):
        if any(self.errors):
            return
        n = sum(1 for f in self.forms if f.cleaned_data and not f.cleaned_data.get("DELETE"))
        if n == 0:
            raise forms.ValidationError("Minimal satu barang harus diisi.")


SaleLineFormSet = formset_factory(SaleLineForm, formset=BaseLineFormSet, extra=0, can_delete=True, min_num=0)
SaleDeskLineFormSet = formset_factory(SaleDeskLineForm, formset=BaseLineFormSet, extra=0, can_delete=True, min_num=0)


class PaymentForm(StyledModelForm):
    token = forms.CharField(widget=forms.HiddenInput)

    class Meta:
        model = Payment
        fields = ["date", "amount", "method", "reference", "notes"]
        widgets = {"date": DateInput()}

    def __init__(self, *args, balance=None, credit=None, **kwargs):
        self.balance = balance
        super().__init__(*args, **kwargs)
        self.fields["amount"].widget.attrs.update({"step": "0.01", "min": "1", "class": "input num"})
        # nota kredit hanya lewat menu Retur; saldo kredit hanya bila pelanggan punya saldo
        self.fields["method"].choices = [c for c in Payment.METHOD_CHOICES
                                         if c[0] != Payment.RETUR and (c[0] != Payment.CREDIT or (credit or 0) > 0)]

    def clean_amount(self):
        a = self.cleaned_data["amount"]
        if a <= 0:
            raise forms.ValidationError("Nominal harus lebih dari 0.")
        if self.balance is not None and a > self.balance:
            raise forms.ValidationError("Nominal melebihi sisa tagihan.")
        return a

    def clean_date(self):
        d = self.cleaned_data["date"]
        if d > timezone.localdate():
            raise forms.ValidationError("Tanggal pembayaran tidak boleh di masa depan.")
        return d
