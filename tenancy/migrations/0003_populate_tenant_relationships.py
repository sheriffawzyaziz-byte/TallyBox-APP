from django.db import migrations


def populate_tenant_relationships(apps, schema_editor):
    database = schema_editor.connection.alias
    Company = apps.get_model("tenancy", "Company")
    Branch = apps.get_model("tenancy", "Branch")
    company = Company.objects.using(database).order_by("pk").first()
    branch = Branch.objects.using(database).order_by("pk").first()
    if company is None or branch is None:
        raise RuntimeError("The default company and branch must exist.")

    company_scoped_models = (
        ("accounts", "Role"),
        ("core", "SystemSetting"),
        ("parties", "Party"),
        ("products", "Category"),
        ("products", "Product"),
    )
    for app_label, model_name in company_scoped_models:
        model = apps.get_model(app_label, model_name)
        model.objects.using(database).filter(company__isnull=True).update(
            company_id=company.pk
        )

    branch_scoped_models = (
        ("accounts", "UserRole"),
        ("finance", "CashBox"),
        ("finance", "CashMovement"),
        ("finance", "EndOfDay"),
        ("finance", "OpenOfDay"),
        ("finance", "TillOperation"),
        ("finance", "TillSession"),
        ("inventory", "InventoryMovement"),
        ("purchases", "PurchaseInvoice"),
        ("purchases", "PurchaseItem"),
        ("sales", "SalesInvoice"),
        ("sales", "SalesItem"),
        ("sales", "SalesReturn"),
        ("sales", "SalesReturnItem"),
        ("sales", "SalesVoidItem"),
    )
    for app_label, model_name in branch_scoped_models:
        model = apps.get_model(app_label, model_name)
        model.objects.using(database).filter(branch__isnull=True).update(
            branch_id=branch.pk
        )

    Product = apps.get_model("products", "Product")
    Product.objects.using(database).filter(barcode="").update(barcode=None)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0006_remove_userrole_unique_user_role_assignment_and_more"),
        ("core", "0007_systemsetting_company"),
        ("finance", "0008_cashbox_branch_cashmovement_branch_endofday_branch_and_more"),
        ("inventory", "0005_inventorymovement_branch"),
        ("parties", "0003_party_company"),
        ("products", "0004_category_company_product_company_and_more"),
        ("purchases", "0003_purchaseinvoice_branch_purchaseitem_branch_and_more"),
        ("sales", "0012_salesinvoice_branch_salesitem_branch_and_more"),
        ("tenancy", "0002_create_default_company_and_branch"),
    ]

    operations = [
        migrations.RunPython(
            populate_tenant_relationships,
            migrations.RunPython.noop,
        ),
    ]
