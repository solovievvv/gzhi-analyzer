"""Метки строк с объявленным банком оборотом."""
import re


_TURNOVER_LABEL = re.compile(r"^(?:обороты?|итого\s+оборотов?|всего\s+оборотов?)\b")


def is_turnover_label(label: str) -> bool:
    return bool(_TURNOVER_LABEL.match(label)) and "остаток" not in label
