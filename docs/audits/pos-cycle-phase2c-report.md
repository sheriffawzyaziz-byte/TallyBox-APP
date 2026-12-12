# POS Cashier Cycle — Phase 2C Report

## R-B finality update

This report's earlier references to reopen audit events and reopen tests describe the pre-R-B behavior and are superseded. There is no reopen route, permission, service, or audit event now. Closed tills/days and End-of-Day snapshots are immutable; each branch/business date has one EOD snapshot. A manager processes a later return from a new processing till, where negative expected cash is preserved. Apply migrations `accounts.0014_remove_pos_reopen_permissions`, `finance.0012_one_end_of_day_per_business_date`, and `finance.0013_closed_records_are_protected` on lab and stage.

Date: 2026-11-07  
Runtime: `restaurant-clean`, `http://127.0.0.1:8600`  
Branch: `pos-cashier-cycle`

## Scope and outcome

Implemented business-date-correct till and End-of-Day reporting, the cashier close receipt, the management full till report, the consolidated End-of-Day snapshot, browser-based 80mm layouts, and remaining report audit events. Sales, Payments, and Voids/Returns date filters remain calendar-date based as approved. No existing shared report code, spec, or `RestaurantReportsReconciliationTests` was changed.

The business date calculation is `max(local date at opening, last closed business date + one day)`. The date is assigned when a day becomes OPEN. End of Day records the OPEN day's business date rather than the calendar date at close. The manual `open_of_day` fallback remains available.

The End-of-Day report groups till-linked activity by the till's business date, shows the real first and last transaction timestamps when present, and includes a read-only count and total of till-linked invoices/payments whose calendar date differs from the business date. Existing closed snapshots were not backfilled; older snapshots keep their originally stored data and the template falls back to dashes/zero values where those fields were not present.

## Files changed

- `accounts/management/commands/seed_pos_cycle_uat.py`
- `accounts/tests_cashier_cycle.py`
- `finance/services.py`
- `finance/tests_cashier_cycle.py`
- `finance/views.py`
- `store_system/urls.py`
- `templates/finance/end_of_day.html`
- `templates/finance/end_of_day_report.html`
- `templates/finance/till_full_report.html` (new)
- `templates/finance/till_management.html`
- `templates/finance/till_receipt.html`
- `templates/finance/tills_report.html`
- `docs/audits/pos-cycle-phase2c-report.md` (this report)

The UAT seeder adds only the three approved permissions to the Manager role: `restaurant.access`, `manage.manage_till`, and `restaurant.can_process_returns`. The `casher` and Accountant roles were not changed. No changes were made to `sales/pos_views.py`.

## Rebuild, migrations, and checks

- Rebuilt `web` and `kitchen-printer-worker` with `docker compose -p restaurant-clean -f compose.restaurant.yaml up -d --build ...`; no volumes were deleted.
- No Phase 2C migrations were created. `makemigrations --check --dry-run` reported `No changes detected`.
- The migrations present on the runtime include `accounts.0010_pos_cashier_cycle_permissions`, `finance.0011_business_day_cycle`, and `restaurant.0034_restaurantorder_till_session`; all reported applied.
- No migration-introducing rebuild occurred, so no new pre-rebuild `pg_dump` was required or created.
- Django system checks reported no issues.
- Existing modified/deleted SQLite files and the pre-existing edits to POS cycle specs were left untouched.

## Reporting, privacy, and printing

- The cashier receipt contains the approved branch/cashier/till/date/timestamp/entered-cash content and the required footer, “Variance is reported to management.” It does not expose expected-cash or variance figures.
- The full till report is backend-protected by `pos.view_till_variance`; it shows the ledger breakdown and a `SHORTAGE`, `OVERAGE`, or `BALANCED` label.
- End-of-Day shows each till, cashier, per-till figures/variance label, consolidated totals, business date, close timestamp, transaction timestamp bounds, and the calendar-date mismatch hint. Its exact note is: “Totals use the business date. Sales and Payments reports filter by calendar date, so for a business day that crosses midnight their totals can differ.”
- Report output uses a narrow, single-column 80mm browser-print layout with an on-screen fallback and print/reprint audit events. Closing a till or day does not depend on printing. Physical printing and printer connectivity were not verified.
- End-of-Day reports render the stored close snapshot; reprints do not mutate or recompute the closed record.

## Audit-event coverage

The live database contained these required event types: `BUSINESS_DAY_AUTO_OPENED`, `END_OF_DAY_PERFORMED`, `NEXT_DAY_AUTO_CREATED`, `ORDERS_TRANSFERRED`, `PERMISSION_DENIED`, `SALE_REJECTED_NO_OPEN_TILL`, `TILL_CLOSED`, `TILL_CLOSE_REJECTED_OPEN_ORDERS`, and `TILL_OPENED`. It also contained `REPORT_PRINTED`, `REPORT_REPRINTED`, `RETURN_FAILED`, and `ORDER_ITEM_STATUS_CHANGED`.

`TILL_REOPENED` and `BUSINESS_DAY_REOPENED` were not present in the live audit log because those reopen actions were not exercised on the current UAT data. Automated tests cover the reason/permission checks and audit entries for both. The cashier-facing receipt does not expose audit variance values.

## Automated tests

- Targeted run: `finance.tests_cashier_cycle accounts.tests_cashier_cycle` — **19 passed**.
- Required run: `finance accounts restaurant` with `--noinput` and no `--parallel` — **210 passed, 2 skipped**.
- Coverage includes business-date edges, same-date Sales/Payments reconciliation, after-midnight grouping and hint/note, `PAY_IN`/`PAY_OUT`/`CASH_DROP` reconciliation, receipt privacy, backend report permissions, print/reprint audit, and End-of-Day close/next-day behavior.

## Live UAT on 8600

The 2B UAT outcomes for U2–U12 remain as recorded in `pos-cycle-phase2b-report.md`; those workflows were not changed. U6 remains partial because the `casher` role does not have `restaurant.can_process_returns`, and that role was intentionally left unchanged.

The HTTP checks below used short-lived authenticated sessions for the named non-superuser accounts; interactive username/password login was not tested. No UAT user or role records were modified.

| Scenario | Identity | Result |
|---|---|---|
| U13 — direct full-till-report URL | `uat_cashier1` | **PASS.** HTTP 403. |
| U14 — full till report | `manager1` | **PASS.** HTTP 200; expected, actual, variance, and `SHORTAGE` were visible. |
| U15 — cashier close receipt | `uat_cashier1` | **PASS.** HTTP 200; no expected-cash or variance figures; required footer present; 80mm print CSS present. |
| U16 — End of Day while a till is open | `manager1` | **PASS / blocked.** Current End-of-Day screen returned HTTP 200, listed `uat_cashier1`'s open till, and stated that every till must be closed. No close was submitted. |
| U17 — close till and perform End of Day | `uat_cashier2`, then `manager1` | **Previously PASS in Phase 2B; not repeated live.** The current runtime already has an OPEN day and `uat_cashier1`'s open till. Closing it and ending the day would alter that retained UAT state. Current-service behavior is covered by the automated close/next-day tests. |
| U18 — next day READY then OPEN | `manager1`, then `uat_cashier1` | **Previously PASS in Phase 2B; not repeated live** for the same retained-state reason. Automated tests cover the transition. |
| U19 — audit-log review | UAT actions | **PARTIAL.** The event types listed above were present. The two reopen events were absent because reopen actions were not performed live; automated tests cover them. |
| U20 — finance pages and `restaurant:pos` | `manager1` | **PASS.** HTTP 200 for till management, tills report, End-of-Day, and `restaurant:pos`. The sidebar displayed links to all four. `accountant1` received HTTP 200 on the tills report. |

The Manager role held the approved three permissions and retained access to `restaurant:pos`, till management, the full till report, and End-of-Day. The Accountant role was not changed; its existing permissions do not grant the Sales, Payments, or Voids/Returns report pages, which returned HTTP 403 in direct checks. No change to those filters or role mappings was made.

## R2 follow-up: business-date basis for shared report filters

Rule to adopt in a later R2 decision: **activity linked to a till uses the till’s business_date; unlinked activity keeps the calendar date.**

Reports and filters affected:

- Sales report — calendar-date and date-range filters.
- Payments report — calendar-date and date-range filters.
- Voids/Returns report — calendar-date and date-range filters.

Before R2, a transaction at 01:00 on 2026-11-07 linked to a till whose `business_date` is 2026-11-06 is included by the 2026-11-07 calendar-date filter and excluded by the 2026-11-06 filter. After the later R2 change, that till-linked transaction would be included under 2026-11-06 and excluded under 2026-11-07. An unlinked transaction at 01:00 remains dated 2026-11-07.

## Open verification limits

- U17 and U18 were not replayed against the retained live day/till state; automated tests passed and the previous live UAT results are recorded above.
- Reopen audit actions were not generated live; automated tests cover them.
- Printing was verified only through the browser's on-screen/print-CSS path. No physical printer output was verified.
- Sales, Payments, and Voids/Returns filters remain calendar-date based pending the separate R2 decision.
