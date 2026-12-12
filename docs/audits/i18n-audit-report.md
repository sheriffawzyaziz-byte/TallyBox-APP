# i18n and UI Language Audit — Phase 5

## Status

**Incomplete; Batches 1 through 7 are deployed to 8600.** Earlier visual checks and remaining gaps are recorded under each batch. Batch 7 passed focused automated tests and was deployed. The authenticated visual check covered the accountant session after the required permissions were granted; some report UI and print-language observations remain open below. The remaining hardcoded English UI candidates listed below have not been changed. Full UI purity is not claimed.

## Batch 1 — prioritized strings

The 20 selected labels are: `Point of Sale`, `Orders`, `Tables`, `Search menu`, `Search dishes...`, `Search by`, `All fields`, `Name`, `Barcode`, `Code`, `Open till`, `Current order`, `No items in the order yet.`, `Subtotal`, `Discount`, `VAT`, `Total`, `Send new items to kitchen`, `Send to kitchen`, and `Table QR codes`.

The relevant POS/navigation, shared menu picker, and order detail templates now mark only these selected labels for translation. `Point of Sale`, `Total`, and `Table QR codes` were already present in the Arabic catalog; their translations are reused. The Orders link also uses the translated `Orders` catalog entry for its accessible name. `Gross Sales` was considered but left unchanged because `PrintLanguageMiddleware` forces the configured print language for `/reports/` routes, independently of the EN/AR switcher. The batch does not translate other candidate strings in these screens.

## Configuration and implementation

- `store_system/settings.py:73`: `LocaleMiddleware` was already installed in the correct position (after session middleware and before common middleware).
- `store_system/settings.py:139-146`: enabled Arabic and English and configured `LOCALE_PATHS` to the repository `locale/` directory.
- `store_system/urls.py:90`: the Django `set_language` routes were already included at `/i18n/`; no URL change was needed.
- `templates/layouts/base.html`: added current-language `lang`/RTL attributes, EN/AR POST controls using `set_language`, and translated the main navigation and shared shell labels. Sidebar labels set by existing JavaScript now read their localized strings from template data attributes.
- `templates/restaurant/customer_menu.html` and `templates/restaurant/customer_order_status.html`: added EN/AR switches and language-aware `lang`/`dir` attributes to the standalone guest screens.
- `templates/restaurant/table_qr_print.html`: replaced the hardcoded Arabic QR instruction with a translatable English source string and made the document direction follow the active language.
- `locale/ar/LC_MESSAGES/django.po`: the earlier 146-message catalog now includes 17 new Batch 1 translations; three selected messages were already translated and reused. No backend code was changed.
- `locale/ar/LC_MESSAGES/django.mo`: compiled with `compilemessages -l ar`.
- No model/schema changes were made. `makemigrations` was not run because i18n adds no database changes.

## Verification

- `python manage.py makemessages -l ar`: completed successfully in a temporary container with gettext installed.
- `python manage.py compilemessages -l ar`: completed successfully.
- Focused Django language-switcher, Arabic RTL/catalog output, base-template, and QR-print direction tests: **4 passed** against the current workspace source.
- Batch 1 POS, order-send behavior, and QR-title tests: **3 passed** against the current workspace source after compiling the Arabic catalog. After the visual check found an English sidebar occurrence and accessible-name fallback, the POS translation test was updated and rerun: **1 passed**.
- An attempted test to switch `Gross Sales` on the sales report to Arabic showed that `PrintLanguageMiddleware` enforces `SystemSetting.print_language` for `/reports/`. The report label was therefore excluded from this batch rather than changing existing report-language behavior.
- Template scan for literal Arabic Unicode characters after the QR print changes: **none found**. Dynamic values such as names and menu data were not altered or classified as UI strings.
- 8600 was rebuilt from the existing running image using an isolated temporary context containing only i18n settings/catalog changes and the affected templates. Startup ran `migrate --noinput` and reported **No migrations to apply**; no migrations or database changes were introduced.
- Browser check on the shared 8600 POS page confirmed the Arabic heading, sidebar Point of Sale link, Orders and Tables links, search controls, empty-cart label, totals, and send-to-kitchen button. The document reports `lang="ar" dir="rtl"` and the Orders link's accessible name is Arabic. The Open till prompt was not visible because a till was already open.

## Batch 2 — actions and page headings

The second batch marks selected user-visible actions and page headings in Sales, Purchases, Inventory, and Finance templates for Arabic translation. The actual headings in the code are `Sales Invoices` and `Inventory movements` rather than the requested shorthand `Sales List` and `Inventory List`; the existing wording was translated without renaming screens. `Purchase Invoice` and `Till Management` are also covered. The existing `Till Management` and `Open till` catalog entries were reused.

Translated action labels include the available Save, Cancel, Confirm, Print, and Post controls and confirmation prompts, including sales returns, purchase posting, stocktake, day open/close, and till close. The scan found no visible Add, Edit, or Delete action labels in the selected templates, so no unused translations were added. Print labels in the shared export toolbar were included because it is used by Sales details and the End of Day report. No `value`, `id`, or `name` attributes, form behavior, or button order were changed.

Files changed for Batch 2:
- `templates/sales/list.html`, `templates/sales/details.html`, `templates/sales/return.html`
- `templates/purchases/list.html`, `templates/purchases/create.html`, `templates/purchases/details.html`
- `templates/inventory/list.html`, `templates/inventory/spot_check.html`, `templates/inventory/cost_adjustment_history.html`
- `templates/finance/open_of_day.html`, `templates/finance/end_of_day.html`, `templates/finance/till_management.html`, `templates/finance/till_operation_slip.html`, `templates/finance/_till_closing_report_content.html`, `templates/finance/end_of_day/_report_content.html`, and `templates/shared/export_toolbar.html`
- `locale/ar/LC_MESSAGES/django.po` and compiled `django.mo`; 24 new messages were added. No migrations were created.
- Focused Arabic-rendering tests were added in `sales/tests.py`, `purchases/tests.py`, `inventory/tests.py`, and `finance/tests.py`.

Verification and deployment:
- `compilemessages -l ar`: passed in a temporary container with gettext installed.
- Four focused Django translation tests across Sales, Purchases, Inventory, and Finance: **4 passed**. They verify the relevant page headings and actions, including the shared print toolbar.
- `manage.py check`: passed for the Batch 2 overlay image.
- Deployed to 8600 as `restaurant-clean-web-i18n-batch2`, based on the Batch 1 image with only the changed templates and Arabic catalog overlaid. Startup ran migrations and reported **No migrations to apply**. The database, other services, and volumes were not recreated.
- In the shared browser, the existing `Casher` account opened Till Management. The page heading and Close till action appeared in Arabic; switching to EN displayed their English text, and switching back restored Arabic. The cashier view showed the management-only totals notice but no expected cash or variance figures.
- The same cashier session could not access Purchases (`403 Forbidden`); Sales did not render for that account. No permissions or users were changed. Automated tests cover the translated screens, but cashier-based visual verification of Sales and Purchases remains open until an already-authorized cashier account is available.

## Batch 3 — product management and reorder workflow

This batch adds 30 new Arabic catalog messages for product list/create/edit screens, product form labels and validation, shared category filters, and the inventory reorder screen. Existing catalog messages for Products, Ingredients, Code, Barcode, Description, POS image, and Save Stocktake are reused. The shared category filter is also used by other pages, so its labels now follow the selected UI language wherever that include appears.

No dedicated category CRUD templates exist under the product templates; category labels in the product form and category selectors are translated, while category values from the database are left unchanged. This batch deliberately stops at 30 new messages. The remaining stocktake instructions/table headings and inventory movement table headings are deferred, as are dynamic product stock-status values.

Files changed for Batch 3:
- `templates/products/list.html`, `templates/products/create.html`, and `templates/products/edit.html`
- `templates/shared/category_report_filters.html`
- `templates/inventory/reorder.html` and selected shared/category labels plus the reorder link in `templates/inventory/list.html`
- `products/forms.py`: lazy translation for visible product-field labels and the category validation message. No model or schema changes.
- `products/tests.py` and `inventory/tests.py`: Arabic form-label/error, product-list/create, reorder, and existing stocktake rendering checks.
- `locale/ar/LC_MESSAGES/django.po` and compiled `django.mo`; **30 new messages**. No migrations.

Verification and deployment:
- `compilemessages -l ar`: passed in a temporary container with gettext installed.
- `products.tests.ProductCategoryFormTests` and `inventory.tests.InventorySpotCheckTests`: **24 passed**. Coverage includes Arabic product list/form rendering, translated field labels and validation, reorder screen labels and empty state, plus existing stocktake behavior.
- `manage.py check` is run against the overlay image before deployment.
- The Batch 3 overlay is deployed to 8600 from the existing Batch 2 image with only the changed templates, product form, and compiled catalog overlaid. Startup reports **No migrations to apply**; no database or volume recreation.
- Browser visual verification has not yet been performed for Batch 3. The shared browser currently shows the Products page as Admin; no cashier or user permissions were changed, and the Admin session was not used for a manual UAT check.

## Batch 4 — stocktake, movement history, and cost adjustments

This batch translates the stocktake screen, inventory movement headings, reorder table headings, and cost-adjustment history. It adds 41 Arabic catalog messages. Since `PrintLanguageMiddleware` deliberately applies `SystemSetting.print_language` to `/reports/`, Arabic report output now requires selecting Arabic as the print language; the existing English choice remains the default. The interface `default_language` setting remains English-only.

Files changed for Batch 4:
- `templates/inventory/spot_check.html`, `templates/inventory/list.html`, `templates/inventory/reorder.html`, and `templates/inventory/cost_adjustment_history.html`
- `locale/ar/LC_MESSAGES/django.po` and compiled `django.mo`; **40 new messages**
- `inventory/tests.py`: Arabic rendering checks for stocktake, movement headings, reorder headers/fallbacks, and cost-adjustment history. The report test sets `print_language="ar"` to exercise the existing report-language behavior.
- `core/models.py`: added Arabic to print-language choices only; the default remains English.
- `core/migrations/0017_alter_systemsetting_print_language.py`: choices-state migration only. `sqlmigrate` reports `(no-op)`; no database columns or existing setting values are changed.
- `core/tests.py`: the settings form test verifies that Arabic print language can be saved while the general interface language remains English.

Verification and deployment:
- `core.tests.SystemBrandTests.test_settings_form_saves_payment_print_and_timeout_values` and `inventory.tests.InventorySpotCheckTests`: **20 passed**.
- The Batch 4 image passed `manage.py check`, `makemigrations --check --dry-run`, and direct Arabic catalog/choice verification.
- Before applying the migration, a fresh PostgreSQL dump was created outside the repository at `/tmp/restaurant-clean-i18n-batch4-pre-migration.sql` (634,647 bytes; contains the standard `-- PostgreSQL database dump` header).
- Deployed only the web service as `restaurant-clean-web-i18n-batch4-visualfix`, based on the Batch 4 image with an isolated template/catalog overlay. The startup reported **No migrations to apply**; no volume was deleted, and the existing print-language setting was not changed.
- In the shared browser, stocktake and reorder pages were checked in Arabic and English; the missing static headings and the `Unassigned` fallback now display in Arabic. The inventory movement list headings display in Arabic. System Settings shows Arabic as an available print language, while English remains selected. Cost Adjustment History correctly stays in English under that current print-language setting, even when the interface language is Arabic; Arabic output is covered by the automated test with `print_language="ar"`.
- Dynamic stock-status text such as `Out of stock` and category names from database records still appear in English. These data/status values were previously deferred and are not included in this batch.

## Batch 5 — stock-status labels

This batch translates the three computed stock-status labels in product and reorder screens:
- `Out of stock` -> `نفد المخزون`
- `Below minimum stock` -> `أقل من الحد الأدنى للمخزون`
- `Normal` -> `طبيعي`

The existing English `stock_status` property remains unchanged for data/API compatibility and tests. Templates now use a separate `stock_status_key` property to choose the translated label; no stock balances or thresholds are altered.

Files changed:
- `products/models.py`: added `stock_status_key`; existing `stock_status` output remains English.
- `templates/products/list.html`: translated stock-status cells.
- `templates/inventory/reorder.html`: translated stock-status cells.
- `inventory/tests.py`: added Arabic and English stock-status rendering coverage.
- `locale/ar/LC_MESSAGES/django.po` and compiled `django.mo`: three new Arabic messages.

Verification:
- `InventorySpotCheckTests` and `ProductCategoryFormTests`: **27 passed**.
- `manage.py check` passed as part of the test runs.
- No model migration or database change is required.
- Deployed to 8600 as `restaurant-clean-web-i18n-batch5`; startup reported **No migrations to apply** and the login endpoint returned HTTP 200.
- Browser UAT with Admin: switched to Arabic and confirmed `نفد المخزون` on Inventory Reorder and Products. Switched back to English and confirmed `Out of stock` remains unchanged. `Below minimum stock` and `Normal` are covered by automated rendering/tests because no matching live stock state was present during the visual check.

## Batch 6 — roles and users

This batch translates the visible account-management templates for roles and users:
- role list/create/edit screens
- user list/create/edit/change-password screens
- account status, actions, confirmation text, and empty states

No permissions, user records, role records, form field names, values, or submission behavior are changed.

Files changed:
- `templates/accounts/role_create.html`
- `templates/accounts/role_list.html`
- `templates/accounts/user_create.html`
- `templates/accounts/user_edit.html`
- `templates/accounts/user_list.html`
- `templates/accounts/user_change_password.html`
- `accounts/tests.py`: added Arabic account-management rendering coverage and updated the existing role-list test for language-neutral rendering.
- `locale/ar/LC_MESSAGES/django.po` and compiled `django.mo`: account-management labels and guidance translations.

Verification:
- `accounts.tests.RoleManagementTests`: **33 passed**.
- `manage.py check` and catalog compilation passed.
- No migration or database data change is introduced.
- Deployed to 8600 as `restaurant-clean-web-i18n-batch6-visualfix-final`; startup reported **No migrations to apply** and the login endpoint returned HTTP 200.
- Visual review in the authenticated Admin session confirmed Arabic role list headings, role-create guidance, role-create buttons, edit-user headings, account status, approval PIN guidance, and save/cancel actions.
- Follow-up visual review identified English role names and role-group labels; these were translated in the account forms and role/user templates for Cashier, Owner, Accountant, Manager, and Admin, plus the account authority group headings.
- A final shared-browser relaunch returned to the login page, so no live login/session UI was left open for further visual UAT. No credentials, roles, users, permissions, or data were changed.
- The later shared-browser review on 8600 confirmed Arabic user/role lists, role names, user form labels, and EN/AR switching. It also exposed untranslated authority names in role-create/edit forms and user permission summaries. With approval, Arabic catalog entries were added for those labels; permission codes, records, assignments, and form values remain unchanged.
- Added focused assertions for translated authority names in role creation and user permission summaries, including preservation of the `pos.access` form value. `accounts.tests.RoleManagementTests`: **33 passed**; catalog compilation passed.
- Deployed to 8600 as `restaurant-clean-web-i18n-batch6-permission-labels`, based on the previous Batch 6 image with only the updated Arabic catalog overlaid. Startup reported **No migrations to apply**; HTTP check returned 302 to login.
- The deployment restart required a fresh Admin login. Post-deployment visual review confirmed the role-create authority labels display in Arabic, switch to English with EN, and return to Arabic with AR. The user-edit permission summary also displayed translated group and permission labels; the `pos.access` value remained unchanged. No forms were submitted and no users, roles, permissions, or other data were changed.

## Batch 7 — financial reports, till closing, and restaurant print documents

This batch localizes the selected report filters, summaries, export/print controls, financial report and till-closing output, End-of-Day output, and restaurant invoice, guest-check, payment-receipt, and return-receipt print documents. The print-language middleware includes the related report and print routes and renders template responses before restoring the previous active language. Amount calculations and stored values are unchanged; Arabic locale formatting is reflected only in rendered output.

Files changed for this batch:
- `core/middleware.py`, `finance/services.py`, `reports/services.py`, `reports/filters.py`, and `reports/exports.py`
- Financial report, End-of-Day, till-closing, and shared report templates under `templates/finance/` and `templates/shared/`
- `templates/restaurant/document_print.html`, `templates/restaurant/payment_receipt.html`, and `templates/restaurant/return_receipt.html`
- `finance/tests.py` and `restaurant/tests.py` for print-language and output regression assertions
- `locale/ar/LC_MESSAGES/django.po` and compiled `django.mo`

Verification and deployment:
- `manage.py check`: passed.
- Focused language/report/receipt tests across Core, Finance, and Restaurant: **5 passed**. Added checks cover Arabic invoice labels and return credit-note output in addition to the existing report, guest-check, and payment receipt coverage.
- `compilemessages -l ar` and `msgfmt --check`: passed. `gettext` was installed only in a temporary container for catalog validation.
- Deployed as `restaurant-clean-web-i18n-batch7`, based on the existing Batch 6 image and containing only the Batch 7 application/templates/catalog overlay. Startup reported **No migrations to apply**; `manage.py check` passed and the login endpoint returned HTTP 302. No volume was deleted or recreated.
- Authenticated visual verification on 8600 was completed with the non-superuser `accountant` account after the required authorities were granted. The Admin superuser session was not used for UAT. Reports and print output were also verified through automated tests.
- Visual check with the non-superuser `accountant` account: the `/reports/tills/` page and closed till report `/finance/till/<id>/report/` returned HTTP 200. The account has `pos.view_till_variance`, `reports.view_tills`, and `pos.print_till_report`; the till report displayed figures and variance for the accountant role. `/reports/payments/` remains HTTP 403 because this account does not hold `reports.view_payments`. `/finance/till/` also returned HTTP 403 because the account lacks the POS/till-management authority required for that page.
- Follow-up visual check after granting the accountant the required report/till authorities: `/reports/discounts/`, `/reports/payments/`, `/reports/tills/`, and `/finance/till/` returned HTTP 200 for the shared browser session. The Discounts report displayed 7 rows and a total discount of `580.00`. The Payments report displayed `28,198.13` collections and `27,948.14` net collections. Till Management opened in Arabic with the heading `إدارة الخزنة`, RTL direction, and the open-till button. No open/close or financial action was submitted.
- The till-management report paths remained partially mixed-language: Batch 7 catalog entries translated the page heading and open-till action, while the paragraph `Open a till before processing POS sales.`, branch guidance, `This business day is still open after its business date.`, and the opening-cash label remained English. `/reports/discounts/`, `/reports/payments/`, and `/reports/tills/` remained English when switching to AR because `SystemSetting.print_language` is `en`; only UI routes outside print-language middleware switch to Arabic. This behavior is consistent with print-language separation but leaves report UI English when English is configured for printing.
- EN/AR switching was attempted on `/reports/tills/`; the page returned to English and `lang="en"` after the AR POST. The configured print language on 8600 is `en`, so print-route output rendered in English. This is consistent with the Batch 7 print-language design, but the requested cashier/accounting UI-language switch behavior remains dependent on the UI locale session rather than the print-only setting.
- No migration or database data change was introduced by this batch.

## Purity audit findings and remaining work

The pre-Batch-1 source scan covered 96 HTML templates. It found 1126 hardcoded English text/attribute candidates in 77 templates. This is a conservative source-text heuristic, so each candidate should be reviewed in its template context; it is not a claim that every candidate is user-visible. The full English/Arabic screen-purity goals therefore **do not pass yet**.

### Candidate counts by template

| Template | Text candidates | Attribute candidates |
|---|---:|---:|
| `templates/accounts/role_create.html` | 3 | 0 |
| `templates/accounts/role_list.html` | 9 | 0 |
| `templates/accounts/user_change_password.html` | 3 | 0 |
| `templates/accounts/user_create.html` | 6 | 0 |
| `templates/accounts/user_edit.html` | 10 | 0 |
| `templates/accounts/user_list.html` | 13 | 0 |
| `templates/core/settings.html` | 38 | 2 |
| `templates/finance/_till_closing_report_content.html` | 40 | 1 |
| `templates/finance/dashboard.html` | 4 | 0 |
| `templates/finance/end_of_day.html` | 15 | 0 |
| `templates/finance/end_of_day/_cash_reconciliation.html` | 1 | 0 |
| `templates/finance/end_of_day/_exceptions.html` | 1 | 0 |
| `templates/finance/end_of_day/_header.html` | 8 | 0 |
| `templates/finance/end_of_day/_payments.html` | 2 | 0 |
| `templates/finance/end_of_day/_report_content.html` | 5 | 1 |
| `templates/finance/end_of_day/_sales.html` | 2 | 0 |
| `templates/finance/end_of_day/_signature.html` | 1 | 0 |
| `templates/finance/end_of_day/_tills.html` | 15 | 0 |
| `templates/finance/end_of_day/_top_items.html` | 7 | 0 |
| `templates/finance/inventory_report.html` | 11 | 0 |
| `templates/finance/open_of_day.html` | 2 | 0 |
| `templates/finance/payment_report.html` | 10 | 1 |
| `templates/finance/sales_report.html` | 20 | 0 |
| `templates/finance/till_closing_report_screen.html` | 2 | 0 |
| `templates/finance/till_management.html` | 28 | 0 |
| `templates/finance/till_operation_slip.html` | 10 | 0 |
| `templates/finance/tills_report.html` | 35 | 1 |
| `templates/finance/voids_returns_report.html` | 33 | 1 |
| `templates/inventory/cost_adjustment_history.html` | 21 | 2 |
| `templates/inventory/list.html` | 11 | 0 |
| `templates/inventory/reorder.html` | 9 | 0 |
| `templates/inventory/spot_check.html` | 7 | 1 |
| `templates/parties/list.html` | 7 | 0 |
| `templates/products/create.html` | 2 | 0 |
| `templates/products/edit.html` | 2 | 0 |
| `templates/products/list.html` | 19 | 0 |
| `templates/purchases/details.html` | 8 | 0 |
| `templates/purchases/list.html` | 4 | 0 |
| `templates/reports/filter_form.html` | 29 | 1 |
| `templates/reports/table_report.html` | 3 | 1 |
| `templates/restaurant/_pos_menu_picker.html` | 17 | 8 |
| `templates/restaurant/dashboard.html` | 53 | 6 |
| `templates/restaurant/device_list.html` | 12 | 0 |
| `templates/restaurant/document_print.html` | 24 | 0 |
| `templates/restaurant/kitchen_printer_print.html` | 6 | 0 |
| `templates/restaurant/menu.html` | 13 | 0 |
| `templates/restaurant/menu_combos.html` | 9 | 0 |
| `templates/restaurant/menu_modifiers.html` | 12 | 0 |
| `templates/restaurant/menu_products.html` | 27 | 3 |
| `templates/restaurant/menu_products_import.html` | 6 | 0 |
| `templates/restaurant/modified_discounts.html` | 21 | 0 |
| `templates/restaurant/order_detail.html` | 122 | 3 |
| `templates/restaurant/order_form.html` | 6 | 0 |
| `templates/restaurant/order_return_form.html` | 24 | 2 |
| `templates/restaurant/orders.html` | 31 | 4 |
| `templates/restaurant/orders_export_pdf.html` | 11 | 0 |
| `templates/restaurant/payment.html` | 47 | 0 |
| `templates/restaurant/payment_receipt.html` | 12 | 0 |
| `templates/restaurant/pos.html` | 25 | 1 |
| `templates/restaurant/recipe.html` | 9 | 0 |
| `templates/restaurant/return_receipt.html` | 23 | 0 |
| `templates/restaurant/simple_form.html` | 3 | 0 |
| `templates/restaurant/table_edit.html` | 4 | 0 |
| `templates/restaurant/table_section_edit.html` | 5 | 0 |
| `templates/restaurant/table_section_form.html` | 3 | 0 |
| `templates/restaurant/tables.html` | 26 | 2 |
| `templates/sales/details.html` | 14 | 0 |
| `templates/sales/list.html` | 5 | 0 |
| `templates/sales/return.html` | 5 | 0 |
| `templates/shared/business_date_report_filters.html` | 23 | 2 |
| `templates/shared/category_report_filters.html` | 8 | 0 |
| `templates/shared/date_range_filters.html` | 4 | 1 |
| `templates/shared/report_branch_filter.html` | 3 | 0 |
| `templates/shared/report_empty_state.html` | 3 | 0 |
| `templates/shared/report_export_toolbar.html` | 2 | 0 |
| `templates/shared/report_print_header.html` | 7 | 0 |
| `templates/shared/report_summary_cards.html` | 0 | 1 |

### Hardcoded candidate strings with source locations

Each entry below is a literal candidate captured by the source scan (script/style contents and `blocktrans` content excluded). Dynamic database/user-generated values remain untouched. Review before translating to avoid treating identifiers, code, or data as UI text.

- `templates/accounts/role_create.html:8` (text): `Choose a name and review the authorities assigned to this role.`
- `templates/accounts/role_create.html:23` (text): `Authorities`
- `templates/accounts/role_create.html:67` (text): `Cancel`
- `templates/accounts/role_list.html:6` (text): `Roles &amp; Authorities`
- `templates/accounts/role_list.html:7` (text): `Create a role, then choose the authorities assigned to it.`
- `templates/accounts/role_list.html:10` (text): `Create Role`
- `templates/accounts/role_list.html:20` (text): `Name`
- `templates/accounts/role_list.html:21` (text): `Code`
- `templates/accounts/role_list.html:22` (text): `Authorities`
- `templates/accounts/role_list.html:23` (text): `Actions`
- `templates/accounts/role_list.html:34` (text): `Edit`
- `templates/accounts/role_list.html:39` (text): `No roles have been created.`
- `templates/accounts/user_change_password.html:5` (text): `Change Password`
- `templates/accounts/user_change_password.html:28` (text): `Cancel`
- `templates/accounts/user_change_password.html:29` (text): `Change password`
- `templates/accounts/user_create.html:5` (text): `Create User`
- `templates/accounts/user_create.html:6` (text): `Enter a name, a strong password, and assign one or more roles.`
- `templates/accounts/user_create.html:27` (text): `Roles (required)`
- `templates/accounts/user_create.html:35` (text): `Create an active role before adding a user.`
- `templates/accounts/user_create.html:42` (text): `Cancel`
- `templates/accounts/user_create.html:43` (text): `Create User`
- `templates/accounts/user_edit.html:5` (text): `Edit User &amp; Authorities`
- `templates/accounts/user_edit.html:15` (text): `Assigned Roles`
- `templates/accounts/user_edit.html:16` (text): `Uncheck all roles to remove every role authority from this user.`
- `templates/accounts/user_edit.html:24` (text): `No active roles are available.`
- `templates/accounts/user_edit.html:34` (text): `No authorities assigned.`
- `templates/accounts/user_edit.html:44` (text): `Account active (turn off to freeze access)`
- `templates/accounts/user_edit.html:49` (text): `Manager approval PIN`
- `templates/accounts/user_edit.html:51` (text): `Leave blank to keep the current PIN. Enter 4-8 digits to set or change it.`
- `templates/accounts/user_edit.html:64` (text): `Cancel`
- `templates/accounts/user_edit.html:65` (text): `Save Changes`
- `templates/accounts/user_list.html:6` (text): `Users`
- `templates/accounts/user_list.html:7` (text): `View user accounts and their assigned roles.`
- `templates/accounts/user_list.html:11` (text): `Create User`
- `templates/accounts/user_list.html:22` (text): `Name`
- `templates/accounts/user_list.html:23` (text): `Roles`
- `templates/accounts/user_list.html:24` (text): `Status`
- `templates/accounts/user_list.html:25` (text): `Actions`
- `templates/accounts/user_list.html:41` (text): `Active`
- `templates/accounts/user_list.html:43` (text): `Inactive`
- `templates/accounts/user_list.html:50` (text): `Edit`
- `templates/accounts/user_list.html:53` (text): `Change password`
- `templates/accounts/user_list.html:67` (text): `Delete`
- `templates/accounts/user_list.html:75` (text): `No users found.`
- `templates/core/settings.html:443` (attribute): `Settings sections`
- `templates/core/settings.html:444` (text): `QUICK NAVIGATION`
- `templates/core/settings.html:445` (text): `Business`
- `templates/core/settings.html:446` (text): `Sales rules`
- `templates/core/settings.html:447` (text): `Customer ordering`
- `templates/core/settings.html:448` (text): `Payments &amp; print`
- `templates/core/settings.html:449` (text): `Sessions &amp; returns`
- `templates/core/settings.html:450` (text): `End of Day`
- `templates/core/settings.html:451` (text): `Inventory`
- `templates/core/settings.html:452` (text): `Branch cash box`
- `templates/core/settings.html:460` (text): `Business &amp; branch`
- `templates/core/settings.html:461` (text): `Identity and contact information used throughout the system.`
- `templates/core/settings.html:481` (text): `Sales rules`
- `templates/core/settings.html:482` (text): `Set tax defaults, discounts, and minimum margin rules.`
- `templates/core/settings.html:506` (text): `Customer ordering`
- `templates/core/settings.html:507` (text): `Control whether customers can submit orders from their QR menu.`
- `templates/core/settings.html:527` (text): `Payments &amp; printing`
- `templates/core/settings.html:528` (text): `Choose accepted payment methods and customize printed documents.`
- `templates/core/settings.html:543` (text): `Current business logo`
- `templates/core/settings.html:545` (attribute): `Current business logo`
- `templates/core/settings.html:546` (text): `This logo is used on receipts, invoices, and reports.`
- `templates/core/settings.html:557` (text): `Sessions &amp; returns`
- `templates/core/settings.html:558` (text): `Configure inactivity logout and the return time limit.`
- `templates/core/settings.html:569` (text): `MIN`
- `templates/core/settings.html:586` (text): `End of Day`
- `templates/core/settings.html:587` (text): `Set an optional automatic closing time.`
- `templates/core/settings.html:607` (text): `Automatic closing is checked when the system receives a request after the selected time. If a till is still open or an invoice is pending, closing is deferred until tills are closed and invoices are settled.`
- `templates/core/settings.html:615` (text): `Inventory`
- `templates/core/settings.html:616` (text): `Enable stock, purchase, supplier, and inventory report features.`
- `templates/core/settings.html:633` (text): `Review your changes before saving.`
- `templates/core/settings.html:646` (text): `Read only`
- `templates/core/settings.html:659` (text): `Branch cash box`
- `templates/core/settings.html:660` (text): `The active cash box is selected automatically when a till opens. Use this section for branch setup, not daily till operations.`
- `templates/core/settings.html:667` (text): `Cash box name`
- `templates/core/settings.html:669` (text): `Add cash box`
- `templates/core/settings.html:676` (text): `Name`
- `templates/core/settings.html:677` (text): `Recorded balance`
- `templates/core/settings.html:678` (text): `Status`
- `templates/core/settings.html:679` (text): `Action`
- `templates/core/settings.html:700` (text): `No cash box is configured for this branch.`
- `templates/finance/_till_closing_report_content.html:3` (text): `Till Closing Report`
- `templates/finance/_till_closing_report_content.html:4` (text): `Report not recorded`
- `templates/finance/_till_closing_report_content.html:9` (text): `TILL CLOSING REPORT`
- `templates/finance/_till_closing_report_content.html:12` (text): `Report #`
- `templates/finance/_till_closing_report_content.html:13` (text): `Cashier:`
- `templates/finance/_till_closing_report_content.html:14` (text): `Business date:`
- `templates/finance/_till_closing_report_content.html:15` (text): `Opened:`
- `templates/finance/_till_closing_report_content.html:16` (text): `Closed by:`
- `templates/finance/_till_closing_report_content.html:17` (text): `Amounts in`
- `templates/finance/_till_closing_report_content.html:18` (text): `Printed`
- `templates/finance/_till_closing_report_content.html:21` (attribute): `Report actions`
- `templates/finance/_till_closing_report_content.html:24` (text): `A4`
- `templates/finance/_till_closing_report_content.html:28` (text): `Print 80mm`
- `templates/finance/_till_closing_report_content.html:29` (text): `Print A4`
- `templates/finance/_till_closing_report_content.html:32` (text): `Browser print / Save as PDF. No physical printer was verified.`
- `templates/finance/_till_closing_report_content.html:37` (text): `SALES`
- `templates/finance/_till_closing_report_content.html:38` (text): `Gross sales`
- `templates/finance/_till_closing_report_content.html:39` (text): `Discounts`
- `templates/finance/_till_closing_report_content.html:40` (text): `Net sales`
- `templates/finance/_till_closing_report_content.html:41` (text): `VAT`
- `templates/finance/_till_closing_report_content.html:42` (text): `Service`
- `templates/finance/_till_closing_report_content.html:43` (text): `TOTAL`
- `templates/finance/_till_closing_report_content.html:44` (text): `Orders:`
- `templates/finance/_till_closing_report_content.html:48` (text): `PAYMENTS`
- `templates/finance/_till_closing_report_content.html:52` (text): `None`
- `templates/finance/_till_closing_report_content.html:54` (text): `Net payments`
- `templates/finance/_till_closing_report_content.html:59` (text): `CASH RECONCILIATION`
- `templates/finance/_till_closing_report_content.html:60` (text): `Opening cash`
- `templates/finance/_till_closing_report_content.html:66` (text): `EXPECTED`
- `templates/finance/_till_closing_report_content.html:67` (text): `COUNTED`
- `templates/finance/_till_closing_report_content.html:72` (text): `EXCEPTIONS`
- `templates/finance/_till_closing_report_content.html:73` (text): `Voids (`
- `templates/finance/_till_closing_report_content.html:74` (text): `Refunds (`
- `templates/finance/_till_closing_report_content.html:78` (text): `Reason:`
- `templates/finance/_till_closing_report_content.html:81` (text): `Comps (`
- `templates/finance/_till_closing_report_content.html:85` (text): `CASH OPERATIONS`
- `templates/finance/_till_closing_report_content.html:88` (text): `Reason:`
- `templates/finance/_till_closing_report_content.html:90` (text): `No cash operations.`
- `templates/finance/_till_closing_report_content.html:95` (text): `SIGNATURES`
- `templates/finance/_till_closing_report_content.html:96` (text): `Cashier: ____________________`
- `templates/finance/_till_closing_report_content.html:97` (text): `Manager: ____________________`
- `templates/finance/dashboard.html:164` (text): `Cash box`
- `templates/finance/dashboard.html:166` (text): `Type`
- `templates/finance/dashboard.html:168` (text): `Reference`
- `templates/finance/dashboard.html:170` (text): `Amount`
- `templates/finance/end_of_day/_cash_reconciliation.html:2` (text): `CASH RECONCILIATION`
- `templates/finance/end_of_day/_exceptions.html:2` (text): `EXCEPTIONS`
- `templates/finance/end_of_day/_header.html:6` (text): `END OF DAY REPORT`
- `templates/finance/end_of_day/_header.html:7` (text): `Business date`
- `templates/finance/end_of_day/_header.html:8` (text): `Period`
- `templates/finance/end_of_day/_header.html:9` (text): `Report #`
- `templates/finance/end_of_day/_header.html:10` (text): `Closed by`
- `templates/finance/end_of_day/_header.html:11` (text): `Amounts in`
- `templates/finance/end_of_day/_header.html:12` (text): `Printed`
- `templates/finance/end_of_day/_header.html:13` (text): `REPRINT`
- `templates/finance/end_of_day/_payments.html:2` (text): `PAYMENTS`
- `templates/finance/end_of_day/_payments.html:7` (text): `No posted payments`
- `templates/finance/end_of_day/_report_content.html:3` (attribute): `Report layout and printing`
- `templates/finance/end_of_day/_report_content.html:5` (text): `A4`
- `templates/finance/end_of_day/_report_content.html:11` (text): `Screen fallback. Use the browser print dialog; physical printer connectivity is not verified.`
- `templates/finance/end_of_day/_report_content.html:12` (text): `Sales and Payments use the processing till's business date. Activity settled after midnight remains attributed to that business day.`
- `templates/finance/end_of_day/_report_content.html:13` (text): `Calendar-date activity different from this business date (till-linked): invoices`
- `templates/finance/end_of_day/_report_content.html:33` (text): `Consolidated totals are unavailable for this historical snapshot.`
- `templates/finance/end_of_day/_sales.html:2` (text): `SALES`
- `templates/finance/end_of_day/_sales.html:12` (text): `Orders`
- `templates/finance/end_of_day/_signature.html:2` (text): `Manager: ____________________ &nbsp; Date: __________`
- `templates/finance/end_of_day/_tills.html:4` (text): `TILLS`
- `templates/finance/end_of_day/_tills.html:8` (text): `Till / Cashier`
- `templates/finance/end_of_day/_tills.html:8` (text): `Times`
- `templates/finance/end_of_day/_tills.html:8` (text): `Cash movement`
- `templates/finance/end_of_day/_tills.html:8` (text): `Reconciliation`
- `templates/finance/end_of_day/_tills.html:14` (text): `Open`
- `templates/finance/end_of_day/_tills.html:14` (text): `Close`
- `templates/finance/end_of_day/_tills.html:31` (text): `No tills recorded`
- `templates/finance/end_of_day/_tills.html:39` (text): `Open`
- `templates/finance/end_of_day/_tills.html:40` (text): `Opening`
- `templates/finance/end_of_day/_tills.html:41` (text): `Cash sales`
- `templates/finance/end_of_day/_tills.html:42` (text): `Pay-ins`
- `templates/finance/end_of_day/_tills.html:43` (text): `Expected`
- `templates/finance/end_of_day/_tills.html:44` (text): `Counted`
- `templates/finance/end_of_day/_tills.html:48` (text): `No tills recorded`
- `templates/finance/end_of_day/_top_items.html:2` (text): `TOP ITEMS · TOP 10 BY NET AMOUNT`
- `templates/finance/end_of_day/_top_items.html:5` (text): `Item`
- `templates/finance/end_of_day/_top_items.html:5` (text): `Net quantity`
- `templates/finance/end_of_day/_top_items.html:5` (text): `Net amount`
- `templates/finance/end_of_day/_top_items.html:10` (text): `No item sales recorded`
- `templates/finance/end_of_day/_top_items.html:22` (text): `No item sales recorded`
- `templates/finance/end_of_day/_top_items.html:28` (text): `Sales by Item report`
- `templates/finance/end_of_day.html:12` (text): `End of Day`
- `templates/finance/end_of_day.html:15` (text): `OPEN`
- `templates/finance/end_of_day.html:25` (text): `Important: this action cannot be undone`
- `templates/finance/end_of_day.html:26` (text): `Continuing summarizes the day's activity and closes the business day. Every till must already be closed, and all unpaid orders must be settled or cancelled.`
- `templates/finance/end_of_day.html:27` (text): `A till and product sales report will be printed automatically after closing.`
- `templates/finance/end_of_day.html:36` (text): `Day cannot be closed: pending sales`
- `templates/finance/end_of_day.html:37` (text): `Post or settle these invoices, or cancel them, then try again.`
- `templates/finance/end_of_day.html:53` (text): `Day cannot be closed: open orders`
- `templates/finance/end_of_day.html:64` (text): `Open tills to be reconciled`
- `templates/finance/end_of_day.html:69` (text): `Till`
- `templates/finance/end_of_day.html:70` (text): `Cash box`
- `templates/finance/end_of_day.html:71` (text): `Cashier`
- `templates/finance/end_of_day.html:72` (text): `Opened`
- `templates/finance/end_of_day.html:89` (text): `There are no open tills. The day report will include tills already closed today.`
- `templates/finance/end_of_day.html:127` (text): `Cancel`
- `templates/finance/inventory_report.html:25` (text): `Branch`
- `templates/finance/inventory_report.html:26` (text): `Name`
- `templates/finance/inventory_report.html:27` (text): `Item Code`
- `templates/finance/inventory_report.html:28` (text): `Barcode`
- `templates/finance/inventory_report.html:29` (text): `Major category`
- `templates/finance/inventory_report.html:30` (text): `Family category`
- `templates/finance/inventory_report.html:31` (text): `Quantity`
- `templates/finance/inventory_report.html:32` (text): `Status`
- `templates/finance/inventory_report.html:34` (text): `Cost Per Unit`
- `templates/finance/inventory_report.html:35` (text): `Total Cost`
- `templates/finance/inventory_report.html:66` (text): `Total`
- `templates/finance/open_of_day.html:12` (text): `Open of Day`
- `templates/finance/open_of_day.html:15` (text): `Manual fallback`
- `templates/finance/payment_report.html:18` (text): `Amounts in EGP`
- `templates/finance/payment_report.html:36` (attribute): `Payments table`
- `templates/finance/payment_report.html:37` (text): `Scroll horizontally to view all columns`
- `templates/finance/payment_report.html:41` (text): `Payment Method`
- `templates/finance/payment_report.html:42` (text): `Amount`
- `templates/finance/payment_report.html:43` (text): `Payments (order x method)`
- `templates/finance/payment_report.html:44` (text): `Return Amount`
- `templates/finance/payment_report.html:45` (text): `Return documents`
- `templates/finance/payment_report.html:46` (text): `Net Amount`
- `templates/finance/payment_report.html:65` (text): `No payment data found.`
- `templates/finance/payment_report.html:71` (text): `Total`
- `templates/finance/sales_report.html:18` (text): `Amounts in EGP`
- `templates/finance/sales_report.html:43` (text): `Gross Sales`
- `templates/finance/sales_report.html:44` (text): `Discount Amount`
- `templates/finance/sales_report.html:45` (text): `Comps`
- `templates/finance/sales_report.html:46` (text): `Net Sales`
- `templates/finance/sales_report.html:47` (text): `Service`
- `templates/finance/sales_report.html:48` (text): `Tax`
- `templates/finance/sales_report.html:49` (text): `Total with tax`
- `templates/finance/sales_report.html:50` (text): `Net before returns`
- `templates/finance/sales_report.html:51` (text): `Order Count`
- `templates/finance/sales_report.html:52` (text): `Average Order`
- `templates/finance/sales_report.html:53` (text): `Cost`
- `templates/finance/sales_report.html:54` (text): `Return Net`
- `templates/finance/sales_report.html:55` (text): `Return Service`
- `templates/finance/sales_report.html:56` (text): `Return Tax`
- `templates/finance/sales_report.html:57` (text): `Return Total`
- `templates/finance/sales_report.html:58` (text): `Returned quantity`
- `templates/finance/sales_report.html:59` (text): `Void Net`
- `templates/finance/sales_report.html:60` (text): `Voided quantity`
- `templates/finance/sales_report.html:61` (text): `Profit`
- `templates/finance/till_closing_report_screen.html:12` (text): `Till closing report`
- `templates/finance/till_closing_report_screen.html:15` (text): `Till #`
- `templates/finance/till_management.html:13` (text): `Till Management`
- `templates/finance/till_management.html:14` (text): `Open a till before processing POS sales.`
- `templates/finance/till_management.html:18` (text): `Tills Report`
- `templates/finance/till_management.html:44` (text): `OPEN`
- `templates/finance/till_management.html:50` (text): `Branch`
- `templates/finance/till_management.html:51` (text): `Cash box`
- `templates/finance/till_management.html:52` (text): `Opened at`
- `templates/finance/till_management.html:53` (text): `First / last transaction`
- `templates/finance/till_management.html:55` (text): `Opening amount`
- `templates/finance/till_management.html:56` (text): `Net cash payments`
- `templates/finance/till_management.html:57` (text): `Pay-ins / Pay-outs`
- `templates/finance/till_management.html:58` (text): `Cash drops`
- `templates/finance/till_management.html:59` (text): `Expected cash`
- `templates/finance/till_management.html:61` (text): `Cash activity totals are available to authorized management.`
- `templates/finance/till_management.html:67` (text): `Till operation`
- `templates/finance/till_management.html:74` (text): `Record operation`
- `templates/finance/till_management.html:81` (text): `Manual drawer open notes`
- `templates/finance/till_management.html:84` (text): `Record manual drawer open`
- `templates/finance/till_management.html:92` (text): `Close till`
- `templates/finance/till_management.html:94` (text): `Expected cash is calculated as opening amount + cash sales − refunds + pay-ins − pay-outs − cash drops.`
- `templates/finance/till_management.html:111` (text): `Transfer order`
- `templates/finance/till_management.html:120` (text): `No other cashier currently has an open till.`
- `templates/finance/till_management.html:130` (text): `Close till`
- `templates/finance/till_management.html:135` (text): `You do not have permission to close this till.`
- `templates/finance/till_management.html:151` (text): `Open a new till`
- `templates/finance/till_management.html:152` (text): `Branch details are taken from System Settings.`
- `templates/finance/till_management.html:159` (text): `Open till`
- `templates/finance/till_management.html:163` (text): `You do not have permission to open a till.`
- `templates/finance/till_operation_slip.html:19` (text): `Till Cash Operation`
- `templates/finance/till_operation_slip.html:20` (text): `Branch`
- `templates/finance/till_operation_slip.html:21` (text): `Till`
- `templates/finance/till_operation_slip.html:22` (text): `Cashier`
- `templates/finance/till_operation_slip.html:23` (text): `Operation`
- `templates/finance/till_operation_slip.html:24` (text): `Amount`
- `templates/finance/till_operation_slip.html:25` (text): `Reason`
- `templates/finance/till_operation_slip.html:26` (text): `Date / time`
- `templates/finance/till_operation_slip.html:27` (text): `Printed by`
- `templates/finance/till_operation_slip.html:30` (text): `Print`
- `templates/finance/tills_report.html:13` (text): `Tills Report`
- `templates/finance/tills_report.html:14` (text): `Opening, cash activity, closing, and drawer variance by till session.`
- `templates/finance/tills_report.html:29` (text): `Branch`
- `templates/finance/tills_report.html:31` (text): `All branches`
- `templates/finance/tills_report.html:41` (text): `Business date from`
- `templates/finance/tills_report.html:45` (text): `Business date to`
- `templates/finance/tills_report.html:49` (text): `Filter`
- `templates/finance/tills_report.html:50` (attribute): `Clear filters`
- `templates/finance/tills_report.html:53` (text): `Quick date filters:`
- `templates/finance/tills_report.html:54` (text): `Today`
- `templates/finance/tills_report.html:55` (text): `Yesterday`
- `templates/finance/tills_report.html:56` (text): `This Week`
- `templates/finance/tills_report.html:57` (text): `Last Week`
- `templates/finance/tills_report.html:58` (text): `This Month`
- `templates/finance/tills_report.html:59` (text): `Last Month`
- `templates/finance/tills_report.html:72` (text): `Business Date`
- `templates/finance/tills_report.html:73` (text): `Branch`
- `templates/finance/tills_report.html:74` (text): `Branch Reference`
- `templates/finance/tills_report.html:75` (text): `User`
- `templates/finance/tills_report.html:76` (text): `Opened At`
- `templates/finance/tills_report.html:77` (text): `Opening Float`
- `templates/finance/tills_report.html:78` (text): `Cash Sales`
- `templates/finance/tills_report.html:79` (text): `Cash Refunds`
- `templates/finance/tills_report.html:80` (text): `Total Pay-ins`
- `templates/finance/tills_report.html:81` (text): `Total Pay-outs`
- `templates/finance/tills_report.html:82` (text): `Total Cash Drops`
- `templates/finance/tills_report.html:83` (text): `Closing Amount`
- `templates/finance/tills_report.html:84` (text): `Expected Amount`
- `templates/finance/tills_report.html:85` (text): `Variance`
- `templates/finance/tills_report.html:86` (text): `Manual Drawer Opens`
- `templates/finance/tills_report.html:87` (text): `Closed At`
- `templates/finance/tills_report.html:108` (text): `Open`
- `templates/finance/tills_report.html:110` (text): `BALANCED —`
- `templates/finance/tills_report.html:112` (text): `SHORTAGE —`
- `templates/finance/tills_report.html:114` (text): `OVERAGE —`
- `templates/finance/tills_report.html:121` (text): `No till sessions found.`
- `templates/finance/voids_returns_report.html:8` (text): `Voids &amp; Returns Report`
- `templates/finance/voids_returns_report.html:10` (text): `Returned and voided item operations with user, quantity, amount, and time.`
- `templates/finance/voids_returns_report.html:12` (text): `Amounts in EGP`
- `templates/finance/voids_returns_report.html:31` (text): `Activity by cashier`
- `templates/finance/voids_returns_report.html:35` (attribute): `Voids and returns activity by cashier table`
- `templates/finance/voids_returns_report.html:36` (text): `Scroll horizontally to view all columns`
- `templates/finance/voids_returns_report.html:39` (text): `Cashier`
- `templates/finance/voids_returns_report.html:40` (text): `Return documents`
- `templates/finance/voids_returns_report.html:41` (text): `Returned lines`
- `templates/finance/voids_returns_report.html:42` (text): `Voided items`
- `templates/finance/voids_returns_report.html:43` (text): `Returns total`
- `templates/finance/voids_returns_report.html:44` (text): `Waste return value (qty / value)`
- `templates/finance/voids_returns_report.html:45` (text): `Voids net`
- `templates/finance/voids_returns_report.html:59` (text): `No cashier activity for these filters.`
- `templates/finance/voids_returns_report.html:64` (text): `Total`
- `templates/finance/voids_returns_report.html:89` (text): `Product`
- `templates/finance/voids_returns_report.html:90` (text): `Major category`
- `templates/finance/voids_returns_report.html:91` (text): `Family category`
- `templates/finance/voids_returns_report.html:92` (text): `Type`
- `templates/finance/voids_returns_report.html:93` (text): `Branch`
- `templates/finance/voids_returns_report.html:94` (text): `Order`
- `templates/finance/voids_returns_report.html:95` (text): `Reason`
- `templates/finance/voids_returns_report.html:96` (text): `Kitchen status`
- `templates/finance/voids_returns_report.html:97` (text): `Waste`
- `templates/finance/voids_returns_report.html:98` (text): `User`
- `templates/finance/voids_returns_report.html:99` (text): `Item Code`
- `templates/finance/voids_returns_report.html:100` (text): `Time`
- `templates/finance/voids_returns_report.html:101` (text): `Quantity`
- `templates/finance/voids_returns_report.html:102` (text): `Return Net`
- `templates/finance/voids_returns_report.html:103` (text): `Return Service`
- `templates/finance/voids_returns_report.html:104` (text): `Return Tax`
- `templates/finance/voids_returns_report.html:105` (text): `Return Total`
- `templates/finance/voids_returns_report.html:106` (text): `Void Net`
- `templates/finance/voids_returns_report.html:148` (text): `No voids or returns found.`
- `templates/inventory/cost_adjustment_history.html:26` (text): `Quantity Added`
- `templates/inventory/cost_adjustment_history.html:34` (text): `Quantity Reduced`
- `templates/inventory/cost_adjustment_history.html:42` (text): `Net Quantity Change`
- `templates/inventory/cost_adjustment_history.html:50` (text): `Net Cost Impact`
- `templates/inventory/cost_adjustment_history.html:61` (text): `Item or Reference`
- `templates/inventory/cost_adjustment_history.html:62` (attribute): `Search by name, code, barcode, or reference`
- `templates/inventory/cost_adjustment_history.html:65` (text): `From`
- `templates/inventory/cost_adjustment_history.html:69` (text): `To`
- `templates/inventory/cost_adjustment_history.html:74` (text): `Filter`
- `templates/inventory/cost_adjustment_history.html:76` (attribute): `Clear filters`
- `templates/inventory/cost_adjustment_history.html:110` (text): `Date &amp; Time`
- `templates/inventory/cost_adjustment_history.html:111` (text): `Reference`
- `templates/inventory/cost_adjustment_history.html:112` (text): `Item`
- `templates/inventory/cost_adjustment_history.html:113` (text): `Direction`
- `templates/inventory/cost_adjustment_history.html:114` (text): `Quantity Change`
- `templates/inventory/cost_adjustment_history.html:115` (text): `Before`
- `templates/inventory/cost_adjustment_history.html:116` (text): `After`
- `templates/inventory/cost_adjustment_history.html:117` (text): `Unit Cost`
- `templates/inventory/cost_adjustment_history.html:118` (text): `Cost Impact`
- `templates/inventory/cost_adjustment_history.html:119` (text): `Notes`
- `templates/inventory/cost_adjustment_history.html:133` (text): `Increase`
- `templates/inventory/cost_adjustment_history.html:135` (text): `Decrease`
- `templates/inventory/cost_adjustment_history.html:145` (text): `Not recorded`
- `templates/inventory/list.html:5` (text): `Inventory movements`
- `templates/inventory/list.html:6` (text): `Reorder items`
- `templates/inventory/list.html:16` (text): `Product`
- `templates/inventory/list.html:17` (text): `Major category`
- `templates/inventory/list.html:18` (text): `Family category`
- `templates/inventory/list.html:19` (text): `Reference`
- `templates/inventory/list.html:20` (text): `Movement type`
- `templates/inventory/list.html:21` (text): `In`
- `templates/inventory/list.html:22` (text): `Out`
- `templates/inventory/list.html:23` (text): `Balance`
- `templates/inventory/list.html:46` (text): `No inventory movements found.`
- `templates/inventory/reorder.html:6` (text): `Items to reorder`
- `templates/inventory/reorder.html:20` (text): `Code`
- `templates/inventory/reorder.html:21` (text): `Product`
- `templates/inventory/reorder.html:22` (text): `Major category`
- `templates/inventory/reorder.html:23` (text): `Family category`
- `templates/inventory/reorder.html:24` (text): `Current stock`
- `templates/inventory/reorder.html:25` (text): `Minimum stock`
- `templates/inventory/reorder.html:26` (text): `Status`
- `templates/inventory/reorder.html:57` (text): `No items need to be reordered.`
- `templates/inventory/spot_check.html:25` (attribute): `Close`
- `templates/inventory/spot_check.html:46` (text): `Item`
- `templates/inventory/spot_check.html:47` (text): `Code`
- `templates/inventory/spot_check.html:48` (text): `Major category`
- `templates/inventory/spot_check.html:49` (text): `Family category`
- `templates/inventory/spot_check.html:50` (text): `System Balance`
- `templates/inventory/spot_check.html:51` (text): `Actual Count`
- `templates/inventory/spot_check.html:52` (text): `Difference`
- `templates/parties/list.html:39` (text): `Name`
- `templates/parties/list.html:41` (text): `Type`
- `templates/parties/list.html:43` (text): `Mobile`
- `templates/parties/list.html:45` (text): `Status`
- `templates/parties/list.html:47` (text): `Actions`
- `templates/parties/list.html:69` (text): `Active`
- `templates/parties/list.html:73` (text): `Inactive`
- `templates/products/create.html:5` (text): `Add product`
- `templates/products/create.html:14` (text): `Save`
- `templates/products/edit.html:5` (text): `Edit product`
- `templates/products/edit.html:14` (text): `Save changes`
- `templates/products/list.html:7` (text): `Add product`
- `templates/products/list.html:14` (text): `Major category`
- `templates/products/list.html:16` (text): `All major categories`
- `templates/products/list.html:23` (text): `Family category`
- `templates/products/list.html:25` (text): `All family categories`
- `templates/products/list.html:31` (text): `Filter`
- `templates/products/list.html:32` (text): `Clear`
- `templates/products/list.html:42` (text): `Code`
- `templates/products/list.html:43` (text): `Product`
- `templates/products/list.html:44` (text): `Major category`
- `templates/products/list.html:45` (text): `Family category`
- `templates/products/list.html:46` (text): `Purchase price`
- `templates/products/list.html:47` (text): `Selling price`
- `templates/products/list.html:49` (text): `Stock`
- `templates/products/list.html:50` (text): `Minimum stock`
- `templates/products/list.html:51` (text): `Stock status`
- `templates/products/list.html:53` (text): `Actions`
- `templates/products/list.html:72` (text): `Edit`
- `templates/products/list.html:78` (text): `No products found.`
- `templates/purchases/details.html:22` (text): `Supplier`
- `templates/purchases/details.html:32` (text): `Total`
- `templates/purchases/details.html:42` (text): `Status`
- `templates/purchases/details.html:56` (text): `Paid from:`
- `templates/purchases/details.html:101` (text): `Item`
- `templates/purchases/details.html:103` (text): `Quantity`
- `templates/purchases/details.html:105` (text): `Unit Price`
- `templates/purchases/details.html:107` (text): `Total`
- `templates/purchases/list.html:32` (text): `Invoice Number`
- `templates/purchases/list.html:34` (text): `Supplier`
- `templates/purchases/list.html:36` (text): `Total`
- `templates/purchases/list.html:38` (text): `Status`
- `templates/reports/filter_form.html:9` (attribute): `Business date presets`
- `templates/reports/filter_form.html:19` (text): `Date from`
- `templates/reports/filter_form.html:24` (text): `Date to`
- `templates/reports/filter_form.html:30` (text): `Branch`
- `templates/reports/filter_form.html:32` (text): `All branches`
- `templates/reports/filter_form.html:41` (text): `More filters`
- `templates/reports/filter_form.html:44` (text): `Cashier`
- `templates/reports/filter_form.html:46` (text): `All cashiers`
- `templates/reports/filter_form.html:53` (text): `Payment method`
- `templates/reports/filter_form.html:55` (text): `All methods`
- `templates/reports/filter_form.html:63` (text): `Major Category`
- `templates/reports/filter_form.html:65` (text): `All major categories`
- `templates/reports/filter_form.html:72` (text): `Family Category`
- `templates/reports/filter_form.html:74` (text): `All family categories`
- `templates/reports/filter_form.html:81` (text): `Item`
- `templates/reports/filter_form.html:83` (text): `All items`
- `templates/reports/filter_form.html:91` (text): `Hour from`
- `templates/reports/filter_form.html:95` (text): `Hour to`
- `templates/reports/filter_form.html:99` (text): `Weekday`
- `templates/reports/filter_form.html:101` (text): `All weekdays`
- `templates/reports/filter_form.html:102` (text): `Monday`
- `templates/reports/filter_form.html:103` (text): `Tuesday`
- `templates/reports/filter_form.html:104` (text): `Wednesday`
- `templates/reports/filter_form.html:105` (text): `Thursday`
- `templates/reports/filter_form.html:106` (text): `Friday`
- `templates/reports/filter_form.html:107` (text): `Saturday`
- `templates/reports/filter_form.html:108` (text): `Sunday`
- `templates/reports/filter_form.html:112` (text): `Apply`
- `templates/reports/filter_form.html:113` (text): `Reset`
- `templates/reports/filter_form.html:117` (text): `Apply filters`
- `templates/reports/table_report.html:11` (text): `Amounts in EGP`
- `templates/reports/table_report.html:22` (attribute): `Active filters`
- `templates/reports/table_report.html:42` (text): `Scroll horizontally to view all columns`
- `templates/reports/table_report.html:53` (text): `No report data found.`
- `templates/restaurant/_pos_menu_picker.html:5` (text): `Search menu`
- `templates/restaurant/_pos_menu_picker.html:6` (attribute): `Search dishes...`
- `templates/restaurant/_pos_menu_picker.html:8` (text): `Search by`
- `templates/restaurant/_pos_menu_picker.html:9` (attribute): `Search by`
- `templates/restaurant/_pos_menu_picker.html:10` (text): `All fields`
- `templates/restaurant/_pos_menu_picker.html:11` (text): `Name`
- `templates/restaurant/_pos_menu_picker.html:12` (text): `Barcode`
- `templates/restaurant/_pos_menu_picker.html:13` (text): `Code`
- `templates/restaurant/_pos_menu_picker.html:19` (text): `Select a major category`
- `templates/restaurant/_pos_menu_picker.html:24` (attribute): `Major categories`
- `templates/restaurant/_pos_menu_picker.html:29` (text): `Family categories`
- `templates/restaurant/_pos_menu_picker.html:30` (attribute): `Family categories`
- `templates/restaurant/_pos_menu_picker.html:65` (text): `Add`
- `templates/restaurant/_pos_menu_picker.html:66` (text): `Add note / options`
- `templates/restaurant/_pos_menu_picker.html:69` (attribute): `Decrease quantity`
- `templates/restaurant/_pos_menu_picker.html:71` (attribute): `Increase quantity`
- `templates/restaurant/_pos_menu_picker.html:75` (text): `Quantity`
- `templates/restaurant/_pos_menu_picker.html:77` (attribute): `Decrease quantity`
- `templates/restaurant/_pos_menu_picker.html:81` (attribute): `Increase quantity`
- `templates/restaurant/_pos_menu_picker.html:102` (text): `Add item note`
- `templates/restaurant/_pos_menu_picker.html:107` (text): `Remove item`
- `templates/restaurant/_pos_menu_picker.html:108` (text): `Done`
- `templates/restaurant/_pos_menu_picker.html:154` (text): `Combo`
- `templates/restaurant/_pos_menu_picker.html:161` (text): `No available menu items or combos. Add items to the restaurant menu first.`
- `templates/restaurant/_pos_menu_picker.html:163` (text): `No items in this category`
- `templates/restaurant/dashboard.html:11` (text): `Dashboard`
- `templates/restaurant/dashboard.html:12` (text): `A clear overview of your restaurant's activity`
- `templates/restaurant/dashboard.html:21` (text): `Amounts in`
- `templates/restaurant/dashboard.html:25` (text): `Dashboard scope`
- `templates/restaurant/dashboard.html:41` (text): `Apply`
- `templates/restaurant/dashboard.html:56` (attribute): `Select dashboard date range`
- `templates/restaurant/dashboard.html:58` (attribute): `Back`
- `templates/restaurant/dashboard.html:78` (attribute): `Key metrics`
- `templates/restaurant/dashboard.html:80` (text): `Net sales`
- `templates/restaurant/dashboard.html:86` (text): `View sales report`
- `templates/restaurant/dashboard.html:91` (text): `Orders`
- `templates/restaurant/dashboard.html:93` (text): `Paid, non-void orders`
- `templates/restaurant/dashboard.html:96` (text): `Average check`
- `templates/restaurant/dashboard.html:102` (text): `Net sales ÷ paid orders`
- `templates/restaurant/dashboard.html:106` (text): `Voided items (pre-tax)`
- `templates/restaurant/dashboard.html:114` (text): `View voids and returns`
- `templates/restaurant/dashboard.html:120` (text): `Cash variance on closed tills`
- `templates/restaurant/dashboard.html:135` (attribute): `Live`
- `templates/restaurant/dashboard.html:137` (text): `Live`
- `templates/restaurant/dashboard.html:139` (text): `View orders`
- `templates/restaurant/dashboard.html:145` (text): `Open orders`
- `templates/restaurant/dashboard.html:149` (text): `Open orders`
- `templates/restaurant/dashboard.html:154` (text): `Open tills`
- `templates/restaurant/dashboard.html:158` (text): `Open tills`
- `templates/restaurant/dashboard.html:162` (text): `Active tables`
- `templates/restaurant/dashboard.html:170` (text): `Sales by hour`
- `templates/restaurant/dashboard.html:174` (attribute): `Sales by active hour`
- `templates/restaurant/dashboard.html:189` (text): `No sales for this period.`
- `templates/restaurant/dashboard.html:195` (text): `Payments by method`
- `templates/restaurant/dashboard.html:199` (attribute): `Payment share by method`
- `templates/restaurant/dashboard.html:205` (text): `Received by method, before refunds`
- `templates/restaurant/dashboard.html:217` (text): `No payment activity for this period.`
- `templates/restaurant/dashboard.html:221` (text): `Payments received`
- `templates/restaurant/dashboard.html:226` (text): `Refunds`
- `templates/restaurant/dashboard.html:231` (text): `Net payments`
- `templates/restaurant/dashboard.html:235` (text): `Total (net + VAT + service)`
- `templates/restaurant/dashboard.html:240` (text): `Unreconciled difference`
- `templates/restaurant/dashboard.html:253` (text): `Top products`
- `templates/restaurant/dashboard.html:267` (text): `No product sales for this period.`
- `templates/restaurant/dashboard.html:274` (text): `Order type analysis`
- `templates/restaurant/dashboard.html:280` (text): `Order type`
- `templates/restaurant/dashboard.html:281` (text): `Orders`
- `templates/restaurant/dashboard.html:282` (text): `Share`
- `templates/restaurant/dashboard.html:283` (text): `Net sales`
- `templates/restaurant/dashboard.html:284` (text): `Sales share`
- `templates/restaurant/dashboard.html:285` (text): `Average sale`
- `templates/restaurant/dashboard.html:303` (text): `No orders for this period.`
- `templates/restaurant/dashboard.html:309` (text): `Closed till cash variance`
- `templates/restaurant/dashboard.html:312` (text): `Showing`
- `templates/restaurant/dashboard.html:322` (text): `Closed`
- `templates/restaurant/dashboard.html:330` (text): `No closed tills in this period.`
- `templates/restaurant/dashboard.html:332` (text): `View all tills`
- `templates/restaurant/dashboard.html:341` (text): `Recent sales`
- `templates/restaurant/dashboard.html:347` (text): `Invoice`
- `templates/restaurant/dashboard.html:348` (text): `Time`
- `templates/restaurant/dashboard.html:349` (text): `Cashier`
- `templates/restaurant/dashboard.html:350` (text): `Order type`
- `templates/restaurant/dashboard.html:351` (text): `Total`
- `templates/restaurant/dashboard.html:375` (text): `No recent sales for this period.`
- `templates/restaurant/device_list.html:6` (text): `Devices`
- `templates/restaurant/device_list.html:9` (text): `Register device`
- `templates/restaurant/device_list.html:21` (text): `Name`
- `templates/restaurant/device_list.html:21` (text): `Type`
- `templates/restaurant/device_list.html:21` (text): `IP address`
- `templates/restaurant/device_list.html:21` (text): `Port`
- `templates/restaurant/device_list.html:21` (text): `Function`
- `templates/restaurant/device_list.html:21` (text): `Status`
- `templates/restaurant/device_list.html:33` (text): `Active`
- `templates/restaurant/device_list.html:35` (text): `Inactive`
- `templates/restaurant/device_list.html:38` (text): `Edit`
- `templates/restaurant/device_list.html:41` (text): `No devices are registered for this branch.`
- `templates/restaurant/document_print.html:140` (text): `UNPAID · NOT AN INVOICE`
- `templates/restaurant/document_print.html:144` (text): `REPRINT`
- `templates/restaurant/document_print.html:148` (text): `Order:`
- `templates/restaurant/document_print.html:149` (text): `Table:`
- `templates/restaurant/document_print.html:151` (text): `Invoice No:`
- `templates/restaurant/document_print.html:152` (text): `Date &amp; time:`
- `templates/restaurant/document_print.html:154` (text): `Date &amp; time:`
- `templates/restaurant/document_print.html:156` (text): `Customer:`
- `templates/restaurant/document_print.html:158` (text): `Payment:`
- `templates/restaurant/document_print.html:164` (text): `Item`
- `templates/restaurant/document_print.html:164` (text): `Qty`
- `templates/restaurant/document_print.html:164` (text): `Total`
- `templates/restaurant/document_print.html:184` (text): `Subtotal`
- `templates/restaurant/document_print.html:185` (text): `Discount`
- `templates/restaurant/document_print.html:187` (text): `After discount`
- `templates/restaurant/document_print.html:188` (text): `Service charge (`
- `templates/restaurant/document_print.html:190` (text): `Taxable amount`
- `templates/restaurant/document_print.html:191` (text): `VAT (`
- `templates/restaurant/document_print.html:192` (text): `Total`
- `templates/restaurant/document_print.html:194` (text): `Amount paid`
- `templates/restaurant/document_print.html:195` (text): `Change`
- `templates/restaurant/document_print.html:197` (text): `Paid so far`
- `templates/restaurant/document_print.html:198` (text): `Balance remaining`
- `templates/restaurant/document_print.html:206` (text): `Back to order`
- `templates/restaurant/kitchen_printer_print.html:26` (text): `Printer IP:`
- `templates/restaurant/kitchen_printer_print.html:27` (text): `Ticket:`
- `templates/restaurant/kitchen_printer_print.html:28` (text): `Order:`
- `templates/restaurant/kitchen_printer_print.html:30` (text): `Section:`
- `templates/restaurant/kitchen_printer_print.html:31` (text): `Table:`
- `templates/restaurant/kitchen_printer_print.html:43` (text): `Print routed ticket`
- `templates/restaurant/menu.html:7` (text): `Categories`
- `templates/restaurant/menu.html:8` (text): `Organize restaurant items into major and family categories.`
- `templates/restaurant/menu.html:13` (text): `Add major category`
- `templates/restaurant/menu.html:15` (text): `Add family category`
- `templates/restaurant/menu.html:17` (text): `Products`
- `templates/restaurant/menu.html:24` (text): `Major and family categories`
- `templates/restaurant/menu.html:33` (text): `Edit`
- `templates/restaurant/menu.html:38` (text): `No family categories configured.`
- `templates/restaurant/menu.html:42` (text): `No major categories configured.`
- `templates/restaurant/menu.html:46` (text): `Unassigned family categories`
- `templates/restaurant/menu.html:51` (text): `Assign major category`
- `templates/restaurant/menu.html:60` (text): `Start by adding a major category, then add family categories under it.`
- `templates/restaurant/menu.html:62` (text): `Add a family category under a major category to continue to menu items.`
- `templates/restaurant/menu_combos.html:6` (text): `Combos`
- `templates/restaurant/menu_combos.html:7` (text): `Create fixed-price bundles from menu items. Cashiers select each combo as one item in POS.`
- `templates/restaurant/menu_combos.html:9` (text): `Add combo`
- `templates/restaurant/menu_combos.html:15` (text): `Combo`
- `templates/restaurant/menu_combos.html:15` (text): `Included products`
- `templates/restaurant/menu_combos.html:15` (text): `Combo price`
- `templates/restaurant/menu_combos.html:15` (text): `Status`
- `templates/restaurant/menu_combos.html:24` (text): `No products selected`
- `templates/restaurant/menu_combos.html:31` (text): `No combos have been added.`
- `templates/restaurant/menu_modifiers.html:6` (text): `Modifiers`
- `templates/restaurant/menu_modifiers.html:7` (text): `Configure modifier groups and options, then assign groups to menu items in Products.`
- `templates/restaurant/menu_modifiers.html:10` (text): `Add modifier group`
- `templates/restaurant/menu_modifiers.html:11` (text): `Add modifier option`
- `templates/restaurant/menu_modifiers.html:22` (text): `Select`
- `templates/restaurant/menu_modifiers.html:25` (text): `Inactive`
- `templates/restaurant/menu_modifiers.html:26` (text): `Edit group`
- `templates/restaurant/menu_modifiers.html:33` (text): `Edit`
- `templates/restaurant/menu_modifiers.html:36` (text): `No options yet.`
- `templates/restaurant/menu_modifiers.html:40` (text): `Assigned products:`
- `templates/restaurant/menu_modifiers.html:44` (text): `Not assigned to any menu item.`
- `templates/restaurant/menu_modifiers.html:49` (text): `No modifier groups configured.`
- `templates/restaurant/menu_products.html:6` (text): `Products`
- `templates/restaurant/menu_products.html:7` (text): `Add restaurant menu items and link each one to a family category.`
- `templates/restaurant/menu_products.html:10` (text): `Import products`
- `templates/restaurant/menu_products.html:11` (text): `Create menu product`
- `templates/restaurant/menu_products.html:12` (text): `Add existing product`
- `templates/restaurant/menu_products.html:14` (text): `Add ingredient or product`
- `templates/restaurant/menu_products.html:23` (text): `Major category`
- `templates/restaurant/menu_products.html:25` (text): `All major categories`
- `templates/restaurant/menu_products.html:34` (text): `Family category`
- `templates/restaurant/menu_products.html:36` (text): `All family categories`
- `templates/restaurant/menu_products.html:47` (text): `Product`
- `templates/restaurant/menu_products.html:49` (attribute): `Search by name, code, or barcode`
- `templates/restaurant/menu_products.html:53` (text): `Filter`
- `templates/restaurant/menu_products.html:55` (attribute): `Clear filters`
- `templates/restaurant/menu_products.html:55` (attribute): `Clear filters`
- `templates/restaurant/menu_products.html:87` (text): `Product`
- `templates/restaurant/menu_products.html:87` (text): `Major category`
- `templates/restaurant/menu_products.html:87` (text): `Family category`
- `templates/restaurant/menu_products.html:87` (text): `Price`
- `templates/restaurant/menu_products.html:87` (text): `Kitchen printers`
- `templates/restaurant/menu_products.html:87` (text): `Inventory`
- `templates/restaurant/menu_products.html:87` (text): `Modifiers`
- `templates/restaurant/menu_products.html:87` (text): `POS availability`
- `templates/restaurant/menu_products.html:87` (text): `Customer menu`
- `templates/restaurant/menu_products.html:99` (text): `No printer assigned`
- `templates/restaurant/menu_products.html:108` (text): `No recipe; stock will not be deducted.`
- `templates/restaurant/menu_products.html:110` (text): `Edit recipe`
- `templates/restaurant/menu_products.html:120` (text): `No modifiers`
- `templates/restaurant/menu_products.html:127` (text): `Edit`
- `templates/restaurant/menu_products.html:131` (text): `Remove`
- `templates/restaurant/menu_products_import.html:5` (text): `Import menu products`
- `templates/restaurant/menu_products_import.html:6` (text): `Download the template, fill in your menu products, then upload the completed workbook. Assign existing modifier groups by their exact names, separated with \|; leave the column blank for products without modifiers.`
- `templates/restaurant/menu_products_import.html:11` (text): `Download the template`
- `templates/restaurant/menu_products_import.html:15` (text): `No products were imported. Correct the following issues and upload the file again:`
- `templates/restaurant/menu_products_import.html:31` (text): `Import products`
- `templates/restaurant/menu_products_import.html:32` (text): `Cancel`
- `templates/restaurant/modified_discounts.html:8` (text): `Modified discounts`
- `templates/restaurant/modified_discounts.html:9` (text): `Manage percentage discounts, permitted roles, and active status.`
- `templates/restaurant/modified_discounts.html:33` (text): `Cancel`
- `templates/restaurant/modified_discounts.html:41` (text): `Discount definitions`
- `templates/restaurant/modified_discounts.html:47` (text): `Name and type`
- `templates/restaurant/modified_discounts.html:48` (text): `Scope`
- `templates/restaurant/modified_discounts.html:49` (text): `Amount`
- `templates/restaurant/modified_discounts.html:50` (text): `Date range`
- `templates/restaurant/modified_discounts.html:51` (text): `Allowed roles`
- `templates/restaurant/modified_discounts.html:52` (text): `Status`
- `templates/restaurant/modified_discounts.html:53` (text): `Actions`
- `templates/restaurant/modified_discounts.html:61` (text): `Percentage discount`
- `templates/restaurant/modified_discounts.html:63` (text): `Orders and items`
- `templates/restaurant/modified_discounts.html:65` (text): `No date range`
- `templates/restaurant/modified_discounts.html:71` (text): `No roles selected`
- `templates/restaurant/modified_discounts.html:77` (text): `Active`
- `templates/restaurant/modified_discounts.html:79` (text): `Inactive`
- `templates/restaurant/modified_discounts.html:85` (text): `Edit`
- `templates/restaurant/modified_discounts.html:87` (text): `More`
- `templates/restaurant/modified_discounts.html:99` (text): `Delete`
- `templates/restaurant/modified_discounts.html:107` (text): `No discount definitions yet.`
- `templates/restaurant/order_detail.html:30` (text): `Delivery · Opened`
- `templates/restaurant/order_detail.html:32` (text): `Takeaway · Opened`
- `templates/restaurant/order_detail.html:35` (text): `Voided`
- `templates/restaurant/order_detail.html:37` (text): `Returned`
- `templates/restaurant/order_detail.html:39` (text): `Partially returned`
- `templates/restaurant/order_detail.html:41` (text): `Paid`
- `templates/restaurant/order_detail.html:43` (text): `Open`
- `templates/restaurant/order_detail.html:54` (text): `Reprint Guest Check`
- `templates/restaurant/order_detail.html:58` (text): `Print Guest Check`
- `templates/restaurant/order_detail.html:65` (text): `Reprint receipt`
- `templates/restaurant/order_detail.html:69` (text): `Print receipt`
- `templates/restaurant/order_detail.html:73` (text): `Return`
- `templates/restaurant/order_detail.html:79` (text): `Reprint`
- `templates/restaurant/order_detail.html:85` (text): `Take payment`
- `templates/restaurant/order_detail.html:87` (text): `Take payment`
- `templates/restaurant/order_detail.html:87` (attribute): `Send the order to the kitchen before taking payment`
- `templates/restaurant/order_detail.html:92` (text): `Send to kitchen`
- `templates/restaurant/order_detail.html:99` (text): `Print guest check`
- `templates/restaurant/order_detail.html:103` (text): `Print guest check`
- `templates/restaurant/order_detail.html:108` (text): `More ▾`
- `templates/restaurant/order_detail.html:111` (text): `Discount`
- `templates/restaurant/order_detail.html:112` (text): `Transfer table (coming later)`
- `templates/restaurant/order_detail.html:114` (text): `Apply order discount`
- `templates/restaurant/order_detail.html:123` (text): `Manager approval (required for restricted discounts and Complimentary 100%)`
- `templates/restaurant/order_detail.html:125` (text): `Manager username`
- `templates/restaurant/order_detail.html:126` (text): `Manager PIN`
- `templates/restaurant/order_detail.html:130` (text): `Cancel`
- `templates/restaurant/order_detail.html:131` (text): `Save discount`
- `templates/restaurant/order_detail.html:137` (text): `Split bill`
- `templates/restaurant/order_detail.html:140` (text): `Void order`
- `templates/restaurant/order_detail.html:142` (text): `Void order`
- `templates/restaurant/order_detail.html:145` (text): `Order-level reason`
- `templates/restaurant/order_detail.html:146` (text): `Details`
- `templates/restaurant/order_detail.html:148` (text): `Manager approval is required because at least one item was sent to the kitchen.`
- `templates/restaurant/order_detail.html:149` (text): `Continue to manager approval`
- `templates/restaurant/order_detail.html:151` (text): `Manager approval`
- `templates/restaurant/order_detail.html:152` (text): `Enter a manager's credentials to continue.`
- `templates/restaurant/order_detail.html:153` (text): `Manager username`
- `templates/restaurant/order_detail.html:154` (text): `Manager PIN`
- `templates/restaurant/order_detail.html:155` (text): `Approve and void order`
- `templates/restaurant/order_detail.html:158` (text): `Confirm order void`
- `templates/restaurant/order_detail.html:161` (text): `Cancel`
- `templates/restaurant/order_detail.html:170` (text): `Back to orders`
- `templates/restaurant/order_detail.html:190` (text): `Returns and credit notes`
- `templates/restaurant/order_detail.html:193` (text): `Return number`
- `templates/restaurant/order_detail.html:193` (text): `Date`
- `templates/restaurant/order_detail.html:193` (text): `Method`
- `templates/restaurant/order_detail.html:193` (text): `Amount`
- `templates/restaurant/order_detail.html:201` (text): `Print credit note`
- `templates/restaurant/order_detail.html:214` (text): `Order items`
- `templates/restaurant/order_detail.html:221` (text): `Item`
- `templates/restaurant/order_detail.html:221` (text): `Qty`
- `templates/restaurant/order_detail.html:221` (text): `Unit price`
- `templates/restaurant/order_detail.html:221` (text): `Total`
- `templates/restaurant/order_detail.html:221` (text): `Status`
- `templates/restaurant/order_detail.html:221` (text): `Actions`
- `templates/restaurant/order_detail.html:232` (text): `Comp`
- `templates/restaurant/order_detail.html:251` (text): `Void history (`
- `templates/restaurant/order_detail.html:271` (text): `Voided`
- `templates/restaurant/order_detail.html:274` (text): `Comp`
- `templates/restaurant/order_detail.html:284` (text): `Mark`
- `templates/restaurant/order_detail.html:292` (text): `Change quantity / Add note`
- `templates/restaurant/order_detail.html:295` (text): `Quantity`
- `templates/restaurant/order_detail.html:296` (text): `Item note`
- `templates/restaurant/order_detail.html:297` (text): `Save changes`
- `templates/restaurant/order_detail.html:302` (text): `Void`
- `templates/restaurant/order_detail.html:304` (text): `Void`
- `templates/restaurant/order_detail.html:307` (text): `Quantity`
- `templates/restaurant/order_detail.html:309` (text): `Reason`
- `templates/restaurant/order_detail.html:310` (text): `Details`
- `templates/restaurant/order_detail.html:312` (text): `Manager approval PIN required.`
- `templates/restaurant/order_detail.html:313` (text): `Continue to manager approval`
- `templates/restaurant/order_detail.html:315` (text): `Manager approval`
- `templates/restaurant/order_detail.html:316` (text): `Enter a manager's credentials to continue.`
- `templates/restaurant/order_detail.html:317` (text): `Manager username`
- `templates/restaurant/order_detail.html:318` (text): `Manager PIN`
- `templates/restaurant/order_detail.html:319` (text): `Approve and void`
- `templates/restaurant/order_detail.html:322` (text): `Confirm void`
- `templates/restaurant/order_detail.html:325` (text): `Confirm void`
- `templates/restaurant/order_detail.html:327` (text): `Cancel`
- `templates/restaurant/order_detail.html:333` (text): `Discount`
- `templates/restaurant/order_detail.html:337` (text): `Applies to this item and its full quantity only.`
- `templates/restaurant/order_detail.html:338` (text): `Manager username`
- `templates/restaurant/order_detail.html:339` (text): `Manager PIN`
- `templates/restaurant/order_detail.html:340` (text): `Save item discount`
- `templates/restaurant/order_detail.html:351` (text): `No items in this order.`
- `templates/restaurant/order_detail.html:359` (text): `Kitchen printer tickets`
- `templates/restaurant/order_detail.html:365` (text): `VOID`
- `templates/restaurant/order_detail.html:368` (attribute): `Kitchen ticket timeline`
- `templates/restaurant/order_detail.html:369` (text): `Queued ·`
- `templates/restaurant/order_detail.html:372` (text): `Printed ·`
- `templates/restaurant/order_detail.html:375` (text): `Preparing ·`
- `templates/restaurant/order_detail.html:375` (text): `Preparing`
- `templates/restaurant/order_detail.html:376` (text): `Ready ·`
- `templates/restaurant/order_detail.html:376` (text): `Ready`
- `templates/restaurant/order_detail.html:387` (text): `Retry print`
- `templates/restaurant/order_detail.html:396` (text): `No kitchen printer is assigned to these items.`
- `templates/restaurant/order_detail.html:401` (text): `No kitchen tickets yet.`
- `templates/restaurant/order_detail.html:408` (text): `Payment history`
- `templates/restaurant/order_detail.html:411` (text): `Receipt`
- `templates/restaurant/order_detail.html:411` (text): `Date`
- `templates/restaurant/order_detail.html:411` (text): `Methods`
- `templates/restaurant/order_detail.html:411` (text): `Amount`
- `templates/restaurant/order_detail.html:411` (text): `Documents`
- `templates/restaurant/order_detail.html:425` (text): `Reprint receipt`
- `templates/restaurant/order_detail.html:429` (text): `Print receipt`
- `templates/restaurant/order_detail.html:432` (text): `Included in Invoice`
- `templates/restaurant/order_detail.html:446` (text): `Order summary`
- `templates/restaurant/order_detail.html:449` (text): `Subtotal`
- `templates/restaurant/order_detail.html:450` (text): `Discount`
- `templates/restaurant/order_detail.html:451` (text): `Service charge`
- `templates/restaurant/order_detail.html:452` (text): `Taxable amount`
- `templates/restaurant/order_detail.html:453` (text): `Tax`
- `templates/restaurant/order_detail.html:454` (text): `Total due`
- `templates/restaurant/order_detail.html:455` (text): `Paid`
- `templates/restaurant/order_detail.html:456` (text): `Balance remaining`
- `templates/restaurant/order_detail.html:460` (text): `Take payment`
- `templates/restaurant/order_detail.html:462` (text): `Take payment`
- `templates/restaurant/order_detail.html:462` (attribute): `Send the order to the kitchen before taking payment`
- `templates/restaurant/order_detail.html:468` (text): `Service details`
- `templates/restaurant/order_detail.html:472` (text): `Customer`
- `templates/restaurant/order_detail.html:475` (text): `Phone`
- `templates/restaurant/order_detail.html:478` (text): `Delivery address`
- `templates/restaurant/order_detail.html:480` (text): `Order notes`
- `templates/restaurant/order_detail.html:481` (text): `Created`
- `templates/restaurant/order_form.html:11` (text): `Choose the service type and add items to the order.`
- `templates/restaurant/order_form.html:27` (text): `Items to add`
- `templates/restaurant/order_form.html:56` (text): `Order notes (optional)`
- `templates/restaurant/order_form.html:62` (text): `Choose menu items to add them to this order.`
- `templates/restaurant/order_form.html:66` (text): `Subtotal`
- `templates/restaurant/order_form.html:73` (text): `Cancel`
- `templates/restaurant/order_return_form.html:8` (text): `Return items`
- `templates/restaurant/order_return_form.html:10` (text): `Order`
- `templates/restaurant/order_return_form.html:11` (text): `Paid order`
- `templates/restaurant/order_return_form.html:12` (text): `Invoice`
- `templates/restaurant/order_return_form.html:16` (text): `Back to order`
- `templates/restaurant/order_return_form.html:27` (text): `Select items and quantities`
- `templates/restaurant/order_return_form.html:30` (text): `Item`
- `templates/restaurant/order_return_form.html:30` (text): `Unit price`
- `templates/restaurant/order_return_form.html:30` (text): `Available`
- `templates/restaurant/order_return_form.html:30` (text): `Return quantity`
- `templates/restaurant/order_return_form.html:30` (text): `Disposition`
- `templates/restaurant/order_return_form.html:50` (attribute): `Decrease return quantity`
- `templates/restaurant/order_return_form.html:52` (attribute): `Increase return quantity`
- `templates/restaurant/order_return_form.html:54` (text): `Estimated refund:`
- `templates/restaurant/order_return_form.html:63` (text): `No items are available to return.`
- `templates/restaurant/order_return_form.html:75` (text): `Estimated refund total`
- `templates/restaurant/order_return_form.html:81` (text): `Refund details`
- `templates/restaurant/order_return_form.html:98` (text): `Returns allowed within`
- `templates/restaurant/order_return_form.html:100` (text): `This return is outside the`
- `templates/restaurant/order_return_form.html:107` (text): `Enter manager approval`
- `templates/restaurant/order_return_form.html:109` (text): `Manager approval required`
- `templates/restaurant/order_return_form.html:110` (text): `This return is outside the`
- `templates/restaurant/order_return_form.html:122` (text): `Cancel`
- `templates/restaurant/order_return_form.html:123` (text): `Approve and confirm return`
- `templates/restaurant/order_return_form.html:127` (text): `Confirm return`
- `templates/restaurant/order_return_form.html:129` (text): `Cancel`
- `templates/restaurant/orders.html:8` (text): `Restaurant orders`
- `templates/restaurant/orders.html:9` (text): `Recent orders for the active branch.`
- `templates/restaurant/orders.html:14` (text): `New order`
- `templates/restaurant/orders.html:19` (attribute): `Order filters`
- `templates/restaurant/orders.html:23` (text): `Search by name or order`
- `templates/restaurant/orders.html:25` (attribute): `Customer name or order number`
- `templates/restaurant/orders.html:28` (text): `From`
- `templates/restaurant/orders.html:32` (text): `To`
- `templates/restaurant/orders.html:36` (text): `Type`
- `templates/restaurant/orders.html:38` (text): `All types`
- `templates/restaurant/orders.html:45` (text): `Status`
- `templates/restaurant/orders.html:47` (text): `All statuses`
- `templates/restaurant/orders.html:54` (text): `Filter`
- `templates/restaurant/orders.html:55` (text): `Clear`
- `templates/restaurant/orders.html:57` (text): `Excel`
- `templates/restaurant/orders.html:59` (attribute): `Choose Save as PDF in the print dialog`
- `templates/restaurant/orders.html:60` (text): `PDF`
- `templates/restaurant/orders.html:63` (text): `Quick date filters`
- `templates/restaurant/orders.html:64` (text): `Today`
- `templates/restaurant/orders.html:65` (text): `Yesterday`
- `templates/restaurant/orders.html:66` (text): `This Week`
- `templates/restaurant/orders.html:67` (text): `Last Week`
- `templates/restaurant/orders.html:68` (text): `This Month`
- `templates/restaurant/orders.html:69` (text): `Last Month`
- `templates/restaurant/orders.html:76` (text): `Showing the 100 most recent matching orders. Excel and PDF exports include all matching orders.`
- `templates/restaurant/orders.html:81` (attribute): `Matching restaurant orders`
- `templates/restaurant/orders.html:86` (text): `Order`
- `templates/restaurant/orders.html:87` (text): `Customer`
- `templates/restaurant/orders.html:88` (text): `Type`
- `templates/restaurant/orders.html:89` (text): `Table`
- `templates/restaurant/orders.html:90` (text): `Status`
- `templates/restaurant/orders.html:91` (text): `Created`
- `templates/restaurant/orders.html:92` (text): `Actions`
- `templates/restaurant/orders.html:144` (text): `Open`
- `templates/restaurant/orders.html:149` (text): `No orders have been created yet.`
- `templates/restaurant/orders_export_pdf.html:6` (text): `Restaurant orders`
- `templates/restaurant/orders_export_pdf.html:20` (text): `Restaurant orders`
- `templates/restaurant/orders_export_pdf.html:22` (text): `Date range:`
- `templates/restaurant/orders_export_pdf.html:24` (text): `Search:`
- `templates/restaurant/orders_export_pdf.html:29` (text): `Order`
- `templates/restaurant/orders_export_pdf.html:29` (text): `Customer`
- `templates/restaurant/orders_export_pdf.html:29` (text): `Type`
- `templates/restaurant/orders_export_pdf.html:30` (text): `Table`
- `templates/restaurant/orders_export_pdf.html:30` (text): `Status`
- `templates/restaurant/orders_export_pdf.html:30` (text): `Created`
- `templates/restaurant/orders_export_pdf.html:60` (text): `No matching orders.`
- `templates/restaurant/payment.html:11` (text): `Take payment`
- `templates/restaurant/payment.html:20` (text): `Item`
- `templates/restaurant/payment.html:20` (text): `Quantity`
- `templates/restaurant/payment.html:20` (text): `Amount`
- `templates/restaurant/payment.html:33` (text): `Subtotal`
- `templates/restaurant/payment.html:34` (text): `Discount`
- `templates/restaurant/payment.html:35` (text): `Service charge (`
- `templates/restaurant/payment.html:36` (text): `Taxable amount`
- `templates/restaurant/payment.html:37` (text): `Tax (`
- `templates/restaurant/payment.html:38` (text): `Total due`
- `templates/restaurant/payment.html:39` (text): `Paid so far`
- `templates/restaurant/payment.html:40` (text): `Balance remaining`
- `templates/restaurant/payment.html:47` (text): `Split checks`
- `templates/restaurant/payment.html:50` (text): `Check`
- `templates/restaurant/payment.html:50` (text): `Split`
- `templates/restaurant/payment.html:50` (text): `Items`
- `templates/restaurant/payment.html:50` (text): `Due`
- `templates/restaurant/payment.html:50` (text): `Paid`
- `templates/restaurant/payment.html:50` (text): `Remaining`
- `templates/restaurant/payment.html:79` (text): `Split method`
- `templates/restaurant/payment.html:81` (text): `Equal shares`
- `templates/restaurant/payment.html:82` (text): `By percentage`
- `templates/restaurant/payment.html:83` (text): `By items`
- `templates/restaurant/payment.html:87` (text): `Number of checks`
- `templates/restaurant/payment.html:90` (text): `Split bill`
- `templates/restaurant/payment.html:99` (text): `Order item`
- `templates/restaurant/payment.html:99` (text): `Quantity`
- `templates/restaurant/payment.html:99` (text): `Assign to check`
- `templates/restaurant/payment.html:110` (text): `Each complete order line is assigned to one check. Line amounts are allocated proportionally, including discount, service charge, and tax.`
- `templates/restaurant/payment.html:112` (text): `The total is divided evenly; any rounding cents go to the first checks.`
- `templates/restaurant/payment.html:119` (text): `Payment history`
- `templates/restaurant/payment.html:122` (text): `Receipt`
- `templates/restaurant/payment.html:122` (text): `Date`
- `templates/restaurant/payment.html:122` (text): `Methods`
- `templates/restaurant/payment.html:122` (text): `Amount`
- `templates/restaurant/payment.html:142` (text): `Amounts in`
- `templates/restaurant/payment.html:148` (text): `Paid so far`
- `templates/restaurant/payment.html:152` (text): `Balance remaining`
- `templates/restaurant/payment.html:156` (text): `Change due`
- `templates/restaurant/payment.html:166` (text): `Split check`
- `templates/restaurant/payment.html:182` (text): `First payment method`
- `templates/restaurant/payment.html:187` (text): `First method amount`
- `templates/restaurant/payment.html:190` (text): `Enter a partial amount, or leave blank to pay the remaining balance.`
- `templates/restaurant/payment.html:193` (text): `Add another payment method`
- `templates/restaurant/payment.html:195` (text): `The Invoice is issued once the full order balance has been paid. Each earlier partial payment receives its own receipt.`
- `templates/restaurant/payment.html:197` (text): `Record payment`
- `templates/restaurant/payment.html:198` (text): `Cancel`
- `templates/restaurant/payment_receipt.html:7` (text): `Payment receipt`
- `templates/restaurant/payment_receipt.html:31` (text): `Payment Receipt`
- `templates/restaurant/payment_receipt.html:34` (text): `REPRINT`
- `templates/restaurant/payment_receipt.html:37` (text): `Receipt No:`
- `templates/restaurant/payment_receipt.html:38` (text): `Date &amp; time:`
- `templates/restaurant/payment_receipt.html:39` (text): `Order:`
- `templates/restaurant/payment_receipt.html:40` (text): `Check:`
- `templates/restaurant/payment_receipt.html:41` (text): `Cashier:`
- `templates/restaurant/payment_receipt.html:47` (text): `Paid now`
- `templates/restaurant/payment_receipt.html:48` (text): `Change`
- `templates/restaurant/payment_receipt.html:49` (text): `Balance remaining`
- `templates/restaurant/payment_receipt.html:53` (text): `Back to order`
- `templates/restaurant/pos.html:11` (text): `Add items to`
- `templates/restaurant/pos.html:13` (text): `Point of Sale`
- `templates/restaurant/pos.html:16` (attribute): `Restaurant pages`
- `templates/restaurant/pos.html:19` (text): `Back to order`
- `templates/restaurant/pos.html:27` (text): `Orders`
- `templates/restaurant/pos.html:36` (text): `Tables`
- `templates/restaurant/pos.html:82` (text): `Only the items in this basket will be added. Existing order items will not change.`
- `templates/restaurant/pos.html:87` (text): `Customer (optional)`
- `templates/restaurant/pos.html:91` (text): `Discount type`
- `templates/restaurant/pos.html:111` (text): `Order notes (optional)`
- `templates/restaurant/pos.html:118` (text): `No items in the order yet.`
- `templates/restaurant/pos.html:121` (text): `Delete selected`
- `templates/restaurant/pos.html:125` (text): `Subtotal`
- `templates/restaurant/pos.html:129` (text): `Discount`
- `templates/restaurant/pos.html:133` (text): `VAT`
- `templates/restaurant/pos.html:137` (text): `Total`
- `templates/restaurant/pos.html:143` (text): `Add items to order`
- `templates/restaurant/pos.html:145` (text): `Send new items to kitchen`
- `templates/restaurant/pos.html:150` (text): `An order and network print job are created from the menu items' printer assignments. Payment is available after sending.`
- `templates/restaurant/pos.html:158` (text): `Manager approval`
- `templates/restaurant/pos.html:159` (text): `Manager approval is required for discounts outside your role and for Complimentary 100%.`
- `templates/restaurant/pos.html:162` (text): `Manager username`
- `templates/restaurant/pos.html:166` (text): `Manager PIN`
- `templates/restaurant/pos.html:171` (text): `Done`
- `templates/restaurant/pos.html:185` (text): `Cancel`
- `templates/restaurant/pos.html:186` (text): `Add to order`
- `templates/restaurant/recipe.html:6` (text): `Recipe:`
- `templates/restaurant/recipe.html:7` (text): `Use the same stock unit selected for each ingredient.`
- `templates/restaurant/recipe.html:9` (text): `Back to menu`
- `templates/restaurant/recipe.html:25` (text): `Add ingredient`
- `templates/restaurant/recipe.html:31` (text): `Recipe ingredients`
- `templates/restaurant/recipe.html:34` (text): `Ingredient`
- `templates/restaurant/recipe.html:34` (text): `Quantity per menu item`
- `templates/restaurant/recipe.html:46` (text): `Remove`
- `templates/restaurant/recipe.html:51` (text): `This menu item has no recipe ingredients.`
- `templates/restaurant/return_receipt.html:8` (text): `Return recorded`
- `templates/restaurant/return_receipt.html:9` (text): `Credit note`
- `templates/restaurant/return_receipt.html:12` (text): `Print credit note`
- `templates/restaurant/return_receipt.html:13` (text): `Back to order`
- `templates/restaurant/return_receipt.html:20` (text): `Return recorded`
- `templates/restaurant/return_receipt.html:24` (text): `CREDIT NOTE`
- `templates/restaurant/return_receipt.html:29` (text): `Order:`
- `templates/restaurant/return_receipt.html:30` (text): `Refund method:`
- `templates/restaurant/return_receipt.html:32` (text): `Cash paid from till:`
- `templates/restaurant/return_receipt.html:37` (text): `Reason:`
- `templates/restaurant/return_receipt.html:39` (text): `Note:`
- `templates/restaurant/return_receipt.html:43` (text): `Item`
- `templates/restaurant/return_receipt.html:43` (text): `Quantity`
- `templates/restaurant/return_receipt.html:43` (text): `Disposition`
- `templates/restaurant/return_receipt.html:43` (text): `Subtotal`
- `templates/restaurant/return_receipt.html:43` (text): `Discount`
- `templates/restaurant/return_receipt.html:43` (text): `Service`
- `templates/restaurant/return_receipt.html:43` (text): `Tax`
- `templates/restaurant/return_receipt.html:43` (text): `Refund`
- `templates/restaurant/return_receipt.html:59` (text): `Return subtotal`
- `templates/restaurant/return_receipt.html:60` (text): `Service charge`
- `templates/restaurant/return_receipt.html:61` (text): `Tax`
- `templates/restaurant/return_receipt.html:62` (text): `Total refund`
- `templates/restaurant/simple_form.html:10` (text): `Please correct the following errors:`
- `templates/restaurant/simple_form.html:40` (text): `No active kitchen printers are registered for this branch.`
- `templates/restaurant/simple_form.html:57` (text): `Cancel`
- `templates/restaurant/table_edit.html:7` (text): `Edit table`
- `templates/restaurant/table_edit.html:12` (text): `Save changes`
- `templates/restaurant/table_edit.html:13` (text): `Cancel`
- `templates/restaurant/table_edit.html:21` (text): `Remove Table`
- `templates/restaurant/table_section_edit.html:7` (text): `Edit section`
- `templates/restaurant/table_section_edit.html:8` (text): `Rename or remove`
- `templates/restaurant/table_section_edit.html:16` (text): `Save changes`
- `templates/restaurant/table_section_edit.html:17` (text): `Cancel`
- `templates/restaurant/table_section_edit.html:25` (text): `Delete section`
- `templates/restaurant/table_section_form.html:7` (text): `Add section`
- `templates/restaurant/table_section_form.html:12` (text): `Save`
- `templates/restaurant/table_section_form.html:13` (text): `Cancel`
- `templates/restaurant/tables.html:8` (text): `Dining tables`
- `templates/restaurant/tables.html:9` (text): `Table availability and active dine-in orders.`
- `templates/restaurant/tables.html:17` (text): `Add section`
- `templates/restaurant/tables.html:23` (attribute): `Table sections`
- `templates/restaurant/tables.html:25` (text): `All sections`
- `templates/restaurant/tables.html:37` (attribute): `Table status legend`
- `templates/restaurant/tables.html:38` (text): `Available`
- `templates/restaurant/tables.html:39` (text): `Occupied — open check`
- `templates/restaurant/tables.html:52` (text): `Add section`
- `templates/restaurant/tables.html:56` (text): `Section Name`
- `templates/restaurant/tables.html:60` (text): `Number Of Tables`
- `templates/restaurant/tables.html:63` (text): `Tables are numbered from 1 to the number entered.`
- `templates/restaurant/tables.html:66` (text): `Cancel`
- `templates/restaurant/tables.html:67` (text): `Save`
- `templates/restaurant/tables.html:88` (text): `Section editing is locked while a table is occupied.`
- `templates/restaurant/tables.html:92` (text): `Edit section`
- `templates/restaurant/tables.html:97` (text): `Add table`
- `templates/restaurant/tables.html:119` (text): `Edit`
- `templates/restaurant/tables.html:122` (text): `Editing unavailable while occupied`
- `templates/restaurant/tables.html:126` (text): `Occupied — open check`
- `templates/restaurant/tables.html:131` (text): `Available`
- `templates/restaurant/tables.html:155` (text): `This section has no active tables.`
- `templates/restaurant/tables.html:163` (text): `Other tables`
- `templates/restaurant/tables.html:180` (text): `Edit`
- `templates/restaurant/tables.html:183` (text): `Editing unavailable while occupied`
- `templates/restaurant/tables.html:187` (text): `Occupied — open check`
- `templates/restaurant/tables.html:192` (text): `Available`
- `templates/restaurant/tables.html:221` (text): `No active tables are configured.`
- `templates/sales/details.html:19` (text): `Customer`
- `templates/sales/details.html:25` (text): `Subtotal`
- `templates/sales/details.html:32` (text): `Service charge (`
- `templates/sales/details.html:39` (text): `VAT %`
- `templates/sales/details.html:45` (text): `Tax amount`
- `templates/sales/details.html:51` (text): `Net total`
- `templates/sales/details.html:57` (text): `Payment type`
- `templates/sales/details.html:63` (text): `Amount paid`
- `templates/sales/details.html:69` (text): `Status`
- `templates/sales/details.html:132` (text): `Product`
- `templates/sales/details.html:133` (text): `Quantity`
- `templates/sales/details.html:134` (text): `Price`
- `templates/sales/details.html:135` (text): `Total`
- `templates/sales/details.html:164` (text): `Sales returns`
- `templates/sales/list.html:25` (text): `Invoice Number`
- `templates/sales/list.html:27` (text): `Customer`
- `templates/sales/list.html:29` (text): `Total`
- `templates/sales/list.html:31` (text): `Status`
- `templates/sales/list.html:33` (text): `Date`
- `templates/sales/return.html:7` (text): `Return items`
- `templates/sales/return.html:34` (text): `Product`
- `templates/sales/return.html:35` (text): `Sold quantity`
- `templates/sales/return.html:36` (text): `Available to return`
- `templates/sales/return.html:37` (text): `Return quantity`
- `templates/shared/business_date_report_filters.html:4` (attribute): `Report filters`
- `templates/shared/business_date_report_filters.html:7` (text): `Business date presets`
- `templates/shared/business_date_report_filters.html:24` (text): `Date from`
- `templates/shared/business_date_report_filters.html:30` (text): `Date to`
- `templates/shared/business_date_report_filters.html:46` (text): `Branch`
- `templates/shared/business_date_report_filters.html:49` (text): `All available branches`
- `templates/shared/business_date_report_filters.html:63` (text): `More filters`
- `templates/shared/business_date_report_filters.html:67` (text): `Cashier`
- `templates/shared/business_date_report_filters.html:69` (text): `All cashiers`
- `templates/shared/business_date_report_filters.html:82` (text): `Payment method`
- `templates/shared/business_date_report_filters.html:84` (text): `All methods`
- `templates/shared/business_date_report_filters.html:97` (text): `Category`
- `templates/shared/business_date_report_filters.html:99` (text): `All categories`
- `templates/shared/business_date_report_filters.html:112` (text): `Item`
- `templates/shared/business_date_report_filters.html:114` (text): `All items`
- `templates/shared/business_date_report_filters.html:127` (text): `Hour from`
- `templates/shared/business_date_report_filters.html:133` (text): `Hour to`
- `templates/shared/business_date_report_filters.html:142` (text): `Weekday`
- `templates/shared/business_date_report_filters.html:144` (text): `All weekdays`
- `templates/shared/business_date_report_filters.html:157` (text): `Reason contains`
- `templates/shared/business_date_report_filters.html:166` (text): `Apply`
- `templates/shared/business_date_report_filters.html:167` (text): `Reset`
- `templates/shared/business_date_report_filters.html:173` (text): `Apply filters`
- `templates/shared/business_date_report_filters.html:174` (text): `Reset`
- `templates/shared/business_date_report_filters.html:180` (attribute): `Active filters`
- `templates/shared/category_report_filters.html:9` (text): `Major category`
- `templates/shared/category_report_filters.html:11` (text): `All major categories`
- `templates/shared/category_report_filters.html:18` (text): `Family category`
- `templates/shared/category_report_filters.html:20` (text): `All family categories`
- `templates/shared/category_report_filters.html:28` (text): `Product`
- `templates/shared/category_report_filters.html:30` (text): `All products`
- `templates/shared/category_report_filters.html:37` (text): `Filter`
- `templates/shared/category_report_filters.html:38` (text): `Clear`
- `templates/shared/date_range_filters.html:18` (attribute): `Business date presets`
- `templates/shared/date_range_filters.html:26` (text): `Date from`
- `templates/shared/date_range_filters.html:31` (text): `Date to`
- `templates/shared/date_range_filters.html:37` (text): `Apply filters`
- `templates/shared/date_range_filters.html:38` (text): `Reset`
- `templates/shared/report_branch_filter.html:10` (text): `Branch`
- `templates/shared/report_branch_filter.html:12` (text): `All branches`
- `templates/shared/report_branch_filter.html:20` (text): `Apply branch`
- `templates/shared/report_empty_state.html:5` (text): `No report activity found`
- `templates/shared/report_empty_state.html:6` (text): `No results were found for`
- `templates/shared/report_empty_state.html:7` (text): `Reset filters`
- `templates/shared/report_export_toolbar.html:2` (text): `Print / Save as PDF`
- `templates/shared/report_export_toolbar.html:3` (text): `Export to XLSX`
- `templates/shared/report_print_header.html:5` (text): `Branches:`
- `templates/shared/report_print_header.html:8` (text): `Period:`
- `templates/shared/report_print_header.html:9` (text): `Amounts in EGP`
- `templates/shared/report_print_header.html:13` (text): `Filters:`
- `templates/shared/report_print_header.html:17` (text): `Filters:`
- `templates/shared/report_print_header.html:17` (text): `None`
- `templates/shared/report_print_header.html:19` (text): `Generated`
- `templates/shared/report_summary_cards.html:3` (attribute): `Report summary`

### Arabic literals missed by extraction

None found in template source after changing the QR print instruction to a translatable message. This scan does not inspect database values or browser-rendered data.

## Stop point

Batch 3 is ready for user review. The remaining hardcoded candidates across the listed templates are intentionally unchanged; do not proceed to another batch until Batch 3 is reviewed.

## Batch 7 follow-up — print-language separation and Arabic amounts

- `templates/finance/payment_report.html`, `templates/shared/report_summary_cards.html`, and `templates/shared/report_daily_trend.html` now use `finance.templatetags.money_formatting.money_format` for financial amounts. It rounds with `ROUND_HALF_UP` and consistently uses comma thousands separators and a period decimal separator, avoiding ambiguous Arabic output such as `28,198,13`. Stored values and calculations are unchanged.
- Added `finance/templatetags/money_formatting.py` and an Arabic rendering regression test in `finance/tests.py`. `finance.tests.PaymentReportTests`: **9 passed**.
- Deployed to 8600 as `restaurant-clean-web-i18n-batch7-money-format`. Startup reported **No migrations to apply**; the payments report endpoint returned HTTP 302 to login when checked without browser authentication.
- Browser verification used the existing non-superuser `accountant` session. The Arabic report showed `28,198.13` in its summary/table and unambiguous amounts in the daily trend. `/reports/payments/?print=1` rendered English, matching the configured English print language.
- The print button's intercepted browser call requested `http://127.0.0.1:8600/reports/payments/?print=1` in a `_blank` target. The print page's served JavaScript includes the load-triggered `window.print()` hook. No printer or physical print job was invoked.
- No migration or database change was introduced. The temporary `.compose-batch7-override.yaml` used for deployment was removed after verification.

## Batch 7 follow-up — remaining financial report amounts

- Applied `finance.templatetags.money_formatting.money_format` to monetary fields in `templates/finance/sales_report.html`, `tills_report.html`, `voids_returns_report.html`, `inventory_report.html`, `dashboard.html`, `till_management.html`, `till_operation_slip.html`, and `end_of_day/_report_content.html`. Shared summary cards and daily trends already use the same formatter.
- Quantity values intentionally retain their existing quantity formatting. The remaining `floatformat:2|intcomma` uses in these templates are quantity fields, not money. No financial calculations, stored amounts, permissions, or user records changed.
- Added Arabic regression coverage for sales, till totals, till management, operation slips, inventory costs, and return amounts. The six focused report tests passed. The full Finance suite ran 98 tests: 92 passed and 6 failed in unrelated existing open-day language and till-closing label assertions (`EndOfDayTests` and `finance.tests_cashier_cycle`); none of those tests target the changed amount-formatting templates.
- `manage.py check` passed, and all 10 affected templates loaded successfully. Deployed to 8600 as `restaurant-clean-web-i18n-batch7-all-money-format`; startup reported **No migrations to apply**.
- Visual verification with the existing non-superuser `accountant` session confirmed clear monetary separators on the Arabic sales, till, void/return, and inventory reports. Till Management opened without changing till state.
- Browser navigation to a `?print=1` sales route invoked the browser print dialog; it was cancelled with Escape. No print job was submitted. Automated tests and the deployed template confirm the formatting code; physical printer output was not tested.
- The temporary `.compose-batch7-override.yaml` was removed after deployment.
