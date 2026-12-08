"""Gumtree UK. Reads the normal search results page, newest first."""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlencode, urljoin

from bs4 import BeautifulSoup

from . import Listing, SiteError

BASE = "https://www.gumtree.com"
AD_LINK = re.compile(r"^(?:https?://www\.gumtree\.com)?/p/[^?#]+?/(\d{6,})(?:[/?#]|$)")
PRICE = re.compile(r"£\s?([\d,]+)")
YEAR = re.compile(r"\b(19[89]\d|20[0-3]\d)\b")
CC = re.compile(r"\b(\d{1,2},?\d{3})\s?cc\b", re.I)
LITRES_UNIT = re.compile(r"(?<![\d.])([1-7]\.\d)\s?(?:l\b|ltr|litre|liter|\s?(?:d|i|td|tdi|tdci|crdi|hdi|cdi|sd|dci|v6|v8|turbo|diesel|petrol)\b)", re.I)
LITRES_BARE = re.compile(r"(?<![\d.£,])([1-7]\.\d)(?![\d.%])")
DEBUG_DIR = Path(__file__).resolve().parent.parent / "debug"


def build_url(search: dict, page: int = 1) -> str:
    g = search.get("gumtree", {}) or {}
    params = {
        "search_category": "cars",
        "search_location": g.get("location", "uk"),
        "q": g.get("query", ""),
        "sort": "date",
    }
    if page > 1:
        params["page"] = page
    if g.get("distance"):
        params["distance"] = g["distance"]
    if search.get("max_price"):
        params["max_price"] = search["max_price"]
    if search.get("min_price"):
        params["min_price"] = search["min_price"]
    for key in ("make", "model", "fuel_type", "transmission"):
        if g.get(key):
            params[f"vehicle_{key}"] = str(g[key]).lower()
    return f"{BASE}/search?{urlencode(params)}"


def engine_size(title: str, text: str) -> float | None:
    """Best guess at engine size in litres from the ad, e.g. '2,993cc' or '3.0d' -> 3.0."""
    m = CC.search(text) or CC.search(title)
    if m:
        cc = int(m.group(1).replace(",", ""))
        if 600 <= cc <= 8000:
            return round(cc / 1000, 1)
    for rx in (LITRES_UNIT, LITRES_BARE):
        m = rx.search(title) or (rx is LITRES_UNIT and rx.search(text))
        if m:
            return float(m.group(1))
    return None


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _card_for(a):
    """Walk up from an ad link to the element holding the whole result tile."""
    node = a
    for _ in range(8):
        parent = node.parent
        if parent is None:
            break
        node = parent
        dq = node.get("data-q", "") if hasattr(node, "get") else ""
        if node.name in ("article", "li") or "search-result" in dq or "listing" in dq:
            return node
    return a.parent or a


def parse(html: str) -> list[Listing]:
    soup = BeautifulSoup(html, "html.parser")
    found: dict[str, Listing] = {}

    for a in soup.find_all("a", href=True):
        m = AD_LINK.match(a["href"])
        if not m:
            continue
        ad_id = m.group(1)
        if ad_id in found:
            continue
        card = _card_for(a)
        title_el = card.select_one('[data-q="tile-title"], [data-q*="title"], h2, h3')
        title = _clean(title_el.get_text(" ") if title_el else a.get("title") or a.get_text(" "))
        card_text = _clean(card.get_text(" "))
        if not title:
            title = card_text[:80]
        price_el = card.select_one('[data-q="tile-price"], [data-q*="price"]')
        pm = PRICE.search(price_el.get_text(" ") if price_el else card_text)
        loc_el = card.select_one('[data-q="tile-location"], [data-q*="location"]')
        ym = YEAR.search(card_text)
        img = card.find("img")
        image = None
        if img:
            image = img.get("src") or img.get("data-src")
            if image and not image.startswith("http"):
                image = None
        details = []
        if ym:
            details.append(ym.group(1))
        if loc_el:
            details.append(_clean(loc_el.get_text(" ")))
        found[ad_id] = Listing(
            site="Gumtree",
            id=ad_id,
            title=title,
            url=urljoin(BASE, a["href"].split("?")[0]),
            price=int(pm.group(1).replace(",", "")) if pm else None,
            details=details,
            text=card_text,
            image=image,
            year=int(ym.group(1)) if ym else None,
            engine=engine_size(title, card_text),
        )
    return list(found.values())


class Gumtree:
    name = "gumtree"

    def __init__(self, session):
        self.s = session

    def search(self, search: dict, page: int = 1) -> list[Listing]:
        url = build_url(search, page)
        r = self.s.get(url, timeout=30, headers={"referer": BASE + "/"})
        if r.status_code != 200:
            raise SiteError(f"Gumtree returned HTTP {r.status_code}")
        listings = parse(r.text)
        if not listings and page == 1:
            DEBUG_DIR.mkdir(exist_ok=True)
            (DEBUG_DIR / "gumtree_last_page.html").write_text(r.text, encoding="utf-8")
            if "No results" not in r.text and "0 results" not in r.text:
                raise SiteError("Gumtree page had no ads I could read (saved to debug/gumtree_last_page.html)")
        return listings
