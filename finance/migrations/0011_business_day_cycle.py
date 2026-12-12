from django.db import migrations, models
from django.db.models import Q


def normalize_existing_days(apps, schema_editor):
    OpenOfDay = apps.get_model("finance", "OpenOfDay")
    EndOfDay = apps.get_model("finance", "EndOfDay")
    database = schema_editor.connection.alias
    days = list(
        OpenOfDay.objects.using(database)
        .order_by("branch_id", "business_date", "pk")
    )
    latest_usable = {}
    for day in days:
        closed = EndOfDay.objects.using(database).filter(
            branch_id=day.branch_id,
            business_date=day.business_date,
            is_superseded=False,
        ).exists()
        if not closed:
            latest_usable[day.branch_id] = day.pk

    for day in days:
        closed = EndOfDay.objects.using(database).filter(
            branch_id=day.branch_id,
            business_date=day.business_date,
            is_superseded=False,
        ).exists()
        if closed:
            status = "CLOSED"
        elif latest_usable.get(day.branch_id) == day.pk:
            status = "OPEN"
        else:
            status = "CANCELLED"
        OpenOfDay.objects.using(database).filter(pk=day.pk).update(
            status=status,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("finance", "0010_alter_cashbox_name_alter_tilloperation_notes"),
    ]

    operations = [
        migrations.AddField(
            model_name="endofday",
            name="revision",
            field=models.PositiveSmallIntegerField(default=1),
        ),
        migrations.AddField(
            model_name="endofday",
            name="is_superseded",
            field=models.BooleanField(default=False),
        ),
        migrations.RemoveConstraint(
            model_name="endofday",
            name="one_end_of_day_per_branch_date",
        ),
        migrations.AddConstraint(
            model_name="endofday",
            constraint=models.UniqueConstraint(
                fields=("branch_reference", "business_date", "revision"),
                name="unique_end_of_day_revision",
            ),
        ),
        migrations.AddConstraint(
            model_name="endofday",
            constraint=models.UniqueConstraint(
                fields=("branch_reference", "business_date"),
                condition=Q(is_superseded=False),
                name="one_active_end_of_day_per_branch_date",
            ),
        ),
        migrations.AddField(
            model_name="openofday",
            name="status",
            field=models.CharField(
                choices=[
                    ("READY", "جاهز"),
                    ("OPEN", "مفتوح"),
                    ("CLOSED", "مغلق"),
                    ("CANCELLED", "ملغى"),
                ],
                default="OPEN",
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="openofday",
            name="business_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.RunPython(
            normalize_existing_days,
            migrations.RunPython.noop,
        ),
        migrations.RemoveConstraint(
            model_name="openofday",
            name="one_open_of_day_per_branch_date",
        ),
        migrations.AddConstraint(
            model_name="openofday",
            constraint=models.UniqueConstraint(
                fields=("branch",),
                condition=Q(status__in=("READY", "OPEN")),
                name="one_active_business_day_per_branch",
            ),
        ),
    ]
