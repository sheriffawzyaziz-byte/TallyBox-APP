# 02 — Permissions and Audit Log

## 1. Existing permission model (verified on the running 8600 database)

- Models: `accounts.Permission` (`code`, `name_ar`, `module_name`), `accounts.RolePermission`, `accounts.Role`, `accounts.UserRole`. Enforcement: `require_authority` in `accounts/permissions.py`. Naming convention: `<module>.<action>`.
- The database currently has 46 permissions and ONE role, `casher` (sic, spelling as stored; do not rename it), with 14 role-permission links. Verify exactly which ones.
- The tab for the remaining POS permissions is `module_name = "POS Authorities"`. New POS permissions go under that exact module name.

Permissions that ALREADY exist and MUST be reused (do not recreate or duplicate):

| Code | Module | Use in this task |
|---|---|---|
| `restaurant.access` | Restaurant Authorities | Access to restaurant area |
| `restaurant.manage_orders` | Restaurant Authorities | Gate of `restaurant:pos` and order actions |
| `manage.manage_till` | Manage Authorities | Currently gates till management (report exactly what it protects) |
| `pos.open_day` | POS Authorities | Manual day opening (fallback only, see spec 01 section 3) |
| `pos.end_of_day` | POS Authorities | Performing End of Day (this is the "close day" permission; do NOT create `pos.close_day`) |
| `pos.print_receipts` | POS Authorities | Receipt printing |
| `reports.view_tills` | Reports Authorities | Tills report screen |
| `restaurant.can_void_sent_items`, `restaurant.can_comp_items`, `restaurant.can_apply_discount`, `restaurant.can_process_returns` | Restaurant Authorities | Existing sensitive actions, unchanged |

## 2. New permissions (create ONLY if no equivalent exists after verification)

Create through a data migration under `module_name = "POS Authorities"`, with Arabic names (`name_ar`) as the model requires:

| New code | Meaning |
|---|---|
| `pos.open_till` | Open a new till |
| `pos.close_till` | Close own till (blind close) |
| `pos.print_till_report` | Print the cashier close receipt / till report copy |
| `pos.transfer_orders` | Transfer open orders to another cashier |
| `pos.view_till_variance` | View expected cash and variances for other tills and access the management full till report |

Phase 1 must report what `manage.manage_till` actually protects. If it already covers opening and closing a till and the owner prefers to keep it, ask before splitting into `pos.open_till` / `pos.close_till`. Default plan: create the dedicated codes and keep `manage.manage_till` working for the management screen.

## 3. Role mapping (must not break existing access)

- The database already has data. The data migration must PRESERVE current access: any role that today can open/close tills (via `manage.manage_till`) must receive `pos.open_till`, `pos.close_till`, `pos.print_till_report` so nobody loses a capability.
- Never grant `pos.view_till_variance` to the `casher` role or to any role that does not already hold management/report authorities.
- Remove the obsolete `pos.reopen_till` and `pos.reopen_day` permission assignments and Permission rows from stored roles. No reopen permission may be reintroduced.
- Propose the complete role-to-permission mapping in the Phase 1 report and wait for owner approval before the migration is written. The data migration must be idempotent and safe on a database that already contains roles and users (and on an empty one).
- For UAT the owner will create Manager and Accountant roles in the Roles screen; the migration cannot assume they exist.

## 4. Enforcement rules

- Every view and every service action listed here is protected in the BACKEND with `require_authority` (or the equivalent used in the codebase). Hiding buttons is never enforcement.
- A cashier without `pos.view_till_variance` may view their own CLOSED till report, but another cashier's full report URL returns HTTP 403/404.
- Permission failures on sensitive actions are recorded using the existing `audit_permission_failure` pattern.

## 5. Audit log

Use the existing `restaurant.AuditLog` model (fields include actor, approved_by, before/after). Reuse it; do not create a second audit mechanism. Each entry records actor, timestamp, branch, entity type/id, and before/after values where relevant.

Required events:

| Event | Details to record |
|---|---|
| Till opened | cashier, branch, business day, opening float |
| Till close rejected (open orders) | cashier, till, count of blocking orders |
| Orders transferred | order ids, from cashier, to cashier, till |
| Till closed | cashier, till, actual cash, expected cash, variance, opened_at, closed_at |
| Business day auto-opened (READY -> OPEN) | day, triggering till |
| End of Day performed | day, tills included, total variance, actor |
| End of Day zero-till manager override | day, manager, mandatory reason, End-of-Day report id |
| Next day auto-created (READY) | day id, date |
| Permission denied on protected action | actor, action attempted |
| Sale/payment rejected for no open till | cashier, branch |

Constraints:
- Audit entries are append-only (no UI edit/delete).
- Before confirming a till close, the cashier-facing UI never displays expected cash or variance. After closing, a cashier may view the detailed report for their own till only. Viewing another till's expected cash or variance requires `pos.view_till_variance`.
- The cashier-facing UI never displays variance recorded in audit entries.
- TillSession, closed OpenOfDay, and EndOfDay records are terminal. Model, service, QuerySet update/delete, and Django Admin must reject edits/deletes to closed records even for superusers; EndOfDay snapshots are immutable from creation.
- A manager return related to a closed till uses the manager's new open processing till. Negative expected cash is valid and must remain negative.
