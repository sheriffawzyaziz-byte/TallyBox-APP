from functools import wraps

from django.conf import settings
from django.http import HttpResponseNotFound


def retail_sales_required(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not settings.RETAIL_SALES_ENABLED:
            return HttpResponseNotFound()
        return view(request, *args, **kwargs)

    return wrapped
