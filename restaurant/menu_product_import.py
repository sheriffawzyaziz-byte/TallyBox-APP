from decimal import Decimal, InvalidOperation
from io import BytesIO
from zipfile import BadZipFile

from core.validators import validate_english_arabic_text
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.functions import Lower
from django.http import HttpResponse
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from xml.etree.ElementTree import ParseError

from products.models import Category, Product

from .models import MenuModifierGroup
from .services import RestaurantOrderService, RestaurantServiceError


HEADERS = (
    "Product code (optional)",
    "Product name",
    "Family category",
    "Selling price",
    "Track inventory (Yes/No)",
    "Available (Yes/No)",
    "Display order",
    "Modifier groups (optional, separate with |)",
)
TRACKING_HEADER = "Track inventory (Yes/No)"
MAX_FILE_SIZE = 5 * 1024 * 1024
MAX_DATA_ROWS = 1000


class MenuProductImportError(Exception):
    def __init__(self, errors):
        self.errors = errors
        super().__init__("The workbook contains errors.")


def build_menu_products_template(company, *, inventory_enabled=True):
    headers = (
        HEADERS
        if inventory_enabled
        else tuple(header for header in HEADERS if header != TRACKING_HEADER)
    )
    workbook = Workbook()
    products_sheet = workbook.active
    products_sheet.title = "Products"
    products_sheet.append(headers)
    products_sheet.freeze_panes = "A2"
    products_sheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}1"

    instructions = workbook.create_sheet("Instructions")
    instructions.append(["Menu product import template"])
    instructions.append(["Fill one product per row in the Products sheet."])
    instructions.append(["Product name, Family category, and Selling price are required."])
    instructions.append(["Use the full category shown in the Family Categories sheet."])
    instructions.append(["Leave Product code blank to generate it automatically."])
    if inventory_enabled:
        instructions.append([
            "Track inventory must be No; add recipe ingredients before enabling it. "
            "Available accepts Yes or No and defaults to Yes."
        ])
    else:
        instructions.append([
            "Inventory tracking is disabled; imported menu products will not track stock. "
            "Available accepts Yes or No and defaults to Yes."
        ])
    instructions.append([
        "Modifier groups must already exist in Modifier Groups; separate multiple exact group names with |."
    ])
    instructions.append(["Leave Modifier groups blank when the product has no modifiers."])
    instructions.append([f"Maximum {MAX_DATA_ROWS} products per workbook."])

    families = workbook.create_sheet("Family Categories")
    families.append(["Category value", "Major category", "Family category"])
    categories = list(
        Category.objects.filter(
            company=company,
            is_active=True,
            major_category__company=company,
            major_category__is_active=True,
        )
        .select_related("major_category")
        .order_by("major_category__name", "name_ar")
    )
    for category in categories:
        families.append([
            f"{category.major_category.name} / {category.name_ar}",
            category.major_category.name,
            category.name_ar,
        ])

    modifiers = workbook.create_sheet("Modifier Groups")
    modifiers.append([
        "Group name",
        "Minimum selections",
        "Maximum selections",
        "Option name",
        "Price adjustment",
    ])
    groups = list(
        MenuModifierGroup.objects.filter(
            company=company,
            is_active=True,
        )
        .prefetch_related("options")
        .order_by("name")
    )
    for group in groups:
        options = list(
            group.options.filter(is_active=True).order_by("name")
        )
        if options:
            for option in options:
                modifiers.append([
                    group.name,
                    group.minimum_selections,
                    group.maximum_selections,
                    option.name,
                    option.price_delta,
                ])
        else:
            modifiers.append([
                group.name,
                group.minimum_selections,
                group.maximum_selections,
                "",
                "",
            ])

    if categories:
        workbook.defined_names.add(DefinedName(
            "FamilyCategoryNames",
            attr_text=f"'Family Categories'!$A$2:$A${len(categories) + 1}",
        ))
        category_validation = DataValidation(
            type="list",
            formula1="=FamilyCategoryNames",
            allow_blank=False,
        )
        products_sheet.add_data_validation(category_validation)
        category_validation.add(f"C2:C{MAX_DATA_ROWS + 1}")

    for sheet in (products_sheet, instructions, families, modifiers):
        for column_cells in sheet.columns:
            width = min(
                max(len(str(cell.value or "")) for cell in column_cells) + 2,
                48,
            )
            sheet.column_dimensions[get_column_letter(column_cells[0].column)].width = width

    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(
        output.getvalue(),
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        ),
    )
    response["Content-Disposition"] = (
        'attachment; filename="restaurant-menu-products-template.xlsx"'
    )
    return response


def _read_yes_no(value, default, row_number, field_name, errors):
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().casefold()
        if normalized in {"yes", "y", "true", "1"}:
            return True
        if normalized in {"no", "n", "false", "0"}:
            return False
    errors.append(f"Row {row_number}: {field_name} must be Yes or No.")
    return default


def _category_lookup(company):
    categories = list(
        Category.objects.filter(
            company=company,
            is_active=True,
            major_category__company=company,
            major_category__is_active=True,
        ).select_related("major_category")
    )
    lookup = {}
    family_counts = {}
    for category in categories:
        full_name = f"{category.major_category.name} / {category.name_ar}"
        lookup[full_name.strip().casefold()] = category
        family_key = category.name_ar.strip().casefold()
        family_counts[family_key] = family_counts.get(family_key, 0) + 1
    for category in categories:
        family_key = category.name_ar.strip().casefold()
        if family_counts[family_key] == 1:
            lookup[family_key] = category
    return lookup


def _modifier_group_lookup(company):
    return {
        group.name.strip().casefold(): group
        for group in MenuModifierGroup.objects.filter(
            company=company,
            is_active=True,
        )
    }


def _parse_workbook(company, uploaded_file, *, inventory_enabled=True):
    errors = []
    expected_headers = (
        HEADERS
        if inventory_enabled
        else tuple(header for header in HEADERS if header != TRACKING_HEADER)
    )
    try:
        workbook = load_workbook(uploaded_file, read_only=True, data_only=False)
    except (BadZipFile, InvalidFileException, OSError, ValueError) as error:
        raise MenuProductImportError(
            ["The uploaded file is not a valid .xlsx workbook."]
        ) from error

    try:
        if "Products" not in workbook.sheetnames:
            raise MenuProductImportError(
                ['The workbook must contain a sheet named "Products".']
            )
        sheet = workbook["Products"]
        if sheet.max_row > MAX_DATA_ROWS + 1:
            raise MenuProductImportError([
                f"The workbook exceeds the limit of {MAX_DATA_ROWS} product rows."
            ])
        rows = sheet.iter_rows(
            min_row=1,
            max_row=MAX_DATA_ROWS + 1,
            values_only=True,
        )
        header = next(rows, None)
        if header is None or tuple(
            str(value).strip() if value is not None else "" for value in header
        ) != expected_headers:
            raise MenuProductImportError([
                "The Products sheet headers do not match the downloaded template."
            ])

        category_lookup = _category_lookup(company)
        modifier_group_lookup = _modifier_group_lookup(company)
        parsed = []
        seen_codes = set()
        code_rows = []
        for row_number, row in enumerate(rows, start=2):
            if any(
                value is not None and str(value).strip()
                for value in row[len(expected_headers):]
            ):
                errors.append(
                    f"Row {row_number}: remove data outside the template columns."
                )
            values = tuple(row[:len(expected_headers)])
            if not any(value is not None and str(value).strip() for value in values):
                continue
            values += (None,) * (len(expected_headers) - len(values))
            row_values = dict(zip(expected_headers, values))
            code_value = row_values[HEADERS[0]]
            name_value = row_values[HEADERS[1]]
            category_value = row_values[HEADERS[2]]
            price_value = row_values[HEADERS[3]]
            track_value = row_values.get(TRACKING_HEADER)
            available_value = row_values[HEADERS[5]]
            order_value = row_values[HEADERS[6]]
            modifier_groups_value = row_values[HEADERS[7]]
            row_errors = []

            if any(
                isinstance(value, str) and value.startswith("=")
                for value in values
            ):
                row_errors.append(
                    f"Row {row_number}: formulas are not supported; enter values instead."
                )

            code = str(code_value).strip() if code_value is not None else ""
            if isinstance(code_value, float) and code_value.is_integer():
                code = str(int(code_value))
            if len(code) > 50:
                row_errors.append(f"Row {row_number}: product code must be 50 characters or fewer.")
            if code:
                normalized_code = code.casefold()
                if normalized_code in seen_codes:
                    row_errors.append(f"Row {row_number}: product code '{code}' is duplicated in the workbook.")
                seen_codes.add(normalized_code)
                code_rows.append((row_number, code, normalized_code))

            name = str(name_value).strip() if name_value is not None else ""
            if not name:
                row_errors.append(f"Row {row_number}: product name is required.")
            elif len(name) > 200:
                row_errors.append(f"Row {row_number}: product name must be 200 characters or fewer.")
            else:
                try:
                    validate_english_arabic_text(name)
                except ValidationError as error:
                    row_errors.append(f"Row {row_number}: {error.messages[0]}")

            category_name = (
                str(category_value).strip() if category_value is not None else ""
            )
            category = category_lookup.get(category_name.casefold())
            if not category_name:
                row_errors.append(f"Row {row_number}: family category is required.")
            elif category is None:
                row_errors.append(
                    f"Row {row_number}: family category '{category_name}' is not an active category for this company."
                )

            try:
                price = Decimal(str(price_value))
                if not price.is_finite() or price < 0:
                    raise InvalidOperation
                decimal_places = max(-price.as_tuple().exponent, 0)
                whole_digits = max(price.adjusted() + 1, 0) if price else 0
                if decimal_places > 2 or whole_digits > 16:
                    raise InvalidOperation
            except (InvalidOperation, TypeError, ValueError):
                price = None
                row_errors.append(
                    f"Row {row_number}: selling price must be a non-negative number with up to 2 decimal places."
                )

            tracks_inventory = (
                _read_yes_no(
                    track_value,
                    False,
                    row_number,
                    "Track inventory",
                    row_errors,
                )
                if inventory_enabled
                else False
            )
            if tracks_inventory:
                row_errors.append(
                    f"Row {row_number}: Track inventory requires at least one recipe ingredient."
                )
            is_available = _read_yes_no(
                available_value, True, row_number, "Available", row_errors
            )
            try:
                if order_value in (None, ""):
                    display_order = 0
                else:
                    order_decimal = Decimal(str(order_value))
                    if not order_decimal.is_finite() or order_decimal != order_decimal.to_integral_value():
                        raise ValueError
                    display_order = int(order_decimal)
                if display_order < 0 or display_order > 2147483647:
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                display_order = 0
                row_errors.append(f"Row {row_number}: display order must be a non-negative whole number.")

            modifier_groups = []
            modifier_groups_text = (
                str(modifier_groups_value).strip()
                if modifier_groups_value is not None
                else ""
            )
            if modifier_groups_text:
                group_names = [
                    group_name.strip()
                    for group_name in modifier_groups_text.split("|")
                ]
                seen_group_names = set()
                for group_name in group_names:
                    normalized_group_name = group_name.casefold()
                    if not group_name:
                        row_errors.append(
                            f"Row {row_number}: modifier group names cannot be empty."
                        )
                    elif normalized_group_name in seen_group_names:
                        row_errors.append(
                            f"Row {row_number}: modifier group '{group_name}' is listed more than once."
                        )
                    elif normalized_group_name not in modifier_group_lookup:
                        row_errors.append(
                            f"Row {row_number}: modifier group '{group_name}' is not an active group for this company."
                        )
                    else:
                        modifier_groups.append(
                            modifier_group_lookup[normalized_group_name]
                        )
                        seen_group_names.add(normalized_group_name)

            if row_errors:
                errors.extend(row_errors)
            else:
                parsed.append({
                    "row_number": row_number,
                    "product_code": code,
                    "name": name,
                    "category": category,
                    "selling_price": price,
                    "tracks_inventory": tracks_inventory,
                    "is_available": is_available,
                    "display_order": display_order,
                    "modifier_groups": modifier_groups,
                })
        existing_codes = set(
            Product.objects.filter(company=company)
            .annotate(normalized_code=Lower("product_code"))
            .filter(normalized_code__in=seen_codes)
            .values_list("normalized_code", flat=True)
        )
        for row_number, code, normalized_code in code_rows:
            if normalized_code in existing_codes:
                errors.append(
                    f"Row {row_number}: product code '{code}' is already in use."
                )
    except MenuProductImportError:
        raise
    except (
        BadZipFile,
        InvalidFileException,
        OSError,
        ValueError,
        KeyError,
        EOFError,
        ParseError,
    ) as error:
        raise MenuProductImportError(
            ["The uploaded file is not a valid .xlsx workbook."]
        ) from error
    finally:
        workbook.close()

    if errors:
        raise MenuProductImportError(errors)
    if not parsed:
        raise MenuProductImportError(["The Products sheet does not contain any products to import."])
    return parsed


@transaction.atomic
def import_menu_products(company, uploaded_file, *, inventory_enabled=True):
    if uploaded_file.size > MAX_FILE_SIZE:
        raise MenuProductImportError(["The Excel file must not exceed 5 MB."])
    products = _parse_workbook(
        company,
        uploaded_file,
        inventory_enabled=inventory_enabled,
    )
    created = []
    for item in products:
        row_number = item.pop("row_number")
        try:
            created.append(
                RestaurantOrderService.create_menu_product(company, **item)
            )
        except (RestaurantServiceError, ValidationError, IntegrityError) as error:
            if isinstance(error, IntegrityError):
                detail = (
                    "The product code conflicts with an existing product."
                )
            elif isinstance(error, ValidationError):
                detail = error.messages[0]
            else:
                detail = str(error)
            raise MenuProductImportError([
                f"Row {row_number}: {detail}"
            ]) from error
    return len(created)
