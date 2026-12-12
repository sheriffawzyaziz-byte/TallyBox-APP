# TallyBox Restaurant Project Summary

Updated: 2026-11-01

## Current handoff (2026-11-01)

This section supersedes older status and next-action notes below where they
conflict. It is intended to let a new conversation resume without relying on
chat history.

### Source of truth and environment boundaries

- The authoritative Restaurant source is `/home/sherif/store-system` in
  Ubuntu WSL. Make Restaurant code and template changes there.
- `C:\projects\store_system` is a separate, older Windows checkout. It is not
  the Restaurant source tree; deployment utilities in that checkout may drive
  WSL commands against the authoritative source.
- Local Restaurant test/review web is exposed on `http://127.0.0.1:8500/`
  by Docker Compose. The separate review VM site is
  `https://tallybox.goldenpyramidstravels.com` (VM address noted below).
- The user has independently edited the synchronization script. Do not
  overwrite or revise those script changes unless asked.
- A Docker image must be rebuilt and the `web` service recreated for source
  changes to appear at port 8500; the service is not a live source bind mount.

### Recent Dashboard work

- `dashboard.view` is allowed by the Restaurant dashboard view and the
  Dashboard navigation link. It must not grant POS/order-management access.
- The dashboard context includes Order Type metrics (order count/share,
  posted sales/share, and average posted invoice value).
- The Dashboard layout was changed to place Hourly Sales below Recent Sales;
  Top 10 Products (ranked by sold quantity) appears above Top Payments in a
  hideable right-hand analytics panel. A separate global navigation collapse
  button and mobile-width spacing changes were also added.
- Related source files include `restaurant/views.py`,
  `templates/restaurant/dashboard.html`, `templates/layouts/base.html`,
  `static/css/theme.css`, `accounts/authorities.py`, and the corresponding
  tests in `restaurant/tests.py` and `accounts/tests.py`.
- The dashboard-only authorization test uses `BranchMembership.update_or_create`
  because user creation already creates a branch membership.
- These changes have **not yet been verified by a passing post-change full test
  run or a fresh browser check**. Do not describe them as fully validated.

### Latest synchronization attempt and exact blocker

- The last deployment log showed that Docker built both Restaurant images and
  `manage.py check` passed.
- The deployment stopped during the local Restaurant test suite, before SSH,
  file transfer, or any VM changes. Therefore that attempt did not synchronize
  code, database, or media to the VM.
- That run discovered 79 tests and failed two Dashboard tests because they
  still expected the old literal `Order Types`; the current heading is
  `Order type analysis`. The failing tests were
  `test_dashboard_uses_restaurant_orders_and_sales` and
  `test_store_system_dashboard_and_pos_are_not_exposed_or_linked`.
- The inspected current `restaurant/tests.py` now asserts the new heading in
  both locations, but the updated suite has not been rerun. First rerun the
  Restaurant tests and require a clean pass before invoking synchronization.
- The synchronization mirrors code **and replaces the VM Restaurant database
  and media** after creating rollback backups and asking for the explicit
  `MIRROR` confirmation. Pause activity on both systems and inspect the
  user's edited script before running it. Store services are out of scope.

### Suggested resume procedure

1. Read this handoff, check the WSL source's Git status/diff, and preserve
   unrelated user edits.
2. From Ubuntu WSL, run:

   ```bash
   cd /home/sherif/store-system
   docker compose -p restaurant-test -f compose.restaurant.yaml run --rm --no-deps -T web python manage.py check
   docker compose -p restaurant-test -f compose.restaurant.yaml run --rm --no-deps -T web python manage.py test restaurant.tests
   ```

3. If tests pass, rebuild/recreate the local web service and visually verify
   the Dashboard at port 8500. Separately confirm the observer account has an
   active membership and the `dashboard.view` role assignment for the selected
   branch if 403 persists.
4. Only after local verification, use the user's current synchronization
   script. Inspect its confirmation, source path, backup and replacement
   behavior first. Confirm the VM's database/media replacement is intended.
5. After deployment, verify the VM web service and Dashboard, and confirm the
   expected release/code identity. Do not touch the separate production Store
   containers or database.

## Executive overview

TallyBox began as a wholesale and retail sales/POS system. The requested
direction is a restaurant management application. Restaurant development and
review are isolated from the existing live retail application and its data.
The restaurant review release is available at
<https://tallybox.goldenpyramidstravels.com>.

The application interface is intended to be English-only. User-entered text
may contain English, Arabic, or a mixture of both. Restaurant screens and
workflows are implemented in English; the retained legacy application has not
yet had a complete source-wide audit for remaining Arabic UI text.

This document describes the project history, design decisions, current
architecture, deployment boundaries, validation, and remaining work. It
contains no passwords, private keys, or environment-variable values.

## Project history and decisions

### 1. Original application and local development

- The starting application handled wholesale and retail sales, POS, products,
  inventory, purchasing, finance, customers, and suppliers.
- The application is built with Django and PostgreSQL for deployed and
  containerized environments. SQLite is a development fallback when
  `POSTGRES_DB` is not set.
- The authoritative source used for implementation is the WSL project at
  `/home/sherif/store-system`. The Windows checkout at
  `C:\projects\store_system` is a separate, older mirror and should not be
  treated as the authoritative runtime source.
- Docker Compose is used to run the application, PostgreSQL, isolated test
  services, and review deployment.

### 2. Safety, backups, and sample data

- PostgreSQL tooling was checked for version compatibility, and a manual
  database backup was created and inspected with `pg_restore --list`.
- A synthetic café seed command was added. It requires an explicit confirmation
  option, refuses databases containing operational data, and is repeatable.
- A separate `tallybox_demo` database and a demo web service were created for
  synthetic sample data. Demo data and media are kept separate from the normal
  application database.
- Backup and restore checks were performed on isolated databases. Backups are
  especially important before schema migrations; no production data should be
  overwritten with demo or review data.

### 3. Company and branch isolation

The user approved this tenancy model:

- Products, categories, customers, suppliers, roles, and company settings are
  shared within a company.
- Sales, purchases, inventory movements, cash, tills, and workdays belong to a
  branch.
- Existing records are preserved and associated with a default company and
  main branch.
- Demo data belongs to its own demo company and branch.
- Branch memberships and active-branch selection restrict a user to assigned
  branches.

The `tenancy` application provides company/branch models, tenant-scoped query
managers, active-branch context and middleware, branch memberships, and
migrations to associate existing data. The restaurant review and local
application databases have received the tenancy migrations.

### 4. Restaurant conversion

The requested restaurant workflows include:

- Dine-in orders and restaurant tables.
- Takeaway and delivery orders.
- Order lifecycle and kitchen tickets, including queued, preparing, ready,
  served, completed, and cancelled states where applicable.
- Menu items, modifiers and options.
- Recipes with ingredient quantities and stock units.
- Inventory consumption when the associated sales invoice is posted.
- Restaurant operational and sales reports.

Behavioral decisions confirmed by the user:

- An order remains open until the customer requests payment.
- The initial release settles the order in one payment.
- Recipe ingredients are deducted when the related invoice is posted.
- The user will manage users and permissions independently; no additional
  account or role setup is part of this work unless requested.
- No existing retail data is to be migrated into or replaced by the restaurant
  release without a separate decision.

### 5. Major Category and Family Category

The user requested a shared category hierarchy and specified the setup
sequence:

1. Create a **Major Category**.
2. Create a **Family Category** and link it to a Major Category.
3. Create the menu item and link it to a Family Category.

The same hierarchy is used by products, menu items, POS, inventory screens,
and category filters in sales and inventory reports. Creating a menu item
updates the linked product to the selected Family Category so that menu and
inventory classification remain consistent. No sample category names are
pre-populated; the user enters the names.

Existing family/category records are preserved. Categories without a Major
Category remain unassigned until the user chooses to assign them. The category
migration can reuse an old restaurant menu-category name as a family-category
name and preserves menu-item links; this migration path was exercised against
an isolated migration-test database. The review database contained no menu
items before this feature was deployed.

## Current application capabilities

### Restaurant and menu

- Restaurant dashboard, orders, tables, kitchen tickets, and menu setup.
- Dine-in, takeaway, and delivery order types.
- Menu items associated with products and family categories.
- Modifier groups/options with selection limits and price changes.
- Recipe ingredient setup with stock units.
- Kitchen workflow allowing new order items to be sent separately.
- Order settlement posts a sales invoice.
- Recipe inventory is consumed on invoice posting.

### Sales and POS

- Product lookup by product name, product code, or barcode.
- POS category navigation by Major Category and Family Category.
- Customer selection, discounts, VAT settings, supported payment types, and
  receipt printing.
- Invoice posting and inventory movement workflows.
- Returns for posted invoices, with returned stock and refund records.
- Voids and returns reporting.

### Inventory and reporting

- Inventory movement history, reorder list, and spot check/stocktake.
- Auditable stock adjustments.
- Inventory report with quantity and cost visibility controlled by permission.
- Sales report with net sales, tax, discounts, order counts, returns, voids,
  cost, and profit.
- Sales report category filters calculate from matching sales lines rather than
  counting an entire invoice when only some lines match.
- Major/Family filters and category labels appear in relevant product,
  inventory, and reporting screens.

### Finance, settings, and access control

- Till sessions, opening and closing amounts, expected cash, variance,
  pay-ins/pay-outs, cash drops, and manual drawer-open tracking.
- Payment, sales, inventory, till, and void/return reports.
- Company/branch settings, currency and VAT settings, discount limits, and
  other operational configuration.
- Server-side authorization checks and navigation based on permissions.
- Cost fields and cost-related reports are restricted to authorized users.
- The system provides user/role controls; the user has chosen to manage these
  independently.

## Main Django applications

- `core`: dashboard, system settings, brand context, and demo data command.
- `tenancy`: companies, branches, memberships, active branch context, and
  tenant-scoped managers.
- `products`: products, Major Categories, and Family Categories.
- `restaurant`: tables, menu items, modifiers, recipes, orders, kitchen tickets,
  settlement, and restaurant reports.
- `sales`: POS, invoices, sales lines, returns, voids, and posting workflows.
- `inventory`: stock movements, reorder, spot checks, and stock adjustments.
- `purchases`: purchase invoices and posting.
- `finance`: cash boxes, cash movements, tills, business days, and reports.
- `parties`: customers and suppliers.
- `accounts`: users, roles, authorities, and access checks.

## Environments and deployment boundaries

### Authoritative development source

- WSL project: `/home/sherif/store-system`.
- Local restaurant test Compose file: `compose.restaurant.yaml`.
- The isolated test service uses PostgreSQL database `restaurant_test` and
  binds the web service to `127.0.0.1:8500`.
- The synthetic café demo database is `tallybox_demo`; its service was
  configured separately on `127.0.0.1:8001`.

Typical local test commands from the WSL project:

```bash
docker compose -p tallybox-restaurant-test -f compose.restaurant.yaml up -d --build
docker compose -p tallybox-restaurant-test -f compose.restaurant.yaml run --rm web python manage.py test
```

The database and volumes used for testing must remain isolated from any live
application database.

### Restaurant review deployment

- Review website: <https://tallybox.goldenpyramidstravels.com>.
- Review VM address at the time of deployment: `35.209.26.55`.
- Review project directory: `/home/it/tallybox-review`.
- Review Compose project: `tallybox-review`.
- Review database: `tallybox_restaurant_review`.
- The review web service binds to `127.0.0.1:8010`; the host HTTPS reverse
  proxy routes the public hostname to that service.
- The review database and media use their own volumes and environment file.
- Before the category migration, a database backup was created at
  `/home/it/tallybox-review/backups/review-pre-category-20261022.dump`.
- Category hierarchy changes were uploaded, the review image was built, its
  migrations were applied, and the review web service was restarted.
- The review sign-in page returned HTTP 200 over HTTPS; HTTP redirected to
  HTTPS with status 301.

### Existing production application

- Existing production project directory: `/home/it/tallybox`.
- Existing production containers have names `tallybox-web-1` and
  `tallybox-db-1`.
- The restaurant category changes were **not** applied to production. The
  production database, web container, data, and site were left unchanged.
- The review database is separate from the production database.
- Do not deploy restaurant changes to production or apply its migrations
  without the user's explicit approval.
- The VM is an existing free-tier e2-micro with 2 vCPUs and 1 GB of memory,
  running Ubuntu 22.04. The user does not want its plan changed.
- The existing retail site is associated with
  `app.goldenpyramidstravels.com`; restaurant review is on the separate
  `tallybox.goldenpyramidstravels.com` hostname.
- The apex website and Microsoft 365 email/MX records were intentionally left
  unchanged. The VM address may be ephemeral, so DNS may need attention if it
  changes.

## Validation completed

Latest local verification after the category hierarchy changes:

- `python manage.py check`: no issues.
- `python manage.py makemigrations --check --dry-run`: no model changes
  missing from migrations.
- Full Django test suite: **85 tests passed**.
- A focused migration simulation confirmed old menu-category names and
  menu-item links migrate to family categories without a Major Category.
- Review migrations for products and restaurant were applied successfully.
- Review HTTPS login and HTTP-to-HTTPS redirect were verified after restart.
- Production web/database containers were observed running and were not
  restarted as part of category deployment.

## Status and next actions

The restaurant version and Major/Family Category feature are deployed to the
isolated review site and are ready for user review. The user should enter the
category names and test the setup sequence on the review site.

Remaining or user-driven work:

1. User review of the restaurant and category screens; capture requested
   adjustments and implement them on the review version.
2. A complete audit of remaining legacy screens and strings to confirm the
   whole application interface is English-only. Restaurant-facing screens are
   in English; a source-wide audit has not been confirmed complete.
3. Any production data migration or replacement plan. This has not been
   approved or performed.
4. Any production deployment of the restaurant version. This has not been
   approved or performed.
5. Optional short commercial URL. This was discussed, but no new DNS record,
   domain, or TLS route was requested or created.

## Data safety and credentials

- Do not commit, print, or place passwords, private SSH keys, or `.env`
  contents in this document or source control.
- Review and production secrets must remain in their own private, untracked
  environment files.
- Never point the review/test Compose projects at production credentials or
  database volumes.
- Preserve user-managed accounts and permissions.
