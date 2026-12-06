import uuid

from django.db import IntegrityError, transaction

from .models import SubmissionToken


class DuplicateSubmission(Exception):
    pass


def new_token():
    return str(uuid.uuid4())


def parse_token(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def claim(key, user, ref=""):
    """Dipanggil di dalam transaksi. Bila token sudah dipakai → DuplicateSubmission.

    Bila transaksi luar gagal, klaim token ikut dibatalkan sehingga pengguna dapat mencoba lagi.
    """
    if key is None:
        raise DuplicateSubmission("Token formulir tidak valid. Muat ulang halaman.")
    try:
        with transaction.atomic():
            SubmissionToken.objects.create(key=key, user=user if getattr(user, "pk", None) else None, ref=ref)
    except IntegrityError:
        raise DuplicateSubmission("Formulir ini sudah diproses sebelumnya.")
