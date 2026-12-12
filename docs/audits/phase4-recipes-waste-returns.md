# Phase 4 — Recipes, Operational Waste, and Returns

**Status:** Implemented in source and verified on the isolated test database. Phase 4 migrations remain unapplied to port 8600. Stop here for review; Phase 5 has not started.

## Already existed

- Restaurant recipe consumption at invoice posting.
- Prepared-item void waste with a `WASTE` movement and `WasteLog`.
- Restaurant restock and discard dispositions.
- Direct and restaurant return workflows.
- Historical sale-cost snapshots and negative-stock enforcement from Phase 3.

## Added in Phase 4

- General operational waste service at `inventory.waste.WasteRecordingService`.
- Waste records now store constrained reasons, branch, raw-material product, quantity, unit cost, total cost, actor, timestamp, optional source void, and linked movement.
- Waste uses the existing branch WAC snapshot and does not re-average the branch WAC.
- Prepared-item void waste is routed through the same waste service. Repeated void processing returns the existing void waste record rather than creating a duplicate.
- Sales return lines now require an explicit `restock` or `discard` disposition.
- Restocked sales return movements use the original sale snapshot. Missing sale snapshot is recorded on the return line as cost-source incomplete and no current WAC or purchase-price value is substituted.
- Restaurant restock returns are also costed from recipe ingredient sale movements. Missing ingredient snapshots mark the return line incomplete and cost unavailable.
- Restaurant discard/waste remains audit-only for inventory: it creates no restocking movement and no second ingredient deduction.
- Screens use the existing cards/theme; waste primary action is visually destructive, and raw-material dropdowns exclude menu products.

## Costing decisions

### Waste does not change WAC

`WasteRecordingService.record()` locks the product and calls `InventoryService.remove_stock()` for the branch WAC snapshot. It writes quantity and value on `WasteLog`, but does not update `InventoryValuation.average_cost`. Waste is not aggregated into sales COGS.

### Return uses the original sale snapshot

Sales and restaurant restock return movements look up `SALE` movement snapshots for the original invoice and product/ingredient. Restock cost is recorded on the return line and movement. When no snapshot exists, `cost_source_incomplete=True` and snapshot fields remain null; the report must mark cost unavailable rather than infer a replacement cost.

## Negative-stock enforcement

The shared stock-out path is used for operational waste and prepared-item void waste. It locks the product, calculates the branch balance, blocks any quantity above available stock, and returns a translated message naming the product and available quantity.

## Models and migrations

New/unapplied migrations:

- `inventory/migrations/0017_wastelog_total_cost_wastelog_unit_cost_and_more.py`
- `sales/migrations/0021_salesreturnitem_cost_source_incomplete_and_more.py`
- `restaurant/migrations/0042_orderreturnitem_cost_source_incomplete_and_more.py`

No migration was applied to port 8600.

## Screen review

- `/inventory/waste/` matches the existing inventory card/form theme.
- Primary waste action uses the red destructive style; navigation uses an outline secondary style.
- Minimum touch height is 44px.
- English and Arabic labels compile and render.
- Product dropdown is restricted to active raw-material products.
- Sales return screen requires Restock or Discard per selected line.
- Restaurant return screen has explicit return-to-stock or waste/discard selection and no silent form default.

## Verification

| Check | Result |
|---|---|
| Phase 4 tests | Core waste/sales/restaurant tests pass |
| Focused suites (`inventory sales restaurant purchases products`) | **367 passed** |
| Full Django suite | **577 run; 9 errors, 3 failures** |
| `manage.py check` | Passed |
| `makemigrations --check --dry-run` | Passed |
| `compilemessages -l ar` | Passed |

The full-suite result has the same 12 pre-existing failures identified before Phase 4:

- **9 report setup errors:** fixtures attach inventory ingredients to restaurant menu items.
- **2 report-page assertion failures:** `test_duplicate_report_screens_are_removed_and_primary_screens_remain` and `test_print_header_shows_branding_scope_filters_and_generation_user`.
- **1 language-guard failure:** `test_ui_source_has_no_arabic_characters_or_digits`.

No new full-suite failure was introduced in Phase 4.

## Legacy `purchase_price` uses

The following legacy uses remain outside this phase and must be closed in the planned later valuation/report phases:

- [reports/services.py](/home/sherif/store-system-clean/reports/services.py): stock-balance and void/valuation display values still read `Product.purchase_price`.
- [sales/services.py](/home/sherif/store-system-clean/sales/services.py) and [sales/views.py](/home/sherif/store-system-clean/sales/views.py): profit-margin validation uses `purchase_price`; this is a margin-pricing mechanism, not the inventory COGS source.
- [restaurant/services.py](/home/sherif/store-system-clean/restaurant/services.py): menu/report cost calculations have legacy `purchase_price` uses. Close these with historical snapshots in the reporting/cost phase.

No live database, Docker volume, migration, deployment, or port-8600 transaction was performed.

## Stop gate

Phase 5 (stocktake sessions and accountant variance approval) has not started.
