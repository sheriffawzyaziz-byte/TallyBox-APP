# POS Cashier Cycle — Phase 1 Verification Report

## R-B finality update

This Phase 1 report's proposed reopen permissions and baseline findings are historical. The approved R-B work removes `pos.reopen_till` and `pos.reopen_day` and makes closed tills, days, and End-of-Day snapshots immutable, including through Django Admin and superuser access. Migrations `accounts.0014_remove_pos_reopen_permissions`, `finance.0012_one_end_of_day_per_business_date`, and `finance.0013_closed_records_are_protected` must be applied on lab and stage.

**Branch:** `pos-cashier-cycle`  
**Runtime:** `http://127.0.0.1:8600` (`restaurant-clean`)  
**Scope:** Read-only verification. No application code, models, migrations, templates, or tests were changed. This report is the only file created.

## Baseline and runtime

- Baseline command, run once as requested and without `--parallel`:
  `docker compose -p restaurant-clean -f compose.restaurant.yaml exec web python manage.py test finance accounts restaurant`
- Initial baseline attempt stopped before any test ran because PostgreSQL reported that `test_restaurant_test` already existed; the interactive prompt then received EOF. Following the owner's explicit instruction, reran the suite using:
  `docker compose -p restaurant-clean -f compose.restaurant.yaml exec web python manage.py test finance accounts restaurant --noinput`
- Final baseline result: **188 tests run; 186 passed, 0 failed, 2 skipped.** Django reported “System check identified no issues (0 silenced).” Both skips are the existing `finance.tests` cases `test_pos_cash_sale_is_linked_to_open_till` and `test_pos_sale_uses_ledger_balance_not_stale_movement_snapshot`, each skipped with “Legacy store POS test: pos_submit is no longer part of restaurant POS.” No test failed, so there are no failing-test names or failure causes to list. These results precede any Phase 2 work; any later failures must be compared against this baseline before attribution.
- With `--noinput`, Django reported destroying the stale **test** database before creating it, and destroyed that test database after the run. A separate read-only query through the configured 8600 database connection confirmed `restaurant_test` still exists. No volume or production database was touched.
- Read-only runtime checks: Compose services `db`, `web`, and `kitchen-printer-worker` were up; `GET /` returned HTTP 302. `showmigrations` showed all migrations applied (through `accounts.0009`, `finance.0010`, and `restaurant.0033`). No rebuild was run because Phase 1 made no application-code changes.
- Printing context: no physical printer is available, so physical printing was not verified. The existing network-printing spec and audit describe reusable restaurant devices, kitchen jobs/worker, and browser printing for other documents; no parallel print subsystem is proposed.
- The worktree was already dirty at inspection: `db.sqlite3` modified and `db_backup_01.sqlite3` through `db_backup_17.sqlite3` deleted. These prohibited files were not read or changed by this audit. No pre-existing files under `docs/` were modified.

## 8600 database snapshot (read-only ORM queries)

| Data | Present |
|---|---:|
| Company / branch | 1 (`TallyBox` / `MAIN`, `Main Branch`) |
| Branch memberships | 2 (`Admin`, `Casher`) |
| Users | 2 (`Admin`, active superuser; `Casher`, active non-superuser) |
| Roles / role-permission links / user-role links | 1 (`casher`) / 14 / 1 |
| Cash boxes | 1 active (`Casher`) |
| Till sessions / manually opened days / End-of-Day records | 0 / 0 / 0 |
| Table sections / tables | 3 / 15 |
| Product categories / restaurant menu items / modifier groups | 19 / 95 / 6 |
| Restaurant devices | 4 (cashier terminal, receipt printer, two kitchen printers) |

The UAT-named accounts `cashier1`, `cashier2`, `manager1`, and `accountant1` do not exist. The existing `Casher` account has the `casher` role; the other account is a superuser with no role assignment, so it cannot substitute for least-privilege permission UAT. There is no Manager or Accountant role. Current catalog, branch, tables, devices, and one cash box are present; no second cash box is required by the current code, which selects an active box for each till. No till or day records exist. No UAT account was used to sign in or change data.

### Existing permissions and role assignments

The database contains 46 permissions. The one existing role, `casher`, has these 14:

`customers.view`, `pos.access`, `pos.apply_discount`, `pos.cancel_sales`, `pos.complete_sale`, `pos.edit_cart`, `pos.open_day`, `pos.print_receipts`, `pos.reprint_guest_check`, `pos.reprint_invoice`, `pos.void_items`, `restaurant.access`, `restaurant.manage_orders`, `restaurant.manage_tables`.

The following existing codes are present: `restaurant.access`, `restaurant.manage_orders`, `manage.manage_till`, `pos.open_day`, `pos.end_of_day`, `pos.print_receipts`, and `reports.view_tills`. The required new codes are all absent: `pos.open_till`, `pos.close_till`, `pos.print_till_report`, `pos.transfer_orders`, `pos.view_till_variance`, `pos.reopen_till`, and `pos.reopen_day`.

`manage.manage_till` gates the finance dashboard and cash-box management (`finance/views.py:161-222`). `till_management` accepts either `manage.manage_till` **or** `pos.access` (`finance/views.py:294-296`); `pos.access` users can open and close their own till, while recording till operations is restricted to `manage.manage_till` (`finance/views.py:299-302, 307-310`). Thus the existing `casher` role can open/close without holding `manage.manage_till`. This differs from spec 02's described preservation rule based only on `manage.manage_till`; the proposed map below also preserves the capability actually granted through `pos.access`.

## Checklist from spec 01, section 9

| Item | Status | Verification |
|---|---|---|
| **A. POS access and permission check** | **EXISTS** | `restaurant:pos` is routed at `restaurant/urls.py:7-8`; `point_of_sale` requires `restaurant.manage_orders` at `restaurant/views.py:817-820`. The root URL points to the restaurant dashboard, not a root-level `pos` route (`store_system/urls.py:93`). |
| **B. Till opening** | **BROKEN** | Opening amount form, cashier/branch/date fields, and a partial unique constraint for one open session per `opened_by` exist (`finance/forms.py:19-30`; `finance/models.py:74-145`; `finance/views.py:294-356`). Opening requires a manually created `OpenOfDay`; there is no dedicated `pos.open_till` check or day-record FK (`finance/views.py:313-321, 593-626`). The uniqueness constraint is global per user, not scoped to branch. |
| **C. Backend sale/payment gating** | **BROKEN** | Neither `RestaurantOrderService.create_order` nor the order creation views require an open till (`restaurant/services.py:1780-1938`; `restaurant/views.py:765-819`). Payment views attach a till only if one is found (`restaurant/views.py:1868-1879`); `record_payment` accepts `till_session_id=None` and only validates a till when an ID is supplied (`restaurant/services.py:3255-3262, 3361-3372`). Cash payments can fall back to an active cash box without a till (`restaurant/services.py:3374-3389`). `RestaurantPayment.till_session` is nullable (`restaurant/models.py:1215-1225`). |
| **D. POS warning and open-till link** | **MISSING** | The POS view does not add till state or open-till permission to its context (`restaurant/views.py:820-993`), and the POS template has no no-open-till warning/link. The “open day first” link exists only on the till-management page (`templates/finance/till_management.html:102-112`), not on the POS screen. |
| **E. Till close, expected amount, blocking orders, transfer** | **BROKEN** | A non-negative closing amount, ledger-derived expected amount, variance, and a row lock exist (`finance/forms.py:62-68`; `finance/views.py:414-452`; `finance/services.py:40-80`). The close flow does not check unpaid/open restaurant orders or provide order transfer (no transfer path found in `restaurant/` or `finance/`). The close page displays expected cash and the calculation help text (`templates/finance/till_management.html:45,75`). |
| **F. Leakage audit: close flow and `till_receipt`** | **BROKEN** | Before closing, the till page renders `totals.expected_amount` (`templates/finance/till_management.html:45`) and explains its calculation (`:75`); the view passes totals to the template (`finance/views.py:473-484`). After close, the success message includes the variance (`finance/views.py:448`). A cashier can access their own closed receipt (`finance/views.py:489-508`), whose context includes till totals (`:514-520`); its template renders expected cash and variance (`templates/finance/till_receipt.html:12,14`). These amounts are therefore visible to the cashier both before and after confirmation. |
| **G. Till report content and 80mm printing** | **BROKEN** | The till receipt is a broad sales/returns and cash-movements page, not the cashier-only receipt or structured management report in spec 03 (`templates/finance/till_receipt.html:1-54`). `tills_report` exposes expected and variance to `reports.view_tills` only, with no `pos.view_till_variance` check (`finance/views.py:668-787`; `templates/finance/tills_report.html:42-83`). The finance print views use browser printing, and these templates have wide tabular layouts with no 80mm page rules (`templates/finance/till_receipt.html:1-54`, `templates/finance/tills_report.html:1-90`). Existing printing components to reuse are `RestaurantDevice`, `KitchenPrintJob`, `RestaurantDocumentPrint`, and the kitchen worker (`restaurant/models.py:92-127, 1020-1059, 1084-1118`; `restaurant/management/commands/run_kitchen_printer_worker.py:15,32`). |
| **H. End of Day blocking and report** | **BROKEN** | The existing pending-invoice check examines `SalesInvoice` rows (`finance/services.py:89-103`), but does not check pending restaurant orders. More importantly, End of Day collects open till sessions and closes them using supplied cash amounts instead of blocking while any till remains open (`finance/views.py:538-553`; `finance/services.py:140-213`). The stored summary includes tills, sales by method, returns, expenses, void amount, and item sales (`finance/services.py:265-385`), but not the complete spec 03 totals/status labels. It is stored as `EndOfDay.summary` and rendered from that snapshot (`finance/models.py:149-168`; `finance/views.py:643-655`); no model-level immutability guard was found. Backup endpoints and service remain present (`finance/views.py:658-665`; `finance/backups.py:109-112`). |
| **I. Automatic business-day cycle vs. manual opening** | **BROKEN** | Current records are `OpenOfDay` and `EndOfDay`; neither has a READY/OPEN/CLOSED state (`finance/models.py:149-200`). `open_of_day` manually creates today's `OpenOfDay` (`finance/views.py:593-626`), and till opening checks that record (`:313-321`). End of Day writes a closed record but does not create a next READY day (`finance/services.py:140-385`). The manual page is operational and must remain as a fallback until the owner approves any change. |
| **J. Permission model and current codes** | **BROKEN** | `Permission`, `RolePermission`, `Role`, and `UserRole` exist (`accounts/models.py:8-129`), and POS authorities use the `POS Authorities` module (`accounts/authorities.py:1-20`). The runtime has the 46 existing permissions described above, the single `casher` role and its 14 links; all seven new permissions are absent. `casher` has `pos.access` but not `manage.manage_till`, despite being able to open/close its own till. |
| **K. Audit coverage** | **BROKEN** | `RestaurantAuditService` writes to the existing `AuditLog` (`restaurant/services.py:90-121`); permission failures are recorded by an opt-in view decorator (`restaurant/views.py:111-138`). `AuditLogQuerySet` rejects queryset updates/deletes (`restaurant/models.py:781-790`). No till/day audit writes were found in `finance/` or the order/payment till paths. Required events for till open/close, open-order close rejection, transfer, reopen, automatic day transitions, End of Day, and no-till sale/payment rejection are missing. Permission-failure logging is partial, not universal to all protected finance/till actions. |
| **L. Stale `pos` / `pos_submit` references** | **BROKEN (legacy-only references)** | No root `pos`/`pos_submit` route is defined; the live POS route is `restaurant:pos` (`restaurant/urls.py:7-8`, `store_system/urls.py:93`). Stale references remain in explicitly excluded legacy files: `templates/core/dashboard.html:497`, `templates/sales/pos.html:1210`, `sales/pos_views.py:188`, and legacy tests in `finance/tests.py:1334-1425`. These legacy paths are not to be edited per the execution protocol. |
| **M. Till/day/EOD models, fields, constraints** | **EXISTS (with lifecycle gaps)** | `TillSession` stores cash box, business date, branch-scoped row, opener, opening amount, status, closer/time, closing amount, expected amount, and variance; a conditional unique constraint allows one open session per user (`finance/models.py:74-145`). `OpenOfDay` and `EndOfDay` store branch/date and user/timestamp; EOD stores a JSON summary and both have date uniqueness constraints (`finance/models.py:149-200`). There is no day-state model/relationship, and `RestaurantPayment.till_session` is optional (`restaurant/models.py:1215-1225`). Restaurant order statuses are draft, placed, ready, completed, cancelled, and voided (`restaurant/models.py:395-401`). |

## Proposed role-to-new-permission mapping — approval required

This is a proposal only. No permissions or role links were changed. Migrations must be safe if Manager/Accountant roles do not yet exist.

| Role | `open_till` | `close_till` | `print_till_report` | `transfer_orders` | `view_till_variance` | `reopen_till` | `reopen_day` |
|---|---:|---:|---:|---:|---:|---:|---:|
| Existing `casher` | Yes | Yes | Yes | Yes | No | No | No |
| Any existing role with `manage.manage_till` | Yes | Yes | Yes | No by default | No by default | No by default | No by default |
| UAT `Manager` role (owner-created) | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| UAT `Accountant` role (owner-created, with report authority) | No | No | Yes | No | Yes | No | No |

Rationale: preserve the `casher` role's actual current ability to open/close its own till through `pos.access`, enable cashier order transfers required to unblock a close, and do not give cashiers variance or reopen permissions. Preserve access for any role that currently holds `manage.manage_till` as spec 02 requires. `Accountant` is proposed to receive only report-related permissions. Please approve or revise the transfer and Accountant assignments; neither is explicitly fixed by the spec's role map.

## Phase 1 UAT readiness

- **Present:** Company, branch, branch memberships, existing `Casher` user/role, one cash box, menu/catalog, tables, and printer devices.
- **Missing:** The four UAT-named accounts, Manager/Accountant roles, new permission codes, till/day records, and any open or closed business-day data.
- **Not run:** U1–U20 interactive scenarios. The required named accounts are absent, no login credentials were provided, and Phase 1 does not create test data. Root URL smoke check returned 302; authenticated finance/POS page statuses were not verified.
- **Automated baseline:** 188 tests; 186 passed, 0 failed, 2 skipped (the two legacy retail POS cases named above).
- **Not verified:** Physical printing; the spec states no physical printer is available.

## Proposed Phase 2 change list (not started)

1. After approval, add the seven missing permissions under `POS Authorities` with Arabic names, in an idempotent data migration. Preserve currently effective till access for roles holding `manage.manage_till` and `pos.access`; do not assume future UAT roles exist.
2. Implement backend till opening/closing and business-day lifecycle transitions with the required locks and constraints; preserve the manual `open_of_day` fallback and existing End-of-Day backup.
3. Enforce an open till at restaurant order creation and every payment/settlement path, link the payment/sale to the acting cashier's till, and add the POS warning/link with permission-aware behavior.
4. Remove expected/variance from the cashier close page, context, success messages, and cashier receipt; add the separate variance-protected management report. Check blocking orders before cash entry; implement atomic audited transfers only to another cashier with an open same-branch till.
5. Make End of Day block on open tills and pending/open restaurant orders; generate the required report totals from the existing ledger source and add the automatic `CLOSED` → next `READY` behavior and required audit events.
6. Reuse existing restaurant print infrastructure and provide the specified 80mm screen/print fallback. Do not claim physical printing without hardware verification.
7. Leave explicitly excluded legacy retail POS files and the existing SQLite/backup files untouched. Do not remove the manual day-opening path without owner approval.

Test follow-ups are gated separately: spec 00 says not to delete the three legacy retail POS tests and to propose `@unittest.skip("legacy retail POS; not part of restaurant")`; it also says to propose correcting `accounts.tests...test_role_authorities_restrict_screens_and_direct_operations` to grant `restaurant.manage_orders`. Neither change was made or added to the baseline results because the baseline suite did not start. Seek approval before applying these test changes.

**Phase 1 complete. STOPPED before Phase 2.**
