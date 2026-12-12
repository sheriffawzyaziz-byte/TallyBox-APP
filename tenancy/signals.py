from django.conf import settings
from django.db.models.signals import post_save
from django.dispatch import receiver

from .context import get_active_branch, has_active_branch_context
from .models import Branch, BranchMembership


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def add_default_branch_membership(sender, instance, created, **kwargs):
    if not created:
        return

    if has_active_branch_context():
        branch = get_active_branch()
    else:
        branches = Branch._base_manager.order_by("pk")
        branch = branches.first() if branches.count() == 1 else None

    if branch is not None:
        BranchMembership.objects.get_or_create(
            user=instance,
            branch=branch,
            defaults={"is_default": True},
        )
