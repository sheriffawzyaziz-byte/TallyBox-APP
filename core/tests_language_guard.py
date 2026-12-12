import json
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase


ARABIC_UI_CHARACTERS = re.compile(
    "[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff"
    "\u0660-\u0669\u06f0-\u06f9]"
)
UI_LANGUAGE_ALLOWLIST = settings.BASE_DIR / "tests" / "ui_language_allowlist.json"
APPLICATION_PACKAGES = (
    "accounts",
    "core",
    "finance",
    "inventory",
    "parties",
    "products",
    "purchases",
    "restaurant",
    "sales",
    "tenancy",
)


def _ui_source_files():
    base_dir = Path(settings.BASE_DIR)
    paths = list((base_dir / "templates").rglob("*.html"))
    paths.extend((base_dir / "static" / "js").rglob("*.js"))
    for package in APPLICATION_PACKAGES:
        for path in (base_dir / package).rglob("*.py"):
            relative_parts = path.relative_to(base_dir / package).parts
            if (
                path.name.startswith("test")
                or "migrations" in relative_parts
                or "fixtures" in relative_parts
                or "demo_data" in relative_parts
            ):
                continue
            paths.append(path)
    return paths


class EnglishOnlyUiGuardTests(SimpleTestCase):
    def test_ui_source_has_no_arabic_characters_or_digits(self):
        allowlist = json.loads(UI_LANGUAGE_ALLOWLIST.read_text())
        findings = []
        for path in _ui_source_files():
            relative_path = path.relative_to(settings.BASE_DIR)
            for line_number, line in enumerate(
                path.read_text().splitlines(),
                start=1,
            ):
                line = line.removeprefix("\ufeff")
                if ARABIC_UI_CHARACTERS.search(line):
                    finding = f"{relative_path}:{line_number}"
                    if finding not in allowlist:
                        findings.append(finding)

        self.assertEqual(findings, [])
