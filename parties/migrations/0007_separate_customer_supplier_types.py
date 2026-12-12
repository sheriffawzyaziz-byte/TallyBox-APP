from django.db import migrations, models


def reject_shared_party_records(apps, schema_editor):
    Party = apps.get_model("parties", "Party")
    existing = (
        Party.objects.using(schema_editor.connection.alias)
        .filter(party_type="BOTH")
        .count()
    )
    if existing:
        raise RuntimeError(
            "Cannot separate customer and supplier records: "
            f"{existing} shared Party record(s) still exist."
        )


class Migration(migrations.Migration):

    dependencies = [
        ("parties", "0006_english_labels"),
    ]

    operations = [
        migrations.RunPython(
            reject_shared_party_records,
            migrations.RunPython.noop,
        ),
        migrations.AlterField(
            model_name="party",
            name="party_type",
            field=models.CharField(
                choices=[("CUSTOMER", "Customer"), ("SUPPLIER", "Supplier")],
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="party",
            constraint=models.CheckConstraint(
                condition=models.Q(party_type__in=("CUSTOMER", "SUPPLIER")),
                name="party_type_customer_or_supplier",
            ),
        ),
    ]
