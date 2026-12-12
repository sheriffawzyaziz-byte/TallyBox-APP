# 01 — Cashier Workflow Specification

## 1. Business flow (start of day to end of day)

1. Cashier signs in and opens the POS screen (`restaurant:pos`).
2. A business day must be available (see section 3). The cashier opens a new till (cash drawer session).
3. While a till is open, the cashier creates orders and takes payments. Every sale and payment is linked to the cashier's open till.
4. At end of shift the cashier closes the till using a BLIND CLOSE (section 5).
5. After confirmation, the cashier sees and prints one comprehensive report for that till (80mm or A4); there is no separate cashier receipt.
6. After all tills are closed, an authorized user performs End of Day. A consolidated End-of-Day report is produced (80mm).
7. A new business day is created automatically in state READY (section 3).

## 2. Decisions (final)

| # | Decision |
|---|----------|
| D1 | A business day is required to open a till. An open till is required for any sale or payment. |
| D2 | Multiple cashiers may have tills open in parallel in the same branch. Each cashier may have only ONE open till at a time. |
| D3 | After End of Day, a new day is auto-created in state READY and becomes OPEN automatically on the first till opening. No manual "open day" step in the normal flow. |
| D4 | Till close is BLIND (section 5). Cashier enters only the total actual cash. No denomination counting. |
| D5 | Any shortage/overage is recorded and shown in management reports. No manager approval is required. It is written to the audit log. |
| D6 | A till with open/unpaid orders cannot be closed until each such order is settled or transferred to another cashier who has an open till. Transfers are audited. |
| D7 | Reports print on the cashier's 80mm thermal printer. They are also viewable on screen. |
| D8 | Deferred (out of scope): Pay-in, Pay-out, Cash Drop, X report. |

## 3. Business day state machine

States: `READY` -> `OPEN` -> `CLOSED`.

- `CLOSED` is terminal for that day record. A closed day is immutable.
- On End of Day success: mark current day `CLOSED`, then create the next day in `READY` (same branch/company scope as existing models).
- `READY` -> `OPEN` happens automatically inside the same transaction as the first successful till opening of that day.
- BUSINESS DATE RULE (approved; the restaurant sometimes closes before midnight and sometimes after):
  - A day that is OPEN stays OPEN until End of Day, regardless of the calendar date. Tills opened after midnight while the day is OPEN belong to that same day and carry its business date.
  - End of Day closes the day under ITS OWN business date, never the calendar date of the moment of closing. Closing at 02:00 on Nov 7 closes business date Nov 6.
  - The next day is created READY without a final date. When its first till opens, the date assigned is `max(local calendar date at that moment, last closed business date + 1 day)`.
  - Examples: close 23:30 Nov 6 -> first till on Nov 7 gets Nov 7. Close 02:00 Nov 7 (for Nov 6) -> first till at 18:00 Nov 7 gets Nov 7. Close 18:00 Nov 6 and a till opened the same evening -> Nov 7 (accepted edge case: one End of Day per business date). Restaurant closed Nov 7-8, first till on Nov 9 -> Nov 9 (never a stale date).
  - The business date is shown prominently on the till screen, till reports and End-of-Day report, together with the real opened/closed timestamps.
  - If an OPEN day is older than the calendar date by more than one day, show a warning (do not block).
- Opening a till while the day is `CLOSED` or no day exists in a usable state: rejected with a clear message.
- `CLOSED` is terminal: a business day cannot be reopened, edited, or deleted by any user, including a superuser. There is no reopen permission or reopen workflow.
- Keep the existing manual `open_of_day` page and `pos.open_day` permission working as a fallback. It may open a READY day; the normal first-till flow opens that same READY day automatically. Neither path may reopen a CLOSED day.

## 4. Sale gating (backend enforced)

Creating a restaurant order or recording a payment is rejected unless ALL are true:
1. Business day is OPEN or READY (READY becomes OPEN on till open, so effectively a till must be opened first).
2. The acting cashier has an OPEN till in the current branch.

On rejection:
- The POS screen shows a clear warning: "No open till. Open a new till first." with a button/link to open a till (respecting the open-till permission).
- Enforcement must live in the service/view layer used by restaurant order creation AND payment recording AND any API/AJAX endpoints. Not only in the template/JS.
- If the user lacks permission to open a till, the message says so and does not show the button.

## 5. Blind close (till close)

Rules:
- Blindness applies only before the cashier confirms the counted cash. While the till is OPEN, including the close screen, a cashier NEVER sees expected cash, variance, cash sales/totals, or a running cash balance. This applies to HTML, hidden inputs, JavaScript, JSON/context data, form help text, validation errors, and other cashier-accessible screens/endpoints.
- In particular, a cashier-visible Pay-Out/Cash Drop validation error must not reveal the amount of cash available in the till. Management screens may show open-till figures only to users with `pos.view_till_variance`.
- The cashier enters the total actual cash amount and presses "Confirm close".
- Validation: reject negative or non-numeric values with a GENERIC message (no expected amount mentioned).
- On confirm, the backend computes: `expected = opening_float + cash_sales - cash_refunds + pay_ins - pay_outs - cash_drops` (approved formula: this is the existing ledger calculation; always computed from the ledger source of truth, never from a stale snapshot. Pay-in/pay-out/cash-drop remain deferred as NEW features, but existing ledger movements of those types are included in expected cash), then `variance = actual - expected` (negative = shortage, positive = overage).
- Store: actual, expected, variance, closed_by, closed_at.
- After confirmation the till is closed and the cashier cannot edit, recount, or close it again. A repeated close request is rejected.
- `CLOSED` is terminal: a till cannot be reopened, edited, or deleted by any user, including a superuser. There is no reopen permission or correction workflow on the closed till.
- A later return against a closed till is processed from a manager's new open processing till. The processing till may have negative expected cash; display the negative value plainly without clamping it to zero. Record the return and audit trail against the processing till.
- Immediately after successful close, redirect to and automatically print/show the single comprehensive report for that till. It includes expected cash, counted cash, and variance labelled `SHORTAGE`, `OVERAGE`, or `BALANCED`.
- The cashier can view and reprint the full report only for their own CLOSED till. Other tills' full reports and figures require `pos.view_till_variance`. Each reprint writes `REPORT_REPRINTED` and the printed copy carries a clear copy/reprint marker.
- There is no separate minimal cashier receipt. Remove the old minimal receipt and the sentence "Variance is reported to management."
- Order of checks: (a) open/unpaid orders check and transfer step first (it does not reveal cash figures), (b) then cash entry, (c) then confirmation.

## 6. Open-order handling at till close

- List the till's open/unpaid orders.
- Each must be paid, or transferred to another cashier who has an open till in the same branch.
- Transfer to a cashier without an open till is rejected.
- Transfer is atomic and audited (order, from cashier, to cashier, time).
- Voided/cancelled orders are not blocking. Verify existing order status values and report them.

## 7. End of Day

Blocked if any of:
- Any till is still open in the branch for that day.
- Any open/unpaid/pending order exists (existing pending-invoice check must remain).
- If no till session exists for the business day, End of Day requires a manager with `pos.end_of_day` to explicitly approve a zero-till override and provide a mandatory reason. Record the reason in the immutable report snapshot and audit log. Automatic End of Day must never apply this override.

On success:
- Close the day, generate its immutable consolidated report snapshot, and create the next READY day. Store one End-of-Day record per branch and business date; there are no revisions or superseded snapshots.
- Write audit entry.
- Existing backup behavior (`end_of_day_backup`) must keep working.
- A CLOSED day and its End-of-Day snapshot are terminal and cannot be reopened, edited, or deleted, including by a superuser or through Django Admin.

## 8. Concurrency and integrity

- Opening a till, closing a till, End of Day, and order transfer run in transactions with row locks (`select_for_update`) where race conditions are possible (e.g., two simultaneous till opens for one cashier; End of Day while a payment is being posted).
- Enforce one-open-till-per-cashier with a database constraint if feasible (partial unique constraint), plus a service-level check.

## 9. Phase 1 verification checklist (report EXISTS / MISSING / BROKEN with file:line)

- A. Cashier access to `restaurant:pos` and the permission check.
- B. Till opening: permission, opening float, link to cashier + branch + business day, block a second open till for the same cashier.
- C. Sale gating in the backend (order creation and payments in `restaurant`).
- D. POS warning message with link/button to open a till.
- E. Till close: cash input, expected computation, variance, open-order block, order transfer.
- F. Leakage audit: does the close page, `till_receipt`, context, JSON or errors expose expected/variance to the cashier?
- G. Till report content versus spec 03; 80mm printing support.
- H. End of Day: blocking rules, consolidated report content.
- I. Auto-day cycle (READY -> OPEN -> CLOSED -> next READY) versus the current manual `open_of_day`.
- J. Existing permissions (table `Permission`, `module_name`, tab "other POS authorities") and which codes already exist.
- K. Audit log coverage for every event in spec 02.
- L. Stale references to `pos` / `pos_submit` in Python and templates.
- M. Which models/fields exist for tills, till sessions, days, end-of-day records (names, constraints).
