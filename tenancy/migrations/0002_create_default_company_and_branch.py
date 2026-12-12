from django.db import migrations
from django.utils.text import slugify


def create_default_tenant(apps, schema_editor):
    Company = apps.get_model("tenancy", "Company")
    Branch = apps.get_model("tenancy", "Branch")
    BranchMembership = apps.get_model("tenancy", "BranchMembership")
    User = apps.get_model("auth", "User")
    SystemSetting = apps.get_model("core", "SystemSetting")
    database = schema_editor.connection.alias

    setting = (
        SystemSetting.objects.using(database)
        .order_by("pk")
        .first()
    )
    company_name = (
        setting.company_name.strip()
        if setting and setting.company_name.strip()
        else "Default Company"
    )
    company_slug = slugify(company_name)[:200] or "default-company"
    suffix = 2
    base_slug = company_slug
    while Company.objects.using(database).filter(slug=company_slug).exists():
        company_slug = f"{base_slug[:190]}-{suffix}"
        suffix += 1
    company = Company.objects.using(database).create(
        name=company_name,
        slug=company_slug,
    )
    branch = Branch.objects.using(database).create(
        company=company,
        code=(
            setting.branch_reference.strip()
            if setting and setting.branch_reference.strip()
            else "MAIN"
        ),
        name=(
            setting.branch_name.strip()
            if setting and setting.branch_name.strip()
            else "Main Branch"
        ),
    )
    memberships = [
        BranchMembership(
            user_id=user_id,
            branch_id=branch.pk,
            is_default=True,
        )
        for user_id in User.objects.using(database).values_list(
            "pk",
            flat=True,
        )
    ]
    BranchMembership.objects.using(database).bulk_create(memberships)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0005_alter_userrole_id"),
        ("core", "0006_systemsetting_auto_end_of_day_and_more"),
        ("tenancy", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(
            create_default_tenant,
            migrations.RunPython.noop,
        ),
    ]
