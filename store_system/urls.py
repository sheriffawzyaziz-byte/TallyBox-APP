from django.contrib import admin
from django.conf import settings
from django.contrib.auth import views as auth_views
from django.conf.urls.static import static
from django.urls import include, path

from core.views import (
    manual_backup,
    system_settings,
)
from accounts.views import (
    role_create,
    role_edit,
    role_list,
    user_create,
    user_change_password,
    user_delete,
    user_edit,
    user_list,
    user_toggle_active,
    cashier_pin_login,
)

from inventory.views import (
    cost_adjustment_history,
    inventory_list,
    inventory_reorder,
    inventory_spot_check,
    opening_balance_create,
    operational_waste_create,
    stocktake_list,
    stocktake_create,
    stocktake_count,
    stocktake_detail,
    inventory_transfer_list,
    inventory_transfer_create,
    inventory_transfer_detail,
)

from finance.views import (
    cashbox_management,
    finance_dashboard,
    inventory_report,
    payment_report,
    sales_report,
    till_management,
    till_receipt,
    till_operation_slip,
    till_full_report,
    end_of_day,
    end_of_day_report,
    end_of_day_backup,
    open_of_day,
    tills_report,
    voids_returns_report,
)
from reports.views import (
    average_check_report,
    discounts_report,
    low_stock_report,
    product_mix_report,
    sales_by_item_report,
    stock_balance_report,
    inventory_movement_report,
    inventory_cost_profit_report,
)

from parties.views import (
    parties_list,
    party_create,
    party_edit,
)

from products.views import (
    products_list,
    product_create,
    product_edit,
)

from purchases.views import (
    purchases_list,
    purchase_details,
    purchase_create,
    purchase_post,
    purchase_orders,
    purchase_order_create,
    purchase_order_details,
    receiving_documents,
    receiving_create,
    receiving_document_details,
)



from tenancy.views import switch_branch
from restaurant.views import dashboard as restaurant_dashboard
from restaurant.views import home as home_redirect


urlpatterns = [
    path("restaurant/", include("restaurant.urls")),
    path("i18n/", include("django.conf.urls.i18n")),
    path("branches/switch/", switch_branch, name="switch_branch"),
    path(
        "accounts/login/",
        auth_views.LoginView.as_view(template_name="registration/login.html"),
        name="login",
    ),
    path(
        "accounts/cashier-pin/",
        cashier_pin_login,
        name="cashier_pin_login",
    ),
    path(
        "accounts/logout/",
        auth_views.LogoutView.as_view(),
        name="logout",
    ),

    path("", home_redirect, name="home"),

    path("settings/", system_settings, name="settings"),
    path("settings/backup/", manual_backup, name="manual_backup"),
    path("manage/roles/", role_list, name="role_list"),
    path("manage/roles/create/", role_create, name="role_create"),
    path("manage/roles/<int:role_id>/edit/", role_edit, name="role_edit"),
    path("manage/users/", user_list, name="user_list"),
    path("manage/users/create/", user_create, name="user_create"),
    path(
        "manage/users/<int:user_id>/change-password/",
        user_change_password,
        name="user_change_password",
    ),
    path("manage/users/<int:user_id>/edit/", user_edit, name="user_edit"),
    path(
        "manage/users/<int:user_id>/toggle-active/",
        user_toggle_active,
        name="user_toggle_active",
    ),
    path("manage/users/<int:user_id>/delete/", user_delete, name="user_delete"),

    path("parties/", parties_list, name="parties"),
    path("parties/create/", party_create, name="party_create"),
    path("parties/edit/<int:party_id>/", party_edit, name="party_edit"),

    path("products/", products_list, name="products"),
    path("products/create/", product_create, name="product_create"),
    path("products/edit/<int:product_id>/", product_edit, name="product_edit"),

    path("purchases/", purchases_list, name="purchases"),
    path("purchases/create/", purchase_create, name="purchase_create"),
    path("purchases/orders/", purchase_orders, name="purchase_orders"),
    path(
        "purchases/orders/create/",
        purchase_order_create,
        name="purchase_order_create",
    ),
    path(
        "purchases/orders/<int:order_id>/",
        purchase_order_details,
        name="purchase_order_details",
    ),
    path(
        "purchases/receiving/",
        receiving_documents,
        name="receiving_documents",
    ),
    path(
        "purchases/receiving/create/",
        receiving_create,
        name="receiving_create",
    ),
    path(
        "purchases/receiving/<int:document_id>/",
        receiving_document_details,
        name="receiving_document_details",
    ),
    path("purchases/post/<int:invoice_id>/", purchase_post, name="purchase_post"),
    path("purchases/<int:invoice_id>/", purchase_details, name="purchase_details"),

    path("inventory/", inventory_list, name="inventory"),
    path(
        "inventory/opening-balance/",
        opening_balance_create,
        name="opening_balance_create",
    ),
    path(
        "inventory/waste/",
        operational_waste_create,
        name="operational_waste_create",
    ),
    path("inventory/reorder/", inventory_reorder, name="inventory_reorder"),
    path(
        "inventory/spot-check/",
        inventory_spot_check,
        name="inventory_spot_check",
    ),
    path(
        "inventory/stocktakes/",
        stocktake_list,
        name="stocktake_list",
    ),
    path(
        "inventory/stocktakes/create/",
        stocktake_create,
        name="stocktake_create",
    ),
    path(
        "inventory/stocktakes/<int:session_id>/count/",
        stocktake_count,
        name="stocktake_count",
    ),
    path(
        "inventory/stocktakes/<int:session_id>/",
        stocktake_detail,
        name="stocktake_detail",
    ),
    path(
        "inventory/transfers/",
        inventory_transfer_list,
        name="inventory_transfer_list",
    ),
    path(
        "inventory/transfers/create/",
        inventory_transfer_create,
        name="inventory_transfer_create",
    ),
    path(
        "inventory/transfers/<int:transfer_id>/",
        inventory_transfer_detail,
        name="inventory_transfer_detail",
    ),
    path(
        "reports/cost-adjustments/",
        cost_adjustment_history,
        name="cost_adjustment_history",
    ),

    path("finance/", finance_dashboard, name="finance"),
    path("finance/cashboxes/", cashbox_management, name="cashbox_management"),
    path("finance/till/", till_management, name="till_management"),
    path(
        "finance/till/<int:session_id>/receipt/",
        till_receipt,
        name="till_receipt",
    ),
    path(
        "finance/till/operation/<int:operation_id>/slip/",
        till_operation_slip,
        name="till_operation_slip",
    ),
    path(
        "finance/till/<int:session_id>/report/",
        till_full_report,
        name="till_full_report",
    ),
    path("pos/end-of-day/", end_of_day, name="end_of_day"),
    path("pos/open-of-day/", open_of_day, name="open_of_day"),
    path(
        "pos/end-of-day/<int:end_of_day_id>/",
        end_of_day_report,
        name="end_of_day_report",
    ),
    path(
        "pos/end-of-day/<int:end_of_day_id>/backup/",
        end_of_day_backup,
        name="end_of_day_backup",
    ),
    path("reports/payments/", payment_report, name="payment_report"),
    path("reports/sales/", sales_report, name="sales_report"),
    path("reports/discounts/", discounts_report, name="discounts_report"),
    path("reports/sales-by-item/", sales_by_item_report, name="sales_by_item_report"),
    path("reports/product-mix/", product_mix_report, name="product_mix_report"),
    path("reports/stock-balance/", stock_balance_report, name="stock_balance_report"),
    path("reports/low-stock/", low_stock_report, name="low_stock_report"),
    path(
        "reports/inventory-movements/",
        inventory_movement_report,
        name="inventory_movement_report",
    ),
    path(
        "reports/cost-profit/",
        inventory_cost_profit_report,
        name="inventory_cost_profit_report",
    ),
    path(
        "reports/average-check/",
        average_check_report,
        name="average_check_report",
    ),
    path("reports/inventory/", inventory_report, name="inventory_report"),
    path("reports/tills/", tills_report, name="tills_report"),
    path(
        "reports/voids-returns/",
        voids_returns_report,
        name="voids_returns_report",
    ),

    path("admin/", admin.site.urls),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
