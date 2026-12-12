# Phase 3 — Movement Ledger, WAC, and Historical Cost Snapshots

**Status:** Implemented and verified for the inventory paths present in the repository. No transfer-dispatch path exists yet, so transfer integration remains for its planned phase. Migrations remain unapplied to port 8600. Stop here for user review; Phase 4 has not started.

## What Phase 2 already provided

- Optional purchase orders and mandatory actual receiving documents, with multi-item support.
- One source-linked `PURCHASE` movement per posted receipt line.
- Weighted-average cost maintained per product and branch during receipt posting.
- Duplicate receipt posting protection.

## Phase 3 changes

- Inventory movements store a six-decimal unit-cost snapshot and a nullable six-decimal total-cost snapshot (`numeric(22,6)` and `numeric(38,6)`). Existing movements are not assigned guessed costs.
- Sale posting snapshots each stock-out at the branch valuation in effect at posting time. Sales-report COGS now comes from those movement snapshots, including product-specific aggregation for filtered reports; later changes to `Product.purchase_price` do not rewrite sale cost.
- Added approved opening-balance documents and items. Approval records the quantity and documented unit cost, initializes branch valuation, and creates a linked `OPENING` movement. The service rejects missing costs and products with prior branch movements or valuation.
- Stock-out checks run transactionally after locking the product row. Retail posting, recipe consumption, prepared-item waste, and physical adjustments use the shared inventory service. Rejections name the product and available quantity; English and Arabic translations are included.
- Reads can explicitly query another branch in the same company; stock-changing operations still validate the active branch. Tests cover balance and WAC separation across branches.
- Recipe quantities remain four decimals; stock movement quantities are six decimals. A database-backed recipe test verifies `0.1234 × 1.23 = 0.151782`, with a `0.379455` historical cost snapshot.
- `Product.current_stock` is non-editable and marked deprecated. A source search found no code writers; the movement ledger remains authoritative.

### Negative-stock enforcement coverage

The shared locked service is exercised for SALE, WASTE, TRANSFER_OUT, and ADJUSTMENT stock-outs. The production paths currently present in the repository are retail sale, recipe consumption, prepared-item waste, and physical adjustment. **There is no transfer-dispatch model or endpoint yet**, so no live transfer path exists to wire; when Phase 6 adds it, dispatch must call `InventoryService.remove_stock` with the source branch.

### Opening and legacy cost notes

- No live database or historical movement was backfilled. A legacy movement without cost remains uncosted, and report cost coverage indicates missing snapshots rather than estimating from current prices.
- The new opening-balance workflow is the application path for establishing opening inventory. Existing historical movements remain intact.
- The inventory valuation report and non-COGS void display still contain separate `purchase_price` uses; they are not used by sales-summary COGS and remain for their relevant reporting phase.

## Migrations

Generated but **not applied to 8600**:

- `core/migrations/0018_alter_systemsetting_inventory_block_negative_stock.py`
- `products/migrations/0016_alter_product_current_stock.py`
- `inventory/migrations/0016_inventorymovement_total_cost_openingbalancedocument_and_more.py`

No deploy, live transaction, migration, or database-volume change was performed.

## Screen review

The opening-balance screen uses the existing base theme and card/form patterns. Its blue primary action is distinct from the outline history-navigation action, with a 44px minimum touch height. English and Arabic labels were verified in rendered responses; Arabic translations compile.

## Verification

All commands ran in the isolated `restaurant-clean` test environment; no tests or transactions used live port 8600.

| Check | Result |
|---|---|
| Phase 3 tests (`inventory.tests_phase3` and `sales.tests_phase3`) | **13 passed** |
| Focused suites (`purchases inventory sales restaurant products`) | **358 passed** |
| Full Django suite | **568 run; 9 errors, 3 failures** |
| `manage.py check` | Passed |
| `makemigrations --check --dry-run` | Passed — no model drift |
| `compilemessages -l ar` | Passed — already compiled and up to date |

The full-suite result has the same 12 pre-existing failures identified before this phase:

- **9 report setup errors:** report fixtures attempt to attach inventory ingredients to restaurant menu items.
- **2 report-page assertion failures:** `test_duplicate_report_screens_are_removed_and_primary_screens_remain` and `test_print_header_shows_branding_scope_filters_and_generation_user`.
- **1 language-guard failure:** `test_ui_source_has_no_arabic_characters_or_digits`.

No Phase 3 focused-test failure remains. No unrelated report or language-guard issue was changed.

## Stop gate

Phase 4 (recipes, operational waste, and returns) has not begun. Review this report and explicitly approve before proceeding.
