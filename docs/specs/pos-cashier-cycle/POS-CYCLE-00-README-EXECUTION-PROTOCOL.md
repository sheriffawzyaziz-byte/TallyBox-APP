# POS Cashier Cycle — Execution Protocol (READ FIRST)

Project: Django restaurant system (`store-system-clean`, Docker Compose project `restaurant-clean`).
Goal: verify, complete, and test the full cashier cycle on the POS screen, from start of day to End of Day.

All five documents live in `docs/specs/pos-cashier-cycle/`. Phase reports go to `docs/audits/` (`pos-cycle-phase1-report.md`, `pos-cycle-phase2-report.md`, `pos-cycle-phase3-report.md`). Existing files in `docs/specs/` and `docs/audits/` (e.g. `network-printing-spec.md`, `printing-audit-P0.md`) are read-only context: read them for printing details, do not modify them.

## Document set (read in this order)

| # | File | Purpose |
|---|------|---------|
| 00 | `POS-CYCLE-00-README-EXECUTION-PROTOCOL.md` | This file: rules, phases, stop gates |
| 01 | `POS-CYCLE-01-WORKFLOW-SPEC.md` | Business workflow, decisions, state rules |
| 02 | `POS-CYCLE-02-PERMISSIONS-AND-AUDIT.md` | Permissions, enforcement, audit log events |
| 03 | `POS-CYCLE-03-REPORTS-AND-PRINTING.md` | Till report, End-of-Day report, 80mm printing |
| 04 | `POS-CYCLE-04-TESTS-AND-ACCEPTANCE.md` | Test plan and acceptance checklist |
| 05 | `POS-CYCLE-05-RUNTIME-AND-MANUAL-UAT.md` | Runtime on http://127.0.0.1:8600, rebuild procedure, manual UAT scenarios |

If documents conflict, precedence is: 01 > 02 > 03 > 04 > 00. If anything is ambiguous or missing, ASK; do not assume.

## Current codebase context (verified by the owner)

- The real POS screen is `restaurant:pos` (`restaurant/views.py: point_of_sale`, protected by `restaurant.manage_orders`). There is NO root-level URL named `pos` or `pos_submit`.
- Finance pages exist: `till_management`, `open_of_day`, `end_of_day`, `end_of_day_report`, `end_of_day_backup`, `till_receipt`, `tills_report` (see `store_system/urls.py`, `finance/views.py`).
- Legacy retail POS code is NOT routed and must NOT be touched: `sales/pos_views.py`, `sales/pos.html`, `core/dashboard.html`. Two live tests in `finance/tests.py` import `pos_void` from `sales/pos_views.py`; keep that import working.
- Three legacy tests depend on the old retail POS (`test_pos_cash_sale_is_linked_to_open_till`, `test_pos_sale_uses_ledger_balance_not_stale_movement_snapshot`, `test_end_of_day_closes_branch_tills_and_prints_summary`). Do not delete them. Propose `@unittest.skip("legacy retail POS; not part of restaurant")` and WAIT for approval.
- One test in `accounts/tests.py` (`test_role_authorities_restrict_screens_and_direct_operations`) calls `reverse("restaurant:pos")` but grants `pos.access`/`pos.complete_sale` while the view needs `restaurant.manage_orders`. Propose a fix and WAIT for approval.
- Printing already exists (`RestaurantDevice`, `KitchenPrintJob`, `RestaurantDocumentPrint`, kitchen printer worker). Reuse it. Do not build a parallel print system.
- `pos` -> `restaurant:pos` fixes were already applied in 3 finance templates and 4 `redirect()` calls in `finance/views.py`. Re-grep for any remaining stale `pos` / `pos_submit` references (Python and templates).

## Hard rules

1. VERIFY BEFORE BUILDING. Do not duplicate or rewrite what already works.
2. Do NOT touch: `db.sqlite3`, `db_backup_*.sqlite3`, any `.env*` file, the original folder `store-system`, port 8500, the legacy retail POS files listed above.
3. Do NOT run `git add -A`. Do NOT commit until the owner reviews each phase.
4. Small, reviewable changes. One migration per model change. Data migrations for permission seeding.
5. Authorization and business rules are enforced in the BACKEND. UI hiding is never sufficient.
6. Code lives inside the Docker image (`COPY . .`). After ANY code change, rebuild before testing:
   `docker compose -p restaurant-clean -f compose.restaurant.yaml up -d --build web kitchen-printer-worker`
7. Run tests WITHOUT `--parallel` (it crashes with a pickle error on failures):
   `docker compose -p restaurant-clean -f compose.restaurant.yaml exec web python manage.py test finance accounts restaurant`
8. Any decision not in these documents: ask the owner.

## Phases and stop gates

### Phase 1 — Verification (NO code changes)
Produce `docs/audits/pos-cycle-phase1-report.md` (follow the existing `docs/audits/` convention) containing, for every item in spec 01 section 9 (verification checklist), a status of EXISTS / MISSING / BROKEN with file path and line numbers, plus a proposed change list. Include a leakage audit of the till-close flow and `till_receipt` (does the cashier currently see expected amount or variance?).
Also run the full existing test suite once (`finance accounts restaurant`, no `--parallel`) BEFORE any change and record the baseline: which tests pass, which fail, and why. The owner's recent uncommitted work (menu product import, POS UI changes in `restaurant/` and `templates/restaurant/pos.html`) is committed as the baseline on the working branch and must be treated as existing code; do not revert or restyle it. Pre-existing failures must be separated from failures you introduce.
STOP. Wait for owner approval before Phase 2.

### Phase 2 — Implementation
Implement only MISSING/BROKEN items, following specs 01-03. After finishing, list modified files, new migrations, and test output.
STOP. Wait for owner review.

### Phase 3 — Tests
Implement the test plan in spec 04. Run the full suite. Report results; the only allowed remaining failures are the known legacy tests, documented.
STOP. Wait for owner review. Then the owner commits.

## Review target

The owner reviews the running system at `http://127.0.0.1:8600` (Docker project `restaurant-clean`). Every phase ends with a rebuild and a check on that URL, as described in file 05. Passing unit tests alone does not complete a phase. Report honestly what could not be verified (e.g., physical printing).

## Out of scope (deferred, do NOT implement)

Pay-in, Pay-out, Cash Drop, X report, denomination (bill/coin) counting, manager approval for cash variances.
