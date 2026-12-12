from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from tenancy.models import BranchMembership

from .models import CashierLoginPIN, UserRole


MAX_FAILED_ATTEMPTS = 5
LOCKOUT_DURATION = timedelta(minutes=5)
CASHIER_ROLE_CODES = ("cashier", "casher")
PRIVILEGED_ROLE_CODES = ("accountant", "admin", "manager", "owner")
REQUIRED_AUTHORITIES = ("pos.access", "restaurant.manage_orders")


def roles_allow_cashier_pin(roles):
    roles = tuple(roles)
    if not roles or any(
        role.code in PRIVILEGED_ROLE_CODES
        or role.rolepermission_set.filter(
            permission__is_active=True,
            permission__code__startswith="manage.",
        ).exists()
        for role in roles
    ):
        return False

    for role in roles:
        if role.code not in CASHIER_ROLE_CODES:
            continue
        authorities = set(
            role.rolepermission_set.filter(
                permission__is_active=True,
            ).values_list("permission__code", flat=True)
        )
        if set(REQUIRED_AUTHORITIES).issubset(authorities):
            return True
    return False


def _branch_for_user(user, selected_branch_id):
    memberships = BranchMembership.objects.filter(
        user=user,
        is_active=True,
        branch__is_active=True,
        branch__company__is_active=True,
    ).select_related("branch", "branch__company")
    membership = None
    if str(selected_branch_id or "").isdecimal():
        membership = memberships.filter(
            branch_id=selected_branch_id,
        ).first()
    if membership is None:
        membership = memberships.order_by(
            "-is_default",
            "branch__company__name",
            "branch__name",
        ).first()
    return membership.branch if membership else None


def is_cashier_pin_eligible(user, branch):
    if (
        not user
        or not user.is_active
        or user.is_staff
        or user.is_superuser
        or not branch
    ):
        return False

    assignments = UserRole._base_manager.filter(
        user=user,
        branch=branch,
        role__is_active=True,
    )
    if assignments.filter(role__code__in=PRIVILEGED_ROLE_CODES).exists():
        return False
    if assignments.filter(
        role__rolepermission__permission__is_active=True,
        role__rolepermission__permission__code__startswith="manage.",
    ).exists():
        return False

    authorities = set(
        assignments.filter(
            role__code__in=CASHIER_ROLE_CODES,
            role__rolepermission__permission__is_active=True,
        ).values_list(
            "role__rolepermission__permission__code",
            flat=True,
        )
    )
    return set(REQUIRED_AUTHORITIES).issubset(authorities)


def _record_pin_attempt(
    *,
    action,
    user,
    branch,
    source_user,
    ip_address,
    failed_attempts=0,
    locked_until=None,
):
    from restaurant.services import RestaurantAuditService

    RestaurantAuditService.record(
        action=action,
        entity_type="cashier_login",
        entity_id=user.pk if user else None,
        branch=branch,
        actor=(
            user
            if action == "cashier_pin_login"
            else source_user if source_user and source_user.is_authenticated else None
        ),
        reason=(
            "Cashier PIN login succeeded."
            if action == "cashier_pin_login"
            else "Cashier PIN login failed."
        ),
        ip_address=ip_address,
        details={
            "source_user_id": (
                source_user.pk
                if source_user and source_user.is_authenticated
                else None
            ),
            "cashier_user_id": user.pk if user else None,
            "failed_attempts": failed_attempts,
            "locked_until": locked_until.isoformat() if locked_until else None,
        },
    )


def _recent_pin_failures(ip_address, *, now=None):
    if not ip_address:
        return 0

    from restaurant.models import AuditLog

    now = now or timezone.now()
    return AuditLog.objects.filter(
        action="CASHIER_PIN_LOGIN_FAILED",
        ip_address=ip_address,
        created_at__gte=now - LOCKOUT_DURATION,
    ).count()


def record_cashier_pin_failure(
    *,
    source_user=None,
    branch=None,
    ip_address=None,
    user=None,
):
    now = timezone.now()
    failed_attempts = _recent_pin_failures(ip_address, now=now) + 1
    _record_pin_attempt(
        action="cashier_pin_login_failed",
        user=user,
        branch=branch,
        source_user=source_user,
        ip_address=ip_address,
        failed_attempts=failed_attempts,
        locked_until=(
            now + LOCKOUT_DURATION
            if failed_attempts >= MAX_FAILED_ATTEMPTS
            else None
        ),
    )


def _pin_lookup_hashes(pin):
    secret_keys = (
        settings.SECRET_KEY,
        *getattr(settings, "SECRET_KEY_FALLBACKS", ()),
    )
    return {
        CashierLoginPIN.lookup_hash_for(pin, secret_key)
        for secret_key in secret_keys
    }


def _matching_pin_credentials(pin):
    eligible_roles = CashierLoginPIN.objects.filter(
        user__is_active=True,
        user__is_staff=False,
        user__is_superuser=False,
        user__role_assignments__role__is_active=True,
        user__role_assignments__role__code__in=CASHIER_ROLE_CODES,
    ).select_related("user").distinct()
    matching = {}

    for credential in eligible_roles.filter(
        pin_lookup_hash__in=_pin_lookup_hashes(pin),
    ):
        if credential.check_pin(pin):
            matching[credential.pk] = credential

    for credential in eligible_roles.filter(pin_lookup_hash__isnull=True):
        if credential.check_pin(pin):
            matching[credential.pk] = credential

    return tuple(matching.values())


@transaction.atomic
def authenticate_cashier_pin(
    *,
    pin,
    selected_branch_id=None,
    source_user=None,
    source_branch=None,
    ip_address=None,
):
    now = timezone.now()
    if _recent_pin_failures(ip_address, now=now) >= MAX_FAILED_ATTEMPTS:
        record_cashier_pin_failure(
            source_user=source_user,
            branch=source_branch,
            ip_address=ip_address,
        )
        return None

    matches = _matching_pin_credentials(pin)
    if len(matches) != 1:
        record_cashier_pin_failure(
            source_user=source_user,
            branch=source_branch,
            ip_address=ip_address,
        )
        return None

    credential = (
        CashierLoginPIN.objects
        .select_for_update()
        .select_related("user")
        .get(pk=matches[0].pk)
    )
    user = credential.user
    branch = _branch_for_user(user, selected_branch_id)
    if not is_cashier_pin_eligible(user, branch):
        record_cashier_pin_failure(
            source_user=source_user,
            branch=branch or source_branch,
            ip_address=ip_address,
            user=user,
        )
        return None

    if credential.locked_until and credential.locked_until > now:
        _record_pin_attempt(
            action="cashier_pin_login_failed",
            user=user,
            branch=branch,
            source_user=source_user,
            ip_address=ip_address,
            failed_attempts=credential.failed_attempts,
            locked_until=credential.locked_until,
        )
        return None

    if credential.locked_until and credential.locked_until <= now:
        credential.failed_attempts = 0
        credential.locked_until = None

    if credential.check_pin(pin):
        credential.failed_attempts = 0
        credential.locked_until = None
        credential.pin_lookup_hash = CashierLoginPIN.lookup_hash_for(pin)
        credential.save(update_fields=(
            "pin_lookup_hash",
            "failed_attempts",
            "locked_until",
            "updated_at",
        ))
        _record_pin_attempt(
            action="cashier_pin_login",
            user=user,
            branch=branch,
            source_user=source_user,
            ip_address=ip_address,
        )
        return user, branch

    record_cashier_pin_failure(
        source_user=source_user,
        branch=branch,
        ip_address=ip_address,
        user=user,
    )
    return None


def validate_cashier_login_pin_available(*, pin, user=None):
    credentials = CashierLoginPIN.objects.all()
    if user is not None:
        credentials = credentials.exclude(user=user)

    lookup_hash = CashierLoginPIN.lookup_hash_for(pin)
    if credentials.filter(pin_lookup_hash=lookup_hash).exists():
        raise ValidationError(_("This PIN is already assigned to another user."))

    for credential in credentials.filter(pin_lookup_hash__isnull=True).iterator():
        if credential.check_pin(pin):
            raise ValidationError(_("This PIN is already assigned to another user."))


def set_cashier_login_pin(*, user, pin, updated_by=None):
    lookup_hash = CashierLoginPIN.lookup_hash_for(pin)
    try:
        with transaction.atomic():
            validate_cashier_login_pin_available(pin=pin, user=user)
            credential, _ = CashierLoginPIN.objects.get_or_create(
                user=user,
                defaults={"pin_hash": ""},
            )
            credential.set_pin(pin)
            credential.failed_attempts = 0
            credential.locked_until = None
            credential.updated_by = updated_by
            credential.save(update_fields=(
                "pin_hash",
                "pin_lookup_hash",
                "failed_attempts",
                "locked_until",
                "updated_by",
                "updated_at",
            ))
    except IntegrityError as error:
        if CashierLoginPIN.objects.filter(
            pin_lookup_hash=lookup_hash,
        ).exclude(user=user).exists():
            raise ValidationError(
                _("This PIN is already assigned to another user.")
            ) from error
        raise
    return credential


def has_cashier_pin_eligibility_anywhere(user):
    if not user.is_active or user.is_staff or user.is_superuser:
        return False
    memberships = BranchMembership.objects.filter(
        user=user,
        is_active=True,
        branch__is_active=True,
        branch__company__is_active=True,
    ).select_related("branch")
    return any(
        is_cashier_pin_eligible(user, membership.branch)
        for membership in memberships
    )
