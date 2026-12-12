# Reports Audit — R0

## Scope and method

- Read-only review of the current `store-system-clean` worktree on branch `inventory-lite-hardening`, at `c046f39`. The worktree already contained unrelated, uncommitted changes before this audit; they were not edited or reverted.
- The database inspection used PostgreSQL transactions explicitly set to `READ ONLY`. Test fixtures ran in Django's temporary test database, which Django removed after the run. No application data was written, no migration command was run, and no commit was created.
- The web image was rebuilt and the `restaurant-clean` web service force-recreated before tests. Its normal startup logged “No migrations to apply.” `http://127.0.0.1:8600/` returned 302 to login; the login page returned 200. No authenticated manual UAT was performed.
- The named `REPORTS-AUDIT-R0-PROMPT.md` was not present in the checkout or session files. The existing lowercase `reports-audit-R0.md` is a historical audit of `restaurant-test`/port 8500 and was not treated as current evidence. This report follows the R0 scope available in the conversation summary; any requirements only present in the missing prompt remain unverified.

## 1. Route and source inventory

The project has no standalone `reports` Django app, `reports/views.py`, or `reports/urls.py`; `reports/services.py` contains shared calculations. Report URLs are wired in `store_system/urls.py` and restaurant order URLs in `restaurant/urls.py`.

| Surface | Route → view → template | Data, filters, and access |
|---|---|---|
| Restaurant dashboard | `/` → `restaurant.views.dashboard` → `restaurant/dashboard.html` | Active branch; defaults to local calendar date, supports a date range. KPIs, hourly sales, payment mix, top products, and order-type analysis. Requires one of `dashboard.view`, `restaurant.access`, `restaurant.manage_orders`. `store_system/urls.py:97`; `restaurant/views.py:220`. |
| Finance dashboard | `/finance/` → `finance.views.finance_dashboard` → `finance/dashboard.html` | Current-branch cashboxes, latest 20 cash movements, posted sales and purchases; no date filter. Requires `manage.manage_till`. `/finance/cashboxes/` redirects to the cashbox settings section. `store_system/urls.py:153`; `finance/views.py:208`. |
| Till management / blind close | `/finance/till/` → `till_management` → `finance/till_management.html` | Open till, operations, unresolved orders, and close action. Expected-cash totals and formula are shown only with `pos.view_till_variance`; cashier receives no expected-cash value in the normal close response. `finance/views.py:386`; `finance/services.py:93`. |
| Till receipt | `/finance/till/<id>/receipt/` → `till_receipt` → `finance/till_receipt.html` | Closed till receipt. Cashier can see the amount they entered; expected balance, variance, payment details, and cash-movement section are supplied/rendered only with `pos.view_till_variance`. `finance/views.py:640-662`; `templates/finance/till_receipt.html:43,82`. |
| Full till report / operation slip | `/finance/till/<id>/report/` → `till_full_report`; `/finance/till/operation/<id>/slip/` → `till_operation_slip` | Full report requires variance authority. Slip is available to its recorder, `manage.manage_till`, or `reports.view_tills`; the slip contains operation details, not expected cash or variance. 80mm browser-print layout. `finance/views.py:643,726`; `templates/finance/till_full_report.html:1`; `templates/finance/till_operation_slip.html:1`. |
| Till history | `/reports/tills/` → `tills_report` → `finance/tills_report.html` | Current branch; optional business-date range; includes open and closed sessions, cash activity, expected/actual cash, and variance. Requires one of `reports.view_tills`, `manage.manage_till`, `pos.end_of_day`, plus `pos.view_till_variance`. `finance/views.py:1089`. |
| End of Day | `/pos/end-of-day/` → `end_of_day`; `/pos/end-of-day/<id>/` → `end_of_day_report` → `finance/end_of_day.html` / `finance/end_of_day_report.html` | Close action validates open tills, unpaid invoices and unpaid orders. The report is a persisted business-date JSON snapshot; report access requires `pos.view_till_variance` and an EOD/report/management authority. Reopen, print audit and backup flows are available under separate authorities. `finance/views.py:801,988,1074`; `finance/services.py:975`. |
| Sales | `/reports/sales/` → `sales_report` → `finance/sales_report.html` | Posted, uncancelled invoices; calendar-date filters, product-category filter, returns and voids. Cost/profit are optional to `inventory.view_costs`. Requires `reports.view_sales`. `finance/views.py:1520`; `reports/services.py:366`. |
| Payments | `/reports/payments/` → `payment_report` → `finance/payment_report.html` | Posted, uncancelled invoice sales, restaurant payment tenders and returns grouped by method; calendar-date filters. Requires `reports.view_payments`. `finance/views.py:1488`; `reports/services.py:542`. |
| Voids and returns | `/reports/voids-returns/` → `voids_returns_report` → `finance/voids_returns_report.html` | Legacy and restaurant returns/voids; calendar-date, permitted branch, cashier, reason and category filters. Requires `reports.view_voids_returns`. Returns and voids have separately labelled amount bases. `finance/views.py:1176`; `reports/services.py:103,265`. |
| Inventory | `/reports/inventory/` → `inventory_report` → `finance/inventory_report.html` | Current-branch ledger balance by product/category; cost fields require `inventory.view_costs`. Inventory switch and `reports.view_inventory` are required. No date filter. `finance/views.py:1555`. |
| Inventory operations | `/inventory/` → movement list; `/inventory/reorder/`; `/inventory/spot-check/`; `/reports/cost-adjustments/` → cost history | Movement log, low-stock list, count/adjustment workflow and adjustment history. Current branch; cost adjustment history has optional date/search filters. Inventory routes are switch-gated and permission-gated. `inventory/views.py:24,49,85,203`. |
| Restaurant orders | `/restaurant/orders/`, `/restaurant/orders/export/excel/`, `/restaurant/orders/export/pdf/` → order list and exports | Current branch; date, status, order type and search filters. List is capped at 100; exports use the full matching queryset. Requires `restaurant.access` or `restaurant.manage_orders`. `restaurant/urls.py:9-14`; `restaurant/views.py:476,712,752`. |
| Sales and purchases transaction screens | `/sales/*`, `/purchases/*` → invoice list/create/detail/post/cancel/return views | These are transaction workflows, not dedicated sales-by-item or purchase-by-supplier reports. Retail-sales routes have their feature gate; purchase routes have the inventory module gate. `store_system/urls.py:127-137`; `sales/views.py:77,96`; `purchases/views.py:31,50`. |

## 2. Report capability coverage

`EXISTS` means there is a report or summary surface; it does not certify accounting suitability. `PARTIAL` means the underlying records or a limited summary exist without the requested analytical report. `MISSING` means no corresponding report surface was found. `BROKEN` is used for a calculation defect or unusable output.

| Capability | Status | Evidence / limitation |
|---|---|---|
| Sales and payment totals, date filtering | EXISTS | Sales and Payments reports. Both are aggregate reports, not daily trend tables. Calendar-date fields differ by source; see §3. |
| Shift/till reconciliation and End of Day | EXISTS | Till and EOD reports include opening, cash sales/refunds, Pay-In, Pay-Out, Cash Drop, expected/actual, and variance. EOD snapshots are immutable per revision. |
| Cashbox statement | PARTIAL | Finance dashboard shows cashbox balances and only the latest 20 movements; there is no full date-filtered cashbox statement. |
| Sales by branch | PARTIAL | Branch-scoped data uses the active branch. Voids & Returns has a permitted-branch selector; no consolidated branch comparison report exists. Live data has one branch, so cross-branch results are not verified. |
| Sales by item / top sellers | PARTIAL | EOD has an item table and the restaurant dashboard has a top-products list. There is no full-period item sales report. |
| Sales by category | PARTIAL | Category filters restrict the Sales summary but do not produce a category-grouped breakdown. |
| Sales by cashier | PARTIAL | Voids & Returns has cashier activity. There is no sales-by-cashier report; till ownership and payment actor are available only as partial proxies. |
| Sales by hour | BROKEN | Restaurant dashboard hourly values add VAT to `net_total` (which already includes VAT) and add returns rather than subtracting them. |
| Discounts and comps | PARTIAL | Sales and till/EOD summaries show totals and counts; there is no full approver/reason analysis report. |
| Payment methods | EXISTS | Payments report uses recorded restaurant tenders and return allocation; historical fallback invoices are shown by their invoice payment method. |
| Voids and returns | EXISTS | Includes both legacy and restaurant sources, branch/cashier/reason filters, and separate return/void totals. Return-waste disposition is not represented (see F4). |
| Inventory movement / stock balance / reorder | EXISTS | Ledger movement list, balance report and reorder list exist while inventory is enabled. Current report valuation is a current-price estimate, not historical inventory valuation (F5). |
| Stock variance | PARTIAL | Spot checks create adjustment movements and cost-adjustment history shows changes; no separate stock-count report preserves expected-versus-counted values as a first-class record. |
| Food/recipe cost and COGS | PARTIAL | A Sales “Cost” and “Profit” can be calculated from current product purchase prices. There is no historical cost snapshot or recipe-consumption COGS report. |
| Supplier statement / purchases by supplier | MISSING | Purchase invoices retain supplier and line data, but no supplier statement, payable ledger, or supplier-grouped purchase report exists. |
| P&L / expense report | MISSING | The finance dashboard subtracts posted purchases from posted sales; it is not a P&L and has no categorized expense ledger. Till Pay-Outs are cash movements, not a general expense ledger. |
| VAT report | PARTIAL | Sales and EOD show VAT totals; no rate-wise tax return or filing report was found. |
| Waste/spoilage | PARTIAL | Restaurant void rows show waste status. Restaurant return-line waste is absent from the shared return rows and waste totals. |
| Till reopen/reprint audit report | PARTIAL | Reopen and print/reprint actions are audited, but there is no dedicated searchable audit-report screen. |

## 3. Calculation, date, and access rules

- Shared report filters use local calendar-date bounds (`created_at__date`) and default to all time when no date bounds are submitted. Sales use invoice creation time, restaurant payments use payment creation time, returns use return-document creation time, and voids use void creation time. `reports/services.py:33`; `finance/views.py:124,1488,1520`.
- Till sessions and EOD use `business_date`, not calendar date. The EOD template explicitly warns that calendar-date Sales/Payments totals may differ when a business day crosses midnight and reports linked after-midnight invoices/payments. `finance/services.py:93,975`; `templates/finance/end_of_day_report.html:31,34`.
- Sales, Payments, Sales report costs, and Inventory report costs are permission-gated. Till receipts hide full cash details unless the user has `pos.view_till_variance`; the cashier receipt otherwise shows only their entered closing amount. Existing tests also assert that expected cash and variance are absent. `accounts/authorities.py:13,80-85`; `finance/views.py:619,726,988,1488,1520,1555`; `finance/tests_cashier_cycle.py:1208`.
- In the live database, all eight inspected report/variance permission codes are active. Role grants observed: **Cashier:** none of those codes; **Accountant:** `reports.view_tills`, `pos.view_till_variance`; **Manager:** `reports.view_tills`, `pos.view_till_variance`. No current role grants Sales, Payments, Voids & Returns, Inventory, Cost Adjustments, or `inventory.view_costs`. Confirm intended role access before UAT. These are database grants, not an assertion that the current role design is wrong.
- Generic export buttons are client-side: Excel downloads the rendered page as HTML with an `.xls` extension; PDF opens the browser print dialog. Restaurant order Excel has a separate workbook export. Physical printer output was not verified. `templates/shared/export_toolbar.html:1`; `static/js/document-exports.js:10,43,51-57`; `restaurant/views.py:712`.

## 4. Findings

| ID | Severity | Finding and impact | Evidence |
|---|---|---|---|
| F1 | HIGH | **Restaurant dashboard sales values are not reconcilable.** `SalesInvoice.net_total` already includes service and VAT (`sales/services.py:60`); the dashboard adds VAT again and adds returns to “Net Sales”. “Net Payments” then algebraically reduces to the pre-adjustment `sales_total`, so refunds do not reduce it. Its return query reads only legacy `SalesReturn`, not restaurant `OrderReturn`. The hourly chart also adds VAT a second time and adds returns as positive sales. The live DB has 1 restaurant return and 0 legacy returns, so the dashboard return KPI would omit that return. | `restaurant/views.py:243,251,265,271-292`; `templates/restaurant/dashboard.html:720-775,851-853`; live DB counts in §5. |
| F2 | MEDIUM | **EOD product return quantities/amounts omit restaurant returns.** `item_sales` builds returned product totals only from `SalesReturnItem`, while restaurant returns are stored in `OrderReturnItem`. EOD refund totals can include the restaurant return while the product-level returned quantity/amount remains understated. The current live return is on the open date, so no closed live EOD demonstrates this discrepancy. | `finance/services.py:1133-1144`; `restaurant/models.py:1330,1427`; EOD item table `templates/finance/end_of_day_report.html:142-164`. |
| F3 | MEDIUM | **Sales cost/profit are estimates, not historical COGS.** Sales report cost is sold quantity × current `Product.purchase_price` less returns at current price. `SalesItem` has no cost snapshot. Inventory report likewise values on-hand quantity at current product purchase price rather than inventory-layer costs. Do not treat these values as accounting-grade profit/valuation. | `reports/services.py:479-508`; `sales/models.py:167`; `finance/views.py:1555`; `products/models.py:76`. |
| F4 | MEDIUM | **Waste from returns is missing in Voids & Returns.** Restaurant void rows include `is_waste`; return summary rows do not include `OrderReturnItem.disposition`/`waste`. The template's Waste column therefore shows a dash for return lines, and the totals do not give a waste quantity/value. | `reports/services.py:103-180`; `templates/finance/voids_returns_report.html:155-204`; `restaurant/models.py:1427`. |
| F5 | MEDIUM | **A historical EOD snapshot lacks consolidated totals.** Live EOD record 1 (2026-11-06) has three till summaries but no `summary.totals`; the report template defaults missing totals to zero. This is a stored-data/versioning issue, not verified as a current close-path failure. Avoid presenting the consolidated zeroes as actual totals. | `templates/finance/end_of_day_report.html:62-70`; live DB snapshot details in §5. |
| F6 | LOW | **Finance “Net activity” is not profit or P&L.** Its value is posted invoice net totals minus posted purchase invoice totals; it excludes expenses, COGS, inventory valuation, and other financial adjustments. | `finance/views.py:208-245`; `templates/finance/dashboard.html:1-55`. |
| F7 | LOW | **Generic report export labels overstate the output format.** “Export to PDF” invokes `window.print()`, and “Export to Excel” creates an HTML document downloaded as `.xls`; neither is server-generated PDF/XLSX. | `static/js/document-exports.js:10-45,50-57`. |

## 5. Live data snapshot and reconciliation

Read-only PostgreSQL snapshot on 2026-11-09, one branch:

| Record type | Count / current value |
|---|---:|
| Sales invoices | 9 |
| Legacy SalesReturn / SalesVoidItem | 0 / 0 |
| Restaurant OrderReturn / RestaurantOrderItemVoid | 1 / 2 |
| Inventory movements | 0 |
| Till sessions / currently open tills | 6 / 1 |
| Till cash operations (PAY_IN, PAY_OUT, CASH_DROP) | 0 |
| Unpaid/open restaurant orders | 0 |
| `inventory_enabled` / `inventory_block_negative_stock` | `True` / `False` |

Live EOD records exist for 2026-11-06, 2026-11-07 and 2026-11-08. On 2026-11-08, the one till has opening 100.00 + cash sales 1,511.59 − cash refunds 0 + Pay-Ins 0 − Pay-Outs 0 − Cash Drops 0 = expected 1,611.59; actual is 1,000.00 and recorded variance is −611.59. This is internally consistent with the stored formula, but is a shortage, not an independent proof of source completeness. No live EOD contains a return or cash operation; live data therefore cannot validate a combined restaurant-return/cash-operation close.

The test suite does provide a two-till EOD reconciliation fixture with sales, legacy refunds and all three cash-operation types:

| Till | Opening | Cash sales | Refund | Pay-In | Pay-Out | Cash Drop | Expected = actual |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1 | 100.00 | 50.00 | 5.00 | 5.00 | 3.00 | 2.00 | 145.00 |
| 2 | 200.00 | 30.00 | 10.00 | 10.00 | 4.00 | 6.00 | 220.00 |
| **Day** | **300.00** | **80.00** | **15.00** | **15.00** | **7.00** | **8.00** | **365.00** |

The day formula is `300 + 80 - 15 + 15 - 7 - 8 = 365`; the test checks both per-till and EOD expected/actual totals and the three operation totals. This fixture uses legacy `SalesReturn`; restaurant return/tender reconciliation is tested separately, not in the same EOD fixture. `finance/tests.py:1761-1876`; `finance/tests.py:1008`.

## 6. Data model availability and gaps

- Sales invoices store subtotal, discount, tax rate/amount, service charge, total, payment method/status, posting/cancellation state, timestamps and optional till. Sales items store product, quantity, unit price and line total, but no historical cost. `sales/models.py:21,167`.
- Restaurant orders store order type, table snapshot, guest count and discount/tax/service parameters. Payments/tenders store payment actor, method, amount and optional cashbox. Return documents store method, reason, total/cash-refund amounts and approver; return lines store allocations and stock/waste disposition. `restaurant/models.py:415,1238,1302,1330,1427`.
- Inventory movements store branch, product, movement type, in/out quantity, resulting balance, optional unit cost and actor. Product purchase price and minimum stock are available; the live ledger currently has no rows. `inventory/models.py:10`; `products/models.py:76`.
- Purchase invoices and items store supplier and purchase line values. Posting records a cash payment from a cashbox; there is no supplier payable/statement ledger or categorized expense model in the reviewed surfaces. `purchases/models.py:8,53`; `purchases/services.py:13,45`.
- Till sessions, operations and EOD snapshots provide business date, cashier, cash activity, expected/actual/variance, reopens and revision history. Audit events exist for till/EOD and report prints, but no general audit-report UI was found. `finance/models.py:74,149,222`; `finance/services.py:678,975`; `finance/views.py:336`.

## 7. Tests and verification

After rebuilding and force-recreating `restaurant-clean` web, ran the following without `--parallel`:

`python manage.py test finance.tests.PaymentReportTests finance.tests.SalesReportTests finance.tests.RestaurantReportsReconciliationTests finance.tests.InventoryReportTests finance.tests.TillWorkflowTests finance.tests.EndOfDayTests finance.tests_cashier_cycle.TillAuthorizationAndLeakageTests finance.tests_cashier_cycle.CashierCyclePhase2CReportTests restaurant.tests.RestaurantReportsNavigationTests --noinput`

**Result: 68 tests, 68 passed, 0 failures/errors; Django system check clean.**

| Test group | Tests | Result |
|---|---:|---|
| Payments report | 5 | Pass |
| Sales report | 10 | Pass |
| Sales/payment/restaurant-return reconciliation | 4 | Pass |
| Inventory report | 2 | Pass |
| Till workflow | 12 | Pass |
| End of Day | 11 | Pass |
| Till authorization and leakage | 10 | Pass |
| Cashier-cycle report/date/reconciliation | 10 | Pass |
| Restaurant report navigation | 4 | Pass |

The `reports` helper module has no separate tests; its relevant calculations are exercised through the Finance report test classes. The test suite does not cover the restaurant dashboard metric formulas or EOD product return rows for `OrderReturnItem`.

## 8. Proposed follow-up (no changes made in R0)

1. Correct restaurant dashboard net sales, net payments, hourly chart and return sources; add tests using both `SalesReturn` and `OrderReturn`.
2. Include restaurant return lines in EOD item-level sold/returned quantities and values; add an EOD test combining `OrderReturnItem` with cash operations.
3. Decide and document cost valuation/COGS and supplier payable requirements before presenting Sales “Profit” or inventory “Total Cost” as accounting figures.
4. Version/validate historical EOD JSON; render missing legacy totals as unavailable rather than zero, without rewriting closed snapshots absent approval.
5. Decide the intended report-permission mapping for Cashier, Accountant and Manager and validate it with named UAT roles.
6. If export formats are acceptance-critical, replace the generic browser-print/HTML `.xls` actions with true exports and test output contents.

## 9. Not verified

- Authenticated manual UAT on 8600, report permission behavior using real named UAT users, or cross-branch output (only one branch exists).
- A live EOD containing restaurant returns plus Pay-In, Pay-Out and Cash Drop in the same business day.
- Physical printer connectivity/output, PDF/XLSX file interoperability, and large-volume performance/query plans.
- Inventory balance/cost correctness against production stock (the live movement ledger is empty).
- Any requirement that may have been specified only in the missing `REPORTS-AUDIT-R0-PROMPT.md`.
