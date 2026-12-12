# Network Printing (Raw TCP 9100) Spec

**Project:** TallyBox (Django) · **Module:** Restaurant Management · **Area:** Printing
**Place this file at:** `docs/specs/network-printing-spec.md` (real restaurant source tree)

> Instructions for the agent: work on ONE phase at a time. Phase P0 is read-only. Do not start a later phase unless asked. No new Python package and no migration may be added without telling me first and waiting for my approval.

---

## 1. Goal

Today documents are printed through the browser (`window.print`). The target is **server-side network printing**: the server sends ESC/POS bytes over TCP (default port 9100) directly to Ethernet thermal printers. Benefits: no print dialogs, no operating-system printer drivers, silent and fast printing, one reliable print queue with retries and reprints, and the same behavior from any cashier device or tablet.

The repository already contains printing pieces (`restaurant/printer.py`, the `run_kitchen_printer_worker` management command, a device model with a printer port, kitchen print jobs, document print records). Phase P0 must establish exactly what exists so the new design reuses it instead of duplicating it.

## 2. Documents to print

Kitchen ticket (per station), void ticket (kitchen), guest check (pre-payment), payment receipt, return receipt. Later: till/shift receipt and end-of-day summary.

## 3. Design principles

1. **Never block the business flow.** Sending an order to the kitchen, taking a payment, or recording a return must succeed even if the printer is offline. Printing is a queued side effect; failures are visible and retryable.
2. **One queue, one worker, serialized per printer.** Jobs are stored in the database with a status (queued, sending, printed, failed), attempts, last error, timestamps and who created them. The worker picks jobs safely (`select_for_update(skip_locked=True)` or equivalent) and never sends two jobs to the same printer at the same time.
3. **Layout defined once, encoded twice.** Build each document as a structured view model (header, lines, totals, footer). Two renderers consume it: a text ESC/POS renderer and an image (raster) renderer. Layout logic is never duplicated per document type.
4. **Arabic correctness first.** Many thermal printers cannot shape or reorder Arabic text. Recommended: render receipts as an **image** (Pillow with an Arabic-capable font bundled in the Docker image, correct shaping and right-to-left ordering) and send it with the ESC/POS raster command. Keep a text mode (with a configurable code page) for English-only or very fast kitchen tickets. Choice is per printer.
5. **Reversible rollout.** Each device has a print method setting (`network` or `browser`). Browser printing stays available as a fallback and as a manual option until the new path is accepted. Switch one document type at a time.
6. **Reprints are controlled.** A reprint creates a new job linked to the original and prints a clear COPY/REPRINT marker. Reprinting payment receipts and guest checks writes an audit log entry (who, when, which document).
7. **Safe destinations.** Printer addresses are validated (private LAN ranges only, configured port, sane timeouts) so the server cannot be used to connect to arbitrary hosts.
8. **Network realities.** Connect timeout about 3 seconds, write timeout about 5 seconds, limited retries with backoff, clear error messages. At-least-once delivery: after an ambiguous failure the retry must be marked as a reprint.

## 4. Device settings (to be confirmed in P0)

Per printer device: IP, port (default 9100), paper width (58 or 80 mm), printable width in dots (for example 384 for 58 mm, 576 for 80 mm, configurable), print mode (`image` or `text`), code page (text mode), cut supported, cash drawer connected, print method (`network` or `browser`), enabled flag. Which kitchen section or document types go to which printer uses the existing printer routing where it exists.

## 5. Phases

### Phase P0: read-only audit (do this first)
Do not change any file except creating `docs/audits/printing-audit-P0.md`.
Report:
1. Every place printing is triggered today (views, templates, JavaScript), per document type, and whether it uses the browser or the network.
2. What `restaurant/printer.py`, the kitchen worker, the device model, the kitchen print job model and the document print model already do, with file and function references.
3. How kitchen tickets are routed to printers and how failures are handled today.
4. Existing assumptions: paper width, encoding, Arabic handling, cash drawer.
5. A concrete design that fits the existing models: what to reuse, what to add (fields, tables), what to leave alone.
6. The list of migrations and new dependencies you would need, with reasons (for example an ESC/POS library, Pillow, Arabic shaping libraries, a font). Do not install or add anything.
7. A test plan using a fake TCP printer (a local socket server that records received bytes).
8. Risks and open questions.
Acceptance: the file exists, every statement has a file reference, and no application file was changed.

### Phase P1: backend foundation (needs my approval after P0)
Device fields, print job model (or reuse), safe destination validation, the TCP sender with timeouts and retries, the worker (serialized per printer, restart-safe), a text ESC/POS builder (initialize, text, feed, cut), a test-page job.
Acceptance: tests with a fake TCP printer prove: bytes received (init, content, cut); connection refused and timeout set the job to failed with an error; retries and backoff work; two jobs for the same printer are never sent concurrently; a worker restart does not lose or duplicate queued jobs; a private-address validation test.

### Phase P2: Arabic image rendering
The document view model, the raster renderer (bundled Arabic font, shaping, right-to-left, 58 and 80 mm widths), conversion to the ESC/POS raster format. Send the raster in bands (for example 128 to 256 rows per command) so printers with small buffers do not overflow or drop data.
Acceptance: tests produce non-empty correctly sized rasters for Arabic, English and mixed text; golden-image comparison for one sample receipt; I verify a real printed sample on the restaurant's printer model.

### Phase P3: document integration, one at a time
Order: kitchen ticket, guest check, payment receipt, return receipt, void ticket. Each one: create the job from the business event, keep the browser path behind the device print method flag, show print status on the order page (queued, printed, failed) with a Reprint action.
Acceptance per document: order flow still succeeds when the printer is unreachable; the job is created exactly once per event; reprint marks COPY and writes an audit entry; existing tests still pass.

### Phase P4: cash drawer, devices page, alerts
Cash drawer pulse (when configured), a Devices page action "Print test page" including an Arabic sample, printer health (last success, last failure) on the dashboard, failed-job alerts.
Acceptance: drawer opens on cash payment only when enabled; failed jobs are visible and retryable from the UI.

### Phase P5: hardening and documentation
Retry tuning, log noise review, an updated `restaurant/PRINTING.md`, and updates to the deployment guides.

## 6. Inputs needed from the restaurant (collect before P2)

**Known so far (from the owner, to be verified on the real device):** the printers are most likely **Xprinter** thermal printers with **80 mm paper**, on Ethernet. Working assumptions until verified: ESC/POS compatible, 576 printable dots (fall back to 512 if a full-width test line is cut off), auto cutter, `GS v 0` raster supported. Arabic code page support varies by Xprinter model and firmware, so image mode is the default for Arabic. Network settings (static IP, DHCP) are done with the vendor tool or the printer's self-test sheet, not by the application.

Still needed:

Printer models (receipt and kitchen), paper width, Ethernet support and IPs, whether Arabic is printed as text or image today, whether a cash drawer is connected to the receipt printer, and a sample of the current printed receipt.

## 7. Out of scope

Payment terminals, fiscal or e-invoice devices, label printers, any change to order totals or business rules.
