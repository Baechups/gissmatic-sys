from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from django.contrib.auth.signals import user_logged_out

        def _forget_push(sender, request, **kwargs):
            """v1.10.97: keluar (logout) di satu HP → HP itu berhenti menerima notifikasi push user tersebut."""
            from . import push
            if request is not None and hasattr(request, "session"):
                push.forget_session(request.session.session_key)

        user_logged_out.connect(_forget_push, dispatch_uid="core.push.forget", weak=False)
