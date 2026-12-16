# Standard Library
import fractions
from datetime import timedelta
from functools import lru_cache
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


@lru_cache
def get_raw_html(url: str) -> str:
    with requests.get(url, timeout=(5, 15), stream=True) as r:
        r.raise_for_status()
        body = b""
        for chunk in r.iter_content(64 * 1024):
            body += chunk
            if len(body) > MAX_PAGE_BYTES:
                raise ValueError("Page is too large to import")
        return body.decode(r.encoding or r.apparent_encoding or "utf-8", errors="replace")
