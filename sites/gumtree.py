"""Gumtree UK. Reads the normal search results page, newest first."""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlencode, urljoin

from bs4 import BeautifulSoup

import json
import random
import time

from . import Listing, SiteError, SitePaused

BASE = "https://www.gumtree.com"
AD_LINK = re.compile(r"^(?:https?://www\.gumtree\.com)?/p/[^?#]+?/(\d{6,})(?:[/?#]|$)")
PRICE = re.compile(r"£\s?([\d,]+)")
YEAR = re.compile(r"\b(19[89]\d|20[0-3]\d)\b")
CC = re.compile(r"\b(\d{1,2},?\d{3})\s?cc\b", re.I)
LITRES_UNIT = re.compile(r"(?<![\d.])([1-7]\.\d)\s?(?:l\b|ltr|litre|liter|\s?(?:d|i|td|tdi|tdci|crdi|hdi|cdi|sd|dci|v6|v8|turbo|diesel|petrol)\b)", re.I)
LITRES_BARE = re.compile(r"(?<![\d.£,])([1-7]\.\d)(?![\d.%])")
DEBUG_DIR = Path(__file__).resolve().parent.parent / "debug"
STATE_FILE = Path(__file__).resolve().parent.parent / "gumtree_state.json"   # cookies + pause, kept across restarts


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
    """Reads Gumtree like a person browsing: one cookie session, a home-page visit first,
    and a pause (10, 20, 40... minutes) whenever Gumtree's bot protection pushes back."""
    name = "gumtree"
    BACKOFF_START = 10 * 60
    BACKOFF_MAX = 3 * 3600

    # Shared by every Gumtree reader (main loop and re-runs), so a re-run can't
    # hammer Gumtree while it's paused.
    paused_until = 0.0
    backoff = BACKOFF_START
    _was_blocked = False

    _loaded = False

    def __init__(self, make_session):
        self.make_session = make_session
        self.s = None
        self.just_blocked = False     # watcher reads these to tell you once
        self.just_recovered = False
        cls = type(self)
        if not cls._loaded:
            cls._loaded = True
            st = self._read_state()
            cls.paused_until = float(st.get("paused_until", 0))
            cls.backoff = int(st.get("backoff", cls.BACKOFF_START))
            cls._was_blocked = bool(st.get("was_blocked", False))

    # -- remembering cookies and pauses across restarts -------------------------------
    @staticmethod
    def _read_state() -> dict:
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_state(self):
        cls = type(self)
        cookies = []
        if self.s is not None:
            cookies = [[c.name, c.value, c.domain, c.path] for c in self.s.cookies.jar]
        data = {"paused_until": cls.paused_until, "backoff": cls.backoff,
                "was_blocked": cls._was_blocked, "cookies": cookies}
        try:
            tmp = STATE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(STATE_FILE)
        except Exception:
            pass

    def _restore_session(self) -> bool:
        cookies = self._read_state().get("cookies") or []
        if not cookies:
            return False
        self.s = self.make_session()
        for name, value, domain, path in cookies:
            self.s.cookies.set(name, value, domain=domain, path=path or "/")
        return True

    def _fresh_session(self):
        self.s = self.make_session()
        r = self.s.get(BASE + "/", timeout=30)
        if r.status_code != 200:
            self._blocked(r)
        time.sleep(random.uniform(1.5, 3.5))

    def _blocked(self, r):
        DEBUG_DIR.mkdir(exist_ok=True)
        try:
            (DEBUG_DIR / f"gumtree_HTTP{r.status_code}.html").write_text(r.text, encoding="utf-8")
        except Exception:
            pass
        cls = type(self)
        mins = int(cls.backoff // 60)
        cls.paused_until = time.time() + cls.backoff
        cls.backoff = min(cls.backoff * 2, cls.BACKOFF_MAX)
        if not cls._was_blocked:
            self.just_blocked = True
        cls._was_blocked = True
        self.s = None                  # next try starts with fresh cookies
        self._save_state()
        raise SitePaused(f"Gumtree is blocking checks right now (HTTP {r.status_code}). "
                         f"Leaving it alone for {mins} min.")

    def search(self, search: dict, page: int = 1) -> list[Listing]:
        if time.time() < type(self).paused_until:
            raise SitePaused("Gumtree paused until " + time.strftime("%H:%M", time.localtime(type(self).paused_until)))
        if self.s is None and not self._restore_session():
            self._fresh_session()
        url = build_url(search, page)
        r = self.s.get(url, timeout=30, headers={"referer": BASE + "/"})
        if r.status_code != 200:
            self._blocked(r)
        listings = parse(r.text)
        if not listings and page == 1:
            DEBUG_DIR.mkdir(exist_ok=True)
            (DEBUG_DIR / "gumtree_last_page.html").write_text(r.text, encoding="utf-8")
            if "No results" not in r.text and "0 results" not in r.text:
                raise SiteError("Gumtree page had no ads I could read (saved to debug/gumtree_last_page.html)")
        cls = type(self)
        if cls._was_blocked:
            cls._was_blocked = False
            self.just_recovered = True
        cls.backoff = cls.BACKOFF_START
        self._save_state()
        return listings
