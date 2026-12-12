# Reports: Decisions after R0 and Phase R1 Spec

**Place this file at:** `docs/specs/reports-r1-spec.md` (inside the real restaurant source tree, next to the other specs)
**Depends on:** `docs/specs/reports-audit-and-roadmap.md` and `docs/audits/reports-audit-R0.md`

> Instructions for the agent: implement ONLY Phase R1 (section 3). Do not start R2 or later. Do not create migrations in R1.

---

## 1. Root cause found in R0 (summary)

The system has two parallel sets of records for returns and voids:
- **Legacy (retail heritage):** `SalesReturn`, `SalesReturnItem`, `SalesVoidItem`.
- **Restaurant:** `OrderReturn`, `OrderReturnItem`, `RestaurantOrderItemVoid`.

The Payments and Sales reports read only the legacy records, so restaurant returns and voids never reach them. Most R0 failures (R1, R2, R4) come from this single cause.

## 2. Decisions (answers to the R0 questions, plus two new rules)

- **D1 Refund records (question 1).** A return document alone is not enough evidence per payment method. Target design (Phase R2, needs a migration): each return stores refund lines per method (cash, card, other) with amount and optional reference; `original` resolves to the method(s) of the original payment, pro-rata to what was paid by each method; the cash part creates a cash movement tied to a till session; the card part is recorded as a manual card refund (no payment-gateway integration). **In R1 (no migration):** in the reporting layer only, allocate each `original` return pro-rata to the payment methods of its original order, document the rule in the code and in the report footnote.
- **D2 Comps (question 2).** Accepted. Gross Sales includes the original price of comped lines; a separate "Comps" line subtracts it; Net Sales is unchanged.
- **D3 Cent allocation (question 3).** Accepted. The existing largest-remainder allocation is the official policy for item-level return amounts. Add a short footnote in the Voids & Returns report and a line in the metric glossary.
- **D4 COGS valuation (question 4).** Decide in R4. Direction: moving weighted average cost. Nothing to implement in R1.
- **D5 Waiter (question 5).** Direction: add an optional waiter on the order, defaulting to the order creator, no backfill of old orders. Decide the UI in R3 after asking the pilot restaurant. Nothing to implement in R1.
- **D6 Voids are not revenue adjustments.** A voided item was never sold, so voids are never subtracted from sales and never added to returns. Returns reduce revenue; voids are a control metric. The Voids & Returns report must show **separate** totals for Returns and Voids and must not show a single combined amount.
- **D7 One canonical source per sale.** For restaurant-linked invoices, returns and voids come only from `OrderReturn*` and `RestaurantOrderItemVoid`. Legacy `SalesReturn*` and `SalesVoidItem` apply only to non-restaurant invoices. Reports use the union of both sets with no double counting; add a test that proves this.

## 3. Phase R1: make the existing reports agree (no migrations)

### Scope
1. **Reporting layer.** Create `reports/services.py` (or the location you propose) with shared, Decimal-based functions for: sales summary, payments summary, returns summary, voids summary. All date filtering goes through ONE helper function, so that Phase R2 can switch it to business date in one place. Propose the date basis per metric in your plan and document it.
2. **Payments report.**
   - Include restaurant returns (`OrderReturn`) in Return Amount and Return Count; Net = Amount - Returns, per method (use D1 R1-rule for `original`).
   - Keep method counts but label them clearly as payments (order x method) and add a separate **Distinct paid orders** total.
   - Exclude cancelled invoices (`is_cancelled=False`) and explain the status rule applied to tender rows.
3. **Sales report.**
   - Include restaurant returns and voids in the return and void columns; show return net, service and tax separately; add **Net after returns**.
   - Add the Comps line per D2.
   - Exclude cancelled invoices.
   - **Profit:** when cost data is missing (no recipe or purchase price for the sold items) do not show Profit equal to Net Sales. Show "N/A (no cost data)" and a cost-coverage note. Keep the cost calculation itself unchanged.
4. **Voids & Returns report.**
   - Show **separate** totals and cards for Returns and for Voids (D6). Remove the combined amount.
   - Returns: show Net, Service, Tax and Total columns. Voids: show Net (after allocated discount).
   - Rename counts to unambiguous labels: Return documents, Returned lines, Voided items.
   - Add the D3 footnote.
5. **Tests (write first).** Add automated tests, using fixtures that mirror the live scenario: a takeaway order without service, a dine-in order with service, a split payment with two methods, a comped item, a return that needs the cent allocation, a return with `original` method, voids after sending to the kitchen, and a cancelled invoice. Tests must never touch the live database. They must assert:
   - Reconciliation R1: Payments net = Sales total with tax minus returns total.
   - R2: Sales return and void columns = Voids & Returns totals.
   - R3: distinct paid orders in Payments = Order Count in Sales.
   - R6: net + service + tax = total per order and for the report totals.
   - R8: returns never exceed the amount paid per order.
   - D7: no double counting when both legacy and restaurant records exist.
6. **Do not change in R1:** order total formulas, tax and service rules, models, migrations, default date filters, Inventory report, Cost Adjustment History, Tills report, return window, business date.

### Acceptance criteria
- All new tests pass; the existing test suite still passes (report actual results).
- Re-run the R0 reconciliation read-only against the live database and show the numbers. Expected on the current data: Payments net after returns = **8,103.78** (9,827.92 - 1,724.14); Sales return amount = **1,724.14** with quantity **5**; Sales void amount = **913.33** with quantity **4**; distinct paid orders = **16**; Voids & Returns shows separate Returns and Voids totals.
- No migration files were created.
- Final report lists: files changed, tests added, test results, and anything you were unsure about.

## 4. Later phases (do not start)

- **R2:** business date and branch cutoff, same-day return window (default 0 days, owner-approved exception), enforced till sessions, refund lines per method (D1), Daily Closing report.
- **R3:** product mix, hour/weekday/order-type reports, improved exceptions report, tax and service report, waiter (D5).
- **R4:** recipes, ingredient costing (D4), food cost and waste reports.
- **R5:** dashboard and scheduled owner reports.
