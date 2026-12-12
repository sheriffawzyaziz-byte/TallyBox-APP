# CP-UAT-01 — Restaurant Cashier-Cycle Acceptance Report

Date: 2026-11-18  
Runtime: `restaurant-clean`, `http://127.0.0.1:8600`  
Served commit: `9eec95f52e693530d1cef39d9397bf212d513aac` (CP-UAT-01f; U11 fix)  
Branch: `pos-cashier-cycle`  
Canonical procedure: [POS-CYCLE-05-RUNTIME-AND-MANUAL-UAT.md](../specs/pos-cashier-cycle/POS-CYCLE-05-RUNTIME-AND-MANUAL-UAT.md)

## Outcome and stopping point

UAT is **PARTIAL / BLOCKED**. U1–U5 passed; the cash and mixed-tender portions of U6 passed, while its refund remains blocked. Latest verified outcomes include U7 PASS, U8 BLOCKED, U9 PASS, U10 PASS, U11 PASS after the CP-UAT-01f UI re-exercise, U12 PASS, U13 PASS with the open-till limitation noted, U14 PASS, U15 PASS, U16 PASS, and U20 PASS for its no-HTTP-500 criterion. The dated CP-UAT-01e section preserves the historical U11 failure.

No application code, migrations, staging deployment, reset, or automated test run was performed during CP-UAT-01f. Only the lab `web` image/container was rebuilt/recreated; no closed record was changed or reopened. Day #9 and till #15 were confirmed CLOSED before this continuation. No Step 6 work was started.

## Runtime and data

- CP-UAT-01f rebuilt the lab `web` image from commit `9eec95f52e693530d1cef39d9397bf212d513aac` and recreated only `web`, without running the configured migration command. The source-file hashes in the running container matched the checkout. The database remained healthy, the worker was not restarted, and the lab root returned HTTP 302.
- During read-only evidence collection, Postgres logged a server-process exit and automatic recovery. Recovery completed and the database was healthy on the subsequent container check; no restart or recovery action was initiated manually.
- Current read-only state: day #10 is OPEN for 2026-11-18. UAT till #16 (`cp_uat01_cashier`, opening float 500.00) is CLOSED with counted cash 889.20; till #49 (`cp_uat01_cashier2`, opening float 300.00) remains OPEN. Order #67 remains `ready` / financially `open` and linked to till #49; till #16's only orders are #65/#66, both completed and paid.
- Orders #65 and #66 are completed and paid, both linked to till #16. Order #66 (`ORD-261118-C1DE8948`) has payment #36, split into cash 222.30 and card 222.30, and invoice #32 (`INV-0032`).
- UAT table #16 (`UAT-CP01`) remains active; neither order #65 nor #66 is linked to it. The table’s live Available/Occupied UI state and actions were not checked in this continuation.
- Modified discount #6 (“CP UAT 01 Complimentary Approval”, 100%) remains active.
- The dedicated UAT users are #12 `cp_uat01_cashier`, #13 `cp_uat01_cashier2`, #14 `cp_uat01_manager`, #15 `cp_uat01_accountant`, and #16 `cp_uat01_owner`. Existing role mappings and users were not changed.

## Current consolidated scenario results

This table reflects the latest verified status. Dated continuation sections below preserve earlier observations and explain how statuses changed.

| Scenario | Steps and expected result | Actual result | Result |
|---|---|---|---|
| U1 — no open-till authority | Attempt to open till as an identity without `pos.open_till`; expect denial. | `cp_uat01_accountant` received HTTP 403 opening till management. This verifies the negative permission path, using the dedicated Accountant rather than a cashier with a restricted role. | **PASS** (identity deviation noted) |
| U2 — order without open till | As cashier before opening a till, try to create an order; expect rejection and an open-till prompt, with no order created. | `cp_uat01_cashier` saw “No open till. Open a new till first.” Sending without a till did not create an order; order count remained 32 at that check. | **PASS** |
| U3 — automatic day/till opening | Open a till with float; expect READY day promotion and till linkage. | `cp_uat01_cashier` opened till #16 with 500.00. Day #10 became OPEN for 2026-11-18 and the till is linked to it. | **PASS** |
| U4 — one open till per cashier | Try opening a second till as cashier #12; expect rejection. | Request was rejected with “You already have an open till”; only one open till was linked to this cashier. | **PASS** |
| U5 — second cashier | Open a till as cashier #13 in the same branch; expect success. | `cp_uat01_cashier2` opened till #49 with 300.00 on day #10. | **PASS** |
| U6 — cash/card payments and refund | Create and pay cash and card orders linked to the cashier’s till; process one refund. | Order #65 was paid in cash for 444.60. Order #66 was paid with cash 222.30 plus card 222.30; database linkage and invoice #32 were verified read-only, and the invoice displayed “Multiple methods · Paid.” No refund was attempted. | **PARTIAL** |
| U7 — unpaid order blocks till close | Create a labeled unpaid UAT order and open the cashier till-close screen; expect close blocked and transfer offered. | As `cp_uat01_cashier`, created order #67 (`ORD-261118-9B290B60`, note `CP-UAT-01c U7-U9 unpaid transfer test`) through POS using Espresso; the UI created kitchen ticket #82. Till Management displayed “Transfer or settle these open orders before closing this till” for the order and offered cashier #2. | **PASS** |
| U8 — transfer without destination open till | Transfer an unpaid UAT order to a cashier without an open till; expect rejection. | **BLOCKED**: both existing UAT cashiers already had open tills. The transfer selector offered only `cp_uat01_cashier2`; no eligible no-open-till destination existed. No till was closed to create one. | **BLOCKED** |
| U9 — transfer to cashier with open till | Transfer order #67 to `cp_uat01_cashier2`; expect success and audit event. | Used the cashier UI; it displayed “The order was transferred.” Read-only verification confirmed order #67 remains unpaid and is linked to till #49, with `ORDERS_TRANSFERRED` audit data identifying order #67 and the source/destination cashiers and tills. | **PASS** |
| U10 — blind till close | Inspect cashier close screen; expect no expected cash or variance before confirmation. | As `cp_uat01_cashier`, the pre-close UI showed only “Actual Cash at Close.” After entering the user-supplied counted amount 889.20 and confirming, the UI showed the comprehensive report with expected 1,166.90, counted 889.20, and `SHORT -277.70`. Reloading the report preserved the same figures. | **PASS** |
| U11 — invalid close amount | Submit negative and non-numeric close amounts; expect validation without confirmation, close processing, or expected-cash/variance leakage. | CP-UAT-01f re-exercised both through the authorized cashier UI. `-1` showed the browser field validation “Value must be greater than or equal to 0.”; malformed non-numeric entry showed “Please enter a number.” Neither attempt opened “Close this till?” or submitted the form. Screenshots were captured. The page exposed only “Actual Cash at Close”; after each attempt read-only checks confirmed till #16 and day #10 remained OPEN, all till close fields/report were null, and no close audit or End-of-Day record existed. | **PASS** (native UI validation; server-side rejection remains covered by CP-UAT-01e tests) |
| U12 — closed-till immutability | Attempt a second close/edit after confirmation; expect rejection. | The cashier's Till Management screen offered only “Open a new till”; the closed report exposed layout/print actions only, with no second-close or edit control. Reloading the report preserved its snapshot. No direct POST or constructed URL was used. | **PASS** (no normal UI mutation path exposed) |
| U13 — cashier full till report permissions | Open own closed till report, then another cashier’s report; expect own access and denial for the other till. | `cp_uat01_cashier` opened own report #16 successfully. The browser GET for till #49 returned 404 “No TillSession matches the given query,” with no figures exposed. Since #49 remains OPEN, this verifies denial/no leakage for an unavailable report, not the permission check against another CLOSED till. | **PASS** (limitation noted) |
| U14 — manager variance report | Open a full till report as manager; expect expected/actual/variance and variance label. | The authenticated `manager` session opened report #16 and displayed expected 1,166.90, actual 889.20, variance -277.70, labeled `SHORT`. No report changes were made. | **PASS** |
| U15 — cashier report/reprint | Reprint own closed till report; expect full figures, copy marking, audit event, and readable 80mm output. | As `cp_uat01_cashier`, clicked “Print 80mm.” The UI marked `REPRINT 18 Nov 2026 12:48 by cp_uat01_cashier`; the 80mm single-column layout remained readable. `REPORT_REPRINTED` was recorded. The report snapshot hash and figures remained unchanged. Browser print layout was checked; no physical printer was verified. | **PASS** |
| U16 — End of Day with open till | Attempt End of Day while cashier #13’s till is open; expect a block. | As `cp_uat01_manager`, the UI listed open tills #16 and #49. After the confirmation checkbox was selected, “Confirm End of Day” remained disabled. No submission occurred. | **PASS** |
| U17 — close till and End of Day | Close the second cashier’s till, then close day with no pending orders; expect consolidated snapshot. | Not attempted; till #49 and day #10 remain OPEN. | **NOT RUN** |
| U18 — next READY day | After End of Day, verify a new READY day and its automatic opening on next till open. | Not attempted; day #10 remains OPEN. | **NOT RUN** |
| U19 — audit review | Review audit events for exercised actions; expect required event entries. | No full audit-log review was performed for this continuation. | **NOT RUN** |
| U20 — finance and POS pages | Click through finance pages and `restaurant:pos`; expect no HTTP 500. | Authenticated browser GETs found no HTTP 500: finance dashboard, cashbox settings redirect, till management, End of Day, tills report, and POS returned HTTP 200; Open Day redirected to POS because the day was already open. Protected reports returned HTTP 403. Detail/report routes requiring closed records were not exercised. | **PASS** (no-500 criterion; access limitations noted) |
| U21 — return from closed source till | Manager processes return using a new open processing till; expect linkage to processing till and negative expected cash retained where applicable. | Not attempted. The manager account has no configured approval PIN, and the existing user/role setup path could not provision one without broader authority. No role or user was altered to bypass this. | **BLOCKED** |

## Kitchen ticket and printer evidence

Orders #65 and #66 created kitchen tickets #80 and #81 respectively. Their new print jobs were #87 and #88. The worker logs show each job automatically exhausted five attempts and failed with `TimeoutError: timed out`. Ticket creation is verified independently from physical printing. No manual retry/replay was initiated for either job; jobs #84–#86 were not touched. Physical printing is **not verified**.

Relevant worker log lines:

```text
Kitchen print job 87 failed (attempt 1/5): TimeoutError: timed out
...
Kitchen print job 87 failed (attempt 5/5): TimeoutError: timed out
Kitchen print job 88 failed (attempt 1/5): TimeoutError: timed out
...
Kitchen print job 88 failed (attempt 5/5): TimeoutError: timed out
```

No screenshots were captured. The printer failure is evidenced by the worker logs and read-only job records; the browser-session expiry is evidenced by the redirect to the login page.

## Blocker and next safe step

The cashier session expired while navigating from the paid invoice to POS. Resume only after an authorized test-user session is available. The manager-approval/return flow also needs an owner-approved way to configure the dedicated test manager’s PIN; do not change existing role mappings or directly write credentials. Continue only on the newly created UAT day/tills/orders and close only those UAT records.

## Resume verification and authentication gate

- Runtime commit: source and lab both report `ed90342`.
- Day #10 remains OPEN for 2026-11-18.
- Tills #16 and #49 remain OPEN, with the recorded opening floats and cashier identities.
- Orders #65 and #66 remain completed and paid; the UAT table and discount retain their reported states.
- The shared browser page at `/restaurant/pos/` is authenticated as `Admin`, and POS displays “No open till. Open a new till first.”

Per the CP-UAT-01 resume authentication gate, U7–U21 were not exercised. Admin was not used as a cashier and no UAT or existing record was changed.

| Scenario | Result | Reason |
|---|---|---|
| U7–U9 — unpaid-order close block and transfer | **BLOCKED** | No authorized active test-user session; only `Admin` was active in the shared browser. |
| U10–U15 — blind close, invalid close inputs, report/reprint | **BLOCKED** | No authorized cashier or manager test-user session. |
| U16–U18 — End of Day and final closing | **BLOCKED** | Final closes were not attempted without an authorized test-user session. |
| U19 — audit review | **BLOCKED** | Remaining audit UI review was not available under an authorized test identity. |
| U20 — finance/POS page checks | **BLOCKED** | POS page was active only under `Admin`; it was not used for UAT. |
| U21 — closed-source-till return | **BLOCKED** | Authorized manager session/PIN path is unavailable, and direct credential or role changes are prohibited. |

## Worktree and changes

The worktree already showed a modified `db.sqlite3`, deletions of `db_backup_01.sqlite3` through `db_backup_17.sqlite3`, and untracked `.clinerules/` and `.vscode/` when checked. These were left untouched. This report is the only file created for this continuation.

## CP-UAT-01b resume check — 2026-11-18 10:40 +02:00

### Environment and preconditions

- Source and lab container both report commit `ed90342`; the database service is healthy and the lab root responds HTTP 302.
- Read-only checks confirm day #10 remains OPEN for 2026-11-18; tills #16 and #49 remain OPEN for `cp_uat01_cashier` and `cp_uat01_cashier2`, with opening amounts 500.00 and 300.00; orders #65 and #66 remain paid/completed and assigned to till #16; table #16 remains active as `UAT-CP01`; discount #6 remains active.
- Dedicated UAT accounts are active, non-superuser accounts. This does not establish which identity is authenticated in a browser.
- No browser page is currently shared with this session. The user indicated entering the shared browser, but the available browser attachment explicitly reports no pages shared and one page open but not shared. The authenticated identity therefore cannot be confirmed.
- Kitchen tickets #80 and #81 remain associated with orders #65 and #66. Print jobs #87 and #88 remain failed after five timeout attempts. No jobs #84–#88 were retried or replayed.
- No UI actions or database writes were made. No tills or business day were closed. No migration, deployment, rebuild, reset, or Step 6 action occurred.

### Remaining scenario dispositions

| Scenario | Preconditions and required user-visible behavior | Observed result / evidence | Result |
|---|---|---|---|
| U6 refund portion | Requires an authorized cashier flow and the existing authorized manager approval path where applicable. | No shared browser page is available to verify an authorized cashier or manager identity. No refund attempted. | **BLOCKED** |
| U7 unpaid-order close block | Requires a clearly identified unpaid UAT order and cashier UI showing blocked close and transfer option. | Existing UAT orders #65/#66 remain paid. No new order was created because the authorized browser identity could not be verified. | **BLOCKED** |
| U8 transfer without open destination till | Requires an unpaid UAT order and safe destination state using existing UAT users. | No order/destination actions attempted without an authorized cashier UI session. | **BLOCKED** |
| U9 transfer to cashier #13 | Requires an unpaid UAT order, cashier UI, and audit evidence. | No transfer attempted. | **BLOCKED** |
| U10 blind close | Requires cashier UI inspection before confirmation and a UAT till with dependent scenarios complete. | Till #16 remains open; no close page was inspected or submitted. | **BLOCKED** |
| U11 invalid close amounts | Requires exercising invalid values in the cashier close UI and verifying no sensitive figures leak. | No UI session available; no values submitted. | **BLOCKED** |
| U12 closed-till immutability | Requires a UAT till to be closed after dependent checks and a subsequent user-visible rejected edit/close attempt. | No till was closed. | **BLOCKED** |
| U13 own/other cashier report permissions | Requires cashier UI requests against closed UAT reports and checking visible figures/denial. | No till was closed and no authorized browser session is shared. | **BLOCKED** |
| U14 manager variance report | Requires an authorized manager browser session and UI inspection. | No manager identity can be verified in the unshared browser. | **BLOCKED** |
| U15 cashier report/reprint | Requires a closed UAT till, cashier UI, 80mm output inspection, and reprint audit evidence. | No till was closed; no report/reprint UI opened. | **BLOCKED** |
| U16 End of Day open-till block | Requires attempting End of Day in the UI while a UAT till is open. | Tills #16/#49 remain open, but no authorized manager UI action was performed; database state alone is not treated as a UI pass. | **BLOCKED** |
| U17 final till and day close | Requires completion of dependent till tests, UI close actions, and snapshot inspection. | Neither till nor day #10 was closed. | **BLOCKED** |
| U18 next READY day | Requires a successful UI End-of-Day close followed by verification of next-day opening behavior. | Day #10 remains OPEN; no close or subsequent day action attempted. | **BLOCKED** |
| U19 audit review | Requires review of the audit evidence for the exercised remaining actions. | No remaining actions were exercised, and no UI audit review was possible without a shared authorized identity. | **BLOCKED** |
| U20 finance/POS page checks | Requires clicking through the pages as an authorized test identity and checking for errors. | No browser page is shared; no pages were opened. | **BLOCKED** |
| U21 closed-source-till return | Requires authorized manager flow and supported manager approval configuration. | The known manager PIN provisioning blocker remains; no PIN was configured and no return attempted. | **BLOCKED** |

### Stop reason

Stopped before continuing UAT because an active authorized UAT browser identity could not be confirmed. The browser was not reported as showing Admin or login; it was simply unavailable to this session. Resume only after the owner shares the already-authenticated test-user page. Do not infer identity from active user records, and do not close day #10 or either UAT till before dependent UI scenarios are complete.

No visual review or screenshots were possible in this continuation. No new print test was performed; physical printing remains unverified due to the prior timeouts.

## CP-UAT-01b live continuation check — 2026-11-18 10:52 +02:00

### Environment and record verification

- The source checkout reports `ed90342`; the running `restaurant-clean` web container is labeled `ed90342`.
- Read-only checks confirm day #10 remains OPEN for 2026-11-18; UAT tills #16 and #49 remain OPEN for `cp_uat01_cashier` and `cp_uat01_cashier2`, with opening amounts 500.00 and 300.00. Orders #65 and #66 remain completed and paid on till #16. UAT table #16 (`UAT-CP01`) and active discount #6 remain unchanged.
- The shared browser initially displayed the POS page with `cp_uat01_manager` in the account header. The account is active and is not a superuser.

### Authentication stop

- Navigating to End of Day for the U16 UI check redirected the shared browser to `/accounts/login/`, displaying “Invalid username or password.” No credentials were entered, requested, or used. The scenario action was not submitted.
- Per the authentication gate, browser interaction stopped immediately at the login redirect. No UAT scenario passed on the basis of this attempt.
- U6 refund and U7–U21 remain **BLOCKED / NOT RUN** as applicable; no tills or day were closed, no records were changed, and no printer jobs were retried. Physical printing remains unverified.

### Resume requirement

The owner must establish a fresh authorized UAT browser session before UI testing can continue. Do not send credentials in chat. Keep day #10 and tills #16/#49 open until dependent UI scenarios are complete. U7 still requires an eligible unpaid UAT order; the existing UAT orders #65/#66 are paid, so do not create or alter an order without approval.

## CP-UAT-01b live continuation — 2026-11-18 10:56 +02:00

### Preconditions and safety

- Source checkout and running `restaurant-clean` web container both report `ed90342`.
- The shared browser shows `cp_uat01_manager`; the account is active and non-superuser. No credentials were requested or entered.
- Read-only checks confirm day #10 is OPEN; tills #16 and #49 are OPEN; orders #65/#66 are paid and completed on till #16; table #16 and discount #6 remain active.
- No record was created, edited, transferred, paid, returned, or closed. No printer jobs were retried. No migration, deployment, or code change was made.

### Remaining scenario results

| Scenario | Steps / expected result | Observed result and evidence | Result |
|---|---|---|---|
| U6 — refund portion | Use an authorized cashier flow and the supported manager-approval path; expect the refund to be processed and audited. | Not attempted: the authenticated identity is the manager, not a cashier with an open processing till; the previously reported manager approval PIN is still unavailable. | **BLOCKED** |
| U7 — unpaid-order close block | Use an unpaid UAT order and open the cashier close screen; expect close blocked and transfer offered. | Preconditions absent: the only existing UAT orders #65/#66 are paid. No order was created or changed. | **BLOCKED** |
| U8 — transfer without destination till | Transfer an unpaid UAT order to a cashier without an open till; expect rejection. | Preconditions absent: both existing UAT cashiers have open tills, and no eligible unpaid order exists. Neither till was closed to manufacture this condition. | **BLOCKED** |
| U9 — transfer to cashier #2 | Transfer an unpaid UAT order to `cp_uat01_cashier2`; expect transfer and audit entry. | No eligible unpaid order; no transfer attempted. | **BLOCKED** |
| U10 — blind close | Inspect the cashier's close UI before confirmation; expect no expected cash or variance. | Not attempted: no cashier session is active, and till-close scenarios are held until U7–U9 are complete. | **NOT RUN** |
| U11 — invalid close amounts | Submit invalid values; expect generic rejection with no sensitive figures. | Not attempted; no cashier close form submitted. | **NOT RUN** |
| U12 — closed-till immutability | After a UAT close, attempt another close/edit; expect rejection. | No till was closed. | **NOT RUN** |
| U13 — cashier report permissions | Open own closed report, then another cashier's; expect own access and denial for the other. | No till was closed; report access was not tested as a cashier. | **NOT RUN** |
| U14 — manager variance report | Open a full report for a closed till; expect expected/actual/variance figures and label. | No closed UAT till/report is available; no report was opened. | **NOT RUN** |
| U15 — cashier report/reprint | Reprint own closed report; expect audited copy and readable 80mm output. | No till was closed; no reprint or print job was initiated. | **NOT RUN** |
| U16 — End of Day with open till | As an authorized manager, attempt End of Day with UAT tills open; expect the close to be blocked. | Opened `/pos/end-of-day/` as `cp_uat01_manager`; the UI listed open tills #16 and #49. After checking the confirmation box, “Confirm End of Day” remained disabled. No submission occurred. | **PASS** |
| U17 — final till/day close | After dependent tests, close the remaining UAT till(s), then day #10; expect the consolidated snapshot. | Not attempted; dependent till scenarios remain incomplete. Both tills and day remain OPEN. | **NOT RUN** |
| U18 — next READY day | After U17, verify next-day READY and automatic opening behavior. | U17 was not performed; no next day was created or opened. | **NOT RUN** |
| U19 — audit review | Review the required audit events through the authorized UI. | The standard audit-log admin URL displayed that `cp_uat01_manager` was authenticated but not authorized. No alternate account or database-only evidence was used to claim a UI pass. | **BLOCKED** |
| U20 — finance/POS page checks | Visit finance pages and POS; expect no HTTP 500. | Browser GET checks: HTTP 200 for `/finance/`, `/finance/cashboxes/` (redirected to settings), `/finance/till/`, `/pos/end-of-day/`, `/reports/tills/`, and `/restaurant/pos/`. `/pos/open-of-day/` redirected to POS with “The business day is already open.” Protected reports returned HTTP 403 (payments, sales, discounts, sales-by-item, product-mix, stock-balance, low-stock, average-check, inventory, voids/returns). No HTTP 500 observed. Detail/report routes requiring a closed till or record ID were not exercised. | **PASS** (no-500 check; access limitations noted) |
| U21 — return from closed source till | Use the supported authorized manager approval path; expect return linked to a new processing till. | Blocked by the unavailable manager approval PIN path and absence of an authorized processing till. No return attempted and no PIN was changed. | **BLOCKED** |

### Visual and printer notes

- The End of Day UI clearly showed day status `OPEN`, both tills requiring reconciliation, the irreversible-close warning, and a disabled confirmation button while tills remain open. No visual defect was observed in the checked desktop view; tablet responsiveness was not checked.
- Kitchen ticket creation remains distinct from physical printing. Jobs #84–#88 were not retried; physical printing remains unverified.

### Stop point

U16 passed and U20 met its no-HTTP-500 criterion. Other remaining work is blocked or not run as listed above. Keep day #10 and tills #16/#49 open. In particular, do not close them until the required dependent U7–U15 checks are completed with the proper cashier identities.

## CP-UAT-01d — U11 safe-resume check — 2026-11-18 11:38 +02:00

### State verification

- The source and lab remain on `ed90342`.
- The shared browser was on `/restaurant/pos/`; the prior “Close this till?” dialog was no longer present. Per the procedure, no close action was resubmitted.
- Read-only verification confirms till #16 is still OPEN, with `closed_at`, `closed_by`, `closing_amount`, `expected_amount`, and `variance` all null. Day #10 remains OPEN. Order #67 remains unpaid and linked to till #49. No End-of-Day record exists for 2026-11-18.
- The only audit action matching till #16 was its existing `TILL_OPENED` event; no close audit event was created.

### U11 result and stop

The prior negative-value attempt (`-1`) opened the browser confirmation dialog “Close this till?” before any close confirmation or server-side rejection was observed. It was not confirmed. The dialog was absent on resume, so it could not be canceled in this session and no further close submission was attempted. This is a **FAIL** for the negative-input validation check because an invalid amount reached the close-confirmation step. The non-numeric check is **NOT RUN** under the stop rule. U11 is therefore incomplete overall; U12–U15 were not started. No till or day was closed, and no printer job #84–#88 was retried.

The U7, U8, U9, U10, U11, U16, and U20 rows in the consolidated table above supersede the corresponding earlier status snapshots; the dated continuation sections remain as historical evidence. Stop here for review before any further till-close testing.

## CP-UAT-01e — U11 defect diagnosis and fix — 2026-11-18

The U11 observation is retained as **FAIL** pending a successful re-exercise through the authorized cashier UI; this code change does not convert it to PASS.

### Confirmed cause

The close confirmation was attached to the submit button's click handler. A click handler runs before the browser performs native constraint validation at form submission, so `-1` opened “Close this till?” even though Django's `TillCloseForm` would reject the value if the request proceeded. The till was not closed in the reported U11 attempt.

### Fix reference

- `templates/finance/till_management.html`: moved confirmation from the button click to the close form's submit handler; native `min`/`step` validation now runs before the confirmation prompt.
- `finance/forms.py`: configured non-negative, two-decimal browser constraints and a single generic field-level message for negative and non-numeric values.
- `finance/services.py`: added a server-side guard for negative, non-finite, or non-Decimal close amounts before any till mutation or audit event.
- `finance/tests_cashier_cycle.py`: added request-level and direct-service regression coverage asserting field errors, no close redirect/audit, no sensitive figures, and unchanged OPEN till state. Existing valid blind-close coverage remains in the focused test set.

Focused validation tests passed: 3 tests, including the two new invalid-input tests and the existing valid blind-close/variance-permission test. The full Django suite passed: 413 tests in 772.778 seconds, without parallelization. It ran in a temporary container bound to the current checkout and used a temporary test database, which was destroyed after the run. The only output warning was that `/app/staticfiles/` was absent. No browser-executable test runner is configured in the project dependencies; the shared live close UI was not used for this code fix.

No live data, UAT users/roles, tills, or business day were changed. No migration, deployment, rebuild, or printer retry was performed. U11 must be re-exercised in the authorized live UI before it can be marked PASS.

## CP-UAT-01f — Rebuild lab and re-exercise U11 — 2026-11-18

### Checkout and runtime

- Checkout branch: `pos-cashier-cycle`; exact fix commit: `9eec95f52e693530d1cef39d9397bf212d513aac` (`Fix till close amount validation`).
- The commit changes only `finance/forms.py`, `finance/services.py`, `finance/tests_cashier_cycle.py`, and `templates/finance/till_management.html`. The template, form, service guard, and regression tests matched the CP-UAT-01e fix description.
- Before rebuild, the worktree also contained the pre-existing modified `db.sqlite3`, deleted `db_backup_01.sqlite3`–`db_backup_17.sqlite3`, untracked `.clinerules/`, `.vscode/`, and this untracked report. These were not touched by the rebuild.
- Built only `web` from the checkout, then force-recreated only that service with `--no-deps`. Because the normal Compose start command runs migrations, a temporary, untracked Compose override started Gunicorn directly; it was removed after startup. No migration command ran, and no database or worker service was recreated.
- The running `web` container serves the fixed sources; their SHA-256 hashes match the checkout:

  | File | SHA-256 |
  |---|---|
  | `templates/finance/till_management.html` | `38934de5b9d0b4f6c8ca01c5f85afb2c1a295d7fb8d0ca5dbac8f72c5221ffa0` |
  | `finance/forms.py` | `dee4b8383e7599fcee1013e0f11018eae4e5a3627ff6862d1690a8201aae30cd` |
  | `finance/services.py` | `a4fc18864918fc0286b29f72d4dbfa3087134c8c68aa2a2dcc3422b016d08a41` |
  | `finance/tests_cashier_cycle.py` | `479adf207ab4e487738c8b1de46aa9068b256334839624bb53fce5e83aec0d2c` |

- `web` was listening on `127.0.0.1:8600` and returned HTTP 302 at `/`; Postgres remained healthy. The worker remained running and was not restarted. Startup logs showed Gunicorn only.

### Preconditions and U11 UI evidence

- After the rebuild, the shared browser remained authenticated as `cp_uat01_cashier`; it did not show Admin or the login page.
- Read-only prechecks confirmed day #10 and till #16 were OPEN. Till #16 had null `closed_at`, `closed_by`, `closing_amount`, `expected_amount`, `variance`, and `closing_report`; no close audit event existed.
- **Negative amount — PASS:** entered `-1` and clicked Close. The browser displayed “Value must be greater than or equal to 0.” beside the field. No “Close this till?” dialog appeared and the page did not submit. Screenshot 1 was captured.
- **Non-numeric amount — PASS:** attempted non-numeric keyboard input in the actual number field and submitted its invalid editing state. The browser displayed “Please enter a number.” No “Close this till?” dialog appeared and the page did not submit. Screenshot 2 was captured. No DOM value injection, direct POST, or alternate submission path was used.
- The close form showed only “Actual Cash at Close”; expected cash and variance were not exposed in either state.
- After each attempt, read-only verification again showed day #10 and till #16 OPEN, every till close field/report null, no `TILL_CLOSED`/`END_OF_DAY_CLOSED` audit event, and no End-of-Day record for 2026-11-18.
- Earlier automated results remain as recorded in CP-UAT-01e: 3 focused tests passed and the full Django suite passed 413 tests without parallelization. Those tests were not rerun in CP-UAT-01f.

The consolidated U11 row now reflects the successful UI re-exercise; the CP-UAT-01d/01e sections retain the historical failure and defect diagnosis. No valid close was submitted. No till or day was closed, and U12–U15 were not started. Stop for review.

## CP-UAT-01g — U12–U15 precondition check — 2026-11-18

### Read-only prechecks

- Checkout and lab remain on commit `9eec95f52e693530d1cef39d9397bf212d513aac`. The running web service is healthy at port 8600; its U11 fix source hashes match the checkout. Postgres is healthy and the root returns HTTP 302.
- The shared browser was at `/accounts/login/`, not authenticated as `cp_uat01_cashier`. No credentials were entered or handled, and no separate authorized manager session was available.
- Day #10 and tills #16/#49 remain OPEN. Till #16's close fields and report remain null.
- Order #67 remains `ready`, financially `open`, and linked to till #49. Orders #65 and #66 are the only orders linked to till #16; both are completed and paid, so no other open/unpaid order blocks #16.
- No `TILL_CLOSED` audit event for till #16 exists.

### Stop and scenario results

The required cashier authentication precondition failed. Per instruction, no close action was attempted; till #16 was not closed, and the final close was not confirmed. U10 remains preliminary/incomplete because its post-close blind-close view cannot be checked without closing through the authorized UI.

| Scenario | Result | Reason |
|---|---|---|
| U12 — closed-till immutability | **BLOCKED** | No authorized cashier session; till #16 was not closed. |
| U13 — own/other cashier report access | **BLOCKED** | No authenticated cashier session; neither report was opened. |
| U14 — manager variance report | **BLOCKED** | No authenticated manager session was available. |
| U15 — report reprint and 80mm output | **BLOCKED** | No authenticated cashier session; no report was closed/reprinted. |

No screenshots of these report scenarios were possible because their UIs were not reached. No till #49 or day #10 was closed, no kitchen jobs #84–#88 were retried, and U6 refund, U8, U19, U21, and physical kitchen printing retain their prior statuses. No migration, code change, deployment, reset, or Step 6 work occurred. Stop for review; resume only after the owner establishes authorized cashier and manager browser sessions.

### CP-UAT-01g manager-session follow-up

- The shared browser now shows the `manager` identity on `/restaurant/`, not the authorized cashier who owns till #16. No credentials were entered or handled.
- Read-only checks still show day #10 and tills #16/#49 OPEN. Order #67 remains ready/unpaid on till #49; the only orders on #16 are #65/#66, both completed and paid. The U11 fix remains present in the running web container.
- No close action was attempted. Closing till #16 from the manager session would not exercise the required cashier-owned close flow, so U10's post-close verification and U12–U15 remain blocked. In particular, U14 also needs till #16 to be closed through its authorized cashier flow before the manager can inspect that closed report.
- No report UI was opened and no report screenshots were captured. Resume when the shared browser is authenticated as `cp_uat01_cashier`; after the final cashier close and own/other report checks, use the authorized manager session for U14.

### CP-UAT-01g continued — cashier close and U12–U15

- **Preconditions:** Runtime remained at commit `9eec95f52e693530d1cef39d9397bf212d513aac`; the shared browser was authenticated as `cp_uat01_cashier`. Read-only checks showed day #10 and tills #16/#49 OPEN, order #67 open/unpaid on #49, and only completed/paid orders #65/#66 on #16. The U11 fix hashes matched the checkout.
- **U10 — PASS:** The close form showed only the actual-cash field before confirmation; neither expected cash nor variance appeared. Using the user-provided counted amount `889.20` EGP, the cashier confirmed the close. The report displayed expected `1,166.90`, counted `889.20`, and `SHORT -277.70`. The close wrote the snapshot and `TILL_CLOSED` event. Till #16 is CLOSED; no valid close was performed on #49 and day #10 remains OPEN.
- **U12 — PASS with UI-scope note:** After closure, Till Management offered only “Open a new till”; the closed report offered only layout and print links, not close/edit controls. The report reloaded with the same figures. No second close, direct POST, or guessed/constructed mutation URL was attempted because the normal UI exposed no such action.
- **U13 — PASS with target-state limitation:** As `cp_uat01_cashier`, report #16 loaded and showed the cashier’s full report. Navigating to the #49 receipt returned 404 (“No TillSession matches the given query”) and exposed no financial figures. Till #49 is OPEN, so the closed-other-cashier permission branch remains untested; it was not closed to manufacture that condition.
- **U14 — PASS:** The authenticated `manager` session opened report #16. It showed expected `1,166.90`, actual `889.20`, variance `-277.70`, label `SHORT`. No report fields were changed.
- **U15 — PASS:** Returned to `cp_uat01_cashier` and clicked the report’s “Print 80mm” UI link. The report displayed the `REPRINT 18 Nov 2026 12:48 by cp_uat01_cashier` copy marker and a narrow, readable single-column print layout. Audit records show `REPORT_PRINTED` at close and `REPORT_REPRINTED` for the cashier. The stored snapshot hash remained `0185697464ab2eea02547df0853c6cc9` before and after the reprint.
- Screenshots captured in this continuation: pre-close blind form, closed report, post-close Till Management controls, #49 404 denial, manager variance view, and 80mm report/reprint marker. Physical printing was not verified; no kitchen printer job #84–#88 was retried.

Day #10 and till #49 remain OPEN. U17/U18 were not started. U6 refund, U8, U19, U21, and kitchen physical printing retain their prior statuses. No application code changed, no migration/deployment/reset occurred, and no Step 6 work began. Stop here for review.
