"""Shared value parsing and evidence references for document checks."""

import re
from decimal import Decimal, InvalidOperation

from .extract import ref

MONTHS = [
    "январ",
    "феврал",
    "март",
    "апрел",
    "ма",
    "июн",
    "июл",
    "август",
    "сентябр",
    "октябр",
    "ноябр",
    "декабр",
]
MONTH = r"(?:январ[ьяе]|феврал[ьяе]|март[ае]?|апрел[ьяе]|ма[йяе]|июн[ьяе]|июл[ьяе]|август[ае]?|сентябр[ьяе]|октябр[ьяе]|ноябр[ьяе]|декабр[ьяе])"
NUMBER = r"\d[\d \u00a0]*(?:[.,]\d{1,2})?"
INVOICE = r"(?:с[\\/]ф|сч[её]т[ -]фактур[а-я]*)\s*№\s*([\w/-]+)"
CENT = Decimal(".01")


def decimal(value):
    s = re.sub(r"\s|₽|руб\.?", "", value, flags=re.I).replace(",", ".")
    if re.fullmatch(r"\d+-\d{2}", s):
        s = s.replace("-", ".")
    if not re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def rub(v):
    return f"{v:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def month(s):
    return next(i for i, v in enumerate(MONTHS, 1) if s.lower().startswith(v))


def cre(doc, n, row, i):
    return ref(doc, n, row["values"][i], row["cells"][i] or row["box"])


def rowref(doc, n, row):
    return ref(doc, n, " · ".join(v for v in row["values"] if v), row["box"])
