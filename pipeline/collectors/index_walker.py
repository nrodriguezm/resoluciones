"""Daily listing of the gestar site: which resolutions were approved on a date.

The listing is a Domino categorized view rendered as nested tables. Rows come in
document order: a departamento row, a tema row, then the documents under it.
"""
import datetime as dt
import html as html_lib
import re
from dataclasses import dataclass

from pipeline.config import settings
from pipeline.collectors.document_fetcher import FetchError

# Category row: the twistie link says how deep it is (Collapse=3 departamento, Collapse=3.2 tema).
# With ExpandView the alt text is "Ocultar detalles para X"; a collapsed one says "Mostrar".
_CATEGORY_RE = re.compile(
    r'(?:Collapse|Expand)=(?P<pos>\d+(?:\.\d+)*)&[^"]*"[^>]*>\s*<img[^>]*'
    r'alt="(?:Ocultar|Mostrar) detalles para (?P<name>[^"]*)"',
    re.I,
)
_DOC_RE = re.compile(
    r'<a href="[^"]*/(?P<unid>[0-9a-f]{32})\?OpenDocument"[^>]*>(?P<numero>.*?)</a>'
    r'(?P<rest>.*)',
    re.I | re.S,
)
_ROW_SPLIT_RE = re.compile(r"<tr\b", re.I)
_CELL_RE = re.compile(r"<td\b[^>]*>(.*?)</td>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_COUNT_RE = re.compile(r"[?&]Count=(\d+)", re.I)


EMPTY_MARKER = "No se ha hallado"


class IndexTruncated(FetchError):
    """The listing has as many rows as the Count asked for, so some are probably missing."""


@dataclass(frozen=True)
class IndexEntry:
    unid: str                 # 32 hex chars, lowercase
    numero: str               # as listed: '925/26/5110' or '5678/26'
    departamento: str | None  # top-level category
    tema: str | None          # second-level category, None when listed right under the departamento
    resumen: str | None       # one-line summary


def _text(fragment: str) -> str:
    text = html_lib.unescape(_TAG_RE.sub(" ", fragment)).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _walk(html: str):
    """Yield ('category', depth, name) and ('doc', IndexEntry) in page order."""
    departamento = None
    temas: list[str] = []
    for row in _ROW_SPLIT_RE.split(html):
        category = _CATEGORY_RE.search(row)
        if category:
            depth = category["pos"].count(".") + 1
            name = _text(category["name"]) or None
            if depth == 1:
                departamento, temas = name, []
            else:
                # deeper levels than tema have not been seen; if they appear, keep the path
                temas = temas[: depth - 2] + ([name] if name else [])
            yield "category", depth, name
            continue
        doc = _DOC_RE.search(row)
        if doc:
            cells = [_text(cell) for cell in _CELL_RE.findall(doc["rest"])]
            resumen = next((cell for cell in cells if cell), None)
            yield "doc", IndexEntry(
                unid=doc["unid"].lower(),
                numero=_text(doc["numero"]),
                departamento=departamento,
                tema=" / ".join(temas) or None,
                resumen=resumen,
            )


def parse_index(html: str) -> list[IndexEntry]:
    """Every document listed in a daily index page. A day without resolutions gives []."""
    entries: dict[str, IndexEntry] = {}
    for item in _walk(html):
        if item[0] == "doc":
            entries.setdefault(item[1].unid, item[1])
    return list(entries.values())


def count_rows(html: str) -> int:
    """View rows in the page (categories + documents): what Domino's Count limits."""
    return sum(1 for _ in _walk(html))


def index_url(date: dt.date) -> str:
    return settings.INDEX_URL_TEMPLATE.format(
        yyyy=f"{date.year:04d}", mm=f"{date.month:02d}", dd=f"{date.day:02d}"
    )


def fetch_index(client, date: dt.date) -> list[IndexEntry]:
    """Fetch and parse the listing for one date.

    Domino cuts the view at Count rows without saying so (no "next" link), so a page
    that comes back exactly full is reported as truncated instead of trusted.
    """
    url = index_url(date)
    html = client.get(url).decode(settings.SOURCE_ENCODING)
    count = _COUNT_RE.search(url)
    if count and count_rows(html) >= int(count[1]):
        raise IndexTruncated(f"index for {date} filled Count={count[1]}; raise it in settings")
    entries = parse_index(html)
    if not entries and EMPTY_MARKER not in html:
        # Neither documents nor the site's own "nothing found" notice: not a listing page.
        raise FetchError(f"unrecognised index page for {date} ({len(html)} chars)")
    return entries
