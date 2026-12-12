import re

from django.core.exceptions import ValidationError


_ENGLISH_ARABIC_TEXT = re.compile(
    r"\A[A-Za-z0-9"
    r"\u0621-\u063A\u0641-\u064A"
    r"\u0660-\u0669\u066E-\u066F"
    r"\u0671-\u06D3\u06D5\u06E5-\u06E6\u06EE-\u06EF"
    r"\u06FA-\u06FC\u06FF\u0750-\u077F\u08A0-\u08C9"
    r"\u064B-\u065F\u0670\u06D6-\u06ED\u08D3-\u08FF"
    r"\s.,!?;:'\"()\[\]{}/\\&@#%+\-_]*\Z"
)


def validate_english_arabic_text(value):
    if value and not _ENGLISH_ARABIC_TEXT.fullmatch(value):
        raise ValidationError(
            "Use English or Arabic letters, numbers, spaces, and common punctuation only.",
            code="unsupported_text_characters",
        )
