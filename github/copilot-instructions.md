# Copilot Instructions for TallyBox

> Place this file at `.github/copilot-instructions.md`. It is read automatically in every chat.

## Project

TallyBox is a Django-based POS system for restaurants, cafes and retail. Users are cashiers, accountants, auditors and restaurant owners. Correct money handling and a clear audit trail matter more than speed of development.

## Working rules

1. **Do one task at a time.** Implement only what was asked. If a spec file defines phases, do only the phase named in the prompt.
2. **Plan first.** Before editing, give a short plan and list the files you will change. If something in the spec conflicts with the existing code, stop and ask.
3. **Stay inside the task.** Do not refactor, rename or reformat unrelated code. Do not upgrade dependencies or add new packages without asking.
4. **Explain migrations** before creating them. New fields on existing tables must be nullable or have defaults so existing data keeps working.
5. **Finish with a report:** files changed, migrations created, tests added and their result, open questions.

## Code conventions

- Follow the style and structure already used in the repository. Check neighboring files before inventing a pattern.
- Business logic goes in a **services layer**, not in views, templates or models' `save()` side effects. Views stay thin.
- Use `transaction.atomic()` for any operation that changes more than one record.
- Money: use `Decimal` only, quantize to 2 places with `ROUND_HALF_UP`. Never use `float` for money.
- Use Django's permission system and password hashers. Never store secrets, PINs or passwords in plain text.
- Never hard-delete financial or operational records (orders, order lines, payments, returns, audit logs). Change their status instead.
- Every sensitive action (void, comp, return, discount, failed approval) must write an audit log entry.
- Dates and times: store timezone-aware datetimes; display in the branch's local time.
- All user-facing strings must be translatable (English and Arabic). Do not hard-code text in a way that blocks translation.

## Testing

- Write tests for every rule in the task's acceptance criteria, including the failure cases (permission denied, invalid quantity, wrong state).
- Run the test suite before saying the task is done, and report the actual result. Do not claim tests pass without running them.
- Prefer `pytest`/Django `TestCase` according to what the project already uses.

## UI conventions

- Keep the existing template stack. No new frontend frameworks.
- Tablet-first: touch targets at least 44px, readable font sizes, good contrast in both light and dark mode.
- One color per meaning: green = payment/success, red = void/destructive, blue = normal action.
- Destructive actions are never placed next to the primary action; put them in a "More" menu and confirm.

## Safety

- Do not run destructive commands (dropping tables, deleting migrations, resetting the database, `git reset --hard`) without asking.
- Never commit real client data, secrets or `.env` files.
