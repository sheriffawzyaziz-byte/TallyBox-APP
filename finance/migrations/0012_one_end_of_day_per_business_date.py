from itertools import groupby

from django.db import migrations, models


def remove_superseded_duplicates(apps, schema_editor):
    EndOfDay = apps.get_model("finance", "EndOfDay")
    database = schema_editor.connection.alias
    records = EndOfDay.objects.using(database).order_by(
        "branch_reference",
        "business_date",
        "-revision",
        "-pk",
    ).iterator()

    for _, grouped_records in groupby(
        records,
        key=lambda record: (record.branch_reference, record.business_date),
    ):
        grouped_records = list(grouped_records)
        if len(grouped_records) < 2:
            continue
        active_records = [
            record for record in grouped_records if not record.is_superseded
        ]
        if len(active_records) > 1:
            raise RuntimeError(
                "Multiple active EndOfDay records exist for one branch/date."
            )
        keeper = active_records[0] if active_records else grouped_records[0]
        duplicate_ids = [
            record.pk for record in grouped_records if record.pk != keeper.pk
        ]
        EndOfDay.objects.using(database).filter(pk__in=duplicate_ids).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("finance", "0011_business_day_cycle"),
    ]

    operations = [
        migrations.RunPython(
            remove_superseded_duplicates,
            migrations.RunPython.noop,
        ),
        migrations.RemoveConstraint(
            model_name="endofday",
            name="unique_end_of_day_revision",
        ),
        migrations.RemoveConstraint(
            model_name="endofday",
            name="one_active_end_of_day_per_branch_date",
        ),
        migrations.RemoveField(
            model_name="endofday",
            name="revision",
        ),
        migrations.RemoveField(
            model_name="endofday",
            name="is_superseded",
        ),
        migrations.AddConstraint(
            model_name="endofday",
            constraint=models.UniqueConstraint(
                fields=("branch_reference", "business_date"),
                name="one_end_of_day_per_branch_date",
            ),
        ),
    ]
