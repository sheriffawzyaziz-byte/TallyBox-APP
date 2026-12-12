# Changes Since VOL1-RC

## Snapshot

- **Repository:** `/home/sherif/store-system-clean`
- **Branch:** `inventory-lite-hardening`
- **HEAD:** `c046f39d82beb5e6147f04b636662bad821e370e` — Copilot, 2026-11-09 11:24:49 +02:00, “Inventory Lite: till cash operations service, audit, reports and slip”.
- **Report date:** 2026-11-09.
- **Read-only actions performed:** Git/filesystem inspection; `manage.py check`; `manage.py makemigrations --check --dry-run`; Django read queries; `showmigrations`; HTTP status request; Docker metadata inspection; wrote the two requested diff files outside the repository and this report.
- **Not run:** Tests, image build, container recreation/restart, migrations, deployment, or manual UAT. The user selected strict read-only after the prompt’s “no restart, no deploy” rule was found to conflict with the requested forced web-container recreation. No test suite was run because the prompt requires that recreation before testing. No files outside the authorized report/diff outputs were changed by this audit.

Evidence: `git rev-parse HEAD` and `git show -s --format='%H%n%an%n%ad%n%s' --date=iso-strict HEAD`; commands recorded below.

## Branches, refs, commits, and tags

`git branch -a` returned:

```text
clean-delivery
* inventory-lite-hardening
master
pos-cashier-cycle
reports-r1
```

`git log --oneline --decorate --all --since='2026-11-09'` returned no rows. The loop counting `git rev-list c046f39..<ref>` returned no branch or remote ref with commits after `c046f39`. `git rev-list --count c046f39..HEAD` returned `0`; `git diff --name-status c046f39..HEAD -- . ':!*.sqlite3'` returned no rows. Therefore there are no post-baseline commits to tabulate or inspect with `git show --stat`.

`git tag --sort=-creatordate | head -15` returned:

```text
stage-deployed-20261108
pos-cycle-2c-accepted
checkpoint-12-snapshot
```

`git stash list` returned no rows.

These are the names currently present; this inspection does not establish whether an untagged commit was deployed to stage.

| Hash | Author | Date | Subject | Files | Migrations |
|---|---|---|---|---|---|
| No commits after baseline | — | — | `HEAD` equals `c046f39` | — | — |

## Uncommitted work

`git diff --stat -- . ':!*.sqlite3'` returned **43 files changed, 2,545 insertions(+), 644 deletions(-)**. The untracked-file listing returned **13 paths**. Git status also showed `db.sqlite3` modified and `db_backup_01.sqlite3` through `db_backup_17.sqlite3` deleted; these paths were excluded from diff collection and were not opened, changed, or restored.

Tracked changed paths:

```text
finance/forms.py
finance/services.py
finance/tests.py
finance/views.py
parties/forms.py
parties/tests.py
products/models.py
products/tests.py
purchases/forms.py
purchases/tests.py
reports/services.py
requirements.txt
restaurant/forms.py
restaurant/services.py
restaurant/tests.py
restaurant/views.py
sales/forms.py
sales/services.py
sales/tests.py
sales/views.py
static/css/restaurant-order-detail.css
store_system/urls.py
templates/finance/inventory_report.html
templates/finance/payment_report.html
templates/finance/sales_report.html
templates/finance/till_operation_slip.html
templates/finance/tills_report.html
templates/finance/voids_returns_report.html
templates/layouts/base.html
templates/parties/create.html
templates/parties/edit.html
templates/purchases/create.html
templates/purchases/details.html
templates/purchases/list.html
templates/restaurant/_menu_picker.html
templates/restaurant/dashboard.html
templates/restaurant/order_detail.html
templates/restaurant/order_return_form.html
templates/restaurant/pos.html
templates/sales/create.html
templates/sales/list.html
templates/shared/category_report_filters.html
templates/shared/date_range_filters.html
```

Untracked paths:

```text
reports/access.py
reports/exports.py
reports/tests_r1.py
reports/tests_r2.py
reports/views.py
static/css/reports-print.css
templates/reports/dashboard.html
templates/reports/filter_form.html
templates/reports/peak_hours_report.html
templates/reports/table_report.html
templates/shared/report_branch_filter.html
templates/shared/report_export_toolbar.html
```

Completeness state: **NOT VERIFIED**. Git status and diffs show worktree contents but do not establish whether the changes are complete or half-done.

Evidence: `git status --short --branch`; `git diff --stat -- . ':!*.sqlite3'`; `git diff --name-only -- . ':!*.sqlite3'`; `git ls-files --others --exclude-standard | grep -v 'sqlite3'`.

### Changes identifiable in the uncommitted diff

- No migration files or management-command files are changed or untracked. No new management command is evidenced by the path checks. The existing `restaurant/management/commands/check_tracked_menu_items.py` performs a queryset read and prints matching menu items.
- `store_system/urls.py` adds report routes: `/reports/`, `/reports/sales-by-item/`, `/reports/product-mix/`, `/reports/stock-balance/`, `/reports/low-stock/`, `/reports/suspicious-voids/`, `/reports/peak-hours/`, and `/reports/average-check/`. Route definitions are at `store_system/urls.py:203-219`.
- `reports/views.py` is untracked and contains corresponding report views. It references authority codes including `reports.view_sales`, `reports.view_inventory`, and `reports.view_voids_returns`; those codes already appear in the unchanged `accounts/authorities.py:81-85`. The authority registry itself has no diff.
- `requirements.txt` had a reporting-export dependency in the earlier snapshot; Step 1 removes it.
- No tracked or untracked change to `store_system/settings.py` or a Git-visible `.env*` path was reported. Ignored environment files were not read.
- No migration files are changed or added in the worktree paths reported by Git; the migration drift check reported `No changes detected`.

Evidence: `git diff --unified=3 -- store_system/urls.py requirements.txt`; `git diff -- accounts/authorities.py accounts/permissions.py`; migration/command path checks; `rg` results in `accounts/authorities.py`.

## Review diffs

Created outside the repository, using the requested commands:

| File | Size |
|---|---:|
| `/home/sherif/review/since-vcl-rc.diff` | 0 bytes |
| `/home/sherif/review/uncommitted.diff` | 198,553 bytes |

The committed diff is empty because `HEAD` equals the baseline. The uncommitted diff excludes `*.sqlite3`; Git's ordinary diff does not include untracked files, whose paths are listed above.

Evidence: `wc -c /home/sherif/review/since-vcl-rc.diff /home/sherif/review/uncommitted.diff`.

## Tests and verification

The supplied baseline is **296 passing tests** (as stated in the task prompt); this audit did not independently rerun that baseline. Current test results versus 296: **NOT RUN / no current count**. Tests were not run because they were ordered after a forced container recreation, which conflicts with the user-confirmed strict read-only/no-restart choice.

| Command | Result |
|---|---|
| `docker compose -p restaurant-clean exec -T web python manage.py check` | `System check identified no issues (0 silenced).` |
| `docker compose -p restaurant-clean exec -T web python manage.py makemigrations --check --dry-run` | `No changes detected` |
| Test suite | Not run, for the reason above |
| Image rebuild / force recreation | Not run, for the reason above |

The currently running image metadata reported `created=2026-11-09T19:52:38.348447874Z`; its container reported `created=2026-11-09T19:52:44.94723795Z` and `started=2026-11-09T19:52:52.019575675Z`. This is metadata for the image/container that existed during inspection, not a build performed by this audit.

Evidence: command outputs above; `docker inspect -f '{{.Image}}' restaurant-clean-web-1`, `docker image inspect`, and `docker inspect` on `restaurant-clean-web-1`.

## Lab database and HTTP state

All queried values below came from the active `restaurant-clean` web container. No migration or database-write command was run.

| Check | Observed value |
|---|---|
| `core.0012_systemsetting_inventory_switches` | Applied (`[X]`) |
| `inventory.0008_movement_actor_and_constraints` | Applied (`[X]`) |
| Tracked restaurant menu items | 0 |
| Tracked items without recipes | 0; `check_tracked_menu_items` printed `No tracked menu items without a recipe.` |
| `SystemSetting.inventory_enabled` | `True` |
| `SystemSetting.inventory_block_negative_stock` | `False` |
| Effective `settings.RETAIL_SALES_ENABLED` | `False` |
| HTTP status for `http://127.0.0.1:8600/` | `302` |

Evidence: `showmigrations core inventory`; one `manage.py shell -c` containing only `.values()` and `.count()` reads; `manage.py check_tracked_menu_items`; `curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8600/`.

## Reports audit status

`docs/audits/REPORTS-AUDIT-R0.md` exists (149 lines). Before creating this deliverable, no `docs/` paths were changed, added, or untracked in the worktree, and `git diff --name-status c046f39..HEAD -- docs` was empty. This audit report is the only `docs/` file created for the current task; `REPORTS-AUDIT-R0.md` itself is unchanged since the baseline.

Docs/specs created or changed by this audit: `docs/audits/CHANGES-SINCE-VOL1-RC.md` — first heading: `# Changes Since VOL1-RC`. No other docs/specs additions or modifications were found since the baseline.

Headings found in the report:

```text
# Reports Audit — R0
## Scope and method
## 1. Route and source inventory
## 2. Report capability coverage
## 3. Calculation, date, and access rules
## 4. Findings
## 5. Live data snapshot and reconciliation
## 6. Data model availability and gaps
## 7. Tests and verification
## 8. Proposed follow-up (no changes made in R0)
## 9. Not verified
```

The report has no separate table titled “proposed classification”. Its section 4 findings table (severity classification) is reproduced verbatim:

| ID | Severity | Finding and impact | Evidence |
|---|---|---|---|
| F1 | HIGH | **Restaurant dashboard sales values are not reconcilable.** `SalesInvoice.net_total` already includes service and VAT (`sales/services.py:60`); the dashboard adds VAT again and adds returns to “Net Sales”. “Net Payments” then algebraically reduces to the pre-adjustment `sales_total`, so refunds do not reduce it. Its return query reads only legacy `SalesReturn`, not restaurant `OrderReturn`. The hourly chart also adds VAT a second time and adds returns as positive sales. The live DB has 1 restaurant return and 0 legacy returns, so the dashboard return KPI would omit that return. | `restaurant/views.py:243,251,265,271-292`; `templates/restaurant/dashboard.html:720-775,851-853`; live DB counts in §5. |
| F2 | MEDIUM | **EOD product return quantities/amounts omit restaurant returns.** `item_sales` builds returned product totals only from `SalesReturnItem`, while restaurant returns are stored in `OrderReturnItem`. EOD refund totals can include the restaurant return while the product-level returned quantity/amount remains understated. The current live return is on the open date, so no closed live EOD demonstrates this discrepancy. | `finance/services.py:1133-1144`; `restaurant/models.py:1330,1427`; EOD item table `templates/finance/end_of_day_report.html:142-164`. |
| F3 | MEDIUM | **Sales cost/profit are estimates, not historical COGS.** Sales report cost is sold quantity × current `Product.purchase_price` less returns at current price. `SalesItem` has no cost snapshot. Inventory report likewise values on-hand quantity at current product purchase price rather than inventory-layer costs. Do not treat these values as accounting-grade profit/valuation. | `reports/services.py:479-508`; `sales/models.py:167`; `finance/views.py:1555`; `products/models.py:76`. |
| F4 | MEDIUM | **Waste from returns is missing in Voids & Returns.** Restaurant void rows include `is_waste`; return summary rows do not include `OrderReturnItem.disposition`/`waste`. The template's Waste column therefore shows a dash for return lines, and the totals do not give a waste quantity/value. | `reports/services.py:103-180`; `templates/finance/voids_returns_report.html:155-204`; `restaurant/models.py:1427`. |
| F5 | MEDIUM | **A historical EOD snapshot lacks consolidated totals.** Live EOD record 1 (2026-11-06) has three till summaries but no `summary.totals`; the report template defaults missing totals to zero. This is a stored-data/versioning issue, not verified as a current close-path failure. Avoid presenting the consolidated zeroes as actual totals. | `templates/finance/end_of_day_report.html:62-70`; live DB snapshot details in §5. |
| F6 | LOW | **Finance “Net activity” is not profit or P&L.** Its value is posted invoice net totals minus posted purchase invoice totals; it excludes expenses, COGS, inventory valuation, and other financial adjustments. | `finance/views.py:208-245`; `templates/finance/dashboard.html:1-55`. |
| F7 | LOW | **Generic report export labels overstate the output format.** “Export to PDF” invokes `window.print()`, and “Export to Excel” creates an HTML document downloaded as `.xls`; neither is server-generated PDF/XLSX. | `static/js/document-exports.js:10-45,50-57`. |

Report change status since `c046f39`: no committed change; uncommitted `reports/services.py` is modified, and `reports/access.py`, `reports/exports.py`, `reports/views.py`, `reports/tests_r1.py`, and `reports/tests_r2.py` are untracked.

Evidence: `test -f docs/audits/REPORTS-AUDIT-R0.md`; `wc -l`; `rg -n '^#{1,6} '`; Git status/diff on `docs` and report paths; report source lines 1, 65-76, 134-149.

## Deploy-artifact changes

No tracked or untracked Git-visible changes were reported for `Deploy_Restaurant.ps1`, `Deploy_Restaurant_Remote.sh`, `Deploy_Menu.bat`, compose files, `Dockerfile`, or `.env*` templates, either committed after the baseline or uncommitted. Deploy-artifact diff stat: empty. Ignored environment files were not inspected.

Evidence: `git diff --stat c046f39..HEAD -- Deploy_Restaurant.ps1 Deploy_Restaurant_Remote.sh Deploy_Menu.bat '*compose*' Dockerfile '.env*'`; uncommitted `git diff --stat` and `git ls-files --others` for those paths.

## Owner answers (left for owner)

- Was anything deployed to stage after 2026-11-08? Deployed commit / `git describe --tags`:
- Was manual UAT performed? Result per scenario:
- Were merges or tags made (`vol1`, merges into `pos-cashier-cycle` / `clean-delivery`):
- Were settings defaults, scope, or report classifications decided without the reviewer?
- Was any VM/stage cleanup performed (other projects, swap, log rotation, Caddy/proxy):

## Facts I could not verify

- Whether any uncommitted feature is complete or half-done.
- Whether anything was deployed to stage, what commit is there, or whether manual UAT occurred.
- Whether the owner made decisions or performed infrastructure cleanup not represented in this repository.
- Current test-suite result (not run under the selected no-restart/read-only constraint).
- Whether ignored `.env*` files or external runtime configuration changed.
- Whether the report routes work under authenticated users; only route definitions and the unauthenticated root HTTP status were inspected.
