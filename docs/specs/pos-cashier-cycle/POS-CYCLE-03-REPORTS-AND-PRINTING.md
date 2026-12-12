# 03 — Reports and Printing (80mm thermal)

## 1. General printing rules

- Target: the cashier's 80mm thermal receipt printer (approx. 42-48 characters per line in the standard font). Narrow single-column layout. NO wide tables, no multi-column grids.
- Reuse the existing printing infrastructure (`RestaurantDevice`, print jobs, `RestaurantDocumentPrint`, kitchen printer worker or its document-print equivalent). Verify what already supports non-kitchen documents; extend minimally. Do not create a parallel print system.
- If no printer is configured or reachable: show the report on screen with a print-friendly 80mm CSS layout (`@media print`, width about 80mm) and a clear notice. Printing failure must never block closing a till or the day. Failed print jobs must be retryable ("Reprint").
- Right-to-left (Arabic) and English support following the existing `LANGUAGE_CODE` convention. Monetary values use the system currency (EGP) with 2 decimals.
- Every printed report includes: company/branch name, report title, date/time printed, printed by.

## 2. Single comprehensive till closing report

- There is one comprehensive till closing report, not a separate/minimal cashier receipt.
- While the till is OPEN, including the close screen, no cashier-visible screen, response, context, JSON, hidden field, help text, or validation error may disclose expected cash, variance, cash sales/totals, or a running cash balance. In particular, cash-availability errors must use generic wording.
- After the cashier submits the counted cash and confirms, the till closes. Redirect to the report for that till and automatically open the browser print dialog. The cashier cannot edit or recount after viewing the result.
- The report is visible to the cashier only for their own CLOSED till. A cashier cannot access another cashier's report (403/404). Viewing other tills' reports requires `pos.view_till_variance`. A CLOSED till and its report are final: no user, including a superuser, may reopen, edit, or delete them.
- Report content:
  - Header: branch, cashier, till id, business date, opened at, closed at, printed by/at, and a clear reprint/copy marker.
  - Opening cash.
  - Sales by payment method, with counts and amounts, and total.
  - Discounts.
  - Refunds by method, with count, amount, and reasons; do not silently net them against sales.
  - Voids and comps, with counts and amounts.
  - Orders count.
  - Every cash operation (Pay-In, Pay-Out, Cash Drop), with time, amount, reason, and user.
  - Expected-cash formula printed line by line: `opening + cash sales - cash refunds + PAY_IN - PAY_OUT - CASH_DROP`.
  - Counted cash and variance clearly labelled `SHORTAGE`, `OVERAGE`, or `BALANCED`.
  - Signature lines for cashier and accountant/manager.
- Use one shared report template for an 80mm browser-print layout and a readable A4 print layout. Printing/reprinting is audited; each reprint writes `REPORT_REPRINTED` and marks the copy. Printer or browser print failure never undoes or blocks till close.
- Remove the old minimal receipt and the sentence "Variance is reported to management."

## 3. Till report access and management

The same comprehensive report serves the cashier and management. The cashier's own closed till is accessible without `pos.view_till_variance`; another cashier's till remains restricted to that permission. Management's till listing and End-of-Day report remain management-restricted. Figure calculations must match `till_session_totals` and the corresponding End-of-Day till rows.

## 4. End-of-Day report (management, `pos.end_of_day` or report permission)

1. Header: branch, business date, closed at, closed by
2. Number of tills, and for EACH till: cashier, opened/closed times, net sales, actual cash, variance (marked SHORTAGE/OVERAGE/BALANCED)
3. Totals across all tills: gross sales, discounts, refunds, voids, comps, tax, service, net sales
4. Totals by payment method
5. Total shortage, total overage, net variance
6. Count of orders by status (completed, cancelled/void)
7. Footer: report id, "Day closed", next day created as READY

Rules:
- Totals must be computed from the same ledger/source of truth used by existing reports (`reports/services.py`, finance ledger), so numbers reconcile with Payments/Sales reports. Add reconciliation tests (see spec 04).
- The report is immutable after day close (re-printing shows the same data snapshot/recomputation that yields identical numbers; verify and report which approach the code uses).
- There is exactly one End-of-Day snapshot per branch and business date. Revisions and superseded snapshots are not used; the snapshot cannot be edited or deleted.
- A return related to an already closed till is recorded on a manager's new open processing till. Its expected cash may be negative and must be shown as a negative amount, never clamped to zero.

## 5. Screen versions

The single till report and End-of-Day report have on-screen versions. The single till report follows the own-closed-till/management access rules above. The End-of-Day report requires the proper management permission. The open-till close flow remains blind until confirmation; after confirmation the cashier sees the full report for their own till.
