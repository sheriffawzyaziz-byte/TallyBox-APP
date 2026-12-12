# Phase 5 — Stocktake Sessions and Accountant Variance Approval

**Status:** Implemented and verified on the isolated test database. Phase 5 migrations remain unapplied to port 8600. Stop here for review; Phase 6 has not started.

## Existing behavior replaced

The old inventory spot-check view posted `ADJUSTMENT` movements directly when submitted. It is now rerouted to the stocktake session flow. The old view must not be used to create direct balance adjustments.

## Added behavior

- `StocktakeSession` records branch, creator, status, notes, timestamps, approver, and approval reason.
- `StocktakeItem` records a branch-ledger expected quantity snapshot, optional counted quantity, computed variance, item status, and posted movement link.
- Session creation rejects raw menu products and captures expected quantities from ledger movements, never `current_stock`.
- Counting updates only session items. Zero counts and uncounted items create no inventory movements or valuation changes.
- Every non-zero variance requires a counted session and an active accountant role with `inventory.approve_stocktake`.
- Approval posts one `ADJUSTMENT` per non-zero item through the locked stock-in/stock-out services.
- Positive adjustments use the branch WAC; negative adjustments use the shared negative-stock guard.
- Posted and closed sessions cannot be re-approved or changed through the stocktake service.

## Decisions

- Duplicate open/counting sessions: a branch may have only one open or counted session. A new session is rejected until the existing session is closed or posted.
- Stale sessions: sessions older than 24 hours cannot be approved. The stale session can be closed, and a fresh session can then be created.
- Stale threshold is implemented as `STOCKTAKE_MAX_AGE = 24 hours`.
- Old direct spot-check path: rerouted to `/inventory/stocktakes/` and can no longer post movements.

## Permission wiring

The new authority `inventory.approve_stocktake` is present in the inventory authority groups. Accounts migration `0016` creates it and assigns it to roles with code `accountant`.

## Migrations

Unapplied migrations:

- `inventory/migrations/0018_stocktakeitem_inventorymovement_stocktake_item_and_more.py`
- `accounts/migrations/0016_inventory_approve_stocktake_permission.py`

No migration was applied to port 8600.

## Screens

- Session list
- Session creation
- Count entry
- Session detail and immutable audit state
- Accountant approve/red action and close action

The screens use the existing base theme, 44px touch targets, neutral counting actions, destructive/red approval, raw-material-only session items, and translated English/Arabic labels.

## Verification

| Check | Result |
|---|---|
| Phase 5 tests | 8 passed |
| Inventory tests and Phase 5 together | 30 passed |
| Affected suites (`inventory accounts restaurant sales purchases products`) | 410 passed |
| Full Django suite | 585 run; 9 errors, 3 failures |
| `manage.py check` | Passed |
| `makemigrations --check --dry-run` | Passed |
| `compilemessages -l ar` | Passed |

The full-suite result is unchanged from the 12-failure baseline:

- 9 report setup errors
- 2 report-page assertion failures
- 1 language-guard failure

No Phase 5 failure is counted in the full-suite change.

## Legacy `purchase_price`

Phase 5 adjustments are costed from `InventoryValuation.average_cost`, not `Product.purchase_price`. Legacy purchase-price reporting uses remain outside this phase and are unchanged.

No live database, Docker volume, deployment, or port-8600 transaction was performed.

## Stop gate

Phase 6 (inter-branch transfers) has not started.
