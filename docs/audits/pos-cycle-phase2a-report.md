# POS Cashier Cycle — Phase 2A Report

## R-B finality update

The role mapping below records the historical Phase 2A state. R1 subsequently removed `pos.reopen_till` and `pos.reopen_day` from the application and added data migration `accounts.0014_remove_pos_reopen_permissions` to delete those permission rows and role links. Closed tills/days and End-of-Day snapshots are now final; see the current POS-CYCLE-01..05 specs. Apply the R-B migrations on lab and stage.

Date: 2026-11-06  
Scope: approved Phase 2A checkpoint only. No Phase 2B work or commit was started.

## Summary

Phase 2A adds the approved till permissions and role links, enforces an open till for restaurant orders and payments, associates those records with the cashier's till, and adds blind-close/report masking and audit coverage. The approved UAT seeder is idempotent and keeps `cashier2` unassigned.

## Rebuild and migrations

- Verified pre-migration backup: `/home/sherif/restaurant_clean_backup_2026-11-06_0203.sql` (281,904 bytes; 2026-11-06 02:03 +0200).
- Rebuilt `web` and `kitchen-printer-worker` with the required `-p restaurant-clean` compose project. The initial rebuild applied:
  - `accounts.0010_pos_cashier_cycle_permissions`
  - `restaurant.0034_restaurantorder_till_session`
- Rebuilt once more after correcting the UAT seeder's branch-membership handling. That code-only rebuild reported no pending migrations.
- Final `showmigrations` confirmed both migrations applied. `web`, `db`, and `kitchen-printer-worker` are running; web logs showed Gunicorn listening without a traceback. `http://127.0.0.1:8600/` returned HTTP 302.
- No volumes were deleted, and no existing documentation files were modified.

## Runtime data and approved role mapping

The post-seed 8600 database has one active branch, five active memberships, one active cash box, and the expected existing restaurant catalog (3 table sections, 15 tables, 4 devices, 95 menu items with 95 printer assignments, and 6 modifier groups). It has no till sessions, restaurant orders, open-day records, or end-of-day records.

The owner selected the existing `Casher` account to represent the cashier for U1. No literal `cashier1` user exists. The seeder added `cashier2`, `manager1`, and `accountant1`, plus the Manager and Accountant roles. The assigned new permissions are:

| Role | New permissions |
|---|---|
| `casher` | `pos.open_till`, `pos.close_till`, `pos.print_till_report`, `pos.transfer_orders` |
| `manager` | All seven: `pos.open_till`, `pos.close_till`, `pos.print_till_report`, `pos.transfer_orders`, `pos.view_till_variance`, `pos.reopen_till`, `pos.reopen_day` |
| `accountant` | `pos.print_till_report`, `pos.view_till_variance` |

`casher` did not receive variance-view or reopen permissions. Its previous authorities were preserved. `cashier2` has no role assignment. All seven new permission codes are active.

## U1 runtime check on 8600

U1 was exercised through the live `http://127.0.0.1:8600/finance/till/` endpoint using a short-lived authenticated session for the existing `Casher` account; no password was reset.

| Check | Result |
|---|---|
| Temporarily assign a test role with `pos.access` but without `pos.open_till`; GET till page | PASS — HTTP 200; open action hidden |
| POST an open-till request using that role | PASS — HTTP 403 |
| Audit event | PASS — `PERMISSION_DENIED`, with attempted action `till_management` |
| Restore original `casher` role and run authorized mirror | PASS — GET HTTP 200 with open action visible; invalid-amount POST HTTP 200 at form validation; no till opened |
| Cleanup | PASS — original role restored, temporary role removed, and `cashier2` remains roleless |

The separate automated authorized-opening test confirms a valid open-till request succeeds in the test database.

## Automated tests

Required command, without `--parallel`:

```text
docker compose -p restaurant-clean -f compose.restaurant.yaml exec web python manage.py test finance accounts restaurant
```

Result: **196 tests run, 194 passed, 0 failed, 2 skipped**. Django reported no system-check issues. The Phase 1 baseline was 188 tests (186 passed, 2 skipped); the existing skip details are recorded in `pos-cycle-phase1-report.md`.

New focused tests cover till-open and close authorization, blind-close variance masking, variance-report access, order/payment till enforcement and rejection auditing, order/payment linkage, and UAT seeder idempotency.

## Files changed for Phase 2A

- `accounts/authorities.py`
- `accounts/migrations/0010_pos_cashier_cycle_permissions.py`
- `accounts/management/commands/seed_pos_cycle_uat.py`
- `accounts/tests_cashier_cycle.py`
- `finance/views.py`
- `finance/tests_cashier_cycle.py`
- `restaurant/models.py`
- `restaurant/migrations/0034_restaurantorder_till_session.py`
- `restaurant/services.py`
- `restaurant/views.py`
- `restaurant/tests.py`
- `restaurant/tests_cashier_cycle.py`
- `templates/finance/till_management.html`
- `templates/finance/till_receipt.html`
- `templates/layouts/base.html`
- `templates/restaurant/pos.html`

This report is the only new documentation file for this checkpoint. No commit was made. The UAT seeder is development-only and must be excluded from client delivery; generated credentials are not recorded here.

## Not verified / deferred

- Manual UAT scenarios U2–U20 were not run in this checkpoint. There are currently no till sessions, orders, or day records in the runtime database, so sale, close, transfer, End-of-Day, and report flows remain unverified on 8600.
- No physical printer is available. Physical printing and print-job delivery were not verified.
- No Phase 2B work was started. Awaiting owner review before proceeding.

## Open questions

None blocking Phase 2A. Owner review and written approval are required before Phase 2B.
