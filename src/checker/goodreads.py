from dataclasses import dataclass
import re
import time
import uuid

import requests
from bs4 import BeautifulSoup

# Goodreads retired its shelf RSS feeds in October 2026. The embeddable shelf
# widget is the remaining public, no-login way to read a shelf.
SHELF_WIDGET = "https://www.goodreads.com/review/custom_widget/{user_id}"
WIDGET_LIMIT = 100  # most books the widget returns; it has no pagination

_WIDGET_CODE = re.compile(r"var widget_code = '((?:[^'\\]|\\.)*)'", re.DOTALL)
_JS_ESCAPE = re.compile(r"\\(.)", re.DOTALL)
_COVER_BOOK_ID = re.compile(r"/books/\d+\w?/(\d+)\.")


@dataclass
class Book:
    title: str
    author: str
    isbn: str
    goodreads_id: str
    goodreads_url: str

    def __str__(self) -> str:
        return f"{self.title} — {self.author}"


def _clean(text: str) -> str:
    text = re.sub(r"\s*\(.*?\)\s*$", "", text)  # strip series info like "(Series, #1)"
    return text.strip()


def _parse_widget(script: str, shelf: str) -> dict[str, Book]:
    """Parse the widget's JavaScript into books keyed by review URL."""
    match = _WIDGET_CODE.search(script)
    if match is None:
        raise ValueError("unexpected response from the Goodreads shelf widget")
    html = _JS_ESCAPE.sub(lambda m: "\n" if m[1] == "n" else m[1], match[1])
    soup = BeautifulSoup(html, "html.parser")

    # Make sure these are the books we asked for, not a cached or default shelf.
    header = soup.select_one("h2 a[href]")
    if header is None or f"shelf={shelf}&" not in header["href"] + "&":
        raise ValueError(f"Goodreads did not return the '{shelf}' shelf")

    books: dict[str, Book] = {}
    for row in soup.select('div[class^="gr_custom_each_container_"]'):
        title_el = row.select_one('div[class^="gr_custom_title_"] a')
        author_el = row.select_one('div[class^="gr_custom_author_"] a')
        if title_el is None or author_el is None:
            continue
        title = _clean(title_el.get_text())
        if not title:
            continue
        url = title_el["href"].split("?")[0]
        cover = row.select_one('div[class^="gr_custom_book_container_"] img[src]')
        book_id = _COVER_BOOK_ID.search(cover["src"]) if cover else None
        books[url] = Book(
            title=title,
            author=author_el.get_text(strip=True),
            isbn="",  # not in the widget; the catalog falls back to title/author search
            goodreads_id=book_id[1] if book_id else "",
            goodreads_url=url,
        )
    return books


def fetch_tbr(user_id: str, shelf: str = "to-read") -> tuple[list[Book], bool]:
    """Return the shelf's books, newest first, and whether the list is complete."""
    session = requests.Session()
    session.headers["User-Agent"] = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )

    def fetch(order: str) -> dict[str, Book]:
        resp = session.get(
            SHELF_WIDGET.format(user_id=user_id),
            params={
                "shelf": shelf,
                "sort": "date_added",
                "order": order,
                "num_books": WIDGET_LIMIT,
                "show_title": 1,
                "show_author": 1,
                "show_cover": 1,
                # Goodreads caches by widget_id and then ignores every other
                # parameter, so each request needs a new one.
                "widget_id": uuid.uuid4().hex,
            },
            timeout=30,
        )
        resp.raise_for_status()
        return _parse_widget(resp.text, shelf)

    newest = fetch("d")
    if len(newest) < WIDGET_LIMIT:
        return list(newest.values()), True

    # Full response: read from the other end too. If the two halves overlap,
    # together they cover the whole shelf.
    time.sleep(1)
    oldest = fetch("a")
    complete = bool(newest.keys() & oldest.keys())
    merged = newest | dict(reversed(oldest.items()))
    return list(merged.values()), complete
