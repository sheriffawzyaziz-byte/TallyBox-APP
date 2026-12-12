# Reports Audit and Roadmap

**Project:** TallyBox (Django) · **Module:** Restaurant Management · **Area:** Reports menu
**Place this file at:** `docs/specs/reports-audit-and-roadmap.md`

> Instructions for the agent: work on ONE phase at a time. This file defines Phase R0 (read-only audit) in detail and outlines later phases. Do not start a later phase unless asked.

---

## 1. Why this audit

The Reports menu currently contains: Payments, Sales, Voids & Returns, Tills, Inventory, Cost Adjustment History. Each report looks internally consistent, but the reports do not agree with each other. Restaurant owners rely on these numbers to detect theft, reconcile cash and understand profit, so every figure must trace back to the same source records.

## 2. Evidence observed (from the running system, test data, no date filter = all time)

| # | Observation | Numbers |
|---|---|---|
| E1 | Payments report: Cash 6718.59 (13 payments) + Card 3109.33 (5 payments) = 9827.92. Return Amount 0.00, Return Count 0. | 18 payments |
| E2 | Sales report: Net Sales 8135.00 + Taxes 1206.94 + Service 485.98 = Net Sales With Tax 9827.92 (matches E1). Order Count 16. Return Amount 0.00, Return Quantity 0.00, Void Amount 0.00, Void Quantity 0.00. Cost 0.00. Profit 8135.00 (equal to Net Sales). | 16 orders |
| E3 | Voids & Returns report shows 9 rows: 5 returns (855.00, 205.20, 434.11, 229.83, 0.00 = 1724.14) and 4 voids (122.80, 114.04, 580.00, 96.49 = 913.33). Total 2637.47. Summary cards say Operations 6, Voids 4, Returns 2, Quantity 9.00. | returns and voids exist |
| E4 | Void amounts equal the item base price (e.g. Steak Diane 580.00). Return amounts include service charge and tax (onion soup base 340.00, returned 434.11 = 340 x 1.12 x 1.14). | mixed basis |
| E5 | Returns on order ORD-261029-83624FE3: salmon fillet base 750.00 returned 855.00 and Appetizers base 180.00 returned 205.20, i.e. base x 1.14 (tax only, no service charge). Returns on ORD-261102-AF6F0CCD include service charge. | verify |
| E6 | Return of Chocolate hazelnuts (menu price 375.00) has amount 0.00. | anomaly |
| E7 | Return of Appetizers (base 180.00, service 12%, tax 14% on subtotal+service) is 229.83; the arithmetic gives 229.824, so expected 229.82. | possible rounding allocation |
| E8 | Tills report: "No till sessions found" although cash payments total 6718.59. | cash not tied to a till |
| E9 | Inventory report: every item quantity 0.00, cost per unit 0.00, total cost 0.00. Cost Adjustment History is empty. Inventory lists menu items, not ingredients. | no costing |
| E10 | Effective service charge is 485.98 / 8135.00 = 5.97%, while the order page applies 12%. This suggests service applies only to some orders; the reports have no order-type breakdown to prove it. | verify |
| E11 | Date filters are empty by default, which means "all time". | UX / performance risk |

## 3. Reporting principles (target design)

1. **Single source of truth.** All reports read from one reporting layer (for example `reports/services/`) that exposes shared queries and shared definitions. No report may compute a metric with its own private logic.
2. **Reports are read-only views over immutable records.** Do not store report totals.
3. **One business-date definition.** A restaurant day may close after midnight. Add a per-branch business-day cutoff (default 05:00) and use `business_date` consistently. Display in the branch time zone (Africa/Cairo).
4. **Every money figure states its basis.** Label columns as Net (before service and tax), Service, Tax, or Gross (with service and tax). Never mix bases in one total.
5. **Sign convention.** Sales positive, returns and voids shown as separate positive columns that are subtracted explicitly in a "Net after returns" line.
6. **Default filter is Today** (not all time). Show an "as of" timestamp and the applied filters on every printed/exported report.
7. **Status rules.** State exactly which order and payment statuses are included in each report (only posted/paid orders count as sales; open orders never count).

## 4. Metric glossary (agent must propose exact formulas and confirm with me before implementing)

- Gross sales = sum of non-voided line amounts before discount, before service, before tax; comped lines contribute their original price.
- Discounts, Comps = shown separately.
- Net sales = Gross sales - Discounts - Comps (before service and tax).
- Service charge, Tax = as calculated on the order (service on net after discount; tax on net + service, per current behavior).
- Total with tax = Net sales + Service + Tax (equals total paid).
- Returns = per Return document: net, service, tax and total refunded, recorded on the **return date**.
- Voids = voided lines, at net basis, with a flag for "sent to kitchen" and "waste".
- Net after returns = Net sales - Returns (net basis).
- COGS = recipe cost of items sold (needs recipes), plus waste cost.
- Gross profit = Net after returns - COGS.
- Item-level return cents use the largest-remainder allocation so the allocated lines reconcile to the rounded document components.

**R1 date basis:** filters use Africa/Cairo calendar dates on `SalesInvoice.created_at` for sales, `RestaurantPayment.created_at` for restaurant tenders, return-document `created_at` for returns, and void `created_at` for voids. R2 can move these sources to business date by changing the shared report-date helper.

**R1 void source limitation:** `SalesVoidItem` has no invoice/order association, so it is reported as a legacy source record and is not heuristically deduplicated against `RestaurantOrderItemVoid`. Exact cross-source void deduplication requires an explicit association rule or schema support; R1 adds neither.

**Decision (confirmed by the owner): returns are allowed only within the same business date as the original sale.** In a restaurant nobody returns food days later. Make the window a per-branch setting with default 0 days; anything outside the window is blocked, or allowed only with owner-level approval as a rare exception. Consequence: a return's business date equals the order's business date, so there is no cross-day accounting problem. The return timestamp is still stored. This rule must be enforced in code (service layer), not only hidden in the UI. Evidence: a return was created on 2026-11-02 for order ORD-261029-83624FE3 (a different day) and the current system accepted it, which is a gap to fix.

## 5. Reconciliation identities (become automated tests in Phase R1)

- **R1:** Payments report "Net Amount" = Sales report "Net Sales With Tax" minus returns (total basis), for the same filters.
- **R2:** Sales report void/return columns = totals from the Voids & Returns report, same filters.
- **R3:** Number of distinct paid orders in Payments = Order Count in Sales (explain any split payments).
- **R4:** Cash expected in a till = opening + cash payments - cash refunds + pay-ins - pay-outs - drops. Variance = closing - expected.
- **R5:** Every Return has a refund record (method and amount) or an explicit "no refund / store credit" flag.
- **R6:** For every order: net + service + tax = total; the report sums equal the sum over orders.
- **R7:** Inventory: opening stock + purchases - consumption (sales by recipe) - waste +/- adjustments = closing stock.
- **R8:** Sum of return amounts per order never exceeds the amount paid for that order.
- **R9:** Every return's business date equals its order's business date (unless it carries an explicit owner-approved exception). List all violations in the current data.

## 6. Phase R0: read-only audit (do this now)

Rules: do **not** change application code, models or migrations. You may create exactly one new file: `docs/audits/reports-audit-R0.md`. You may run read-only queries (Django shell, a read-only management command or a test that does not write data).

Deliver, inside `docs/audits/reports-audit-R0.md`:

1. **Report inventory.** For each report in the Reports menu: URL, view, template, the models and fields it reads, the filters, the status filters applied, how each column is calculated (cite file and function), how date filters map to dates (business date vs created time vs paid time).
2. **Root causes** for each evidence item E1 to E11: what in the code produces it, with file and line references. Mark each as Confirmed bug, Design gap, or Working as intended (with reasoning).
3. **Reconciliation run.** Execute R1 to R8 against the current database and show actual numbers, pass/fail, and the records responsible for each mismatch (order numbers, return ids).
4. **Gap analysis** against the target reports in section 7: for each target report, say Exists / Partial / Missing, and what data model support exists or is missing (for example recipes, ingredient stock, till sessions, business date, order type, waiter).
5. **Proposed fix plan** in small ordered steps (R1, R2, ...), each with: files touched, migrations needed, risk, tests to add. Include the exact formulas you propose for section 4 and any open questions for me.
6. **Anything else suspicious** you noticed while reading the reporting code.

Acceptance for R0: the file exists, every E-item has a verdict with code references, R1 to R8 have been run with real numbers, and no application file was modified.

## 7. Target reports for restaurant owners and operators (priority order)

What an owner checks every night: how much did we sell, is the cash right, who voided or discounted, what sold best, what is the food cost.

### Tier 1: needed before a restaurant pilot
1. **Daily Closing report (Z report)** per branch and business date: gross, discounts, net, service, tax, total; returns, voids; payments by method; orders count; guests/covers; average check; till variance. Printable one page, locked after the day is closed.
2. **Till / Shift report with enforced till sessions:** cash payments require an open till session; close shows expected, counted, variance; drops, pay-ins, pay-outs; per cashier.
3. **Sales by item (product mix):** quantity, net sales, share of total, rank; filter by category, family, date, branch. Top and bottom sellers.
4. **Sales by hour and by weekday** and **by order type** (dine-in, takeaway, delivery); by table and by waiter.
5. **Exceptions report (voids, returns, discounts, comps):** add Approved by, order type, time between order and void, percentage of the cashier's sales, grouping by reason; keep the activity-by-cashier table. All on one consistent amount basis.
6. **Tax and service report** for the accountant: per day and per rate, matching the Sales report exactly.

### Tier 2: needed to know real profit
7. **Recipes (BOM) and ingredient costing:** each menu item has a recipe of ingredients with quantities; ingredient unit cost; item cost; margin per item.
8. **Ingredient inventory:** stock on hand per ingredient, stock movement ledger, low-stock alerts, stocktake (count) with variance, purchases/receiving with supplier.
9. **Food cost report:** theoretical usage (from sales and recipes) vs actual usage (from counts); variance by ingredient; food cost percentage.
10. **Waste report:** from voids after preparation, spoilage, returns marked waste; with cost.
11. **Staff performance:** sales, average check, voids and discounts per waiter/cashier.
12. **Kitchen performance:** ticket time (sent to ready) per station and per item.

### Tier 3
13. Owner dashboard with KPIs and comparison to yesterday, last week and last month.
14. Scheduled daily email/PDF of the Closing report to the owner.
15. Customer and delivery reports; multi-branch comparison; audit log viewer.

## 8. Later phases (do not start now)

- **R1:** Central reporting layer + glossary implemented, fix confirmed bugs from R0, add reconciliation tests (section 5) that fail the build when reports disagree.
- **R2:** Business date, enforced till sessions, Daily Closing report.
- **R3:** Sales by item, by hour/weekday/order type, improved exceptions report, tax and service report.
- **R4:** Recipes, ingredient inventory, costing, food cost and waste reports.
- **R5:** Dashboard and scheduled reports.
