# Inventory Epic — Authority/Permission Audit

## Scope

Source of truth: `accounts/authorities.py`, permission enforcement in Python/template code, and role assignment migrations.

## Summary

- 56 authorities are registered.
- No authority call was found using a code absent from `accounts/authorities.py`.
- `pos.reopen_till` and `pos.reopen_day` are removed legacy codes: they are registered during migration `0010`, but migration `0014` deletes them.
- `inventory.approve_stocktake` is the newest inventory authority and is assigned to roles whose code is `accountant`.
- Superusers bypass authority checks.
- `inventory_enabled=False` hides inventory/report authority choices and inventory navigation/routes.
- `RETAIL_SALES_ENABLED=False` hides/404s retail sales routes.

## Default role assignments

| Role code | Default permissions |
|---|---|
| `casher` | `pos.open_till`, `pos.close_till`, `pos.print_till_report`, `pos.transfer_orders` |
| Roles with `manage.manage_till` | `pos.open_till`, `pos.close_till`, `pos.print_till_report` |
| `manager` | UAT: `pos.open_till`, `pos.close_till`, `pos.print_till_report`, `pos.transfer_orders`, `pos.view_till_variance`, `pos.access`, `pos.open_day`, `pos.end_of_day`, `restaurant.manage_orders`, `reports.view_tills`, `restaurant.access`, `manage.manage_till`, `restaurant.can_process_returns`; migration: `pos.approve_late_return`, `pos.approve_discount` |
| `accountant` | UAT: `pos.print_till_report`, `pos.view_till_variance`, `reports.view_tills`; migration: `inventory.approve_stocktake` |
| `owner`, `admin`, and custom roles | No automatic assignment found; permissions are assigned explicitly through role management |

## Authority table

| Code | Display name | Module | Main usage | Default roles | Status | Notes |
|---|---|---|---|---|---|---|
| `pos.access` | Access POS | POS | [sales/views.py](/home/sherif/store-system-clean/sales/views.py), [restaurant/views.py](/home/sherif/store-system-clean/restaurant/views.py), layout navigation | casher/UAT, manager UAT | Existing | POS entry point |
| `pos.open_day` | Open business day | POS | [finance/views.py](/home/sherif/store-system-clean/finance/views.py), layout | manager UAT | Existing | Open-day workflow |
| `pos.open_till` | Open till | POS/finance | [finance/services.py](/home/sherif/store-system-clean/finance/services.py), [finance/views.py](/home/sherif/store-system-clean/finance/views.py) | casher, manage-till role, manager UAT | New in 0010 | Required to open a till |
| `pos.close_till` | Close own till | POS/finance | [finance/services.py](/home/sherif/store-system-clean/finance/services.py), [finance/views.py](/home/sherif/store-system-clean/finance/views.py) | casher, manage-till role, manager UAT | New in 0010 | Required to close a till |
| `pos.print_till_report` | Print till report | POS/reports | [finance/services.py](/home/sherif/store-system-clean/finance/services.py), [finance/views.py](/home/sherif/store-system-clean/finance/views.py) | casher, management, manager UAT, accountant UAT | New in 0010 | Also used for till print reports |
| `pos.transfer_orders` | Transfer open orders | POS | [finance/services.py](/home/sherif/store-system-clean/finance/services.py) | casher, manager UAT | New in 0010 | Transfer open restaurant/POS orders |
| `pos.view_till_variance` | View till variances | POS/reports | [finance/views.py](/home/sherif/store-system-clean/finance/views.py), [reports/views.py](/home/sherif/store-system-clean/reports/views.py) | manager UAT, accountant UAT | New in 0010 | Used with till/report checks |
| `pos.complete_sale` | Complete sales | POS | [sales/views.py](/home/sherif/store-system-clean/sales/views.py), sales details template | None automatic | Existing | Post/complete sales |
| `pos.edit_cart` | Edit cart | POS | No direct view enforcement found | None automatic | Existing | Authority is declared but not currently enforced at a direct Python call |
| `pos.apply_discount` | Apply discounts | POS | No direct `require_authority` call found | None automatic | Existing | Discount approval uses `pos.approve_discount` and restaurant bypass authorities |
| `pos.void_items` | Void cart items | POS | [sales/voids.py](/home/sherif/store-system-clean/sales/voids.py) | None automatic | Existing | Combined with `pos.access` |
| `restaurant.manage_tables` | Add and Edit Table | Restaurant | [restaurant/views.py](/home/sherif/store-system-clean/restaurant/views.py), [templates/restaurant/tables.html](/home/sherif/store-system-clean/templates/restaurant/tables.html) | None automatic | Existing | Table section/table editing |
| `pos.process_returns` | Process returns | POS | [sales/views.py](/home/sherif/store-system-clean/sales/views.py) | UAT manager via seed | Existing | Combined with `pos.access` |
| `pos.approve_late_return` | Approve late returns | POS | [restaurant/services.py](/home/sherif/store-system-clean/restaurant/services.py) | `manager` migration | New in 0011 | Late restaurant/POS return approval |
| `pos.approve_discount` | Approve discounts | POS | [restaurant/services.py](/home/sherif/store-system-clean/restaurant/services.py) | `manager` migration | New in 0013 | Manager approval for discounts |
| `pos.print_receipts` | Print receipts | POS | [restaurant/views.py](/home/sherif/store-system-clean/restaurant/views.py) | None automatic | Existing | Invoice/payment receipt printing |
| `pos.reprint_guest_check` | Reprint Guest Check | POS | [restaurant/views.py](/home/sherif/store-system-clean/restaurant/views.py) | None automatic | Existing | Guest-check reprint |
| `pos.reprint_invoice` | Reprint Invoice | POS | [restaurant/views.py](/home/sherif/store-system-clean/restaurant/views.py) | None automatic | Existing | Invoice reprint |
| `pos.reprint_payment_receipt` | Reprint Payment Receipt | POS | [restaurant/views.py](/home/sherif/store-system-clean/restaurant/views.py) | None automatic | Existing | Payment receipt reprint |
| `pos.end_of_day` | End of Day | POS/finance | [finance/views.py](/home/sherif/store-system-clean/finance/views.py), [finance/services.py](/home/sherif/store-system-clean/finance/services.py) | manager UAT | Existing | End-of-day close |
| `pos.cancel_sales` | Cancel unpaid sales | POS | [sales/views.py](/home/sherif/store-system-clean/sales/views.py) | None automatic | Existing | Cancels an unpaid/draft sale |
| `pos.reopen_till` | Reopen till | POS | No active source usage | Removed | Removed | Created in 0010, deleted by 0014 |
| `pos.reopen_day` | Reopen day | POS | No active source usage | Removed | Removed | Created in 0010, deleted by 0014 |
| `customers.view` | View customers | Customers | [parties/views.py](/home/sherif/store-system-clean/parties/views.py) | None automatic | Existing | Customer/supplier party views |
| `customers.create` | Create customers | Customers | Party create template and [parties/views.py](/home/sherif/store-system-clean/parties/views.py) | None automatic | Existing | Template and view |
| `customers.edit` | Edit customers | Customers | Party edit template and [parties/views.py](/home/sherif/store-system-clean/parties/views.py) | None automatic | Existing | Template and view |
| `customers.manage_status` | Manage customer status | Customers | [parties/views.py](/home/sherif/store-system-clean/parties/views.py) | None automatic | Existing | Activate/deactivate customers |
| `sales.access` | Access Sales screen | Sales | [sales/views.py](/home/sherif/store-system-clean/sales/views.py) | None automatic | Existing | Distinct from sales reports |
| `inventory.view` | View inventory | Inventory | [inventory/views.py](/home/sherif/store-system-clean/inventory/views.py), layout | None automatic | Existing | Inventory screens |
| `inventory.manage_products` | Manage products | Inventory/products | [products/views.py](/home/sherif/store-system-clean/products/views.py) | None automatic | Existing | Create/edit products |
| `inventory.manage_suppliers` | Manage suppliers | Inventory/parties | [parties/views.py](/home/sherif/store-system-clean/parties/views.py), [purchases/views.py](/home/sherif/store-system-clean/purchases/views.py) | None automatic | Existing | Supplier records |
| `inventory.create_purchases` | Create purchases | Inventory/purchases | [purchases/views.py](/home/sherif/store-system-clean/purchases/views.py) | None automatic | Existing | Purchase orders and receiving entry |
| `inventory.post_purchases` | Post purchases | Inventory/purchases | [purchases/views.py](/home/sherif/store-system-clean/purchases/views.py) | None automatic | Phase 2/new | Purchase/receipt posting |
| `inventory.spot_check` | Perform inventory spot checks | Inventory | [inventory/views.py](/home/sherif/store-system-clean/inventory/views.py) | None automatic | Existing/phase 5 rerouted | Legacy spot-check route redirects to stocktake |
| `inventory.approve_stocktake` | Approve stocktakes | Inventory | [inventory/views.py](/home/sherif/store-system-clean/inventory/views.py), [inventory/stocktake.py](/home/sherif/store-system-clean/inventory/stocktake.py) | `accountant` migration | New in Phase 5 | Accountant-only variance approval |
| `inventory.view_costs` | View inventory costs | Inventory/reports | [finance/views.py](/home/sherif/store-system-clean/finance/views.py), [reports/views.py](/home/sherif/store-system-clean/reports/views.py) | None automatic | New in Phase 7 | Cost columns and inventory value |
| `manage.view_settings` | View system settings | Management | [core/views.py](/home/sherif/store-system-clean/core/views.py) | None automatic | Existing | Settings view |
| `manage.edit_settings` | Edit system settings | Management | [core/views.py](/home/sherif/store-system-clean/core/views.py) | None automatic | Existing | Settings edit |
| `manage.create_roles` | Create roles | Management | [accounts/views.py](/home/sherif/store-system-clean/accounts/views.py) | None automatic | Existing | Role create/edit/list |
| `manage.create_users` | Add user | Management | [accounts/views.py](/home/sherif/store-system-clean/accounts/views.py) | None automatic | Existing | User create/edit/list |
| `manage.manage_till` | Manage tills and treasury | Management/finance | [finance/services.py](/home/sherif/store-system-clean/finance/services.py), [finance/views.py](/home/sherif/store-system-clean/finance/views.py), [core/views.py](/home/sherif/store-system-clean/core/views.py) | management-role UAT | Existing | Open/close/treasury actions |
| `reports.view_payments` | View Payments report | Reports | [finance/views.py](/home/sherif/store-system-clean/finance/views.py) | None automatic | Existing | Payments report |
| `reports.view_sales` | View Sales report | Reports | [reports/views.py](/home/sherif/store-system-clean/reports/views.py), [finance/views.py](/home/sherif/store-system-clean/finance/views.py) | None automatic | Modern report/new phase | Sales and sales-by-item |
| `reports.view_inventory` | View Inventory report | Reports/inventory | [finance/views.py](/home/sherif/store-system-clean/finance/views.py), [reports/views.py](/home/sherif/store-system-clean/reports/views.py) | None automatic | Modern report/new phase | WAC and stock balance |
| `reports.view_cost_adjustments` | View Cost Adjustment History | Reports/inventory | [inventory/views.py](/home/sherif/store-system-clean/inventory/views.py) | None automatic | Phase 3/new | Cost-adjustment history |
| `reports.view_tills` | View Tills Report | Reports/finance | [finance/views.py](/home/sherif/store-system-clean/finance/views.py) | manager/accountant UAT | Existing | Tills report |
| `reports.view_voids_returns` | View Voids & Returns Report | Reports | [finance/views.py](/home/sherif/store-system-clean/finance/views.py) | None automatic | Existing/modernized | Voids and returns |
| `dashboard.view` | View dashboard | Dashboard | [restaurant/views.py](/home/sherif/store-system-clean/restaurant/views.py) | None automatic | Existing | Main dashboard |
| `restaurant.manage_modified_discounts` | Open and manage Modified Discounts | Restaurant | [restaurant/views.py](/home/sherif/store-system-clean/restaurant/views.py) | None automatic | Existing/new | Modified discounts |
| `restaurant.access` | Access restaurant | Restaurant | [restaurant/views.py](/home/sherif/store-system-clean/restaurant/views.py) | manager UAT | Existing | Restaurant order screens |
| `restaurant.manage_orders` | Manage orders | Restaurant | [restaurant/views.py](/home/sherif/store-system-clean/restaurant/views.py) | manager UAT | Existing | Create/update/settle orders |
| `restaurant.can_void_sent_items` | Void sent items without PIN | Restaurant | [restaurant/services.py](/home/sherif/store-system-clean/restaurant/services.py) | None automatic | Existing | Used by void approval checks |
| `restaurant.can_comp_items` | Comp items without PIN | Restaurant | [restaurant/services.py](/home/sherif/store-system-clean/restaurant/services.py) | None automatic | Existing | Direct comp bypass |
| `restaurant.can_apply_discount` | Apply discounts without PIN | Restaurant | [restaurant/services.py](/home/sherif/store-system-clean/restaurant/services.py) | None automatic | Existing | Discount bypass, not usually `pos.approve_discount` |
| `restaurant.can_process_returns` | Process returns without PIN | Restaurant | [restaurant/services.py](/home/sherif/store-system-clean/restaurant/services.py) | manager/UAT | Existing | Direct return bypass |
| `restaurant.manage_menu` | Manage menu | Restaurant | [restaurant/views.py](/home/sherif/store-system-clean/restaurant/views.py) | None automatic | Existing | Menu/recipe management |
| `restaurant.manage_digital_menu` | Manage Digital Menu Studio | Restaurant | [restaurant/views.py](/home/sherif/store-system-clean/restaurant/views.py) | None automatic | Existing | Digital menu studio |
| `restaurant.assign_item_printers` | Assign printers to menu items | Restaurant | [restaurant/views.py](/home/sherif/store-system-clean/restaurant/views.py) | None automatic | Existing | Printer routing |

## Feature switches

- `RETAIL_SALES_ENABLED=False`: `sales` routes are hidden by `retail_sales_required` in [sales/features.py](/home/sherif/store-system-clean/sales/features.py). `True` enables retail routes and sale navigation.
- `inventory_enabled=False`: inventory/purchase/report routes are hidden or inventory choices removed in [accounts/views.py](/home/sherif/store-system-clean/accounts/views.py), [inventory/features.py](/home/sherif/store-system-clean/inventory/features.py), and templates.
- `inventory_block_negative_stock` exists in settings but is deprecated; runtime negative-stock blocking is unconditional in `InventoryService.remove_stock`.

## Findings

- 56 authorities are registered and `_ensure_authorities()` creates missing `Permission` rows automatically.
- All source strings used directly in `require_*`/`has_authority` resolve to registered codes.
- `pos.reopen_till` and `pos.reopen_day` are stale registry remnants but inactive and removed by migration `0014`.
- `pos.apply_discount` is registered but no direct enforcement call was found.
- `pos.edit_cart` is registered but no direct enforcement call was found.
- `customers.create/edit` are template-used and exist in party views.
- No role is globally hard-coded for all custom roles; assignment is database/role-permission driven.

