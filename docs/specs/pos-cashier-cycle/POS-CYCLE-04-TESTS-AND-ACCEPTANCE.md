# 04 — Test Plan and Acceptance Checklist

Write Django tests (extend `finance/tests.py` or create `finance/tests_cashier_cycle.py`; follow the existing test style, fixtures and helper patterns). Run WITHOUT `--parallel`.

## 1. Permissions

- Cashier without `pos.open_till` -> 403 on opening a till; with it -> success.
- Cashier without `pos.close_till` cannot close a till.
- User without `pos.view_till_variance` -> 403/404 on another cashier's full till report URL; own closed-till report access follows the own-cashier rule.
- Cashier role never receives `pos.view_till_variance` from the data migration.
- New permissions exist after migration and appear under the correct module/tab.

## 2. Till opening

- Opening a second till for the same cashier is rejected.
- Another cashier in the same branch can open a till in parallel.
- Opening a till records branch, cashier, day, opening float.
- First till opening turns a READY day into OPEN.
- Opening a till when the day is CLOSED is rejected.
- Concurrency: two simultaneous opens for one cashier produce exactly one open till (constraint or lock).

## 3. Sale gating

- Creating a restaurant order without an open till for that cashier is rejected in the backend (not only UI), with the specified message.
- Recording a payment without an open till is rejected.
- Direct POST/AJAX to the order/payment endpoints without a till is rejected.
- POS page shows the warning and the open-till link for a user with permission; no link without permission.
- With an open till, orders and payments succeed and are linked to that till.

## 4. Blind close

- Close page response (full content, including hidden inputs, scripts, context) does not contain expected cash or variance for the cashier.
- Invalid input (negative, non-numeric, empty) is rejected with a generic message that does not reveal expected cash.
- Matching cash -> variance 0, status BALANCED.
- Lower cash -> negative variance (SHORTAGE) recorded; higher -> positive (OVERAGE) recorded; no manager approval needed in both.
- Expected = opening float + cash sales - cash refunds + pay-ins - pay-outs - cash drops, using the ledger source of truth (test with sales, refunds, a stale-snapshot scenario, and a till that has PAY_IN / PAY_OUT / CASH_DROP ledger movements as well as one without).
- After confirmation: till cannot be closed again; entered amount cannot be edited.
- After close, the cashier's own till report shows expected cash, counted cash, and variance with the SHORTAGE/OVERAGE/BALANCED label; another cashier's report remains restricted.
- Reprinting the cashier's own closed-till report records `REPORT_REPRINTED` and carries a copy marker.
- Closed till model save/delete and QuerySet update/delete are rejected; verify that no reopen route or permission remains.

## 5. Open orders at close

- Till with open/unpaid orders cannot be closed (blocking list shown, no cash figures).
- After paying them, close succeeds.
- Transfer to another cashier with an open till succeeds; the order is now owned by the target; audited.
- Transfer to a cashier without an open till is rejected.
- Voided/cancelled orders do not block.

## 6. End of Day and day cycle

- End of Day blocked with any open till.
- End of Day blocked with pending/open orders (existing pending-invoice test must still pass).
- End of Day with no till sessions is rejected unless a user with `pos.end_of_day` explicitly confirms the manager override and supplies a reason; the override is recorded in the report snapshot and audit log. Automatic End of Day cannot bypass this requirement.
- End of Day succeeds when clean; the day becomes CLOSED.
- A new day is auto-created as READY; it becomes OPEN on the first till opening.
- A closed day cannot be reopened, edited, or deleted; verify model and QuerySet guards.
- EndOfDay snapshots cannot be edited or deleted, including by superusers through Django Admin; no bulk-delete action is available.
- A manager return for a closed till uses a new processing till; negative expected cash is preserved in till management, till report, and End-of-Day rows.
- One End-of-Day snapshot per branch/business date; duplicate creation is rejected.
- Existing backup behavior (`end_of_day_backup`) still works.

## 7. Reports

- Till report totals by payment method, refunds, discounts, voids, comps, tax, net sales match a known fixture.
- End-of-Day report lists every till, per-till variance, and correct totals (shortage, overage, net variance).
- Reconciliation: End-of-Day totals equal the sum of per-till totals and agree with the existing Payments/Sales reports for the same day.
- 80mm output: no line exceeds the configured character width; no wide tables.
- Print failure does not block close; reprint works; screen fallback renders.

## 8. Audit log

- One entry per required event in spec 02 with correct actor and values (till opened, orders transferred, till closed, day auto-opened, End of Day, next day created, permission denied, sale rejected). No reopen event or path exists.

## 9. Smoke tests

- For a suitable user: `restaurant:pos`, `till_management`, `open_of_day`, `end_of_day`, `end_of_day_report`, `till_receipt`, `tills_report`, `home` return 200 or 302, never 500.
- No stale `reverse("pos")`, `redirect("pos")`, `{% url 'pos' %}` or `pos_submit` references remain in live code or templates (grep check).

## 10. Known legacy tests

These are expected to remain failing or skipped, documented, and require owner approval before any change:
- `test_pos_cash_sale_is_linked_to_open_till`
- `test_pos_sale_uses_ledger_balance_not_stale_movement_snapshot`
- `test_end_of_day_closes_branch_tills_and_prints_summary`
- `accounts.tests...test_role_authorities_restrict_screens_and_direct_operations` (permission mismatch for `restaurant:pos`)

## 11. Acceptance checklist

- [ ] No 500 in any page of the daily cycle
- [ ] New permissions exist, are enforced in the backend, and tested
- [ ] No sale or payment without an open till (backend)
- [ ] Blind close: no leakage of expected/variance to the cashier; management report shows shortage/overage clearly
- [ ] Open orders block till close and can be transferred (audited)
- [ ] Till report and End-of-Day report are correct and print on 80mm with a screen fallback
- [ ] End of Day blocks correctly; the new day is created READY and opens automatically
- [ ] Audit log covers every event in spec 02
- [ ] All new tests pass; only the documented legacy tests remain failing/skipped
- [ ] Phase reports delivered; no commit made without owner review
