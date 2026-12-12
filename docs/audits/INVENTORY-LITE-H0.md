# Inventory Lite — Checkpoint H0 (Read-only)

- **Branch:** `inventory-lite-hardening`
- **HEAD:** `97382aa65996520c8b428cfc338c9907c3c62223` (unchanged)
- **Scope:** Phase H0 only. No application code, models, migrations, tests, templates, settings, or seed data were changed.
- **Lab database access:** SELECT-only Django ORM queries through the `restaurant-clean` web container. No saves, updates, deletes, creates, or migrations were run against the lab database.
- **Baseline test command:** `docker compose -p restaurant-clean exec -T web python manage.py test --noinput` (without `--parallel`)
- **Baseline result:** 126 tests run; 122 passed, 2 skipped, 2 errors. The two errors are pre-existing URL reverse failures in `core.tests.SystemBrandTests`: `reverse("dashboard")` has no matching URL (`core/tests.py:121`) and is also used in `test_dashboard_and_pos_are_linked_in_navigation` (`core/tests.py:110`). The configured root URL instead points to `restaurant.views.dashboard` without a `dashboard` route name (`store_system/urls.py`). System check reported no issues. Test DB was created and destroyed by Django.
- **Initial worktree state:** modified `db.sqlite3`, deleted `db_backup_01.sqlite3` through `db_backup_17.sqlite3`, and untracked `docs/audits/INVENTORY-MODULE-AUDIT.md` were present before this phase. They remain untouched.

## 1. Lab menu, recipe, and movement counts

The SELECT-only ORM query against the lab database returned:

| Measure | Count |
|---|---:|
| `RestaurantMenuItem` rows | 95 |
| Rows with `tracks_inventory=True` | 68 |
| Tracked rows with at least one `RecipeIngredient` | 0 |
| Tracked rows without any recipe line | 68 |
| `RecipeIngredient` rows, all menu items | 0 |
| Distinct recipe ingredient products | 0 |
| Recipe ingredient products with positive movement-derived balance | 0 |
| `InventoryMovement` rows | 0 |

These are database-wide counts from the queried lab database, not counts inferred from fixtures. Recipe rows relate a menu item to an ingredient `Product` (`restaurant/models.py:RecipeIngredient`); tracked-menu queries use `RestaurantMenuItem.tracks_inventory` and its `recipe_ingredients` relation (`restaurant/models.py:RestaurantMenuItem`).

## 2. Tracked-menu sale behavior

`RestaurantInventoryService.consume_order(order, invoice_number)` first excludes voided order items, skips untracked items, then loads recipe lines for each tracked item. If no recipe lines exist, it continues without checking stock and without writing a movement (`restaurant/services.py:RestaurantInventoryService.consume_order`).

| Case | Code behavior | Cashier-visible result |
|---|---|---|
| Tracked item, no recipe | Silently skipped by inventory consumption; order settlement continues; no movement. | No inventory warning/error. |
| Tracked item, recipe, enough stock | Locks ingredient products, checks active status and balances, then records `SALE` movements. | Settlement succeeds. |
| Tracked item, recipe, insufficient stock | Raises `RestaurantServiceError("Insufficient stock for {name}; {quantity} {unit} is required.")`; settlement transaction does not complete. | `order_payment` adds the exception text as a non-field form error. (`restaurant/views.py:order_payment`) |
| Untracked item | Silently skipped by inventory consumption; no stock check or movement. | Settlement proceeds without an inventory error. |

Therefore current UAT restaurant sales can pass with all 68 tracked items because none has a recipe line: the inventory service silently skips those items. This does **not** demonstrate recipe deduction, stock availability enforcement, or successful sales against positive stock. (`RestaurantInventoryService.consume_order`; lab counts above)

## 3. Refunds, voids, and order transfers

- **Restaurant returns:** `RestaurantReturnService.create_return` restores recipe quantities only for returned lines whose disposition is `STOCK` and whose menu item tracks inventory. It loads the menu item's recipe and creates `RETURN` movements. With no recipe line, there is nothing to restore. (`restaurant/services.py:RestaurantReturnService.create_return`)
- **Retail SalesInvoice returns:** `SalesReturnService.create_return` creates `RETURN` inventory movements for returned product quantities. Restaurant invoices are redirected to the restaurant order screen by the retail return view. (`sales/services.py:SalesReturnService.create_return`; `sales/views.py:sales_return_create`)
- **Restaurant voids:** A paid/closed order cannot be voided through the order-item void flow; voiding is restricted to unpaid orders. Recipe stock is consumed at settlement, not when the unpaid order is first created, and voided lines are excluded from consumption. The void path itself does not restock inventory. (`restaurant/services.py:RestaurantOrderService.void_order_item`; `RestaurantInventoryService.consume_order`)
- **Order transfers:** `transfer_restaurant_order` accepts only active unpaid orders and reassigns the order to another open till. It does not call InventoryService or create movements; stock is checked/consumed later when payment settles. (`finance/services.py:transfer_restaurant_order`; `RestaurantOrderService.settle_order`)

## 4. Purchase-posting money side and till interaction

`PurchasePostingService.post_invoice` posts each purchase item to inventory, obtains `CashService.get_default_cashbox()` (the first active cashbox), then calls `CashService.payment` without a `till_session` argument (`purchases/services.py:PurchasePostingService.post_invoice`; `finance/services.py:CashService.get_default_cashbox`; `finance/services.py:CashService.payment`).

That call creates a `CashMovement` of type `PAYMENT` whose `till_session` is nullable; in this purchase path it remains unlinked. It decreases the cashbox balance, but does not create a till `PAY_OUT` operation, does not require an open till, and is not included in the till expected-cash formula. Till expected cash is computed from opening amount, till-linked cash sales/refunds, and `PAY_IN`/`PAY_OUT`/`CASH_DROP` operations (`finance/services.py:till_session_totals`). End-of-Day validates and snapshots business-day/till activity through `EndOfDayService.close_day` (`finance/services.py:EndOfDayService.close_day`).

**Variance implication:** Purchase posting does not by itself alter a till's recorded expected cash. If the purchase is physically paid from a cashier's drawer, however, the purchase payment is not recorded as that till's `PAY_OUT`; actual cash can then be lower than expected and a variance can arise without an explicit till operation. If paid from separate treasury cash, the till drawer need not be affected.

## 5. Source of the 95 menu rows

The repository's `core/management/commands/seed_demo_data.py` declares four demo retail products and creates/posts a purchase for them; it does not create the lab's 95 restaurant menu items (`core/management/commands/seed_demo_data.py:DEMO_PRODUCTS`, `Command._create_products`, `Command._create_purchase`). The dev-only `seed_pos_cycle_uat` command creates UAT roles/users, not menu items (`accounts/management/commands/seed_pos_cycle_uat.py:Command.handle`). The menu-product import code can read a `tracks_inventory` value (`restaurant/menu_product_import.py`), but no repository seeder producing exactly these 95 rows was found.

**Not verified:** which exact external/manual import or seed operation populated the lab's 95 menu items and their tracking flags. The only confirmed values are the SELECT-only database counts above.

## 6. Retail standard-sales surface versus restaurant settlement

Restaurant settlement constructs `SalesInvoice`/`SalesItem` records and calls `SalesPostingService.post_invoice` internally (`restaurant/services.py:RestaurantOrderService.settle_order`). For restaurant-linked invoices, that shared posting service delegates stock handling to `RestaurantInventoryService.consume_order` (`sales/services.py:SalesPostingService.post_invoice`). These model/service paths must remain available even if retail screens are hidden.

| Surface | Classification | Reason |
|---|---|---|
| `/restaurant/pos/`, restaurant orders, payments, order invoice/receipt and restaurant returns | **Keep (used by POS)** | This is the restaurant workflow and settlement path (`restaurant/urls.py`; `restaurant/views.py:order_payment`; `RestaurantOrderService.settle_order`). |
| `/sales/` and `templates/sales/list.html` | **Hide** | Legacy retail invoice list; restaurant settlement does not navigate through it. It may contain restaurant-linked invoices, so reports/reconciliation must not be confused with the retail entry screen (`sales/views.py:sales_list`). |
| `/sales/create/` and `templates/sales/create.html` | **Hide** | Retail invoice entry form; restaurant settlement creates invoice records through services instead (`sales/views.py:sales_create`; `RestaurantOrderService.settle_order`). |
| `/sales/post/<id>/` | **Hide route/UI; keep shared service** | Retail posting endpoint is not used by restaurant settlement, but `SalesPostingService.post_invoice` is used internally by restaurant settlement (`sales/views.py:sales_post`; `sales/services.py:SalesPostingService.post_invoice`). |
| `/sales/<id>/cancel/` | **Hide** | Retail draft/unpaid invoice cancellation endpoint; restaurant orders have their own cancellation flow (`sales/views.py:sales_cancel`; `restaurant/urls.py`). |
| `/sales/<id>/return/` and `templates/sales/return.html` | **Hide retail form; keep redirect behavior or replace deliberately** | Retail return creation is not the restaurant refund flow; restaurant-linked invoices are redirected to the order page (`sales/views.py:sales_return_create`; `RestaurantReturnService.create_return`). |
| `/sales/<id>/` and `templates/sales/details.html` | **Unclear / hide from cashier navigation** | Retail invoice detail screen can render any SalesInvoice, but restaurant invoice actions belong to restaurant order pages. Keep access for any specifically approved accounting/support workflow rather than deleting the underlying record path (`sales/views.py:sales_details`). |
| `templates/sales/pos.html` | **Unclear; appears unused** | No route to this template was found in the root URL configuration; the active POS route is `restaurant:pos` (`store_system/urls.py`; `restaurant/urls.py`). |
| `/reports/sales/`, `/reports/payments/`, `/reports/voids-returns/` and report-menu entries | **Keep (shared)** | Restaurant settlement writes SalesInvoice and cash/payment records consumed by shared reports; these are not retail-only screens (`finance/views.py:sales_report`, `payment_report`, `voids_returns_report`; `RestaurantOrderService.settle_order`). |
| `/products/`, `/products/create/`, `/products/edit/<id>/` | **Unclear/shared master data; do not hide without replacement** | Products are used by retail sales but also by restaurant menu items and recipe ingredients; this is not exclusively a retail surface (`products/views.py`; `restaurant/models.py:RestaurantMenuItem`, `RecipeIngredient`). |
| `/parties/` and party create/edit routes | **Keep/shared** | Party records represent customers and suppliers; purchase workflows use supplier parties (`parties/models.py:Party`; `purchases/models.py:PurchaseInvoice`). |
| `/purchases/*`, `/inventory/*`, `/reports/inventory/`, `/reports/cost-adjustments/` | **Keep when Inventory is enabled** | These are in the approved Inventory Lite scope, not the retail standard-sales UI (`store_system/urls.py`; `purchases/views.py`; `inventory/views.py`). |
| Base sidebar | **No retail Sales entry currently found; hide relevant Inventory links only under the future switch** | Sidebar contains restaurant POS and Inventory/report links; Sales reports are shared. Product master is linked as “Ingredients” (`templates/layouts/base.html`). |
| `core/dashboard.html` stock cards and alerts | **Hide when Inventory is off; dashboard availability unclear** | Product count and stock alerts are inventory-only, but sales/tax/return totals and recent invoices include shared SalesInvoice records. The root route currently points to the restaurant dashboard, not `core.views.dashboard`; the legacy core template was not shown as a routed dashboard (`store_system/urls.py`; `core/views.py:_render_dashboard`; `templates/core/dashboard.html`). |

## 7. Checkpoint findings and limits

- The database's 68 tracked items currently have no recipe lines; consequently current tracked-menu sales are silently inventory-neutral, not stock-controlled.
- There are no inventory movement rows in the lab database and no recipe ingredient products with positive balance.
- Purchase posting changes the default cashbox ledger but is not included in till expected cash unless separately recorded as a till operation.
- Restaurant POS must continue using `SalesInvoice` and `SalesPostingService`; hide the retail UI/routes rather than removing shared settlement models/services.
- The full-suite baseline differs from the prompt's stated historical 210 passed + 2 skipped: the current run discovered 126 tests, with 122 passed, 2 skipped, and 2 URL-reversal errors. No fixes were attempted because H0 is read-only.
- Not verified: physical cash handling during purchase payment, actual rendered user experience, provenance of the lab's 95 menu rows, and production data beyond the read-only lab counts.
