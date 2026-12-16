# Standard Library
import fractions
import re
from datetime import timedelta
from unicodedata import normalize

# Third Party
import requests


def un_unicode(string: str) -> str:
    out = ""
    for char in string:
        normalized = normalize("NFKC", char).replace("⁄", "/")

        if normalized != char:
            normalized = str(float(fractions.Fraction(normalized)))[1:]
        out += normalized

    return out


def get_isosplit(s, split):
    if split in s:
        n, s = s.split(split)
    else:
        n = 0
    return n, s


def parse_isoduration(s: str) -> timedelta:
    try:
        s = s.split("P")[-1]
    except IndexError, AttributeError:
        return timedelta()

    days, s = get_isosplit(s, "D")
    _, s = get_isosplit(s, "T")
    hours, s = get_isosplit(s, "H")
    minutes, s = get_isosplit(s, "M")
    seconds, s = get_isosplit(s, "S")

    return timedelta(days=int(days), hours=int(hours), minutes=int(minutes), seconds=int(seconds))


MAX_PAGE_BYTES = 5 * 1024 * 1024


def get_raw_html(url: str) -> str:
    with requests.get(url, timeout=(5, 15), stream=True) as r:
        r.raise_for_status()
        body = b""
        for chunk in r.iter_content(64 * 1024):
            body += chunk
            if len(body) > MAX_PAGE_BYTES:
                raise ValueError("Page is too large to import")
        return body.decode(r.encoding or r.apparent_encoding or "utf-8", errors="replace")


COUNTED_RE = re.compile(r"^([\d\.\/]+)\s+(\S.*)$")
INGREDIENT_RE = re.compile(r"^(([\d\.\/]+)\s*([\w,\.]+))\s+(.+)$")


def parse_ingredient(text: str):
    """Turn "2 tbsp soy sauce" into name, quantity and unit. Anything without a known unit counts as "of"."""
    # Locals
    from ..models import Unit
    from ..services import DEFAULT_UNIT, IngredientData

    norm = un_unicode(text).strip()
    matches = INGREDIENT_RE.match(norm)
    if not matches:
        if counted := COUNTED_RE.match(norm):  # "2 eggs"
            return IngredientData(name=counted[2], quantity=float(fractions.Fraction(counted[1])), unit=DEFAULT_UNIT)
        return IngredientData(name=norm, quantity=1, unit=DEFAULT_UNIT)
    quantity = float(fractions.Fraction(matches[2]))
    if Unit.is_unit(matches[3]):
        return IngredientData(name=matches[4], quantity=quantity, unit=matches[3])
    return IngredientData(name=f"{matches[3]} {matches[4]}", quantity=quantity, unit=DEFAULT_UNIT)


def import_recipes_from_url(owner, url: str) -> int:
    """Fetch the page once and save every recipe on it, trying each format in turn. Returns how many were found."""
    # Locals
    from . import SchemaOrg, YoastSchemaGraph

    raw_html = get_raw_html(url)
    for extractor_class in (SchemaOrg, YoastSchemaGraph):
        if found := extractor_class(owner).parse(raw_html, url):
            return found
    return 0
