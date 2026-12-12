# Phase 5: Localization (i18n) and UI Audit Instructions

## Objective
Implement Django internationalization (i18n) to support both Arabic and English, and perform a language audit of the UI.

## CRITICAL CONSTRAINTS (Non-Negotiable)
- **NO modification to Backend Logic, Frontend Logic, or Functional Code.**
- **Scope:** This audit/translation applies ONLY to system UI text (labels, buttons, navigation, prompts, instructions).
- **Exclusion:** DO NOT modify user-generated content, database values, item names (product names), or user names.
- **Methodology:** Use Django's built-in `i18n` system (translation tags, `.po` files).

---

## Task Steps

### 1. Configuration Setup
- **File:** `store_system/settings.py`
  - Ensure `django.middleware.locale.LocaleMiddleware` is present.
  - Update `LANGUAGES` to include `('ar', 'Arabic')` and `('en', 'English')`.
  - Configure `LOCALE_PATHS` to point to a new `locale/` directory.

### 2. Implementation of Language Switcher
- **File:** `templates/layouts/base.html` (or equivalent)
  - Implement a simple language toggle (EN/AR).
  - Use `django.conf.urls.i18n` with the `set_language` redirect view.

### 3. UI Text Translation (The Audit Process)
- **Workflow:** 
  - Wrap all "System/UI" text in `{% trans '...' %}` or `{% blocktrans %}...{% endblocktrans %}`.
  - DO NOT touch variables or data (e.g., `{{ product.name }}`).
- **Execution:**
  - Run `python manage.py makemigrations` (not needed for i18n, just a reminder to be safe).
  - Run `python manage.py makemessages -l ar` to generate translation files.

### 4. Language Purity Audit
- **Task:** Perform a comprehensive audit of all templates.
- **Goal:**
    - In **English Mode**: Ensure no Arabic text (labels/buttons) remains.
    - In **Arabic Mode**: Ensure no English text (labels/buttons) remains.
- **Reporting:** Create a report `docs/audits/i18n-audit-report.md`:
    - List any hardcoded strings that were found.
    - List any Arabic words found in the "English mode" screens that were missed by `makemessages`.

---

## Instructions for Copilot Agent:
1. **Apply** the configuration settings in `settings.py`.
2. **Implement** the language toggle in the base layout.
3. **Wrap** UI text in `{% trans %}` tags.
4. **Generate** the initial `.po` files.
5. **Report** on the status of the audit in `docs/audits/i18n-audit-report.md`.
6. **Stop** before making further changes; wait for manager review of the audit report.