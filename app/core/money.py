"""Разбор сумм выписок и расчёт в копейках."""
import re
from decimal import Decimal, ROUND_HALF_UP


_LEGACY_AMOUNT = re.compile(r"(\d+)-(\d{2})")
_AMOUNT = re.compile(r"[+-]?(?:\d+(?:[.,]\d+)?|[.,]\d+)")
_GROUPED = re.compile(r"[+-]?\d{1,3}(?P<separator>[,.])\d{3}(?:(?P=separator)\d{3})*")


def amount(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        parsed = Decimal(str(value))
        return parsed if parsed.is_finite() else None
    if not isinstance(value, str):
        return None

    text = "".join(value.split()).replace("−", "-")
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    legacy = _LEGACY_AMOUNT.fullmatch(text)
    if legacy:
        text = ".".join(legacy.groups())
    if "," in text and "." in text:
        decimal_separator = "," if text.rfind(",") > text.rfind(".") else "."
        integer, fraction = text.rsplit(decimal_separator, 1)
        grouping = _GROUPED.fullmatch(integer)
        if grouping is None or not fraction.isdigit():
            return None
        text = integer.replace(grouping["separator"], "") + "." + fraction
    if _AMOUNT.fullmatch(text):
        return Decimal(text.replace(",", "."))
    return None


def cents(value):
    return int(Decimal(str(value)).scaleb(2).to_integral_value(rounding=ROUND_HALF_UP))


def money_sum(values):
    return sum(cents(value) for value in values) / 100
