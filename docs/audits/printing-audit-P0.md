# Network printing audit (Phase P0)

## Scope
This audit is read-only. It records the current restaurant printing design so the replacement network-printing design can reuse existing models instead of duplicating them, as required by the design brief in `docs/specs/network-printing-spec.md`. No application code file was changed as part of this audit.

## 1) Current print triggers by document type

### Kitchen ticket / void ticket
- Order submission to kitchen creates a `KitchenTicket`, creates `KitchenTicketItem` rows, and routes each item to the assigned kitchen printers. The actual routing and `KitchenPrintJob` creation happen in `RestaurantOrderService.send_to_kitchen()` in `restaurant/services.py`.
- Manual kitchen-ticket reprint is served by `kitchen_ticket_printer_print()` in `restaurant/views.py`, which renders `templates/restaurant/kitchen_printer_print.html`. That template calls `window.print()` on load, so the browser print dialog is the current manual fallback for reprints.
- The order detail page lists each ticket and printer job and exposes a retry/reprint path in `templates/restaurant/order_detail.html`. The page shows `job.status` and offers a browser-open print view, not a direct network send.
- A voided kitchen ticket follows the same route: `RestaurantOrderService.record_void()` in `restaurant/services.py` creates a void ticket and creates `KitchenPrintJob` records for the selected printer IDs with the same worker path.

### Guest check and invoice
- The guest check/invoice flow is implemented in `_initial_document_print()` and `_reprint_restaurant_document()` in `restaurant/views.py` and the response is rendered through `_restaurant_document_response()`. The actual HTML is `templates/restaurant/document_print.html`.
- That template calls `window.addEventListener("load", () => window.print());` so the user prints through the browser. This is the current mechanism for both initial guest-check print and invoice print.
- `order_guest_check_print()`, `order_invoice_print()`, `order_guest_check_reprint()`, and `order_invoice_reprint()` in `restaurant/views.py` are the entry points.

### Payment receipt
- Payment receipts are created in `payment_receipt_print()` and `payment_receipt_reprint()` in `restaurant/views.py`.
- The HTML is rendered in `templates/restaurant/payment_receipt.html`, which also auto-calls `window.print()` on load.
- `order_payment()` redirects immediately to the receipt print route after a payment is recorded, so the receipt path is part of the normal cashier flow; see `restaurant/views.py`.

### Return receipt / credit note
- The return flow writes an `OrderReturn` and then opens `return_receipt()` in `restaurant/views.py`, which renders `templates/restaurant/return_receipt.html`.
- The template contains a browser-triggered button `onclick="window.print()"` and does not use a server queue or TCP send.

### Miscellaneous reports and exports
- `templates/finance/till_receipt.html` and `templates/finance/end_of_day_report.html` call `window.print()` through inline scripts.
- `templates/restaurant/orders_export_pdf.html` and `static/js/document-exports.js` also trigger `window.print()` for export/document actions.
- These are browser-print pages, not network-print jobs.

### Summary of current state
- Kitchen ticket printing is the only print path that is already server-side and network-aware in code. The rest of the document print flow is browser-based.
- This is visible in `restaurant/printer.py`, `restaurant/management/commands/run_kitchen_printer_worker.py`, and the route setup in `restaurant/urls.py`.

## 2) What the current printing model already does

### `restaurant/printer.py`
- `render_kitchen_ticket()` in `restaurant/printer.py` builds a raw ESC/POS-like byte payload for a kitchen ticket: it initializes the printer, bolds the header, writes ticket/order metadata, item lines, modifiers, notes, and a final cutter command (`b"\x1d\x56\x01"`).
- `send_kitchen_ticket_to_printer()` validates that the target device uses a private RFC1918 IPv4 address, is a `KITCHEN_PRINTER`, and is active. It then opens a TCP socket and sends the byte payload via `socket.create_connection()` and `connection.sendall()`.
- This is the existing server-side network print implementation and is deliberately limited to a private IPv4 safety check.

### Kitchen worker
- `run_kitchen_printer_worker` is the management command in `restaurant/management/commands/run_kitchen_printer_worker.py`.
- `Command.handle()` loops, and `Command.process_one()` does the actual work: it resets stale `PRINTING` jobs to `FAILED`, then uses `KitchenPrintJob.objects.select_for_update(skip_locked=True)` to claim one queued job safely. It marks the job `PRINTING`, sends the payload, and marks it `PRINTED` or `FAILED`.
- The file already includes retry logic with exponential backoff, a `MAX_ATTEMPTS` cap, and a `next_attempt_at` schedule.

### Device model
- `RestaurantDevice` in `restaurant/models.py` stores device identity and network settings: `device_type`, `name`, `ip_address`, `printer_port`, `is_active`, and branch scoping.
- The model includes unique constraints for branch IPs and names but does not currently include `print_method`, `paper_width`, `print_mode`, `code_page`, `cut_supported`, or `cash_drawer_connected`.

### Kitchen print job model
- `KitchenPrintJob` in `restaurant/models.py` stores `ticket`, `printer`, `status`, `attempts`, `next_attempt_at`, `last_error`, `created_at`, `printed_at`, and `updated_at`.
- The model enforces one job per `(ticket, printer)` and indexes by `(status, next_attempt_at)` for polling.
- This is already the queue / retry model that the network printer worker operates on.

### Document print model
- `RestaurantDocumentPrint` in `restaurant/models.py` stores `order`, `document_type`, `printed_by`, `printed_at`, and `is_reprint` for guest checks and invoices.
- It enforces “one initial print per order+document type” and reprints are represented with `is_reprint=True`.
- `RestaurantPaymentReceiptPrint` in `restaurant/models.py` follows the same initial-vs-reprint pattern for payment receipts.

## 3) How kitchen tickets are routed and how failures are handled today

### Routing
- `RestaurantOrderService.send_to_kitchen()` in `restaurant/services.py` creates a `KitchenTicket`, then `KitchenTicketItem` rows, then `KitchenTicketPrinterRoute` entries for each route.
- It fetches `ticket_item.order_item.menu_item.kitchen_printers.all()`, filters for the active kitchen-printer device type, and creates one route per printer; then it creates one `KitchenPrintJob` per printer in the same ticket.
- `KitchenTicketItem.printer_routes` and `KitchenTicketPrinterRoute` in `restaurant/models.py` are the actual route table and the `printer_routes__printer` filter is used when emitting a kitchen ticket payload.

### Failure handling
- `render_kitchen_ticket()` and `send_kitchen_ticket_to_printer()` fail with `ValueError` for bad device settings and `OSError` for network failures; `run_kitchen_printer_worker.py` catches `(OSError, ValueError, UnicodeError)`.
- On failure, the worker sets `status=FAILED`, stores `last_error`, and schedules `next_attempt_at` with `delay = min(300, 5 * (2 ** (job.attempts - 1)))`.
- Stale `PRINTING` jobs are automatically reset to `FAILED` if they appear to have been left behind by an interrupted worker, in `Command.process_one()`.
- Retries are user-triggered only for kitchen jobs through `retry_kitchen_print_job()` in `restaurant/views.py` and the `Retry print` button in `templates/restaurant/order_detail.html`.

## 4) Existing assumptions already encoded in the code

- Paper width and layout: the browser templates assume 80 mm thermal paper via `@page { size: 80mm auto; }` and `width: 74mm` in `templates/restaurant/document_print.html`, `templates/restaurant/kitchen_printer_print.html`, and `templates/restaurant/payment_receipt.html`.
- Encoding: `restaurant/printer.py` serializes ticket content with `"\n".join(lines).encode("utf-8")`, which means UTF-8 is accepted by default, but there is no per-printer code-page selection or text fallback strategy.
- Arabic handling: there is no shaping or bidirectional output layer in the network path. `render_kitchen_ticket()` writes plain strings and does not run a right-to-left or shaping step. No Arabic font or shaping library is configured in the project; `requirements.txt` includes `Pillow` but no Arabic-specific printer package.
- Cash drawer: no `cash_drawer_connected` or drawer-pulse field exists in `RestaurantDevice` in `restaurant/models.py`; there is no current cash-drawer support in the device model.
- Browser print fallback stays active: all browser templates auto-trigger `window.print()`, and the app still relies on that path for non-kitchen documents.

## 5) Concrete design that fits existing models

### Reuse
- Reuse `RestaurantDevice` as the per-printer configuration object; it already has the branch scoping, IP, port, and device type needed for network printing.
- Reuse `KitchenTicket`, `KitchenTicketItem`, `KitchenTicketPrinterRoute`, and `KitchenPrintJob` as the queueing and retry primitives for all kitchen and kitchen-like jobs.
- Reuse `RestaurantDocumentPrint` and `RestaurantPaymentReceiptPrint` as the audit trail for initial-print/reprint status; a future `is_reprint` / `printed_by` pattern already exists.
- Reuse `restaurant/printer.py` as the network sender boundary and keep a single worker process per printer or a serialized queue.

### Add
- Extend `RestaurantDevice` with the network-print settings the spec expects: `print_method` (`network` vs `browser`), `paper_width_mm`, `print_mode` (`image` vs `text`), `code_page`, `cut_supported`, `cash_drawer_connected`, `enabled`, and printable width in dots.
- Keep a “one queue, one worker, serialized per printer” model by reusing the `KitchenPrintJob` status model and adding printer-specific job ordering if needed for documents beyond kitchen tickets.
- Add a document-layer `print job` abstraction only if the project decides to treat guest checks/payment receipts as a generic queue, but the current model already gives a strong pattern for reprints and retry states.
- Add a network printer validation layer to ensure only private LAN addresses are allowed, with sane timeout handling and backoff.

### Leave alone
- Do not replace the browser templates immediately; keep them as a fallback and manual path until network printing is accepted.
- Do not duplicate the layout logic across each document type; instead, create a single structured view model and render it into both text and raster outputs.
- Do not change the order-payment or order-return business logic beyond adding printer-side side effects; the current service layer is a sensible integration point.

## 6) Migrations and new dependencies to plan later

This is a design list only; no migrations or dependencies are added in P0.

### Migrations likely needed later
- A migration on `RestaurantDevice` to add printer configuration fields (`print_method`, `paper_width_mm`, `print_mode`, `code_page`, `printable_width_dots`, `cut_supported`, `cash_drawer_connected`, `enabled` if the model is split from the current `is_active` semantics).
- A migration to extend `KitchenPrintJob` if the project needs document-type-agnostic reprint metadata (`reprint_of_id`, print-source marker, or printer-source metadata) beyond the existing kitchen-job model.
- A migration for stronger audit metadata if payment/guest-check reprints need a centralized log table aligned with `RestaurantDocumentPrint` and `RestaurantPaymentReceiptPrint`.

### Dependencies likely needed later
- `Pillow`: already present in `requirements.txt` and useful for image rendering; needed for Arabic-capable raster output.
- Arabic shaping / bidi support (`arabic-reshaper` and/or `python-bidi` or a bundled equivalent) for right-to-left order and glyph shaping when rendering receipts as images.
- A bundled Arabic font in the container image (for example Amiri or Noto Naskh Arabic) for reliable rendering.
- An ESC/POS library or internal encoder for text output, if the project chooses to expose text mode alongside image mode.
- No dependency is required for the current read-only audit, but these are the likely additions for Phase P2 and beyond.

## 7) Test plan using a fake TCP printer

The project already has a strong testing pattern in `restaurant/tests.py` for the current kitchen worker:
- `test_printer_worker_sends_ticket_and_marks_job_printed()` patches `restaurant.printer.socket.create_connection` and asserts that the payload contains the expected text and the final cutter bytes.
- `test_printer_worker_records_connection_errors_for_retry()` asserts the failure path, `last_error`, retry timing, and `attempts` count.

A future Phase P1/P2 test plan can extend this model using a local TCP listener that records bytes:
1. Start a `socketserver.TCPServer` or `socket.socket` listener on a free local port.
2. Have the worker connect to that fake printer and send ESC/POS data.
3. Assert on the captured bytes for: initialization, content, and cut command (`b"\x1d\x56\x01"` or equivalent raster command).
4. Simulate `connection refused` using a closed port and assert `job.status == FAILED`, `last_error` contains the exception, and `next_attempt_at` is in the future.
5. Simulate a timeout and confirm the same failed state and retry schedule.
6. Create two jobs for the same printer and assert they are not sent concurrently by checking the worker lock / `select_for_update(skip_locked=True)` behavior.
7. Simulate a worker restart between claim and completion, and assert queued jobs are not lost or duplicated.
8. Validate private-address enforcement by constructing devices with `10.x`, `172.16.x`, `192.168.x`, and invalid public IPs, then checking the exception path.
9. For image rendering, feed a sample Arabic/English/mixed receipt into the raster renderer and assert a non-empty payload and stable dimensions.

## 8) Risks and open questions

- The current print system is intentionally browser-driven for most document types, which means the project has to migrate one document type at a time to avoid operational regressions.
- The existing network code validates only that the IP is private and that the device type is a kitchen printer; it does not validate the printer’s actual readiness or response quality beyond a socket send.
- The current implementation prints UTF-8 text to thermal printers without a printer-specific code page or Arabic shaping. That may work for English menu text but is a risk for Arabic receipts.
- The actual restaurant printer model and paper width still need verification from the real deployment. The spec notes Xprinter 80 mm Ethernet printers as likely in `docs/specs/network-printing-spec.md`, but the code currently assumes 80 mm via the templates in `templates/restaurant/document_print.html` and `templates/restaurant/payment_receipt.html`, not a runtime setting.
- There is no durable cash-drawer configuration in `RestaurantDevice`, so the project must decide whether a cash-drawer feature belongs to the device model or a separate capability table.
- There are no migration references in the current code for print mode or printer capabilities; the next phase will need a design decision on how to represent those fields without breaking existing branch data.

## Acceptance checklist
- [x] The audit file exists at `docs/audits/printing-audit-P0.md`.
- [x] Every substantive statement has a file reference or code path reference.
- [x] No application code file was changed during this read-only audit.
