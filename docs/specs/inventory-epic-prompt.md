# Inventory Epic - Professional Prompt for Copilot Agent

## Objective
Audit, build, and validate a **complete inventory management model** for TallyBox Restaurant, aligned with industry standards from leading F&B systems (Lightspeed POS, TouchBistro, MarketMan). The goal is a **closed-loop inventory cycle** that is accurate, auditable, and supports financial reporting.

---

## Critical Constraints (Non-Negotiable)
- **DO NOT** modify business logic outside the inventory scope without explicit approval.
- **DO NOT** alter user-generated data, permissions, or existing financial reports unless part of this plan.
- Use **Django** best practices: models, migrations, signals, managers, tests.
- Follow **Context7 / Docs7** documentation standards for any generated reports.
- All new functionality must be **test-first** (TDD) and pass the full existing suite.

---

## Phase 1: Inventory Audit (Current State Assessment)
**Goal:** Understand the existing inventory model and identify gaps.

### 1.1 Codebase Review
- Review `inventory/models.py`, `inventory/views.py`, `inventory/forms.py`.
- Review `restaurant/models.py` (RecipeIngredient, RestaurantMenuItem).
- Review `purchases/models.py` (PurchaseInvoice).
- Review `sales/models.py` (SalesInvoice, SalesItem, SalesReturn).

### 1.2 Data Flow Mapping
- Trace the flow: **Purchase → Stock In → Menu Item Sold → Recipe Consumption → Stock Out → Spot Check → Adjustment**.
- Identify any **breakpoints** where stock is NOT updated correctly.

### 1.3 Deliverables
- Produce `docs/audits/inventory-audit-current-state.md` with:
  - Current schema (tables, relationships).
  - Identified gaps (e.g., missing waste tracking, no FIFO/WAC method).
  - Risk matrix (financial, operational, data integrity).

---

## Phase 2: Consumption & Waste Cycle
**Goal:** Ensure recipe-based consumption and waste tracking are accurate.

### 2.1 Recipe Consumption (Auto-Deduction)
- Verify that posting a `SalesInvoice` triggers **automatic deduction** of `RecipeIngredient` quantities.
- Ensure deduction uses the **correct branch** and **product unit** (Decimal precision).
- Add tests: `test_recipe_consumption_on_post`, `test_no_consumption_on_void`.

### 2.2 Waste & Spoilage Tracking
- Create `WasteLog` model (branch, product, quantity, reason, user, timestamp).
- Integrate with `RestaurantOrderItemVoid` where `is_waste=True`.
- Add tests: `test_waste_log_creation`, `test_waste_updates_stock`.

### 2.3 Returns & Restock
- Ensure `SalesReturn` / `OrderReturn` with `restock=True` adds stock back.
- Add tests: `test_return_restock_increases_stock`, `test_return_no_restock`.

---

## Phase 3: Stocktake & Adjustments
**Goal:** Implement accurate, auditable physical inventory counts.

### 3.1 Spot Check / Stocktake
- Verify `inventory_spot_check` flow supports partial counts.
- Add **StocktakeSession** model (branch, started_by, status, expected vs counted).

### 3.2 Variance Handling
- Calculate `variance = counted - system_quantity`.
- Allow manager approval for variance beyond threshold.
- Log variance in `AuditLog` (auditable).

### 3.3 Transfers Between Branches
- Create `InventoryTransfer` model (from_branch, to_branch, product, qty, status).
- Add tests: `test_transfer_reduces_source`, `test_transfer_increases_destination`.

---

## Phase 4: Financial Valuation & COGS
**Goal:** Accurate cost accounting using Weighted Average Cost (WAC).

### 4.1 Weighted Average Cost (WAC) Calculation
- Verify `average_cost` updates on **every purchase**:
  `WAC = (old_qty * old_cost + new_qty * new_cost) / (old_qty + new_qty)`.
- Add tests: `test_wac_updates_on_purchase`, `test_wac_no_change_without_purchase`.

### 4.2 COGS Calculation
- Ensure `COGS = Σ(quantity_sold × WAC_at_time_of_sale)`.
- Exclude waste from COGS if it is operational (not sales-related).
- Add tests: `test_cogs_calculation_accuracy`.

### 4.3 Inventory Valuation Report
- Create `InventoryValuationReport` that lists:
  - Product, Quantity on hand, WAC, Total Value.
- Add tests: `test_valuation_report_accuracy`.

---

## Phase 5: Reports & Alerts
**Goal:** Operational and financial visibility.

### 5.1 Reorder Level Alerts
- Verify `inventory_reorder` shows items below `min_stock`.
- Add notification badge count on dashboard.
- Add tests: `test_reorder_list_shows_low_stock`.

### 5.2 Inventory Movement Report
- Create `InventoryMovementReport` (date range, product, movement type).
- Add tests: `test_movement_report_filters`.

### 5.3 Cost & Profitability Report
- Create `CostProfitReport` (product-level revenue vs COGS).
- Add tests: `test_cost_profit_report`.

### 5.4 Dashboard Integration
- Add inventory KPI cards (total SKUs, low stock count, inventory value).
- Add tests: `test_dashboard_inventory_kpis`.

---

## Execution Protocol
1. **Audit First:** Complete Phase 1 report before writing any code.
2. **Test-First:** For each feature, write a **failing test**, then implement, then refactor.
3. **Branch Isolation:** Work in a dedicated branch (`inventory-epic`).
4. **Migration Safety:** Create migration, apply to isolated DB (port 8600/8610), verify.
5. **Documentation:** Update `docs/audits/` and `docs/specs/` after each phase.
6. **Final Report:** Produce `docs/audits/inventory-epic-final-report.md` summarizing all deliverables.

---

## Acceptance Criteria (Definition of Done)
- [ ] All tests pass (existing + new).
- [ ] Inventory cycle is **closed-loop** (purchase → consume → adjust → report).
- [ ] WAC calculation is accurate and auditable.
- [ ] Waste and spoilage tracked.
- [ ] Reports are filterable and accurate.
- [ ] No business logic outside scope modified.
- [ ] Documentation updated per phase.
