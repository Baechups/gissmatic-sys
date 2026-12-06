import datetime as dt
import decimal
import threading

from .models import AuditLog

_local = threading.local()


def set_request(request):
    _local.request = request


def clear_request():
    _local.request = None


def _client_ip(request):
    if request is None:
        return None
    fwd = request.META.get("HTTP_X_FORWARDED_FOR")
    ip = fwd.split(",")[0].strip() if fwd else request.META.get("REMOTE_ADDR")
    return ip or None


def _jsonable(value):
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def log(user, action, obj=None, data=None, reason="", object_type=None):
    request = getattr(_local, "request", None)
    return AuditLog.objects.create(
        user=user if (user is not None and getattr(user, "pk", None)) else None,
        username=getattr(user, "username", "") or "sistem",
        action=action,
        object_type=object_type or (obj._meta.label_lower if obj is not None else ""),
        object_id=str(obj.pk) if obj is not None and obj.pk is not None else "",
        object_repr=str(obj)[:200] if obj is not None else "",
        data=_jsonable(data or {}),
        reason=reason or "",
        ip_address=_client_ip(request),
    )
