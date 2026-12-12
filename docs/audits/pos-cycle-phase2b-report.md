# POS Cashier Cycle — Phase 2B Report

## R-B finality update

The reopen controls and revision/supersession behavior described in this historical Phase 2B report were later removed. R1 removes both reopen permissions, routes, services, and UI controls; R2 removes End-of-Day revisions/supersession and enforces one snapshot per business date; R3 protects closed TillSession/OpenOfDay and all EndOfDay records at model, service, QuerySet, and Admin levels. Migrations `accounts.0014_remove_pos_reopen_permissions`, `finance.0012_one_end_of_day_per_business_date`, and `finance.0013_closed_records_are_protected` must be applied on lab and stage. Reopening is not a recovery path.

Date: 2026-11-06  
Runtime: `restaurant-clean`, `http://127.0.0.1:8600`  
Branch: `pos-cashier-cycle`

## Scope and outcome

Implemented the automatic business-day cycle, single-open-till protections, blind close, order transfer, reopening controls, and audit events. The manual `open_of_day` page and `pos.open_day` permission remain as a fallback. No role mappings or printer settings were changed.

The approved cash-ledger formula is preserved: opening float + cash sales − cash refunds + pay-ins − pay-outs − cash drops. No pay-in, pay-out, or cash-drop screens or flows were added. The owner should align POS-CYCLE-01 section 5 and POS-CYCLE-03 with this approved formula; spec files were not edited.

## Backup, migration, and runtime

- Before the migration rebuild, a PostgreSQL dump outside the repository was verified at `/home/sherif/restaurant_clean_backup_2026-11-06_2b_prebuild.sql`: 286,935 bytes, beginning with `-- PostgreSQL database dump`.
- The read-only constraint preflight found no existing till/day/End-of-Day rows or duplicate groups conflicting with the new constraints.
- Migration `finance.0011_business_day_cycle` applied successfully on 8600. It adds End-of-Day revisions/supersession, OpenOfDay lifecycle status and nullable business date, and normalizes existing day rows before adding constraints.
- The database migration is data-safe and reversible for schema changes; its data-normalization reverse is a no-op.
- The web service and kitchen printer worker are running; `finance.0011_business_day_cycle` is applied; startup logs showed no migrations pending or traceback; `http://127.0.0.1:8600/` returned HTTP 302.
- No volumes were deleted.

### Constraints

- Existing `one_open_till_per_user`: partial unique constraint on `TillSession.opened_by` where `status="OPEN"` (migration 0003).
- `one_active_business_day_per_branch`: unique `OpenOfDay.branch` where status is `READY` or `OPEN`.
- `unique_end_of_day_revision`: unique End-of-Day `(branch_reference, business_date, revision)`.
- `one_active_end_of_day_per_branch_date`: unique End-of-Day `(branch_reference, business_date)` where `is_superseded=False`.

The service also locks the branch and cashier during till opening and checks for an existing open till. End of Day remains blocked by open tills and unpaid invoices/orders. Voided/cancelled orders do not block close. Transfers require a target cashier with an open till in the same branch and write an audit event. Till/day reopen requires the corresponding permission, a reason, and an audit event.

## Files changed

- `docs/audits/pos-cycle-phase2b-report.md`
- `accounts/management/commands/seed_pos_cycle_uat.py`
- `accounts/tests_cashier_cycle.py`
- `core/middleware.py`
- `finance/forms.py`
- `finance/migrations/0011_business_day_cycle.py`
- `finance/models.py`
- `finance/services.py`
- `finance/tests.py`
- `finance/tests_cashier_cycle.py`
- `finance/views.py`
- `restaurant/services.py`
- `sales/pos_views.py`
- `sales/services.py`
- `store_system/urls.py`
- `templates/finance/end_of_day.html`
- `templates/finance/end_of_day_report.html`
- `templates/finance/till_management.html`
- `templates/finance/till_receipt.html`
- `templates/finance/tills_report.html`
- `templates/layouts/base.html`

`finance/tests.py` was updated to use an open business date for the till-close calculation and to assert the intended READY-to-OPEN transition. Existing documentation/spec files were not modified; this report is new.

The approved dev-only seeder creates `uat_cashier1` and `uat_cashier2` with the existing `casher` role and MAIN membership. It did not modify `cashier2`, the `casher` role, or manager/accountant mappings. The seeder and UAT accounts must be removed before client delivery. Passwords are intentionally not recorded here.

## Automated tests

- Required full run: `docker compose -p restaurant-clean -f compose.restaurant.yaml exec -T web python manage.py test finance accounts restaurant --noinput`
- Result: **202 tests passed; 2 skipped** (1,094.348 seconds).
- The two lifecycle regression tests passed separately after correcting their stale date/lifecycle assumptions.
- `makemigrations --check --dry-run` and Django system checks passed.

## Live UAT on 8600

All checks used the designated non-superuser identities; no Admin superuser was used. Runtime HTTP requests used session-authenticated requests for those accounts; username/password login itself was not tested. HTTP 200 below is the rendered form/page response where an expected validation error is displayed.

| Scenario | Identity | Result |
|---|---|---|
| U2 — create an order without an open till | `uat_cashier2` | **PASS.** A valid POS order submission returned HTTP 200 with the no-open-till warning and open-till action; no order was created. |
| U3 — open till and bootstrap day | `uat_cashier1` | **PASS.** Till opened; the business day became OPEN on 2026-11-06 and the till linked to the same branch/date. |
| U4 — open a second till | `uat_cashier1` | **PASS.** Rejected; cashier retained exactly one open till. |
| U5 — second cashier opens a till | `uat_cashier2` | **PASS.** Opened a till in the same branch. |
| U6 — cash/card payments and refund | `uat_cashier1` | **PARTIAL.** Cash and card orders were created, paid, and linked to the cashier’s till. The return attempt was rejected; no return was created because the `casher` role lacks `restaurant.can_process_returns`. No role mapping was changed. |
| U7 — close with an unpaid order | `uat_cashier1` | **PASS.** Close was blocked, the order was shown, and transfer was offered. |
| U8 — transfer to a cashier without an open till | `uat_cashier1` / `uat_cashier2` | **PASS.** After closing cashier2’s till, transfer to that closed till was rejected and the order remained with cashier1. Cashier2 then opened another till for U9. |
| U9 — transfer to cashier2 | `uat_cashier1` | **PASS.** The unpaid order moved to cashier2’s open till; `ORDERS_TRANSFERRED` audit entry exists. The order was later paid by cashier2. |
| U10 — blind close and receipt | `uat_cashier1` | **PASS.** Till closed. Cashier receipt HTTP 200; page source contained no expected-cash or variance labels/figures. |
| U11 — negative and text close amounts | `uat_cashier1` | **PASS.** Both values were rejected; till remained open and neither response exposed expected cash or variance. |
| U12 — close again after confirmation | `uat_cashier1` | **PASS.** No till reopened; the cashier had zero open tills after the close. |
| U16 — End of Day with cashier2 till open | `manager1` | **PASS.** End of Day was blocked; no EndOfDay record was created. |
| U17 — close cashier2 till and perform End of Day | `uat_cashier2`, then `manager1` | **PASS.** End of Day completed; consolidated report returned HTTP 200 and included both cashiers. It listed three till sessions because U8 intentionally closed and reopened cashier2’s till. |
| U18 — next day READY then OPEN | `manager1`, then `uat_cashier1` | **PASS.** End of Day created READY; opening the next till promoted it to OPEN for 2026-11-07 and linked the till to that date. |

### Additional authorization and manager checks

- A direct backend request by a test user holding `reports.view_tills` but not `pos.view_till_variance` returned 403. This is covered by `test_blind_close_and_variance_report_permissions`; the `tills_report` view also requires both authorities.
- `manager1` received HTTP 200 for `restaurant:pos`, till management, full tills report, and End of Day. The sidebar displayed links to all four.
- The manager role lacks `restaurant.access` and `manage.manage_till`. The requested screens remain accessible through its other authorities, but `/finance/` returned 403. No manager mapping change was made.
- The accountant role has `reports.view_tills` and `pos.view_till_variance`; its mapping was not changed.

## Printing and leakage audit

- Cashier till management and receipt output did not expose expected cash, variance, or movement components. The manager’s full till report included variance information.
- The initial device-count probe used the wrong case for the device type. The actual database has two active kitchen printers.
- POS UAT order creation queued three kitchen jobs. The running worker attempted them; all three ended `FAILED` after five attempts with `TimeoutError`. The failed jobs and printer configuration were left untouched. No further UAT orders were created after the timeouts.
- No physical print was verified. The report does not claim that tickets reached a printer.

## Permissions requiring owner decision

- `manager1` lacks `restaurant.access` and `manage.manage_till`. The requested pages are accessible through the other assigned authorities, but the finance dashboard is not. Do not change the manager mapping without owner approval.
- The cashier refund in U6 is blocked by missing `restaurant.can_process_returns` in the `casher` role (and the current manager mapping). Do not change either role mapping without owner approval.
- The manual Open-of-Day fallback remains enabled. When a READY day exists, either the automatic first-till flow or the manual page opens that same day; when an OPEN day exists, the fallback reports that it is already open. The fallback was not removed.

## Final runtime state and caveats

- The 2026-11-06 business day is CLOSED and has an End-of-Day report.
- The 2026-11-07 business day is OPEN with an open till for `uat_cashier1`, as exercised by U18.
- The two cash/card test orders are paid; the transferred order is paid; no refund was created.
- Three failed kitchen print jobs remain in the database. Physical printing is unverified.
- The repository had pre-existing `db.sqlite3` modification and `db_backup_*.sqlite3` deletions. They were not read or modified for this task; no staging, restore, stash, or commit operation was run.
