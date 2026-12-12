import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from restaurant.models import KitchenPrintJob
from restaurant.printer import send_kitchen_ticket_to_printer


MAX_ATTEMPTS = 5


class Command(BaseCommand):
    help = "Send queued kitchen tickets to their assigned network printers."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--poll-interval", type=float, default=2.0)

    def handle(self, *args, **options):
        poll_interval = max(0.25, options["poll_interval"])
        while True:
            if not self.process_one():
                if options["once"]:
                    return
                time.sleep(poll_interval)
            elif options["once"]:
                return

    def process_one(self):
        now = timezone.now()
        KitchenPrintJob.objects.filter(
            status=KitchenPrintJob.Status.PRINTING,
            updated_at__lt=now - timedelta(minutes=2),
        ).update(
            status=KitchenPrintJob.Status.FAILED,
            last_error="Printer worker stopped before confirming completion.",
            next_attempt_at=now,
        )
        with transaction.atomic():
            job = (
                KitchenPrintJob.objects.select_for_update(skip_locked=True)
                .filter(
                    status__in=(
                        KitchenPrintJob.Status.QUEUED,
                        KitchenPrintJob.Status.FAILED,
                    ),
                    attempts__lt=MAX_ATTEMPTS,
                    next_attempt_at__lte=now,
                )
                .select_related(
                    "ticket__order",
                    "printer",
                )
                .order_by("created_at", "pk")
                .first()
            )
            if job is None:
                return False
            job.status = KitchenPrintJob.Status.PRINTING
            job.attempts += 1
            job.last_error = ""
            job.save(update_fields=("status", "attempts", "last_error", "updated_at"))

        ticket = job.ticket
        printer = job.printer
        try:
            send_kitchen_ticket_to_printer(ticket, printer)
        except (OSError, ValueError, UnicodeError) as error:
            delay = min(300, 5 * (2 ** (job.attempts - 1)))
            job.status = KitchenPrintJob.Status.FAILED
            job.last_error = f"{type(error).__name__}: {error}"[:500]
            job.next_attempt_at = timezone.now() + timedelta(seconds=delay)
            job.save(
                update_fields=(
                    "status",
                    "last_error",
                    "next_attempt_at",
                    "updated_at",
                ),
            )
            self.stderr.write(
                self.style.ERROR(
                    f"Kitchen print job {job.pk} failed "
                    f"(attempt {job.attempts}/{MAX_ATTEMPTS}): {job.last_error}"
                )
            )
            return True

        job.status = KitchenPrintJob.Status.PRINTED
        job.printed_at = timezone.now()
        job.save(update_fields=("status", "printed_at", "updated_at"))
        self.stdout.write(
            self.style.SUCCESS(
                f"Kitchen print job {job.pk} sent to {printer.name}."
            )
        )
        return True
