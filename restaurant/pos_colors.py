import re


FAMILY_COLOR_PALETTE = (
    "#0F766E",
    "#2563EB",
    "#C2410C",
    "#7C3AED",
    "#BE185D",
    "#047857",
    "#A16207",
    "#0E7490",
)

_MAJOR_CATEGORY_COLORS = {
    "all": "#1D4ED8",
    "all items": "#1D4ED8",
    "food": "#C2410C",
    "foods": "#C2410C",
    "beverage": "#0E7490",
    "beverages": "#0E7490",
    "drink": "#0E7490",
    "drinks": "#0E7490",
}
_HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
_CONTRAST_THRESHOLD = 4.5


def _rgb(color):
    if not isinstance(color, str) or not _HEX_COLOR.fullmatch(color):
        return None
    return tuple(
        int(color[index:index + 2], 16) / 255
        for index in (1, 3, 5)
    )


def _luminance(rgb):
    linear = tuple(
        channel / 12.92
        if channel <= 0.04045
        else ((channel + 0.055) / 1.055) ** 2.4
        for channel in rgb
    )
    return sum(
        weight * channel
        for weight, channel in zip((0.2126, 0.7152, 0.0722), linear)
    )


def contrast_ratio(first, second):
    first_rgb = _rgb(first)
    second_rgb = _rgb(second)
    if first_rgb is None or second_rgb is None:
        return 0
    first_luminance = _luminance(first_rgb)
    second_luminance = _luminance(second_rgb)
    lighter, darker = sorted(
        (first_luminance, second_luminance),
        reverse=True,
    )
    return (lighter + 0.05) / (darker + 0.05)


def mix_hex_color(color, other, weight):
    color_rgb = _rgb(color)
    other_rgb = _rgb(other)
    if color_rgb is None or other_rgb is None or not 0 <= weight <= 1:
        raise ValueError("Colors must be six-digit hex values and weight between 0 and 1.")
    channels = (
        round((first * weight + second * (1 - weight)) * 255)
        for first, second in zip(color_rgb, other_rgb)
    )
    return "#" + "".join(f"{channel:02X}" for channel in channels)


def readable_foreground(color):
    if _rgb(color) is None:
        return None
    foregrounds = (
        ("black", "#000000"),
        ("white", "#FFFFFF"),
    )
    name, foreground = max(
        foregrounds,
        key=lambda candidate: contrast_ratio(color, candidate[1]),
    )
    return (
        name
        if contrast_ratio(color, foreground) >= _CONTRAST_THRESHOLD
        else None
    )


def major_category_color(name):
    normalized_name = " ".join(str(name).strip().casefold().split())
    return _MAJOR_CATEGORY_COLORS.get(normalized_name)


def assign_pos_item_colors(menu_items, combos):
    family_colors = {}
    entries = [
        (
            item,
            str(item.category.major_category_id or "other"),
            str(item.category_id),
            item.category.major_category.name
            if item.category.major_category_id
            else "Other",
        )
        for item in menu_items
    ]
    entries.extend(
        (combo, "combos", "combos", "Combos")
        for combo in combos
    )

    for item, major_id, family_id, major_name in entries:
        family_key = (major_id, family_id)
        if family_key not in family_colors:
            color_index = len(family_colors) % len(FAMILY_COLOR_PALETTE)
            family_colors[family_key] = (
                color_index,
                FAMILY_COLOR_PALETTE[color_index],
            )
        color_index, family_color = family_colors[family_key]
        major_color = major_category_color(major_name)
        item.pos_family_color_index = color_index
        item.pos_family_color = family_color
        item.pos_family_foreground = readable_foreground(family_color)
        item.pos_major_color = major_color
        item.pos_major_foreground = readable_foreground(major_color)
