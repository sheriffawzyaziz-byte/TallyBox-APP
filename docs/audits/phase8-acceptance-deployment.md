# Phase 8 — Acceptance, Technical Debt, and Deployment

**Status:** Complete. No further inventory epic code changes planned.

## 8610 review deployment

- The inventory module modifications were deployed only to the `restaurant-clean-fresh` Compose project on port 8610.
- The 8610 database and web container were not used to touch port 8600 or port 8500.
- A pre-deployment backup was taken outside the repository:
  `/home/sherif/restore-points/inventory-epic-8610-pre-deployment-20261128150223.sql`
- Backup size: 305,652 bytes.
- SHA-256:
  `baef524f66050e14f9020897c4d02ca871cb55a9949bea3ec8314b7fca03b624`
- The 8610 database container and volume were not deleted or reset.
- Only the 8610 web service was rebuilt and restarted with `--no-deps`.

### 8610 migration result

All inventory epic migrations pending in the 8610 review database were applied by its web startup command:

- `purchases.0008`, `purchases.0009`
- `inventory.0013`–`inventory.0020`
- `core.0018`
- `products.0014`–`products.0016`
- `sales.0021`
- `restaurant.0042`
- `accounts.0016`

Live verification confirmed 0 uncommitted migration changes and `[X]` migration state for all target apps.

### 8610 smoke result

- `/` returned 302.
- `/accounts/login/` returned 200.
- `/reports/inventory-movements/` and `/reports/cost-profit/` returned 302 unauthenticated.
- Inventory-module routes returned 404 without authentication or while the module was off, with no HTTP 500 response.
- Django system check passed.
## Final completion update

- Full suite rerun after the idempotent migration recovery: **600 tests passed, 0 failures, 0 errors**.
- Live `migrate` startup completed the remaining stocktake/transfer and dependent migrations.
- Live `makemigrations --check --dry-run`: no changes detected.
- Live web rebuild/restart completed on port 8600.
- Live root/login smoke checks: 302/200.
- Live stocktake/transfer tables and movement source-link columns verified after migration recovery.
## Test completion

- Final isolated Django suite: **600 tests passed, 0 failures, 0 errors**.
- End-to-end lifecycle test: `inventory.tests_e2e_lifecycle.test_complete_inventory_accounting_lifecycle` passed.
- The complete test suite covered opening balance, receiving, sale consumption, waste, restock/discard returns, stocktake approval, transfer dispatch/receipt, and historical-cost drift.
- Migration drift: no uncommitted model changes.

## Pre-migration backup

- Live target: port 8600, Docker Compose project `restaurant-clean`.
- Database: `restaurant_test`
- Role: `restaurant_test`
- Backup path:
  `/home/sherif/restore-points/inventory-epic-8600-final-pre-migration-20261128123043.sql`
- Size: 663,738 bytes.
- SHA-256:
  `5b8b01f85bb5645d6fd1ab4d5188e8e9d04e1cf9ba5600aaaaaf13b39b63fb5a`

No live garbage transactions were inserted.

## Migration application

All 14 inventory epic migrations are recorded as applied on 8600:

### Purchases
- `purchases.0008_purchaseorder_purchaseorderitem_receivingdocument_and_more`
- `purchases.0009_alter_receivingdocument_purchase_invoice`

### Inventory
- `inventory.0014_inventoryvaluation`
- `inventory.0015_inventorymovement_receiving_document_item_and_more`
- `inventory.0016_inventorymovement_total_cost_openingbalancedocument_and_more`
- `inventory.0017_wastelog_total_cost_wastelog_unit_cost_and_more`
- `inventory.0018_stocktakeitem_inventorymovement_stocktake_item_and_more`
- `inventory.0019_alter_inventorymovement_movement_type_and_more`
- `inventory.0020_remove_inventorytransferaudit_branch_and_more`

### Other apps
- `core.0018_alter_systemsetting_inventory_block_negative_stock`
- `products.0016_alter_product_current_stock`
- `sales.0021_salesreturnitem_cost_source_incomplete_and_more`
- `restaurant.0042_orderreturnitem_cost_source_incomplete_and_more`
- `accounts.0016_inventory_approve_stocktake_permission`

The stocktake/transfer migrations were applied with idempotent database recovery behavior because live schema objects existed while migration records were pending.

## Negative-stock setting

`core/0018` remains present with deprecation text. Runtime stock-out enforcement is unconditional in `InventoryService.remove_stock`; `inventory_block_negative_stock` is retained only for compatibility. It should be removed in later technical cleanup if this field is no longer needed.

## Rebuild and runtime verification

- Rebuilt only the 8600 `web` service from the current workspace.
- Database container and Docker volumes were untouched.
- `restaurant-clean-fresh`/8610 and `restaurant-test`/8500 were not modified.
- Live Django check passed.
- Live Arabic translation compilation passed.
- `collectstatic` copied 151 static files during the web image build.

### HTTP smoke checks

| Route | Status |
|---|---:|
| `/` | 302 |
| `/accounts/login/` | 200 |
| `/inventory/stocktakes/` | 404 when unauthenticated or inventory module disabled |
| `/inventory/transfers/` | 404 under the same unauthenticated/off setting |
| `/purchases/receiving/` | 404 under inventory module unauthenticated/off context |
| `/reports/inventory-movements/` | 302 unauthenticated |
| `/reports/cost-profit/` | 302 unauthenticated |
| `/inventory/waste/` | 404 under inventory module unauthenticated/off context |

No route smoke check returned HTTP 500.

## UAT guide

### Storekeeper

1. Log in with a non-superuser storekeeper role.
2. Open `/purchases/receiving/`.
3. Create a multi-item receipt and verify supplier, branch, quantities, units, and receipt posting.
4. Open `/inventory/waste/`.
5. Select a raw material, enter quantity/reason/notes, and submit. The red action is the waste action.
6. Verify the movement history shows a `WASTE` snapshot.

### Stocktake

1. Storekeeper creates a stocktake under `/inventory/stocktakes/`.
2. Count at least one item with a non-zero variance.
3. Confirm the balance is unchanged until approval.
4. Log in with an accountant role holding `inventory.approve_stocktake`.
5. Open the counted session and approve with mandatory reason.
6. Verify exactly one `ADJUSTMENT` movement is posted.

### Transfers

1. A source-branch user creates a transfer.
2. Dispatch it and verify source stock decreases once.
3. Log in in the destination branch and receive it.
4. Re-posting receipt must create no second movement.

### Manager/Cashier

1. Open POS and confirm the normal menu/sale flow.
2. Verify sales consume recipe ingredients once at invoice posting.
3. Verify negative stock is blocked instead of creating a negative balance.

### Accountant/Auditor

1. Open `/reports/cost-profit/` and `/reports/inventory-movements/`.
2. Test branch and date filters.
3. Verify incomplete costs show `Not available / غير متاح`.
4. Verify purchase-price changes do not alter historical snapshot figures.

## Technical debt

The known test baseline was paid off. The full suite now reports 600 tests, 0 failures, 0 errors.

## Legacy purchase-price boundary

`Product.purchase_price` remains allowed in retail margin-pricing validation only. Inventory valuation and COGS reporting use WAC/snapshot fields. Legacy purchase-price uses outside pricing are not used for the inventory report, valuation, or historical cost outputs.
