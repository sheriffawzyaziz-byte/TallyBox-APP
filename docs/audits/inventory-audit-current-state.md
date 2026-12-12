# Inventory Epic — Phase 1 Current-State Audit

**Audit date:** 2026-11-25  
**Scope:** Read-only audit of the current workspace source for the inventory epic.  
**Runtime scope:** No container, database, or live user data was accessed. 8600 was not changed; 8610 was not accessed.  
**Changes:** This report only. No application code, models, migrations, tests, or runtime data were changed. Tests were not run.

## Executive summary

The application has a usable inventory movement ledger and implements purchase stock-in, retail sales stock-out, recipe consumption when a restaurant order is posted, return/restock flows, partial spot checks, reorder views, and inventory reports.

The flow is not yet a closed-loop, cost-accounted inventory model:

- Purchase and sale movements do not preserve a transaction-time weighted average cost (WAC). Existing stock valuation and sales cost calculations use the product's current `purchase_price`.
- Voids of prepared items are recorded as waste, but voided order items are excluded from recipe consumption at posting. Their ingredient quantities therefore produce no stock-out movement.
- Recipe quantities allow four decimal places, while inventory movement quantities allow two.
- Spot checks write adjustment movements directly; there is no stocktake session, expected/count snapshot, variance approval, or stocktake audit workflow.
- There is no `WasteLog`, `InventoryTransfer`, WAC field/service, or WAC-based COGS/valuation report in the current source.
- Reorder and stock-balance reports exist, but the restaurant dashboard has no inventory KPI cards or low-stock badge. The generic movement list does not provide the requested date/product/type filters.

This is a source review of a dirty working tree on branch `reports-vol1`, not a verification of the deployed 8600 image or its database. The source branch and local changes should be resolved before Phase 2, which requires an isolated `inventory-epic` branch.

## Current schema and relationships

| Model | Current role and relevant fields |
|---|---|
| `Product` | Company-scoped product with `stock_unit`, `purchase_price`, and legacy `current_stock`. `stock_balance` is calculated as the sum of ledger `qty_in` minus `qty_out`; `current_stock` is not read by the stock-balance property. See [products/models.py](../../products/models.py#L77), [stock_unit](../../products/models.py#L97), [current_stock](../../products/models.py#L134), and [stock_balance](../../products/models.py#L172). |
| `InventoryMovement` | Branch-scoped ledger row linked to a product, with movement type, reference string, timestamp, `qty_in`, `qty_out`, `balance_after`, optional `unit_cost`, notes, and optional actor. Types are PURCHASE, SALE, RETURN, ADJUSTMENT, OPENING. Database checks prohibit negative in/out values and simultaneous nonzero in/out values, but allow both values to be zero. See [inventory/models.py](../../inventory/models.py#L10). |
| `PurchaseInvoice` / `PurchaseItem` | Branch-scoped invoice and product lines; lines store quantity, unit price, and total. Posting is represented by `is_posted`. See [purchases/models.py](../../purchases/models.py#L8). |
| `SalesInvoice` / `SalesItem` / `SalesReturn` | Branch-scoped sales documents and item lines. Retail sales returns retain the source invoice/item and returned quantity. See [sales/models.py](../../sales/models.py#L21). |
| `RestaurantMenuItem` / `RecipeIngredient` | Menu item is linked one-to-one to a product and can opt into inventory tracking. Recipe lines link that menu item to an ingredient product and a positive quantity with four decimal places. Recipe quantity has no separate unit field; it relies on the ingredient product's stock unit. See [restaurant/models.py](../../restaurant/models.py#L196) and [RecipeIngredient](../../restaurant/models.py#L397). |
| `RestaurantOrderItemVoid` | Retained, branch-scoped void record with quantity, reason, kitchen state, actor/approver, and `is_waste`. It is an operational void record, not an ingredient-level waste movement. See [restaurant/models.py](../../restaurant/models.py#L867). |
| `OrderReturn` / `OrderReturnItem` | Retained restaurant return document and lines; each line has STOCK/WASTE disposition and `restock`/`waste` flags. See [OrderReturn](../../restaurant/models.py#L1456) and [OrderReturnItem](../../restaurant/models.py#L1560). |

`InventoryMovement.unit_cost` is nullable. The regular stock service does not accept or set it; the purchase posting call also supplies no cost. The spot-check view is the production path found setting `unit_cost`, using the product's current `purchase_price`. See [inventory/services.py](../../inventory/services.py#L39), [purchases/services.py](../../purchases/services.py#L13), and [inventory/views.py](../../inventory/views.py#L146).

## Inventory flow verification

| Flow / requirement | Status | Evidence and finding |
|---|---|---|
| Purchase → stock-in | **EXISTS, cost incomplete** | `PurchasePostingService` locks the invoice, adds a PURCHASE movement for each line, posts the cash payment, and marks the invoice posted inside an atomic transaction. It does not record the item's purchase unit cost on the movement or update a weighted average. [purchases/services.py](../../purchases/services.py#L13) |
| Retail sale → stock-out | **EXISTS** | The sales view checks available stock before posting; `SalesPostingService` requires a paid, non-cancelled invoice and open till, then records SALE movements through `InventoryService.remove_stock`. [sales/views.py](../../sales/views.py#L315) and [sales/services.py](../../sales/services.py#L352) |
| Restaurant sale → recipe consumption | **EXISTS, with waste gap** | When inventory is enabled, posting aggregates recipe requirements, locks ingredient products, checks the negative-stock setting, and records SALE movements. Only non-voided order items are consumed. [restaurant/services.py](../../restaurant/services.py#L4151) |
| Void of prepared item → stock/waste | **BROKEN for stock accounting** | Voids capture `is_waste` for items already preparing, ready, or served and write an audit event. The order item is then excluded from `consume_order`; no ingredient-level waste record or movement is created. This leaves consumed ingredients unreflected in stock. [restaurant/services.py](../../restaurant/services.py#L3107), [restaurant/services.py](../../restaurant/services.py#L3219), and [restaurant/services.py](../../restaurant/services.py#L4151) |
| Retail return → restock | **EXISTS; disposition not configurable** | `SalesReturnService` validates remaining quantities and records a RETURN movement for the sold product. It has no `restock`/waste disposition. [sales/services.py](../../sales/services.py#L440) |
| Restaurant return → restock/waste | **EXISTS** | Return lines record STOCK or WASTE. A STOCK return for an inventory-tracked menu item calculates ingredient quantities from its recipe and creates RETURN movements; WASTE does not restock. [restaurant/services.py](../../restaurant/services.py#L745), [restaurant/services.py](../../restaurant/services.py#L1185), and [restaurant/models.py](../../restaurant/models.py#L1560) |
| Spot check / partial count | **PARTIAL** | Per-product count fields are optional, so a subset can be counted. On submit, the view locks products, recomputes balances, and writes ADJUSTMENT movements with before/count/difference notes and actor. There is no `StocktakeSession`, saved expected-vs-counted record, variance threshold, approval, or stocktake-level audit event. [inventory/forms.py](../../inventory/forms.py#L4) and [inventory/views.py](../../inventory/views.py#L86) |
| Branch and unit correctness | **PARTIAL / context-dependent** | Products are company-scoped while movements are branch-scoped. The stock property and movement service use the default manager, whose filtering depends on the active-branch context; the stock service has no explicit branch parameter. Recipe quantities have four decimals, but movement quantities have two, and there is no unit conversion field/flow. [tenancy/models.py](../../tenancy/models.py#L12), [tenancy/models.py](../../tenancy/models.py#L160), [products/models.py](../../products/models.py#L97), [restaurant/models.py](../../restaurant/models.py#L397), and [inventory/models.py](../../inventory/models.py#L44) |
| WAC and historical COGS | **MISSING** | No WAC field/calculation was found. Sales reports calculate cost from the product's current `purchase_price`; inventory valuation similarly multiplies current quantity by current `purchase_price`. Thus a later price edit can change the apparent cost of prior sales and stock. [reports/services.py](../../reports/services.py#L1224) and [reports/services.py](../../reports/services.py#L2224) |
| Inventory valuation | **PARTIAL** | An inventory report exists and can display quantity, current purchase price, and extended cost. It is not a WAC-based valuation report or a valuation snapshot. [finance/views.py](../../finance/views.py#L1804) |
| Reorder alerts | **PARTIAL** | Reorder and low-stock pages/reports exist. No dashboard badge count was found. [inventory/views.py](../../inventory/views.py#L50), [reports/views.py](../../reports/views.py#L517), and [templates/restaurant/dashboard.html](../../templates/restaurant/dashboard.html#L75) |
| Inventory movement report | **PARTIAL** | The inventory page lists movements with category filtering; it does not offer date, product, or movement-type filters. Cost Adjustment History has date and item/reference search, but only for ADJUSTMENT movements. [inventory/views.py](../../inventory/views.py#L25) and [inventory/views.py](../../inventory/views.py#L204) |
| Cost/profit report | **PARTIAL** | Existing sales reporting estimates cost using current `purchase_price`; a dedicated product-level report based on historical WAC was not found. [reports/services.py](../../reports/services.py#L470), [reports/services.py](../../reports/services.py#L733), and [reports/services.py](../../reports/services.py#L1224) |
| Branch transfers | **MISSING** | No `InventoryTransfer` model/service or transfer movement flow was found. The movement type choices have no transfer type. [inventory/models.py](../../inventory/models.py#L10) |
| Dashboard inventory KPIs | **MISSING** | The dashboard view/template includes sales, order, void, till, and table metrics, but no inventory value, SKU count, or low-stock count. [restaurant/views.py](../../restaurant/views.py#L1324) and [templates/restaurant/dashboard.html](../../templates/restaurant/dashboard.html#L75) |

## Existing test coverage observed

The source contains focused tests for purchase posting/idempotency/rollback, retail returns, recipe deduction at invoice posting, restaurant return stock/waste disposition, partial stock checks, movement creation, negative stock behavior, and concurrent stock additions:

- [purchases/tests.py](../../purchases/tests.py#L214)
- [sales/tests.py](../../sales/tests.py#L334)
- [restaurant/tests.py](../../restaurant/tests.py#L5533)
- [restaurant/tests.py](../../restaurant/tests.py#L8715)
- [inventory/tests.py](../../inventory/tests.py#L143) and [inventory/tests.py](../../inventory/tests.py#L537)

No tests named or found for WAC updates, time-of-sale COGS, inventory transfers, stocktake approval/session lifecycle, or waste movements for prepared voids. Existing restaurant void tests verify `is_waste` metadata, not ingredient stock movement. No tests were run in this audit.

## Risk matrix

| Risk | Severity | Basis / impact |
|---|---|---|
| Historical cost and valuation drift | **High — financial** | No WAC is maintained; reports use current `purchase_price`. Gross margin, COGS, and inventory value can change retroactively after a product price edit. |
| Prepared waste not deducted | **High — operational/data integrity** | A void marked waste is excluded from recipe consumption and has no corresponding ingredient stock-out. Stock and reorder quantities can be overstated. |
| Recipe precision loss | **Medium — data integrity** | Recipe lines allow 4 decimal places but movement quantities allow 2. Small quantities can be rounded or lost when persisted; this needs a focused database-backed test before changing precision. |
| Branch-dependent balance resolution | **Medium — data integrity** | Product balances are derived through branch-scoped movements but rely on ambient active-branch context. Background/admin/service calls without that context may aggregate across branches or fail to assign a branch when multiple branches exist. |
| Unapproved physical adjustments | **Medium — operational/audit** | Spot check posts adjustments directly without a stocktake document, threshold, or manager approval; there is no persisted expected/count snapshot. |
| Negative restaurant stock | **Medium — operational/financial** | `inventory_block_negative_stock` defaults to false; restaurant recipe consumption therefore permits negative stock unless configured otherwise. See [core/models.py](../../core/models.py#L151) and [restaurant/services.py](../../restaurant/services.py#L4151). |

## Proposed change list for later phases

No implementation is authorized by this Phase 1 report. Subject to review and the required isolated branch:

1. **Phase 2 — consumption and waste:** add failing tests first for recipe stock deduction, prepared-item void waste, duplicate prevention, correct branch/unit, and return restock/no-restock. Add an ingredient-level waste record and movement path that accounts for voided prepared quantities without consuming them twice at invoice posting.
2. **Phase 3 — stocktake and transfers:** add a stocktake session with branch, actor, status, expected/count values, variance, and approval audit. Add transfer lifecycle and paired source/destination movements. The variance threshold and transfer dispatch/receipt semantics need a product decision before implementation.
3. **Phase 4 — WAC and COGS:** define migration-safe opening cost, purchase-cost updates, negative-stock behavior, return costing, and historical sale-cost snapshots before adding WAC and replacing current-price report estimates.
4. **Phase 5 — reporting and alerts:** extend stock-balance valuation to WAC, add movement filters and product-level cost/profit views, and add permission-aware dashboard inventory KPIs and low-stock count.
5. Before Phase 2, establish the required `inventory-epic` branch without discarding or silently carrying the existing `reports-vol1` working-tree changes. Keep any deployment scope limited to 8600, as requested.

## Open decisions for later phases

- What variance threshold and manager authority should govern stocktake approval?
- Should a transfer reduce source stock at dispatch or only when the receiving branch accepts it?
- How should WAC behave during negative stock, opening balances, and stock returns?
- Should purchase and recipe quantities remain implicitly expressed in each product's base `stock_unit`, or should purchase/recipe conversion units be represented explicitly?
