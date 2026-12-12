from decimal import Decimal

from django import forms
from django.forms import BaseFormSet, formset_factory

from core.forms import DateInput, StyledForm
from sales.models import Customer


class QuotationHeaderForm(StyledForm):
    token = forms.CharField(widget=forms.HiddenInput, required=False)
    number = forms.CharField(label="Nomor penawaran", max_length=40, required=False,
                             help_text="Terisi otomatis; boleh diganti. Harus diawali angka urut, mis. 1577/QTT/X/26/C; revisi: 1577R1/QTT/X/26/C.")
    number_auto = forms.CharField(widget=forms.HiddenInput, required=False)
    date = forms.DateField(label="Tanggal", widget=DateInput())
    customer = forms.ModelChoiceField(label="Pelanggan", queryset=Customer.objects.filter(is_active=True),
                                      widget=forms.Select(attrs={"data-search": "Load saved customer…"}),
                                      empty_label="Load saved customer…")
    customer_name = forms.CharField(label="Nama di surat", max_length=200, required=False,
                                    help_text="Kosongkan untuk memakai nama pelanggan.")
    attn = forms.CharField(label="Attn", max_length=255, required=False)
    new_contacts = forms.CharField(widget=forms.HiddenInput(attrs={"id": "id_new_contacts"}), required=False)
    phone = forms.CharField(label="Telp", max_length=60, required=False)
    email = forms.CharField(label="Email", max_length=150, required=False)
    location = forms.CharField(label="Kota pelanggan", max_length=100, required=False, help_text="Mis. PATI")
    lamp = forms.CharField(label="Lamp", max_length=60, required=False)
    subject = forms.CharField(label="Hal", max_length=100)
    brand = forms.CharField(label="Merek", max_length=60, help_text="Dipakai di kalimat pembuka, mis. SIEMENS")
    intro = forms.CharField(label="Kalimat pembuka", widget=forms.Textarea(attrs={"rows": 2}),
                            help_text="{brand} akan diganti dengan merek di atas.")
    price_term = forms.CharField(label="Harga", max_length=200, required=False)
    payment_term = forms.CharField(label="Pembayaran", max_length=200, required=False)
    payment_note = forms.CharField(label="Keterangan pembayaran", max_length=200, required=False)
    delivery_term = forms.CharField(label="Delivery", max_length=200, required=False)
    extra_terms = forms.CharField(label="Syarat lain (satu per baris)", required=False,
                                  widget=forms.Textarea(attrs={"rows": 2}))
    validity = forms.CharField(label="Validity", max_length=100, required=False)
    closing = forms.CharField(label="Kalimat penutup", required=False, widget=forms.Textarea(attrs={"rows": 3}))
    show_grand_total = forms.BooleanField(label="Tampilkan baris TOTAL (bila lebih dari 1 barang)", required=False)
    city = forms.CharField(label="Kota surat", max_length=50)
    signer_name = forms.CharField(label="Nama penanda tangan", max_length=100)
    signer_title = forms.CharField(label="Jabatan", max_length=100, required=False)
    sales_code = forms.CharField(label="Kode sales (akhiran nomor otomatis)", max_length=5, required=False)
    use_signature = forms.BooleanField(label="Bubuhkan tanda tangan", required=False)
    use_stamp = forms.BooleanField(label="Bubuhkan stempel perusahaan", required=False)
    # ---- Commercial terms (form "Quotation Desk") ----
    address = forms.CharField(label="Alamat", required=False, widget=forms.Textarea(attrs={
        "rows": 3, "placeholder": "Street, building\nPostal code, country"}))
    customer_ref = forms.CharField(label="Customer reference / RFQ no.", max_length=80, required=False)
    gst_on = forms.TypedChoiceField(label="Lokasi pelanggan", required=False, coerce=lambda v: v == "1", empty_value=None,
                                    choices=[("1", "Singapore · GST"), ("0", "Overseas · no GST")],
                                    widget=forms.RadioSelect)
    currency = forms.ChoiceField(label="Mata uang", required=False,
                                 choices=[("", "—"), ("SGD", "SGD"), ("EUR", "EUR"), ("USD", "USD")])
    usd_rate = forms.DecimalField(label="1 EUR → USD", max_digits=12, decimal_places=4, min_value=Decimal("0.0001"),
                                  required=False)
    incoterms = forms.CharField(label="Incoterms", max_length=60, required=False)
    validity_days = forms.IntegerField(label="Validity", min_value=1, max_value=365, required=False)
    margin_percent = forms.DecimalField(label="Margin (atas harga jual)", max_digits=5, decimal_places=2,
                                        min_value=Decimal("0"), max_value=Decimal("99.99"), required=False)
    discount_percent = forms.DecimalField(label="Diskon tambahan (opsional)", max_digits=5, decimal_places=2,
                                          min_value=Decimal("0"), max_value=Decimal("100"), required=False)
    prepared_by = forms.CharField(label="Prepared by", max_length=100, required=False)
    remarks = forms.CharField(label="Catatan di penawaran (opsional)", required=False,
                              widget=forms.Textarea(attrs={"rows": 3}))
    eur_rate = forms.DecimalField(label="Kurs EUR (S$)", max_digits=12, decimal_places=4, min_value=Decimal("0.0001"), required=False)
    price_factor = forms.DecimalField(label="Faktor pengali", max_digits=14, decimal_places=8, min_value=Decimal("0"),
                                      required=False, help_text="Dipakai bila level harga = Manual.")
    shipping_cost = forms.DecimalField(label="Ongkos kirim (S$)", max_digits=18, decimal_places=2, min_value=Decimal("0"),
                                       required=False)

    def __init__(self, *args, editing=False, allow_stamp=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not allow_stamp:
            del self.fields["use_stamp"]
        self.fields["eur_rate"].widget.attrs.update({"class": "input num", "step": "0.0001", "id": "id_eur_rate"})
        self.fields["price_factor"].widget.attrs.update({"class": "input num", "step": "any", "id": "id_price_factor"})
        from pricing import levels
        levels.header_fields(self)
        self.fields["shipping_cost"].widget.attrs.update({"class": "input num", "step": "0.01", "id": "id_shipping_cost"})
        if editing:
            del self.fields["sales_code"]
        for f, cls in (("usd_rate", "num"), ("margin_percent", "num js-margin"), ("discount_percent", "num js-disc"),
                       ("validity_days", "num")):
            self.fields[f].widget.attrs.update({"class": "input " + cls, "step": "any"})
        self.fields["usd_rate"].widget.attrs["step"] = "0.0001"
        self.fields["validity_days"].widget.attrs["step"] = "1"
        self.fields["discount_percent"].widget.attrs["placeholder"] = "0"
        self.fields["payment_term"].widget.attrs["list"] = "pay-terms"
        self.fields["incoterms"].widget.attrs["list"] = "incoterms-list"
        # isian surat lama: tidak ada di form baru, tetap disimpan dengan nilai bawaan
        for f in ("subject", "brand", "intro", "city", "signer_name"):
            self.fields[f].required = False

    def clean(self):
        d = super().clean()
        for f in ("gst_on", "currency", "usd_rate", "margin_percent", "validity_days"):
            if d.get(f) in (None, ""):
                d.pop(f, None)          # tidak diisi → service memakai bawaan (jenis pelanggan / nilai tersimpan)
        if d.get("discount_percent") is None:
            d["discount_percent"] = Decimal("0")
        return d


class QuotationLineForm(StyledForm):
    price_required = True     # baris komponen set tanpa harga
    product = forms.CharField(label="SKU", max_length=60, required=False)
    type_code = forms.CharField(label="Type", max_length=60,
                                error_messages={"required": "Isi Type (SKU) atau pilih barang."})
    description = forms.CharField(label="Desc", required=False, widget=forms.Textarea(attrs={"rows": 3}))
    qty = forms.DecimalField(label="Qty", max_digits=14, decimal_places=2, min_value=Decimal("0.01"),
                             error_messages={"min_value": "Qty harus lebih dari 0."})
    uom = forms.CharField(label="Uom", max_length=20, initial="PC")
    unit_price = forms.DecimalField(label="Unit Price", max_digits=18, decimal_places=2, min_value=Decimal("0"),
                                    required=False)
    # Barang 1 set (v1.10.56): indeks form baris set → baris ini komponen (qty = per set, harga ikut set)
    set_of = forms.IntegerField(required=False, min_value=0, widget=forms.HiddenInput(attrs={"class": "js-set-of"}))
    stock_note = forms.CharField(label="Estimated delivery time", max_length=60, required=False)
    list_price = forms.DecimalField(label="P1", max_digits=18, decimal_places=4, min_value=Decimal("0"), required=False)
    list_currency = forms.ChoiceField(choices=[("SGD", "S$"), ("EUR", "€")], required=False)
    price_factor = forms.DecimalField(label="Faktor", max_digits=14, decimal_places=8, min_value=Decimal("0"), required=False)
    ship_per_unit = forms.DecimalField(label="Ongkir / pc", max_digits=18, decimal_places=2, min_value=Decimal("0"),
                                       required=False, error_messages={"min_value": "Ongkir tidak boleh minus."})

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        f = self.fields
        f["product"].widget = forms.HiddenInput(attrs={"class": "js-qp"})
        f["type_code"].widget.attrs.update({"class": "input js-type", "autocomplete": "off",
                                            "placeholder": "Part number (MLFB)"})
        f["description"].widget.attrs.update({"class": "input js-desc", "rows": 2, "placeholder": "Description"})
        f["qty"].widget.attrs.update({"class": "input num js-qty", "step": "0.01"})
        f["uom"].widget.attrs.update({"class": "input js-uom"})
        f["unit_price"].widget.attrs.update({"class": "input num js-price", "step": "0.01", "placeholder": "from price list"})
        f["stock_note"].widget.attrs.update({"class": "input js-stock", "placeholder": "from stock"})
        f["list_price"].widget.attrs.update({"class": "input num js-p1", "step": "any", "placeholder": "P1"})
        f["list_currency"].widget.attrs.update({"class": "input js-cur"})
        f["price_factor"].widget.attrs.update({"class": "input js-factor num", "step": "any", "placeholder": "faktor"})
        f["ship_per_unit"].widget.attrs.update({"class": "input num js-ship", "step": "0.01", "placeholder": "Ongkir / pc (S$)"})
        from pricing import levels
        levels.line_fields(self)

    def clean_product(self):
        from inventory.catalog import pick
        return pick(self.cleaned_data.get("product"))      # penawaran: katalog (v1.10.31)

    def clean(self):
        d = super().clean()
        # Unit Price kosong → dihitung dari price list + margin saat disimpan (quotations.services.price_lines)
        # Bila Type cocok dengan SKU di katalog, hubungkan otomatis
        if not d.get("product") and d.get("type_code"):
            from inventory.catalog import pick
            d["product"] = pick(d["type_code"])
        return d


class BaseQLineFormSet(BaseFormSet):
    def clean(self):
        if any(self.errors):
            return
        if not any(f.cleaned_data and not f.cleaned_data.get("DELETE") for f in self.forms):
            raise forms.ValidationError("Minimal satu barang harus diisi.")


QuotationLineFormSet = formset_factory(QuotationLineForm, formset=BaseQLineFormSet, extra=0, can_delete=True)


# ---------------------------------------------------------------- Penawaran project
class ProjectHeaderForm(QuotationHeaderForm):
    project_title = forms.CharField(label="Judul project (dicetak di atas tabel)", max_length=200,
                                    help_text="Mis. 1 Lot Project Drumming VK5")
    cc = forms.CharField(label="CC", max_length=100, required=False)
    scope = forms.CharField(label="Scope pekerjaan (satu per baris)", required=False,
                            widget=forms.Textarea(attrs={"rows": 4}))
    notes = forms.CharField(label="Catatan lain (satu per baris; awali '-' untuk sub-butir)", required=False,
                            widget=forms.Textarea(attrs={"rows": 5}))
    sf_percent = forms.DecimalField(label="SF (%)", max_digits=5, decimal_places=2, min_value=Decimal("0"),
                                    max_value=Decimal("100"), initial=Decimal("2.5"))
    round_to = forms.TypedChoiceField(label="Bulatkan ke atas", coerce=int, choices=[])
    material_price = forms.DecimalField(label="Material dicetak", max_digits=18, decimal_places=2,
                                        min_value=Decimal("0"), required=False)
    service_price = forms.DecimalField(label="Jasa dicetak", max_digits=18, decimal_places=2,
                                       min_value=Decimal("0"), required=False)
    print_line_prices = forms.BooleanField(label="Cetak harga per baris (default: hanya Material / Jasa / Grand Total)",
                                           required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from .project import ROUND_CHOICES
        for f in ("brand", "lamp", "show_grand_total", "shipping_cost", "price_factor"):
            self.fields.pop(f, None)
        for f in ("subject", "intro", "city", "signer_name"):
            self.fields[f].required = True
        self.fields["round_to"].choices = ROUND_CHOICES
        self.fields["intro"].help_text = ""
        self.fields["location"].help_text = "Dicetak di bawah nama pelanggan, mis. SINGAPORE"
        self.fields["number"].help_text = "Terisi otomatis (urutan QTT yang sama); boleh diganti."
        for f, cls in (("sf_percent", "js-sf"), ("material_price", "js-mat-price"), ("service_price", "js-svc-price")):
            self.fields[f].widget.attrs.update({"class": f"input num {cls}", "step": "any", "id": f"id_{f}"})
        self.fields["round_to"].widget.attrs.update({"class": "input js-round", "id": "id_round_to"})


FP_CHOICES = [("", "P default")] + [(str(i), f"P{i}") for i in range(1, 21)] + [("0", "× manual")]


class ProjectLineForm(QuotationLineForm):
    price_required = False    # harga dasar atau @Price (dicek di clean)
    section = forms.ChoiceField(choices=[("material", "Material"), ("service", "Jasa")], widget=forms.HiddenInput)
    brand = forms.CharField(label="Brand", max_length=60, required=False)
    # Multi-panel (v1.10.109): indeks form panel (formset "panels") tempat baris ini berada
    panel = forms.IntegerField(required=False, min_value=0, widget=forms.HiddenInput(attrs={"class": "js-panel"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        f = self.fields
        for k in ("ship_per_unit", "price_up", "price_minus"):
            f.pop(k, None)
        f["type_code"].required = False
        f["description"].required = True
        f["description"].error_messages["required"] = "Isi deskripsi."
        f["description"].widget.attrs["rows"] = 2
        f["unit_price"].required = False
        f["unit_price"].widget.attrs.update({"placeholder": "@Price"})
        f["list_price"].widget.attrs.update({"placeholder": "harga dasar"})
        f["price_level"] = forms.ChoiceField(choices=FP_CHOICES, required=False)
        f["price_level"].widget.attrs.update({"class": "input js-lvl"})
        f["price_factor"].widget.attrs.update({"placeholder": "× faktor"})
        f["section"].widget.attrs.update({"class": "js-section"})
        f["brand"].widget.attrs.update({"class": "input js-brand"})
        f["uom"].initial = "PC"

    def clean(self):
        d = super().clean()
        if d.get("DELETE") or d.get("set_of") is not None:
            return d
        if d.get("list_price") is None and d.get("unit_price") is None:
            self.add_error("unit_price", "Isi harga dasar atau @Price.")
        if d.get("list_price") is not None and d.get("price_level") == "0" and d.get("price_factor") is None:
            self.add_error("price_factor", "Isi faktor manual.")
        return d


class BaseProjectLineFormSet(BaseFormSet):
    def clean(self):
        if any(self.errors):
            return
        if not any(f.cleaned_data and not f.cleaned_data.get("DELETE") for f in self.forms):
            raise forms.ValidationError("Minimal satu baris material atau jasa harus diisi.")


ProjectLineFormSet = formset_factory(ProjectLineForm, formset=BaseProjectLineFormSet, extra=0, can_delete=True)


class ProjectPanelForm(StyledForm):
    """Satu panel dalam penawaran project (v1.10.109): nama + harga dicetak; barisnya menunjuk lewat `panel`."""
    name = forms.CharField(label="Nama panel", max_length=60, required=False)
    material_price = forms.DecimalField(label="Material dicetak", max_digits=18, decimal_places=2,
                                        min_value=Decimal("0"), required=False)
    service_price = forms.DecimalField(label="Jasa dicetak", max_digits=18, decimal_places=2,
                                       min_value=Decimal("0"), required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs.update({"class": "input js-panel-name", "placeholder": "mis. Panel MDP 1"})
        for f, cls in (("material_price", "js-mat-price"), ("service_price", "js-svc-price")):
            self.fields[f].widget.attrs.update({"class": f"input num {cls}", "step": "any"})


ProjectPanelFormSet = formset_factory(ProjectPanelForm, extra=0, can_delete=True)
