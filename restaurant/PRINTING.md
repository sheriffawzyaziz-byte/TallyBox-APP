# Kitchen network printing

The Restaurant compose stack runs `run_kitchen_printer_worker` as a separate
service. When new order items are routed to kitchen printers, the application
creates one durable print job per ticket and printer. The worker sends the
ticket to the configured private IPv4 address and TCP port.

Kitchen printers must accept raw ESC/POS over TCP (commonly port `9100`).
Register the printer under **Manage → Devices**, set its IP address and port,
and assign it to menu items. Orders with no printer assignment are not sent
to a printer; the order page displays that no printer is configured.

Jobs are retried automatically with increasing delays, up to five attempts.
Failed jobs and the last error appear on the order page, where an authorized
order manager can queue another attempt. The order page also retains a manual
browser-print fallback.

The worker only connects to RFC1918 private IPv4 addresses. Printers must be
reachable from the Restaurant Docker network. This implementation uses ESC/POS
initialization, text, and paper-cut commands and transmits text as UTF-8.
Verify that each printer supports raw ESC/POS TCP and UTF-8 text; vendor-specific
code pages or Arabic raster printing require a model-specific profile. A socket
write confirms network delivery, not that paper physically emerged, so check
the printer status for critical tickets.
