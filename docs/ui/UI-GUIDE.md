# TallyBox UI guide

The shared interface uses the approved dark and light palettes from
`static/css/tokens.css`. The `<html>` element's `data-theme` is set before
rendering; first visits follow the system color preference and default to dark
if that preference cannot be read. The theme switch remembers its choice when
browser storage is available and continues to work when it is not.

The application shell in `templates/layouts/base.html` uses `tb-*` classes for
the brand, branch and user bar, theme switch, logout action, grouped navigation,
and responsive sidebar. Shell and shared styling live in `static/css/theme.css`.
The desktop shell reserves the topbar height above the page grid and keeps the
sidebar sticky with its own scroll area; the compact menu remains an overlay on
phone widths. Dashboard rows are Sales by hour (8/12) beside Payments and Needs
attention stacked in the remaining column; Top products beside Order type
analysis and Closed till cash variance stacked in the remaining column; then
full-width Recent sales.
The older screen variables (`--primary`, `--bg`, `--surface`, and related
names) are compatibility aliases to the tokens so existing pages use the new
palette without being individually restyled.

## File layout

- `static/css/tokens.css` — theme palettes, compatibility aliases, and local font.
- `static/fonts/` and `static/css/fonts/` — self-hosted Inter and Bootstrap Icons;
  their licenses are in `static/licenses/`.
- `static/css/theme.css` — shared shell and base styles.
- `static/css/components/components.css` — page headers, cards, KPI tiles, chips,
  alerts, buttons, form controls, checkboxes, tables, bar charts, and dialogs.
- `static/css/pages/restaurant-dashboard.css` — restaurant dashboard layout
  and responsive calendar styles.
- `static/css/pages/restaurant-pos.css` — POS, legacy order-entry, and payment
  screen layouts, using the shared palette and component classes.
- `static/css/pages/restaurant-operations.css` — restaurant order, return,
  modified-discount, and table screens, using scoped `ops-*` layout hooks and
  shared `tb-*` components. Operational tables use horizontal overflow only;
  document scrolling remains natural.
- `static/css/pages/finance-operations.css` — screen-only till management,
  Open of Day, End of Day, till variance, and till closing-report presentation.
- `static/js/restaurant-dashboard.js` — dashboard date-range calendar behavior.
- `templates/restaurant/dashboard.html` — dashboard composition using shared
  components.
- `static/css/reports-print.css` — independent print styles; keep print output
  neutral and separate from screen themes.

## Component conventions

Use the shared `tb-*` classes for common screen UI, and add narrowly scoped
page classes under `static/css/pages/` for layout-specific behavior. Use token
foreground/background pairs for colored surfaces (for example
`--tb-ac-contrast` on `--tb-ac`), and do not add inline dashboard styles or
scripts. The restaurant dashboard is the first page converted to this library.

The restaurant dashboard keeps its hero and KPI group side by side when space
allows, with wrapped KPI cards at narrower widths. Hourly sales use vertical
activity bars and payment methods use a stacked share bar with a matching
legend. Dashboard order-type sales are pre-tax net sales, and the page header
states the currency once for all displayed amounts.

## POS and operational entry screens

The Point of Sale, menu-based order entry, and payment screens use shared
`tb-page-header`, `tb-card`, `tb-button`, `tb-alert`, form-control, table, and
dialog components. Their page-specific responsive layout is in
`static/css/pages/restaurant-pos.css`; prices and other numeric values use
tabular figures. POS category colors are assigned from data without persisted
color fields: All items, Food, and Beverages use their reference colors, other
major categories use the primary-accent fallback, and family colors cycle
through the eight-color palette in menu encounter order. Foreground ink is
selected for contrast, and the same colors tint product cards and family
buttons in both themes.
POS and new-order entry share the picker markup in
`templates/restaurant/_pos_menu_picker.html`; the new-order basket stays in the
right panel while its product and family panes scroll independently.

Restaurant operational screens use the page header, cards, badges, buttons,
form controls, and table patterns from the shared component library. Their
screen-specific layout is scoped under `.ops-screen`; keep data filters,
permission-gated actions, return confirmation, and table state presentation in
their templates while preserving business logic in the existing services.
Modified discount definitions have no date-range fields, so their list states
that no date range is configured instead of implying a schedule.

Native `<dialog>` elements with the `tb-dialog` class provide the menu-option,
modifier, and manager-PIN prompts. `tb-checkbox` and `tb-checkbox-label`
provide accessible, touch-sized modifier and cart-selection controls. Native
modal behavior supplies focus containment and Escape handling; scripts focus
the first relevant input when opening. Keep form field names, IDs, and
`data-*` hooks stable when changing these screens. Print receipts and report
layouts remain independent of screen styles.

## Finance operational screens

Till management, Open of Day, End of Day, and the tills variance list use the
shared shell and token-based controls. Their presentation is scoped under
`.finance-ops`; wide report tables scroll horizontally within their table
wrappers while the document remains the vertical scroll surface. Keep blind
close values behind the existing variance permission checks and preserve every
form name, ID, and action.

Closed-till reports use `finance/till_closing_report_screen.html` for the
screen view. Explicit print requests continue to use the existing 80mm/A4
templates and `reports-print.css`; screen styles for the report wrapper are
restricted to `@media screen`.
