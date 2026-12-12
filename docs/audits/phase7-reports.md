# Phase 7 — Inventory Reports, Valuation, and Alerts

**Status:** Implemented and verified on the isolated test database. No Phase 7 migration is required. Stop here for review; Phase 8 has not started.

## Pre-work — core/0018 negative-stock setting

`core/0018_alter_systemsetting_inventory_block_negative_stock.py` left `inventory_block_negative_stock=True` with deprecation help text. The setting is not consulted by stock-out services: negative-stock blocking is unconditional in `InventoryService.remove_stock`. The field remains switchable in data/admin compatibility only and should be removed before Phase 8 cleanup, not in this report-only phase.

## Legacy costing closure

- `reports/services.stock_balance_summary()` now uses `InventoryValuation.average_cost` for each branch/product. `Product.purchase_price` is no longer used for inventory valuation.
- The finance inventory report now renders unit/total cost from the stock-balance WAC result.
- Missing valuation renders `Not available / غير متاح`; it never substitutes `purchase_price`.
- Restaurant void COGS uses `WASTE` movement snapshots rather than `purchase_price`.
- Sales margin-pricing paths remain allowed to use `purchase_price`; they are pricing validation paths, not inventory COGS.

## Movement report

The inventory movement list supports:

- inclusive date range
- product
- movement type
- source reference
- branch scope

Rows show unit cost, total cost, and source document category where a Phase 2–6 relational link exists. Uncosted legacy rows show “Not available.”

## Profitability and reconciliation

Profitability report values use sale movement `total_cost`, subtract restocked return movement cost, and present waste `total_cost` separately. Items without sale/return snapshot coverage are excluded from blended totals and listed under incomplete data.

Reconciliation fields report sale COGS, restock reduction, waste value, and inventory value from the same movement/WAC inputs.

## Reorder alerts

Low stock means `balance < minimum_stock`; equality is not low. Suggested quantity is:

`max((minimum_stock × 2) - balance, 0)`

This formula proposes enough stock to reach twice the reorder point.

## Dashboard

The dashboard shows active raw-material SKU count and low-stock count for authorized branches. Inventory value uses branch balance × WAC and is visible only with `inventory.view_costs`. If any component lacks valuation, the value card renders unavailable rather than an estimate.

## Cost permission behavior

Report structure remains visible without `inventory.view_costs`. Cost columns and value cards are marked unavailable instead of showing purchase-price values.

## Verification

| Check | Result |
|---|---|
| Phase 7 tests | Report and unavailable-cost tests pass |
| Affected suites (`inventory reports finance restaurant sales purchases products accounts`) | 563 run; 9 report setup errors and 2 report-page assertion failures |
| Full Django suite | **599 run; 9 errors, 3 failures** |
| `manage.py check` | Pass |
| `makemigrations --check --dry-run` | Pass |
| `compilemessages -l ar` | Pass |

The full suite is unchanged at exactly the 12-failure baseline: 9 report setup errors, 2 report-page assertions, and 1 language guard.

No migration is required for Phase 7 unless additive report state is added later.

## Stop gate

Phase 8 (acceptance, cleanup, migration application, and deployment) has not started.
