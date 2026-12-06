"""Olah unggahan gambar tanda tangan → PNG transparan kecil (data URI)."""
import base64
import io

from django import forms

MAX_UPLOAD = 3 * 1024 * 1024


def process_signature(upload, box=(700, 260), what="tanda tangan"):
    from PIL import Image, ImageOps, UnidentifiedImageError
    # Batasi ukuran piksel agar gambar kecil yang "mekar" jadi raksasa (decompression bomb) tidak menghabiskan memori server
    Image.MAX_IMAGE_PIXELS = 40_000_000  # ~40 MP; cukup untuk scan/foto TTD & stempel
    if upload.size > MAX_UPLOAD:
        raise forms.ValidationError(f"Ukuran file {what} maksimal 3 MB.")
    try:
        im = Image.open(upload)
        im.load()
    except Image.DecompressionBombError:
        raise forms.ValidationError(f"Resolusi gambar {what} terlalu besar. Gunakan foto/scan biasa.")
    except (UnidentifiedImageError, OSError, ValueError):
        raise forms.ValidationError("File bukan gambar yang valid (gunakan PNG atau JPG).")
    if im.format not in ("PNG", "JPEG", "WEBP"):
        raise forms.ValidationError("Gunakan gambar PNG atau JPG.")
    im = ImageOps.exif_transpose(im).convert("RGBA")
    # Latar putih/terang hasil scan/foto → transparan
    px = im.getdata()
    im.putdata([(r, g, b, 0) if (r > 200 and g > 200 and b > 200) else (r, g, b, a) for r, g, b, a in px])
    bbox = im.getbbox()
    if not bbox:
        raise forms.ValidationError(f"{what.capitalize()} tidak terdeteksi (gambar kosong/terlalu terang).")
    im = im.crop(bbox)
    im.thumbnail(box)
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def process_stamp(upload):
    """Stempel perusahaan: latar putih jadi transparan, maks. 500×500 px."""
    return process_signature(upload, box=(500, 500), what="stempel")
