# 05 — Runtime Environment and Manual UAT (http://127.0.0.1:8600)

The owner reviews the work in a browser at `http://127.0.0.1:8600`. Passing automated tests is NOT enough: every phase must also be running and verifiable on that URL.

## 1. Environment facts

- Compose project: `restaurant-clean`; compose file: `compose.restaurant.yaml`; services: `db` (postgres:17), `web` (gunicorn, `127.0.0.1:8600 -> 8000`), `kitchen-printer-worker`.
- ALWAYS pass `-p restaurant-clean`. Never run compose commands without it. Never touch project `restaurant-test` (original stack on port 8500).
- Application code is baked into the Docker image (`COPY . .`). Changes appear on 8600 ONLY after a rebuild.
- `web` runs `python manage.py migrate --noinput` on start, so new migrations (including permission-seeding data migrations) apply automatically on rebuild/restart. The worker waits until migration `restaurant.0019` is applied.
- The database is the Docker volume `restaurant-clean_restaurant_test_pgdata`. It was created from scratch, so it may contain no company, branch, users, roles, cashboxes, menu items or tables. Automated tests use a throwaway test database and do NOT populate this one.
- `DJANGO_DEBUG=true` in `.restaurant-test.env` (test setup). Production hardening (debug off, secrets, hosts) is out of scope here.
- There is no physical printer on this machine. Verify printing through the on-screen 80mm print layout and, where possible, queued print jobs; do not claim physical printing was verified.

## 2. Rebuild and verify (run after EVERY phase)

```bash
docker compose -p restaurant-clean -f compose.restaurant.yaml up -d --build web kitchen-printer-worker
docker compose -p restaurant-clean -f compose.restaurant.yaml ps
docker compose -p restaurant-clean -f compose.restaurant.yaml logs web --tail=40
docker compose -p restaurant-clean -f compose.restaurant.yaml logs kitchen-printer-worker --tail=20
curl -s -o /dev/null -w "HTTP %{http_code}\n" http://127.0.0.1:8600/
```

Expected: all migrations applied without traceback, gunicorn listening, worker running, HTTP 302 (login redirect) or 200.
Never use `down -v` or delete volumes without the owner's explicit written approval.

## 3. UAT data setup

Before manual UAT, check what already exists in the 8600 database and report it. Create only what is missing, through the application screens or the Django admin, as disposable test data:
- Data already present (verified by the owner on 2026-11-05): 1 company, 1 branch, 2 branch memberships, 1 cash box, 1 role (`casher`) with 1 user-role link, 46 permissions, 3 table sections, 15 tables, 4 restaurant devices, 95 menu items with printer assignments, 6 modifier groups. Re-verify, and do NOT recreate or modify these.
- Missing for the UAT scenarios (create as disposable test data through the application screens): a second cashier user, a Manager role + user, an Accountant role + user. A second cash box only if the till flow requires one per cashier (verify).
- New permissions must be assigned to roles per the approved mapping in spec 02 section 3; the existing `casher` role must keep working exactly as before except for the intended new restrictions.
- Users: `cashier1`, `cashier2`, `manager1`, `accountant1`.
- At least one cashbox (till requires it; verify), menu categories and items, one table section with tables.
- Optional (propose in the Phase 1 report, implement only if the owner approves): an idempotent, clearly labeled dev-only management command that seeds this demo data. It must never run automatically and must be excluded from the client delivery.

## 4. Manual UAT scenarios (execute on 8600 and record results)

| # | Scenario | Expected |
|---|---|---|
| U1 | `cashier1` without open-till permission tries to open a till | 403 / permission message |
| U2 | `cashier1` (with permission) tries to create an order with no open till | Rejected, warning with "open a new till" button |
| U3 | `cashier1` opens a till (with opening float) | Day becomes OPEN automatically; till linked to cashier/branch/day |
| U4 | `cashier1` tries to open a second till | Rejected |
| U5 | `cashier2` opens a till in the same branch | Allowed |
| U6 | `cashier1` creates and pays orders (cash and card), one refund | Orders linked to `cashier1`'s till |
| U7 | `cashier1` leaves an unpaid order, opens close screen | Close blocked; transfer offered |
| U8 | Transfer to a cashier WITHOUT an open till | Rejected |
| U9 | Transfer to `cashier2` | Succeeds; audit entry exists |
| U10 | `cashier1` closes the till with a cash amount | Close page and page source show NO expected cash and NO variance |
| U11 | Enter invalid amount (negative, text) | Generic error, no expected amount shown |
| U12 | After confirm, `cashier1` tries to close again / edit | Rejected |
| U13 | `cashier1` opens the full till report for their own closed till, then tries another cashier's report | Own report shows the full figures; other till returns 403/404 |
| U14 | `manager1` opens the full till report | Shows expected, actual, variance with SHORTAGE/OVERAGE/BALANCED label |
| U15 | Cashier's own closed-till report/reprint | Full figures and variance label; reprint is audited and marked as a copy; fits 80mm |
| U16 | End of Day while `cashier2` till is open | Blocked |
| U17 | Close `cashier2` till; End of Day with no pending orders | Succeeds; consolidated report lists both tills and totals |
| U18 | After End of Day | New day exists in READY; opening a till turns it OPEN |
| U19 | Audit log review | Entries for every event in spec 02 |
| U20 | Click through all finance pages and `restaurant:pos` | No 500 |
| U21 | Manager processes a return for an order from a closed till | Return is assigned to the manager's new open processing till; a negative expected cash value remains negative in the processing till report and End-of-Day row |

Run each scenario with the proper user. Record pass/fail, HTTP status, and any defect in the phase report. A defect found here is fixed and re-verified, not ignored.

Closed tills, closed business days, and End-of-Day snapshots are terminal and immutable. There is no reopen permission, route, or manual recovery procedure. Admin/model/queryset immutability is covered by automated tests; do not use a superuser to bypass it.

## 5. Evidence required in each phase report

- Rebuild output summary and migration list applied on 8600.
- Result table for the UAT scenarios relevant to the phase (U1-U20).
- Automated test summary (no `--parallel`).
- Explicit list of what was NOT verified (for example physical printing).
