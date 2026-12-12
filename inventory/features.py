from functools import wraps

from django.http import HttpResponseNotFound


def inventory_setting(branch=None, request=None):
    from core.models import SystemSetting

    cache = getattr(request, "_inventory_settings", None)
    if cache is None:
        cache = {}
        if request is not None:
            request._inventory_settings = cache
    key = branch.company_id if branch is not None else None
    if key in cache:
        return cache[key]

    settings = SystemSetting.objects.all()
    if branch is not None:
        settings = settings.filter(company=branch.company)
    else:
        settings = settings.order_by("pk")
    rows = list(settings[:2])
    setting = rows[0] if len(rows) == 1 or branch is not None and rows else None
    if request is not None:
        cache[key] = setting
    return setting


def inventory_enabled(branch=None, request=None):
    setting = inventory_setting(branch, request=request)
    return bool(setting and setting.inventory_enabled)


def inventory_module_required(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not inventory_enabled(
            getattr(request, "branch", None),
            request=request,
        ):
            return HttpResponseNotFound()
        return view(request, *args, **kwargs)

    return wrapped
