# Inventory (Warehouse) Module — Read-Only Audit

- **Branch:** `pos-cashier-cycle`
- **Commit:** `97382aa65996520c8b428cfc338c9907c3c62223`
- **Date:** 2026-11-08
- **Run:** `python manage.py test inventory --noinput` — 8 passed; two isolated restaurant service tests covering untracked menu items / no movement rows — 2 passed. Static inspection of the files cited below.
- **Not run:** Full test suite, tests against the development database, browser/UAT checks, migrations, seed commands, and any write operation against the running application. No SQLite files were opened or changed by this audit.
- **Worktree note:** At audit start, `db.sqlite3` was modified and `db_backup_01.sqlite3` through `db_backup_17.sqlite3` were already shown deleted. Those pre-existing changes were left untouched.

## Executive summary

1. Inventory exists as a movement-ledger feature, but it is **not optional in the current POS behavior**.
2. Standard sales validate available stock and posting deducts it; zero movement rows means zero stock and blocks the sale. (`sales/services.py:SalesInvoiceService.create_invoice`, `sales/services.py:SalesPostingService.post_invoice`)
3. Restaurant menu inventory is separately optional per item: untracked items can sell without recipe stock; tracked items consume recipe ingredients. (`restaurant/models.py:RestaurantMenuItem`, `restaurant/services.py:RestaurantInventoryService.consume_order`)
4. No inventory enable/disable flag was found in the settings, tenant models, or permission list examined. (`store_system/settings.py:INSTALLED_APPS`, `accounts/authorities.py:AUTHORITIES`)
5. Inventory has one stock-record model, no warehouse/location model, and no explicit immutable-ledger enforcement. (`inventory/models.py:InventoryMovement`)
6. Stock balances are derived from movements; a separate `Product.current_stock` field is not the balance source. (`products/models.py:Product.stock_balance`)
7. Standard sales and restaurant tracked recipes both cross into Inventory; excluding the app is not a safe lean-build option.
8. The purchase-posting flow is a high-risk mutation: posting is reachable by GET and its service is not atomic or serialized. (`purchases/views.py:purchase_post`, `purchases/services.py:PurchasePostingService.post_invoice`)
9. Inventory-specific tests cover spot-check adjustments and adjustment-history filtering, not the broader inventory lifecycle. (`inventory/tests.py`)
10. The module is suitable for a limited/manual stock ledger, but not a robust warehouse, costing, supplier-payables, or audit solution.

## Part A — Inventory map

### Files and purpose

All module files and line counts:

| File | Lines | Purpose |
|---|---:|---|
| `inventory/__init__.py` | 0 | Package marker. |
| `inventory/admin.py` | 30 | Registers movement records in Django admin; only `balance_after` is readonly. |
| `inventory/apps.py` | 5 | App configuration. |
| `inventory/forms.py` | 23 | Builds per-product decimal fields for spot counts. |
| `inventory/models.py` | 82 | Defines `InventoryMovement`. |
| `inventory/services.py` | 83 | Adds/removes stock and calculates a balance from movements. |
| `inventory/views.py` | 253 | Inventory list, reorder, spot check, and adjustment-history views. |
| `inventory/tests.py` | 185 | Eight spot-check and cost-adjustment-history tests. |
| `inventory/migrations/__init__.py` | 0 | Migration package marker. |
| `inventory/migrations/0001_initial.py` | 33 | Creates the original movement model. |
| `inventory/migrations/0002_inventorymovement_reference_no.py` | 18 | Adds reference number. |
| `inventory/migrations/0003_inventorymovement_return_type.py` | 25 | Adds return movement type. |
| `inventory/migrations/0004_inventorymovement_unit_cost.py` | 21 | Adds optional unit cost. |
| `inventory/migrations/0005_inventorymovement_branch.py` | 20 | Adds nullable branch relation. |
| `inventory/migrations/0006_alter_inventorymovement_branch.py` | 20 | Makes branch non-null. |
| `inventory/migrations/0007_alter_inventorymovement_notes.py` | 19 | Adds bilingual-text validation to notes. |
| `templates/inventory/list.html` | 46 | Movement list. |
| `templates/inventory/reorder.html` | 65 | Below-minimum stock list. |
| `templates/inventory/spot_check.html` | 122 | Physical count form and system balances. |
| `templates/inventory/cost_adjustment_history.html` | 157 | Adjustment history and quantity/value summaries. |

These are the files under `inventory/` and its inventory template directory. There is no app-local `urls.py`, signal module, or management command; URL patterns are centralized in `store_system/urls.py`. (`store_system/urls.py`)

### Models, fields, and relations

`InventoryMovement` is the only model defined in the Inventory app. It inherits the branch relation from `BranchScopedModel`. Its fields are: `product` (`ForeignKey`, `PROTECT`), `reference_no` (blank string, max 50), `movement_type` (choice string), `movement_date` (auto-created datetime), `qty_in` / `qty_out` / `balance_after` (18 digits, 2 decimals, default zero), optional `unit_cost` (18 digits, 2 decimals), and blank `notes` text with English/Arabic character validation. (`inventory/models.py:InventoryMovement`, `tenancy/models.py:BranchScopedModel`)

There are no model-level check constraints or explicit indexes on movement quantity consistency, nonnegative quantities, unique references, or append-only behavior. `product` is protected from deletion while movement rows reference it. (`inventory/models.py:InventoryMovement`)

Related records:

```text
Company
  ├─ Category ── Product
  │                ├─ InventoryMovement (branch, movement quantities/cost snapshot)
  │                └─ RestaurantMenuItem (one-to-one Product)
  │                     └─ RecipeIngredient ── ingredient Product
  ├─ Party (supplier/customer classification)
  └─ Branch

PurchaseInvoice ── Party supplier
  └─ PurchaseItem ── Product
       └─ posting creates InventoryMovement and a CashMovement

SalesInvoice ── SalesItem ── Product
  └─ posting creates InventoryMovement for standard product sales;
     restaurant orders instead use RestaurantMenuItem recipe ingredients.
```

Evidence: `products/models.py:Category`, `products/models.py:Product`, `restaurant/models.py:RestaurantMenuItem`, `restaurant/models.py:RecipeIngredient`, `inventory/models.py:InventoryMovement`, `purchases/models.py:PurchaseInvoice`, `purchases/models.py:PurchaseItem`, `parties/models.py:Party`, `sales/models.py:SalesItem`, `purchases/services.py:PurchasePostingService.post_invoice`, `sales/services.py:SalesPostingService.post_invoice`.

### Routes, permissions, and methods

The table lists routes that expose inventory data/actions and purchase operations that create its movement records. All these routes are declared in `store_system/urls.py`; there is no inventory-owned URLconf. Methods below are from the view implementations. Forms/views use ordinary Django request handling; the mutation views noted do not enforce POST-only at the view boundary.

| Route | View | Permission enforcement | Methods / effect |
|---|---|---|---|
| `/inventory/` | `inventory_list` | `inventory.view` decorator | GET; lists movement rows. |
| `/inventory/reorder/` | `inventory_reorder` | `inventory.view` decorator | GET; filters products at/below minimum. |
| `/inventory/spot-check/` | `inventory_spot_check` | `inventory.spot_check` decorator | GET and POST; POST creates adjustment movements. |
| `/reports/cost-adjustments/` | `cost_adjustment_history` | Both `inventory.view_costs` and `reports.view_cost_adjustments` decorators | GET; filters and summarizes adjustments. |
| `/reports/inventory/` | `inventory_report` | `reports.view_inventory` decorator; cost values additionally gated in view | GET; movement-derived quantities and optional costs. |
| `/purchases/` | `purchases_list` | `inventory.create_purchases` decorator | GET. |
| `/purchases/create/` | `purchase_create` | `inventory.create_purchases` decorator | GET/POST; creates invoice/item. |
| `/purchases/<id>/` | `purchase_details` | `inventory.create_purchases` decorator | GET. |
| `/purchases/post/<id>/` | `purchase_post` | `inventory.post_purchases` decorator | GET and other methods are not rejected; posts invoice and stock. |

The product and party screens are shared outside the Inventory app and are permission-gated by product/party authorities; the purchase screens use the inventory authorities above. Supplier records are `Party` records, not an Inventory-specific supplier model. (`products/views.py`, `parties/views.py`, `purchases/views.py`, `accounts/authorities.py`)

### Permissions

Defined in `accounts/authorities.py`: `inventory.view`, `inventory.manage_products`, `inventory.manage_suppliers`, `inventory.create_purchases`, `inventory.post_purchases`, `inventory.spot_check`, `inventory.view_costs`, `reports.view_inventory`, and `reports.view_cost_adjustments`.

Enforcement observed: inventory list/reorder require `inventory.view`; spot count requires `inventory.spot_check`; adjustment history requires both cost authorities; purchase list/details/create require `inventory.create_purchases`; posting requires `inventory.post_purchases`; inventory report requires `reports.view_inventory`. (`inventory/views.py`, `purchases/views.py`, `finance/views.py:inventory_report`)

`inventory.manage_products` and `inventory.manage_suppliers` are exposed in the authority catalog and used for navigation/landing-page reachability, but product and party operations are implemented in their own apps. No Inventory view was found without its corresponding authority decorator. Direct access behavior was not browser-tested. (`accounts/authorities.py`, `core/views.py:home`, `products/views.py`, `parties/views.py`)

### Inventory test coverage

`inventory/tests.py` contains 8 tests and all 8 passed with `python manage.py test inventory --noinput`. They cover system balance display, positive and negative count adjustments, no-op counts, invalid negative input, unit-cost snapshot, adjustment history summary, and filtering. They do not cover purchase posting and rollback, concurrent counts/posts, mutation methods, movement immutability, valuation correctness, stock transfer, supplier balances, user-level authorization boundaries, or POS sale behavior. (`inventory/tests.py`)

## Part B — Optionality

| Question | Answer | Evidence |
|---|---|---|
| Is there a module enable/disable flag? | **No flag found.** Inventory is installed as an app; tenant models inspected contain company/branch scoping but no inventory enablement field. | `store_system/settings.py:INSTALLED_APPS`; `tenancy/models.py:Company`, `tenancy/models.py:Branch`; `core/models.py:SystemSetting` |
| Is it permission-only hiding? | **Partial.** Role authorities gate relevant pages and `home` redirects based on permissions; this is access control/navigation, not feature disablement. | `accounts/authorities.py`; `core/views.py:home` |
| What does a non-inventory restaurant see/reach? | Users assigned inventory authorities can see stock, reorder, purchases, spot-check and inventory reports; authorized users can still directly request the corresponding routes. A restaurant that removes those permissions may hide access but still has Inventory installed and POS behavior remains stock-coupled. | `core/views.py:home`; `store_system/urls.py`; `templates/inventory/*.html`; `finance/views.py:inventory_report` |
| Where are inventory references presented? | `home` includes inventory, product-management, supplier-management, purchase, inventory-report and cost-adjustment destinations in its accessible-page list; the shared report menu also links to the inventory report. Exact rendered sidebar visibility depends on the active user’s permissions. | `core/views.py:home`; `restaurant/tests.py:test_restaurant_reports_menu_links_all_existing_reports`; `store_system/urls.py` |
| Is it tenant-aware? | **Yes for data scoping, not enablement.** Movements are branch-scoped, products/categories are company-scoped, and the tenancy migration populates movement branch IDs. | `inventory/models.py:InventoryMovement`; `products/models.py:Product`; `tenancy/migrations/0003_populate_tenant_relationships.py` |
| Can the app be omitted from a lean build? | **No, not safely.** It is in `INSTALLED_APPS`, URLs import its views, products compute stock by querying its model, sales and restaurant services import its service/model, finance queries movement rows, and a tenancy migration depends on its migration. | `store_system/settings.py:INSTALLED_APPS`; `store_system/urls.py`; `products/models.py:Product.stock_balance`; `sales/services.py`; `restaurant/services.py`; `finance/views.py`; `tenancy/migrations/0003_populate_tenant_relationships.py` |

### Cross-boundary references and POS impact

| Boundary | References found | Impact if Inventory code/tables are disabled or empty |
|---|---|---|
| `products` | Product has `current_stock`, but `stock_balance` computes `qty_in - qty_out` from `InventoryMovement`; stock status/minimum comparisons use this property. | Removing the table breaks product stock access. Empty movements produce zero stock. |
| `sales` | Invoice creation checks stock; posting calls `InventoryService.remove_stock` for each non-restaurant invoice item. Sales returns add stock. | Standard product sales with no movement rows are blocked as out of stock; posting also cannot import/call Inventory service. Returns depend on it. |
| `restaurant` | `RestaurantInventoryService.consume_order` checks `tracks_inventory`; tracked menu items consume recipe ingredient stock. Restaurant return handling can restock recipe ingredients. | Untracked menu items are not inventory-dependent; tracked items need sufficient ingredient balance. Disabling the app breaks those service imports/calls. |
| `purchases` | Purchase posting imports `InventoryService.add_stock`; it creates movements and records a cash payment. | Posting fails if Inventory service/tables are absent; with no previous movements, successful purchase posting establishes balance. |
| `finance` / reports | Finance imports movement model; inventory report aggregates its quantities; inventory/cost views display movement-derived data. | Removing model/table breaks imports or reports. |
| `core` | Dashboard aggregates movement rows and reports low-stock/stock summary. | Dashboard queries depend on Inventory tables; a zero-row ledger yields zero balances/alerts. |
| `accounts` | Permission catalog defines Inventory/report authorities; home routing uses authorities. | Permission definitions can remain but do not switch off code or data. |
| `parties` | Suppliers are represented as `Party`; purchases reference supplier parties. | Supplier management is shared party functionality, not isolated from other party use. |

Evidence for the above: `products/models.py:Product.stock_balance`; `sales/services.py:SalesInvoiceService.create_invoice`; `sales/services.py:SalesPostingService.post_invoice`; `restaurant/services.py:RestaurantInventoryService.consume_order`; `restaurant/services.py:RestaurantReturnService`; `purchases/services.py:PurchasePostingService.post_invoice`; `finance/views.py:inventory_report`; `core/views.py:_render_dashboard`; `accounts/authorities.py`.

**POS independence conclusion:** POS code does read and write inventory data today. Standard product POS sale is not independent: creating a sale requires positive stock and posting deducts it. Restaurant menu sale behavior differs: `tracks_inventory=False` permits no recipe movement; `tracks_inventory=True` causes recipe stock checks and deductions. (`sales/services.py:SalesInvoiceService.create_invoice`, `sales/services.py:SalesPostingService.post_invoice`, `restaurant/services.py:RestaurantInventoryService.consume_order`)

**Test-database check:** The two previously run isolated restaurant tests passed for untracked menu/no movement behavior. They do not establish that the standard Product sales flow works with zero movements; code inspection indicates the opposite, because zero balance is rejected at invoice creation. No further runtime check was run. (`sales/services.py:SalesInvoiceService.create_invoice`; isolated restaurant test result recorded above)

## Part C — Capability matrix

| Capability | Status | Evidence and quality note |
|---|---|---|
| Stock items vs services vs menu items | **PARTIAL** | `Product` is the stock/sellable product; `RestaurantMenuItem` wraps a Product and has `tracks_inventory`. There is no explicit service/non-stock product classification. Basic. (`products/models.py:Product`; `restaurant/models.py:RestaurantMenuItem`) |
| Warehouses/locations/transfers | **MISSING** | No warehouse/location or transfer model found; movement is branch-scoped only. (`inventory/models.py:InventoryMovement`) |
| Stock balance / ledger | **PARTIAL** | Balance is derived from summed movement quantities, but mutable `Product.current_stock` also exists, movement rows are not immutable, and `balance_after` is not enforced against the ledger. Fragile. (`products/models.py:Product`; `inventory/services.py:InventoryService`; `inventory/admin.py:InventoryMovementAdmin`) |
| Units and conversions | **PARTIAL** | Product has one stock unit (`each`, `g`, `kg`, `ml`, `l`); recipe ingredient quantity uses a decimal, but no conversion or purchase-unit model exists. Basic. (`products/models.py:Product`; `restaurant/models.py:RecipeIngredient`) |
| Costing | **PARTIAL** | `purchase_price` and optional movement `unit_cost` exist; no FIFO/weighted-average cost engine. Inventory report values stock using current product purchase price, not a ledger valuation method. Basic/fragile. (`products/models.py:Product`; `inventory/models.py:InventoryMovement`; `finance/views.py:inventory_report`) |
| Purchases | **PARTIAL** | Create and post exist. Posting is immediate, one-time by `is_posted`; no safe reversal/partial receipt lifecycle was found. Supplier invoice number is represented by invoice number; no verified tax workflow. Fragile. (`purchases/models.py`; `purchases/services.py:PurchasePostingService.post_invoice`) |
| Supplier accounts/payables | **MISSING** | Supplier is a Party; purchase posting records a cash payment, not a payable ledger entry. No supplier payment/account balance lifecycle found. (`purchases/services.py:PurchasePostingService.post_invoice`; `parties/models.py:Party`; finance models) |
| Spot check / stock count | **PARTIAL** | Count form writes adjustment movements in `transaction.atomic`; no approval, reversal, or finance variance posting. Requires `inventory.spot_check`. No row lock or idempotency protection. (`inventory/views.py:inventory_spot_check`; `inventory/tests.py`) |
| Waste/damage/consumption reasons | **PARTIAL** | Movement type supports adjustment; free-text notes exist, but no dedicated waste/damage workflow or required reason. Restaurant recipe consumption exists for tracked items. (`inventory/models.py:InventoryMovement`; `restaurant/services.py:RestaurantInventoryService.consume_order`) |
| Reorder | **PARTIAL** | Products have `minimum_stock`; reorder page lists current balances at/below the threshold; no purchase-order generation. (`products/models.py:Product`; `inventory/views.py:inventory_reorder`) |
| Batch/lot/expiry | **MISSING** | No such fields/models found in Inventory. (`inventory/models.py:InventoryMovement`) |
| Recipes, sub-recipes, modifiers | **PARTIAL** | RecipeIngredient ties menu items to products; no sub-recipe/yield structure; modifier consumption is not represented in recipe schema. (`restaurant/models.py:RecipeIngredient`; `restaurant/models.py:RestaurantMenuItem`) |
| Negative stock policy | **PARTIAL** | Standard sale blocks insufficient stock and tracked restaurant orders check recipe balances, but no configurable policy exists; direct service calls can add/remove without explicit positive-quantity validation. (`sales/services.py:SalesInvoiceService.create_invoice`; `restaurant/services.py:RestaurantInventoryService.consume_order`; `inventory/services.py:InventoryService`) |
| Reports | **PARTIAL** | Movement list, reorder list, inventory quantity/cost report, and adjustment history exist. Stock valuation is not a formal costing valuation; no food-cost or supplier purchase report was verified. (`inventory/views.py`; `finance/views.py:inventory_report`) |
| Audit trail | **MISSING** | Movement records have no actor, before/after snapshot beyond a caller-supplied `balance_after`, or immutable audit enforcement. (`inventory/models.py:InventoryMovement`) |
| Import/export | **PARTIAL** | A menu/product import path exists elsewhere, but no verified Inventory opening-balance importer/exporter. (`restaurant/menu_product_import.py`; `inventory/`) |
| Opening balances | **PARTIAL** | An `OPENING` movement type exists, and demo purchase posting creates opening quantities through purchase movements; no dedicated, audited opening-balance workflow was found. (`inventory/models.py:InventoryMovement`; `core/management/commands/seed_demo_data.py:Command._create_purchase`) |

## Part D — Data integrity and safety

- **Transactions/concurrency:** `InventoryService.add_stock` and `remove_stock` compute current balance and create a row without an atomic boundary or product row lock. Two concurrent updates can calculate from the same old balance and write inconsistent `balance_after` values. (`inventory/services.py:InventoryService.add_stock`, `inventory/services.py:InventoryService.remove_stock`)
- **Spot check:** The view wraps the write in `transaction.atomic`, but aggregates movements and then creates adjustments without locking the product or serializing competing counts; concurrent counts can both reconcile from stale balances. (`inventory/views.py:inventory_spot_check`)
- **Purchase posting:** The view is not POST-only and the service has no transaction or lock around movement creation, cash payment, and posted flag. A partial failure or concurrent/double request can leave stock and cash/document state inconsistent. (`purchases/views.py:purchase_post`; `purchases/services.py:PurchasePostingService.post_invoice`)
- **Constraint enforcement:** Movement model has no `CheckConstraint` requiring positive quantity, exactly one of `qty_in`/`qty_out`, or consistency between movement type and direction. (`inventory/models.py:InventoryMovement`)
- **Precision:** Stock quantities and costs use `DecimalField`; stock helpers normalize with `Decimal(str(qty))`. No float conversion was found in the inspected movement helpers. (`inventory/models.py:InventoryMovement`; `inventory/services.py:InventoryService`)
- **Deletion / immutability:** Product deletion is protected when movements refer to it, but movement records themselves have no model-level immutability or audit actor. Admin marks only `balance_after` readonly; it does not prevent edits/deletion. (`inventory/models.py:InventoryMovement`; `inventory/admin.py:InventoryMovementAdmin`)
- **Input/CSRF:** Spot-check form uses a decimal field with `min_value=0`; view is permission-decorated and changes data only on POST. It does not carry an explicit `require_POST`; Django project CSRF middleware is configured globally. Purchase post is also not explicitly POST-only. (`inventory/forms.py:InventorySpotCheckForm`; `inventory/views.py:inventory_spot_check`; `purchases/views.py:purchase_post`; `store_system/settings.py:MIDDLEWARE`)
- **Posted-document immutability:** Purchase invoice posting state is represented by `is_posted`, but no service-level atomic/locking guarantee or complete post-edit/reverse lifecycle was found. (`purchases/models.py:PurchaseInvoice`; `purchases/services.py:PurchasePostingService.post_invoice`)

## Part E — VOL2 readiness: deducting stock on sale

1. **Best hook:** `SalesPostingService.post_invoice` is the central transaction-wrapped posting hook. It already calls either the restaurant inventory consumer or `InventoryService.remove_stock`; restaurant order payment/settlement services ultimately create/post sales invoices. (`sales/services.py:SalesPostingService.post_invoice`; `restaurant/services.py:RestaurantInventoryService.consume_order`)
2. **Relationship:** `RestaurantMenuItem.product` is a one-to-one sellable product relation; `RecipeIngredient` maps a menu item to ingredient Product and quantity. A menu item's direct product is not used as the recipe itself. Missing pieces include unit conversion, yield/sub-recipe semantics, modifier consumption, stock-location selection, and a durable order-line-to-movement idempotency link. (`restaurant/models.py:RestaurantMenuItem`; `restaurant/models.py:RecipeIngredient`)
3. **POS risks:** Inventory failure currently blocks standard sale creation/posting; adding or changing deduction must define whether insufficient stock blocks payment, allows backorder, or records an exception. Also address transaction boundaries, bulk movement performance, retry/idempotency, returns/voids, order transfers, recipe changes after sale, and concurrent sales competing for the same ingredient. Existing code has product locks in sales and restaurant recipe consumption, but inventory helpers themselves do not lock. (`sales/services.py:SalesInvoiceService.create_invoice`; `sales/services.py:SalesPostingService.post_invoice`; `restaurant/services.py:RestaurantInventoryService.consume_order`; `inventory/services.py:InventoryService`)
4. **Effort:** **L (more than 1–2 weeks)** for a production-safe, multi-tenant, auditable rollout; primary drivers are sales policy, costing/unit conversion, reversal/retry semantics, and migration/UAT coverage.
5. **VOL1 design decisions to make now:** Decide whether POS stock checks are optional per tenant/product; treat movements as append-only; define actor/reference/idempotency fields; standardize quantity units and movement-direction constraints; keep recipe/product references stable; and decide cost valuation and stock-location semantics before relying on `balance_after`.

## Part F — UX and delivery quality

| Screen | URL / template | What it shows | Code-visible limitations |
|---|---|---|---|
| Movement list | `/inventory/` — `templates/inventory/list.html` | Movement rows with product and quantities. | Has an empty state, but no pagination; view orders by ID and does not select related product/category, so rendering product fields can cause N+1 queries. (`inventory/views.py:inventory_list`) |
| Reorder | `/inventory/reorder/` — `templates/inventory/reorder.html` | Products at/below minimum stock. | Has an empty state; no pagination; materializes/filter products and calls `stock_balance` per product, causing repeated movement queries. No purchase-order action. (`inventory/views.py:inventory_reorder`) |
| Spot check | `/inventory/spot-check/` — `templates/inventory/spot_check.html` | System balance and actual-count inputs for active products. | Has an empty state and validation messages; no pagination, approval, explicit reason field, or print/export view. (`inventory/views.py:inventory_spot_check`) |
| Cost adjustment history | `/reports/cost-adjustments/` — `templates/inventory/cost_adjustment_history.html` | Date/search filtered adjustments, quantity and value impacts. | Has empty state and print-related CSS hooks, but no pagination. Error/filter strings are hard-coded; no consistent translation markup was found. (`inventory/views.py:cost_adjustment_history`) |
| Inventory report | `/reports/inventory/` — `templates/finance/inventory_report.html` | Product quantities and optional cost totals. | Implemented in Finance, not Inventory; quantity is movement-derived and reported cost uses current purchase price, not a valuation engine. (`finance/views.py:inventory_report`) |

Templates use hard-coded English/Arabic strings in places and do not consistently use Django translation tags; the checked inventory templates contain no general translation markup, explicit RTL layout, or dedicated inventory print view. The four list-like pages have empty states; pagination was not found. (`templates/inventory/*.html`)

### Demo data

The current `core` demo seeder declares four demo products (not 95), creates them with minimum stock, then creates a demo purchase and posts it, producing purchase movements. It does not seed `RestaurantMenuItem` records in the inspected command. Therefore the audited seed path does create inventory balances for its four product records, but does not establish that a separate set of 95 menu items has corresponding stock products; that claim was **not verified** and no 95-item seed was found in the searched code. (`core/management/commands/seed_demo_data.py:DEMO_PRODUCTS`, `Command._create_products`, `Command._create_purchase`; `restaurant/`)

### Buyer confusion

The inventory list, reorder page, product stock status, and inventory report can imply that stock changes with restaurant sales, while menu items with `tracks_inventory=False` do not consume stock. Conversely, standard product sales do require stock. The distinction is driven by product/restaurant-menu-item path, not an obvious inventory feature setting. (`products/models.py:Product.stock_balance`; `sales/services.py:SalesInvoiceService.create_invoice`; `restaurant/models.py:RestaurantMenuItem`; `restaurant/services.py:RestaurantInventoryService.consume_order`)

## Risks ranked

| Rank | Risk | Who is hurt | Suggested fix size |
|---|---|---|---|
| **High** | Inventory cannot be safely disabled; standard POS sales require stock. | Especially restaurants that do not want inventory; their standard sales are blocked without movements. | **L** |
| **High** | Purchase posting is non-atomic and exposed without POST-only enforcement. | Any restaurant using purchase posting; can cause duplicate/partial financial and stock effects. | **M** |
| **High** | Stock helper race conditions and spot-count concurrency can corrupt derived balance snapshots. | Inventory users and any standard POS sale relying on stock checks. | **M** |
| **High** | Movement rows are editable/deletable and lack actor/audit immutability. | Inventory customers needing auditability; indirectly POS reconciliation. | **M** |
| **Medium** | No explicit movement direction/quantity constraints; service helpers do not reject zero/negative quantities. | Inventory users; incorrect direct/service calls can create invalid movements. | **S–M** |
| **Medium** | Inventory report cost is current product purchase price multiplied by balance, not a defined valuation method. | Inventory users making valuation/food-cost decisions. | **M–L** |
| **Medium** | No supplier payable lifecycle; posting purchase creates cash payment. | Restaurants expecting supplier-credit accounting. | **L** |
| **Medium** | Spot check lacks approval, reason requirement, and finance posting/reversal workflow. | Inventory controllers and auditors. | **M** |
| **Medium** | Reorder is only a list; no warehouse, transfer, lot/expiry, or robust purchase lifecycle. | Multi-location/perishable-stock operations. | **L** |
| **Low** | No pagination and likely per-row queries on movement/reorder screens. | Large inventories and lower-powered devices. | **S–M** |

## Findings that contradict the audit brief's assumptions

- The brief says Inventory is not linked to POS sales. In code, standard product sales read movement-derived stock, reject zero/insufficient balance, and post outbound movements. (`sales/services.py:SalesInvoiceService.create_invoice`, `sales/services.py:SalesPostingService.post_invoice`)
- Restaurant menu items have a separate `tracks_inventory` switch. Untracked menu items can be sold without recipe movement; tracked ones consume recipe ingredients. (`restaurant/models.py:RestaurantMenuItem`, `restaurant/services.py:RestaurantInventoryService.consume_order`)
- The demo command inspected defines four products and posts one demo purchase; it is not evidence for 95 demo menu items. (`core/management/commands/seed_demo_data.py:DEMO_PRODUCTS`, `Command._create_purchase`)
- No module-level enable/disable switch was found; hiding permissions does not remove POS dependencies or database models. (`store_system/settings.py:INSTALLED_APPS`; `accounts/authorities.py`; `sales/services.py`; `products/models.py`)

## Decisions the owner must make

1. **Should inventory be truly optional for each restaurant?**
   - A. Keep current hard coupling for standard product POS sales.
   - B. Add tenant-level feature configuration and bypass stock checks/movements when disabled.
   - C. Limit POS sale types to explicit stock-managed products and separately mark service/non-stock items.
   - **Recommendation:** B plus explicit per-product stock tracking, with a data migration/rollout plan; permission hiding alone is insufficient.
2. **What is the stock decrement policy?**
   - A. Block sale when stock is insufficient.
   - B. Allow sale and record negative stock.
   - C. Configure policy per tenant/item, with auditable override.
   - **Recommendation:** C, defaulting to block only when stock tracking is enabled.
3. **What cost method is required for release?**
   - A. Current purchase price snapshot.
   - B. Weighted average.
   - C. FIFO/lot costing.
   - **Recommendation:** Choose and document the intended method before presenting stock value as accounting-grade.
4. **What supplier lifecycle is in scope?**
   - A. Cash-only purchases.
   - B. Supplier payables and payments in Finance.
   - C. Defer supplier balances explicitly from Inventory.
   - **Recommendation:** B if the module is sold as inventory/procurement for restaurants that buy on credit.
5. **What audit and warehouse controls are required?**
   - A. Single branch ledger with no approval.
   - B. Immutable, actor-attributed movements and approved counts.
   - C. Add multiple locations, transfers, and lot/expiry support.
   - **Recommendation:** B for VOL1; decide whether perishables/multiple stores make C a release blocker.

## Facts I could not verify

- Whether the live 8600 database contains demo items, current stock rows, or role-specific inventory grants; the development database was intentionally not queried.
- Whether a production-facing deployment has an out-of-repository feature switch or navigation configuration; only repository settings/models were examined.
- Whether the owner’s referenced “95 demo menu items” are created by an external import, fixture, or database seed outside this repository path.
- Exact browser-rendered sidebar visibility, translations/RTL behavior under each locale, and actual inventory page performance with production-sized data.
- Whether purchase tax, invoice reversal, supplier payment, or export behavior is supplied by an external integration not present in the inspected Django code.
- Whether unlisted/manual stock movements are created through operational admin procedures or external scripts.
