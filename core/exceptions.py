class BusinessError(Exception):
    """Pelanggaran aturan bisnis; pesan aman untuk ditampilkan ke pengguna."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message

    def __str__(self):
        return self.message
