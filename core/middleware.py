import logging
import re

from django.conf import settings as django_settings
from django.contrib.auth import logout
from django.db import IntegrityError
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.utils import timezone, translation

from core.models import SystemSetting
from finance.models import EndOfDay, OpenOfDay, TillSession
from finance.services import EndOfDayError, EndOfDayService
from tenancy.context import active_branch_identity


logger = logging.getLogger(__name__)

PRINT_LANGUAGE_PATHS = (
    re.compile(r"/pos/end-of-day/\d+/"),
    re.compile(r"/finance/till/\d+/(?:receipt|report)/"),
    re.compile(r"/finance/till/operation/\d+/slip/"),
    re.compile(r"/restaurant/orders/\d+/(?:guest-check(?:/reprint)?/|invoice/(?:print|reprint)/)"),
    re.compile(r"/restaurant/payments/\d+/receipt(?:/reprint)?/"),
    re.compile(r"/restaurant/returns/\d+/receipt/"),
)


class InactiveUserLogoutMiddleware:
    session_key = "last_activity_timestamp"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            setting = SystemSetting.objects.only(
                "inactive_users_logout_minutes",
            ).first()
            timeout_minutes = (
                setting.inactive_users_logout_minutes if setting else 0
            )
            now = timezone.now().timestamp()
            last_activity = request.session.get(self.session_key)

            if (
                timeout_minutes
                and last_activity is not None
                and now - last_activity >= timeout_minutes * 60
            ):
                logout(request)
                return redirect(django_settings.LOGIN_URL)

            request.session[self.session_key] = now

        return self.get_response(request)


class PrintLanguageMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info
        standalone_print = any(
            pattern.fullmatch(path) for pattern in PRINT_LANGUAGE_PATHS
        )
        report_print = (
            request.GET.get("print") == "1"
            and (
                path.startswith("/reports/")
            )
        )
        if not (standalone_print or report_print):
            return self.get_response(request)

        setting = SystemSetting.objects.only("print_language").first()
        language = setting.print_language if setting else None
        if language not in dict(django_settings.LANGUAGES):
            return self.get_response(request)

        original_language = translation.get_language()
        translation.activate(language)
        request.LANGUAGE_CODE = language
        try:
            response = self.get_response(request)
            if isinstance(response, TemplateResponse) and not response.is_rendered:
                response.render()
            return response
        finally:
            if original_language:
                translation.activate(original_language)
            else:
                translation.deactivate()


class AutoEndOfDayMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        self._close_due_business_day()
        return self.get_response(request)

    @staticmethod
    def _close_due_business_day():
        branch_name, branch_reference = active_branch_identity()
        if branch_reference is None:
            return
        setting = SystemSetting.objects.only(
            "auto_end_of_day",
            "auto_end_of_day_time",
        ).first()
        if not (
            setting
            and setting.auto_end_of_day
            and setting.auto_end_of_day_time
        ):
            return

        now = timezone.localtime()
        if now.time().replace(tzinfo=None) < setting.auto_end_of_day_time:
            return

        open_day = OpenOfDay.objects.filter(
            branch_reference=branch_reference,
            status="OPEN",
        ).order_by("-business_date", "-pk").first()
        if open_day is None:
            return
        business_date = open_day.business_date
        day_filter = {
            "business_date": business_date,
            "branch_reference": branch_reference,
        }
        if EndOfDay.objects.filter(
            **day_filter,
        ).exists():
            return
        if TillSession.objects.filter(**day_filter, status="OPEN").exists():
            logger.info(
                "Automatic end of day deferred for branch %s: open tills remain.",
                branch_reference,
            )
            return

        try:
            EndOfDayService.close_day(
                closed_by=None,
                closing_amounts={},
                business_date=business_date,
            )
        except EndOfDayError as error:
            logger.info(
                "Automatic end of day deferred for branch %s: %s",
                branch_reference,
                error,
            )
        except IntegrityError:
            if not EndOfDay.objects.filter(
                **day_filter,
            ).exists():
                raise
