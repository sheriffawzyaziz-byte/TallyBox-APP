from django.urls import path

from . import views


app_name = "restaurant"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("pos/", views.point_of_sale, name="pos"),
    path(
        "modified-discounts/",
        views.modified_discounts,
        name="modified_discounts",
    ),
    path("orders/", views.order_list, name="orders"),
    path("orders/export/excel/", views.order_export_excel, name="order_export_excel"),
    path("orders/export/pdf/", views.order_export_pdf, name="order_export_pdf"),
    path("orders/new/", views.order_create, name="order_create"),
    path("orders/<int:order_id>/", views.order_detail, name="order_detail"),
    path(
        "orders/<int:order_id>/discount/",
        views.order_discount,
        name="order_discount",
    ),
    path(
        "orders/<int:order_id>/returns/new/",
        views.order_return_create,
        name="order_return_create",
    ),
    path(
        "returns/<int:return_id>/receipt/",
        views.return_receipt,
        name="return_receipt",
    ),
    path(
        "orders/<int:order_id>/items/",
        views.order_add_items,
        name="order_add_items",
    ),
    path(
        "orders/<int:order_id>/items/<int:item_id>/void/",
        views.order_item_void,
        name="order_item_void",
    ),
    path(
        "orders/<int:order_id>/items/<int:item_id>/update/",
        views.order_item_update,
        name="order_item_update",
    ),
    path(
        "orders/<int:order_id>/items/<int:item_id>/status/",
        views.order_item_status_update,
        name="order_item_status_update",
    ),
    path(
        "orders/<int:order_id>/items/<int:item_id>/comp/",
        views.order_item_comp,
        name="order_item_comp",
    ),
    path(
        "orders/<int:order_id>/items/<int:item_id>/discount/",
        views.order_item_discount,
        name="order_item_discount",
    ),
    path(
        "orders/<int:order_id>/send-to-kitchen/",
        views.order_send_to_kitchen,
        name="order_send_to_kitchen",
    ),
    path(
        "orders/<int:order_id>/cancel/",
        views.order_cancel,
        name="order_cancel",
    ),
    path(
        "orders/<int:order_id>/payment/",
        views.order_payment,
        name="order_payment",
    ),
    path(
        "orders/<int:order_id>/split-bill/",
        views.order_split_bill,
        name="order_split_bill",
    ),
    path(
        "payments/<int:payment_id>/receipt/",
        views.payment_receipt_print,
        name="payment_receipt_print",
    ),
    path(
        "payments/<int:payment_id>/receipt/reprint/",
        views.payment_receipt_reprint,
        name="payment_receipt_reprint",
    ),
    path(
        "orders/<int:order_id>/guest-check/",
        views.order_guest_check_print,
        name="order_guest_check_print",
    ),
    path(
        "orders/<int:order_id>/guest-check/reprint/",
        views.order_guest_check_reprint,
        name="order_guest_check_reprint",
    ),
    path(
        "orders/<int:order_id>/invoice/print/",
        views.order_invoice_print,
        name="order_invoice_print",
    ),
    path(
        "orders/<int:order_id>/invoice/reprint/",
        views.order_invoice_reprint,
        name="order_invoice_reprint",
    ),
    path(
        "orders/<int:order_id>/tickets/<int:ticket_id>/printers/<int:printer_id>/print/",
        views.kitchen_ticket_printer_print,
        name="kitchen_ticket_printer_print",
    ),
    path(
        "orders/<int:order_id>/printer-jobs/<int:job_id>/retry/",
        views.retry_kitchen_print_job,
        name="retry_kitchen_print_job",
    ),
    path("tables/", views.tables, name="tables"),
    path("digital-menu/", views.digital_menu_studio, name="digital_menu_studio"),
    path(
        "digital-menu/preview/<str:token>/",
        views.digital_menu_preview,
        name="digital_menu_preview",
    ),
    path(
        "tables/qr/print/",
        views.tables_qr_print_all,
        name="tables_qr_print_all",
    ),
    path(
        "tables/<int:table_id>/qr/image/",
        views.table_qr_image,
        name="table_qr_image",
    ),
    path(
        "tables/<int:table_id>/qr/print/",
        views.table_qr_print,
        name="table_qr_print",
    ),
    path(
        "tables/sections/new/",
        views.table_section_create,
        name="table_section_create",
    ),
    path(
        "tables/sections/<int:section_id>/tables/new/",
        views.section_table_create,
        name="section_table_create",
    ),
    path(
        "tables/sections/<int:section_id>/edit/",
        views.table_section_edit,
        name="table_section_edit",
    ),
    path(
        "tables/sections/reorder/",
        views.reorder_table_sections,
        name="reorder_table_sections",
    ),
    path(
        "tables/reorder/",
        views.reorder_section_tables,
        name="reorder_section_tables",
    ),
    path(
        "tables/<int:table_id>/edit/",
        views.table_edit,
        name="table_edit",
    ),
    path("tables/new/", views.table_create, name="table_create"),
    path(
        "menu/<uuid:table_uuid>/",
        views.customer_menu_view,
        name="customer_menu_view",
    ),
    path(
        "api/submit-order/",
        views.api_submit_order,
        name="api_submit_order",
    ),
    path(
        "order-status/<uuid:order_uuid>/",
        views.customer_order_status,
        name="customer_order_status",
    ),
    path(
        "api/order-status/<uuid:order_uuid>/",
        views.api_customer_order_status,
        name="api_customer_order_status",
    ),
    path(
        "api/pending-qr-orders/",
        views.api_pending_qr_order_count,
        name="api_pending_qr_order_count",
    ),
    path("menu/", views.menu, name="menu"),
    path("menu/products/", views.menu_products, name="menu_products"),
    path("menu/products/new/", views.menu_product_create, name="menu_product_create"),
    path("devices/", views.device_list, name="device_list"),
    path("devices/new/", views.device_create, name="device_create"),
    path(
        "devices/<int:device_id>/edit/",
        views.device_edit,
        name="device_edit",
    ),
    path(
        "menu/products/import/",
        views.menu_products_import,
        name="menu_products_import",
    ),
    path(
        "menu/products/import/template/",
        views.menu_products_import_template,
        name="menu_products_import_template",
    ),
    path("menu/modifiers/", views.menu_modifiers, name="menu_modifiers"),
    path("menu/combos/", views.menu_combos, name="menu_combos"),
    path("menu/combos/new/", views.combo_create, name="combo_create"),
    path("menu/categories/new/", views.menu_category_create, name="menu_category_create"),
    path(
        "menu/categories/<int:category_id>/edit/",
        views.family_category_edit,
        name="family_category_edit",
    ),
    path(
        "menu/major-categories/new/",
        views.major_category_create,
        name="major_category_create",
    ),
    path("menu/items/new/", views.menu_item_create, name="menu_item_create"),
    path(
        "menu/items/<int:menu_item_id>/edit/",
        views.menu_item_edit,
        name="menu_item_edit",
    ),
    path(
        "menu/items/<int:menu_item_id>/remove/",
        views.menu_item_remove,
        name="menu_item_remove",
    ),
    path("menu/items/<int:menu_item_id>/recipe/", views.recipe_edit, name="recipe_edit"),
    path(
        "menu/items/<int:menu_item_id>/recipe/<int:ingredient_id>/delete/",
        views.recipe_ingredient_delete,
        name="recipe_ingredient_delete",
    ),
    path(
        "menu/modifier-groups/new/",
        views.modifier_group_create,
        name="modifier_group_create",
    ),
    path(
        "menu/modifier-groups/<int:group_id>/edit/",
        views.modifier_group_edit,
        name="modifier_group_edit",
    ),
    path(
        "menu/modifier-options/new/",
        views.modifier_option_create,
        name="modifier_option_create",
    ),
    path(
        "menu/modifier-options/<int:option_id>/edit/",
        views.modifier_option_edit,
        name="modifier_option_edit",
    ),
]
