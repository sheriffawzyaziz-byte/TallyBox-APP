# Order Detail Page Redesign + Void / Return

**Project:** TallyBox (Django) · **Module:** Restaurant Management · **Page:** Order detail (`ORD-...`)
**Place this file at:** `docs/specs/order-detail-redesign.md`

> Instructions for the agent: implement ONE phase at a time. Never start the next phase unless asked.
> Before writing any code in a phase, restate the plan in a short list and wait for confirmation if anything in this spec conflicts with the existing code.

---

## 0. Problems with the current page

1. "Add items" renders the whole menu (25+ cards) with quantity inputs and a notes textarea on each card. Long scroll, no search, no categories, slow for a cashier.
2. The order items table has no per-line actions (no quantity change, note, Void, Comp).
3. "Send status" is plain text, not a status badge.
4. No **Void** and no **Return** at all.
5. Header text is ambiguous ("Dine in · 1 · Ready"). Phone and Delivery address are shown for dine-in orders.
6. Totals are rows inside the items table; Total due is not prominent.
7. Small fonts and low contrast; controls are too small for tablet use.

## 1. Golden rules (apply to every phase)

- **No hard delete** of orders, order lines, payments, returns or audit records. Only status changes.
- **Money uses `Decimal`**, quantized to 2 places with `ROUND_HALF_UP`. Never `float`.
- **Business logic lives in a service layer** (`services/orders.py`, `services/voids.py`, `services/returns.py`), not in views or templates. Views call services.
- Every Void, Comp, Return, discount and permission failure writes an **AuditLog** row.
- Every state-changing operation runs inside `transaction.atomic()`.
- Preserve the **existing totals calculation** (subtotal, discount, service charge, tax). Current behavior: service charge is applied on the subtotal after discount; tax is applied on (subtotal after discount + service charge). Example: subtotal 1475.00 + service 12% = 177.00 → taxable 1652.00 → tax 14% = 231.28 → total 1883.28. Voided lines are excluded from the subtotal. Do not change the formula; extend it.
- Do not add new frontend frameworks. Use the current template stack plus small progressive JavaScript.
- Do not touch unrelated apps (retail, inventory, accounts) except where a phase says so.

## 2. Order and line states

### Order status
`OPEN` → `PAID` → (`PARTIALLY_RETURNED` | `RETURNED`)
`OPEN` → `VOIDED` (whole order cancelled before payment)

- Status is stored, but `PARTIALLY_RETURNED` / `RETURNED` may be derived from Return documents if that is simpler. Decide after Phase 0 and tell me.
- A `PAID` order is **immutable**: no editing lines, no Void. Only Return.

### Line (OrderItem) lifecycle
`NEW` (not sent) → `SENT` → `PREPARING` → `READY` → `SERVED`
Plus an independent `is_voided` flag (with `voided_at`, `voided_by`, `void_reason`, `void_approved_by`) and `is_comp` flag (free item, with reason and approver).

A voided line stays in the database and on screen (struck through, gray, badge "Voided"). It is excluded from totals.

## 3. Void rules (before payment only)

| Situation | Behavior |
|---|---|
| Line is `NEW` (not sent to kitchen) | Can be removed by any cashier. Still audit-logged. No reason required. |
| Line already sent (`SENT` or later) | **Reason required** (from a list). **Manager approval** (PIN) required unless the user has the `can_void_sent_items` permission. Print a **Void Ticket** to the same kitchen printer. If status was `PREPARING`/`READY`/`SERVED`, mark it as **Waste** for reporting. |
| Void whole order | Same rules as above applied to all lines, plus order-level reason. Order status becomes `VOIDED`. Only allowed if there is no completed payment. |
| Order is `PAID` | Void is **not available**. Show Return instead. |

Void reasons (seed as data, editable later): Customer changed mind · Wrong item entered · Kitchen error · Item unavailable · Long wait · Other (requires free text).

## 4. Return / Refund rules (after payment only)

- The **Return** button appears **only** when order status is `PAID` or `PARTIALLY_RETURNED`.
- A Return is a **new document** (`OrderReturn`) linked to the original order. It never edits the original order, lines or payment.
- Return form: choose lines and quantity per line (cannot exceed `quantity - already returned`), refund method (Cash / Card / Original method), reason (required), and per line: **Return to stock** or **Waste**.
- Refund amount per line = proportional share of the line price **plus its share of the service charge and tax** (and discount if the order had one). Document the rounding rule and make the sum of all returns never exceed the amount paid.
- Return number is generated from its own sequence (e.g. `RET-YYMMDD-XXXX`), independent from order numbers.
- Return always requires **Manager approval** (PIN) unless the user has `can_process_returns`.
- Print a **Return receipt / Credit note**.

## 5. Permissions and Manager PIN

- Permissions (Django permissions or a role field, follow what exists): `can_void_sent_items`, `can_comp_items`, `can_process_returns`, `can_apply_discount`.
- **Manager PIN**: each manager has a hashed PIN (use Django's password hashers, never store plain text). A modal asks for it when the current user lacks the permission. The approver is stored on the record (`approved_by`).
- Rate limit PIN attempts (e.g. 5 failures → 5 minute lock) and audit-log failures.
- The cashier's own session must **not** be elevated; approval applies to that single action only.

## 6. Audit log

Append-only model `AuditLog`: `created_at`, `actor`, `approved_by` (nullable), `action` (e.g. `LINE_VOIDED`, `ORDER_VOIDED`, `RETURN_CREATED`, `COMP_APPLIED`, `PIN_FAILED`), `object_type`, `object_id`, `reason`, `before` (JSON), `after` (JSON), `branch`, `ip_address`.
- No update or delete in the admin: make it read-only.
- Add a manager report **Voids & Returns**: filter by date, branch, cashier, reason; show totals and counts per cashier (to spot abuse).

## 7. Data model changes (adapt names to the existing code)

- `OrderItem`: add `is_voided`, `voided_at`, `voided_by`, `void_reason` (FK or choices), `void_note`, `void_approved_by`, `is_comp`, `comp_reason`, `comp_approved_by`, `is_waste` (bool, set when voided after preparation).
- `VoidReason`: `code`, `label_en`, `label_ar`, `requires_note`, `is_active`.
- `OrderReturn`: `number`, `order` (FK), `created_by`, `approved_by`, `refund_method`, `reason`, `note`, `subtotal`, `service_charge`, `tax`, `total`, `created_at`.
- `OrderReturnLine`: `order_return` (FK), `order_item` (FK), `quantity`, `amount`, `restock` (bool), `waste` (bool).
- `AuditLog` (section 6).
- Manager PIN storage on the user profile (hashed) + failed attempt counter and lock time.
- Provide **migrations**. Existing orders must keep working: all new fields nullable or defaulted. Explain every migration before creating it.

## 8. Service layer API (suggested)

```text
void_line(order_item, user, reason, note=None, approved_by=None)
void_order(order, user, reason, note=None, approved_by=None)
comp_line(order_item, user, reason, approved_by)
create_return(order, user, lines, refund_method, reason, approved_by=None)
verify_manager_pin(pin) -> User | None
recalculate_totals(order)
```

Each function validates state, checks permissions, writes the AuditLog, and returns the updated object or raises a clear domain exception that the view turns into a user message.

## 9. UI spec

### 9.1 Header
- `Table 1 · 2 guests · Waiter: <name> · Opened 10:45` with a **status badge** (Open / Paid / Voided / Returned).
- Hide Phone and Delivery address unless the order type is Delivery or Takeaway.

### 9.2 Items table
- Columns: Item (with modifiers and notes below it) · Qty · Unit price · Line total · Status badge · Actions (`⋮` menu).
- Status badges with one color per meaning: Sent, Preparing, Ready, Served, Voided (gray, struck through), Comp.
- Per-line actions: change quantity (only while `NEW`), add note, **Void**, **Comp**, transfer (later).
- Row height and buttons at least 44px; readable font size; adequate contrast in both light and dark mode.

### 9.3 Add items (replace the full-menu cards)
- Button `+ Add items` opens a **side drawer** (or large modal).
- Drawer: search box, **category tabs** (Soups, Mains, Hot Drinks, Desserts, ...), item grid.
- Tap an item = add quantity 1; `+` / `−` to adjust.
- Items with modifiers open a small popup for the modifier choice (Cooked Level, Extra Bev, ...). Items without modifiers add instantly.
- Notes are hidden behind an `Add note` link, not shown by default.
- Footer of the drawer: running total and `Add to order` button.

### 9.4 Summary card (separate from the items table)
Subtotal · Discount · Service charge (12%) · Taxable amount · Tax (14%) · **Total due** (large font).

### 9.5 Action buttons depend on order status
- `OPEN`: **Take payment** (primary, green) · Send to kitchen · Print guest check · Discount · More ▾ (Split bill, Transfer table, **Void order** in red).
- `PAID`: Reprint receipt · **Return**.
- `VOIDED`: read-only, Reprint only.
- Dangerous actions are red, grouped under "More", never next to Take payment.

### 9.6 Kitchen tickets
- Show each ticket as a small timeline: Queued → Printed → Preparing → Ready, with times.
- Buttons: Reprint. Void tickets appear in the list marked "VOID".

### 9.7 Modals
- Void modal: reason dropdown (required if line was sent), note field, confirm button (red). If Manager PIN is needed, show the PIN step in the same flow.
- Return page/modal: lines with quantity steppers, refund method, reason, restock/waste per line, computed refund total, confirm.

## 10. Phases and acceptance criteria

### Phase 0: Discovery (read-only, no code changes)
Read the existing code for orders, order items, kitchen tickets, payments, permissions and printing. Report back:
1. File and model names that correspond to Order, OrderItem, KitchenTicket, Payment.
2. How totals, service charge and tax are currently computed and where.
3. How permissions/roles are handled today.
4. How kitchen printing works.
5. A concrete mapping of section 7 onto the existing models, and any conflicts with this spec.
**Done when:** I confirm the mapping. No files changed.

### Phase 1: Backend foundation
Models + migrations, AuditLog, VoidReason seed, Manager PIN, service functions for void/comp/recalculate, permission checks, void ticket generation.
**Done when:**
- Migrations apply cleanly on a copy of existing data.
- Tests pass for: void of an unsent line; void of a sent line without reason is rejected; void of a sent line by a cashier without permission needs a valid PIN; voided lines excluded from totals (use the 1475 / 177 / 231.28 / 1883.28 example); void is rejected on a paid order; every void creates an AuditLog row; wrong PIN is audit-logged and rate limited; no code path deletes lines.

### Phase 2: Returns backend
`OrderReturn`, `OrderReturnLine`, `create_return`, numbering, proportional refund calculation, stock/waste handling.
**Done when:**
- Tests pass for: return only on paid orders; cannot return more than purchased minus already returned; refund includes proportional service charge and tax; total refunds never exceed the amount paid; original order is unchanged after a return; return requires approval for users without permission; return creates AuditLog.

### Phase 3: Order detail UI
Header, items table with badges and per-line menu, summary card, status-dependent action buttons, Void modal with PIN step, Return screen.
**Done when:** every item in section 9.1, 9.2, 9.4, 9.5, 9.7 works on a tablet-sized viewport, for both light and dark mode, and Void/Return buttons appear only in the states defined above.

### Phase 4: Add-items drawer
Search, category tabs, tap-to-add, modifier popup, hidden notes.
**Done when:** a cashier can add 5 mixed items (with and without modifiers) in under 30 seconds without scrolling a long page, and the old full-menu card list is removed from this page.

### Phase 5: Kitchen timeline and report
Ticket timeline UI and the Voids & Returns report with filters.
**Done when:** the report totals match the AuditLog and the underlying records for a test date range.

## 11. How to run each phase (prompt to paste into Copilot Agent mode)

```text
Read .github/copilot-instructions.md and docs/specs/order-detail-redesign.md.
Implement Phase <N> only. Do not start the next phase.
First give me a short plan and list the files you will change.
Write tests for every acceptance criterion of this phase and run them.
At the end, summarize: files changed, migrations created, tests run and their result, and anything you were unsure about.
```
