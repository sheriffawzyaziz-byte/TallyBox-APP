import ipaddress
import socket

from django.utils import timezone

from .models import RestaurantDevice


_PRIVATE_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)


def _safe_text(value):
    return "".join(
        character
        for character in str(value)
        if character in "\n\t" or ord(character) >= 32
    )


def render_kitchen_ticket(ticket, printer, ticket_items):
    lines = [
        "\x1b@",
        "\x1ba\x01",
        "\x1bE\x01",
        "VOID TICKET" if ticket.is_void_ticket else "KITCHEN ORDER",
        "\x1bE\x00",
        "\x1ba\x00",
        f"Ticket: {ticket.ticket_number}",
        f"Order: {ticket.order.order_number}",
        f"Time: {timezone.localtime(ticket.created_at):%d %b %Y %H:%M}",
    ]
    if ticket.is_void_ticket and ticket.void_reason:
        lines.append(f"Reason: {_safe_text(ticket.void_reason)}")
    if ticket.order.table_section_name_snapshot:
        lines.append(
            f"Section: {_safe_text(ticket.order.table_section_name_snapshot)}"
        )
    if ticket.order.table_name_snapshot:
        lines.append(f"Table: {_safe_text(ticket.order.table_name_snapshot)}")
    lines.append("-" * 32)
    for ticket_item in ticket_items:
        item = ticket_item.order_item
        lines.append(f"{ticket_item.quantity:g} x {_safe_text(item.item_name)}")
        for modifier in item.selected_modifiers.all():
            lines.append(f"  + {_safe_text(modifier.option_name)}")
        if item.notes.strip():
            lines.append(f"  Note: {_safe_text(item.notes.strip())}")
        lines.append("")
    lines.extend(["-" * 32, f"Printer: {_safe_text(printer.name)}", "", ""])
    return "\n".join(lines).encode("utf-8") + b"\x1d\x56\x01"


def send_kitchen_ticket_to_printer(ticket, printer, timeout=5):
    address = ipaddress.ip_address(printer.ip_address)
    if address.version != 4 or not any(
        address in network for network in _PRIVATE_NETWORKS
    ):
        raise ValueError("Kitchen printers must use an RFC1918 private IPv4 address.")
    if printer.device_type != RestaurantDevice.DeviceType.KITCHEN_PRINTER:
        raise ValueError("Print jobs can only be sent to kitchen printers.")
    if not printer.is_active:
        raise ValueError("The configured kitchen printer is inactive.")
    ticket_items = (
        ticket.items.filter(printer_routes__printer=printer)
        .select_related("order_item")
        .prefetch_related("order_item__selected_modifiers")
        .distinct()
    )
    payload = render_kitchen_ticket(ticket, printer, ticket_items)
    with socket.create_connection(
        (str(address), printer.printer_port),
        timeout=timeout,
    ) as connection:
        connection.sendall(payload)
