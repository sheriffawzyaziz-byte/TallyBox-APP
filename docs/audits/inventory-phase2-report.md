# Inventory Phase 2 Report

Date: 2026-11-26

## Scope implemented

- Separated menu products from inventory stock items with `Product.is_stock_item`.
- Existing menu product relations are classified as non-stock items in the migration.
- Inventory spot-check and reorder views include stock items only.
- Purchase and direct retail item forms include stock items only.
- Recipe ingredient forms accept stock items only.
- Purchase lines preserve purchase unit and purchase-to-stock factor snapshots.
- Purchase posting converts purchased quantity into stock quantity.
- Prepared and ready voids write a waste movement for each recipe ingredient.
- Waste records are deduplicated per void and product.
- Inventory movement quantities and balances support four decimal places.

## Migrations

- `products/migrations/0014_product_inventory_separation.py`
- `purchases/migrations/0007_purchaseitem_stock_conversion.py`
- `inventory/migrations/0013_inventory_waste_and_precision.py`

The migrations use safe defaults:

- `Product.is_stock_item` defaults to true, then existing menu products are changed to false.
- `purchase_unit` defaults to `each`.
- `purchase_to_stock_factor` defaults to `1`.
- Purchase item snapshots default to `""` and `1`.
- Existing inventory values are converted to four decimal places.
- WasteLog uses `IF NOT EXISTS` for compatibility with the existing 8600 table.

## Constraints

- Purchase conversion factors are decimal values greater than or equal to one.
- Recipe ingredients may not be a menu product.
- Waste quantity must be positive.
- `inventory_waste_per_void_product` prevents duplicate waste per void/product.

## Backup

- `/tmp/restaurant-clean-pre-inventory-phase2-20261126-215341.sql`
- Size: 643873 bytes.
- PostgreSQL dump header verified.

## Deployment

- Deployed with Docker Compose project `restaurant-clean` on port 8600.
- `-p restaurant-clean` was used for rebuild and runtime commands.
- No volumes or database files were deleted.
- The live database records all three new migrations.
- Live classification result: 95 menu products, 0 stock items; no purchase/movement data existed in the lab database.

## Tests

- Final full affected suite: 405 tests passed.
- Focused tests for carton conversion, menu/stock separation, recipe waste, and product/recipe compatibility passed.
- Remaining interface failures found before the final fixes:
  - All-branches dashboard business date display.
  - Guest-check reprint logging.
  - `/parties/create/` parameterless route under inventory switches off.
  - POS template inline-style guard.
  - Two Arabic account-management label assertions.

All six were resolved and verified by focused tests, then the complete affected suite passed.
