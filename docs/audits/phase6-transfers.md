# Phase 6 — Inter-Branch Inventory Transfers

**Status:** Implemented and verified on the isolated test database. Phase 6 migrations remain unapplied to port 8600. Stop here for review; Phase 7 has not started.

## What Phase 6 added

- `InventoryTransfer` document with source/destination branches, status, actors, timestamps, notes, and immutable terminal states.
- `InventoryTransferItem` line with raw-material product, six-decimal quantity, status, dispatch/receipt movements, and actors/timestamps.
- `InventoryTransferAudit` records created, dispatched, received, and cancelled state transitions with actor and timestamp.
- `TRANSFER_OUT` and `TRANSFER_IN` movement types and relational `transfer_item` source links.
- Transfer list, create, and detail screens following the existing theme.

## Dispatch and receipt state machine

1. Create: line status `DRAFT`.
2. Dispatch: source branch, source raw material, and DRAFT state are locked and validated.
3. Dispatch calls `InventoryService.remove_stock` with the source branch explicitly. Negative stock blocks dispatch and leaves the line DRAFT.
4. Dispatch creates exactly one `TRANSFER_OUT` with source-WAC unit cost and 38,6 total cost.
5. Receipt: only DISPATCHED lines can be received on the destination branch.
6. Receipt posts exactly one `TRANSFER_IN`. Repeating receipt returns the existing received line and creates no movement.
7. Receipt updates destination WAC:
   `(existing_quantity × existing_WAC + incoming_quantity × dispatch_unit_cost) / (existing_quantity + incoming_quantity)`.
   An empty destination starts at the dispatch unit cost.
8. Cancel: only DRAFT lines can be cancelled. DISPATCHED lines cannot be recalled; in-flight quantity remains committed.

## In-flight stock

Dispatch removes quantity from source available balance. Receipt is separate and destination balance does not increase until receipt. Dispatched/received status remains visible on the transfer while the quantity is not double-counted on either branch.

## Scope and branch isolation

Transfer source and destination must differ and belong to the same company. Products must be active raw materials. The line and movement are validated against source for `TRANSFER_OUT` and destination for `TRANSFER_IN`. Tests cover branch isolation and six-decimal quantities.

## Migrations

Unapplied migrations:

- `inventory/migrations/0019_alter_inventorymovement_movement_type_and_more.py`
- `inventory/migrations/0020_remove_inventorytransferaudit_branch_and_more.py`

No migration was applied to port 8600.

## Screen review

- Transfer list, create, and detail use the existing card/table theme.
- Dispatch and receipt actions use primary 44px controls; cancellation uses no standalone destructive action in the UI yet and remains a documented service rule.
- Status badges distinguish DRAFT, DISPATCHED, RECEIVED, and CANCELLED.
- Receipt controls appear only for the destination branch context.
- Dispatch controls appear only for the source branch context.
- Product selection excludes menu items and inactive/non-stock products.
- English and Arabic labels compile and render.

## Verification

| Check | Result |
|---|---|
| Phase 6 tests | 7 passed |
| Phase 6 plus inventory tests | 29 passed |
| Affected suites (`inventory purchases sales restaurant products accounts`) | 417 passed |
| Full Django suite | 592 run; 9 errors, 3 failures |
| `manage.py check` | Passed |
| `makemigrations --check --dry-run` | Passed |
| `compilemessages -l ar` | Passed |

The full-suite result is the unchanged 12-failure baseline:

- 9 report setup errors
- 2 report-page assertion failures
- 1 language-guard failure

No Phase 6 regression or additional full-suite failure was introduced.

Dispatch wiring is confirmed: `InventoryTransferService.dispatch()` calls `InventoryService.remove_stock()` with `branch=transfer.source_branch` and `movement_type="TRANSFER_OUT"`.

## Legacy `purchase_price`

Phase 6 transfer cost is sourced only from source-branch WAC. Existing legacy purchase-price uses in reporting, margin validation, and valuation displays remain outside this phase.

No live database, Docker volume, deployment, or port-8600 transaction was performed.

## Stop gate

Phase 7 (reports, valuation dashboards, and reorder alerts) has not started.
