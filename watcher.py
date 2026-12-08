"""
Car Watcher: checks AutoTrader and Gumtree for new cars matching your searches
and sends them to you on Telegram.

    python watcher.py                run forever (normal use)
    python watcher.py --test         check every search once, print what it sees,
                                     and send one test message to Telegram
    python watcher.py --get-chat-id  find your Telegram chat ID
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import random
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path

import yaml
from curl_cffi import requests

import panel
from sites import Listing, SiteError
from sites.autotrader import AutoTrader
from sites.gumtree import Gumtree

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "config.yaml"
DB = HERE / "seen.db"
SEARCHES_JSON = HERE / "searches.json"   # written by the control panel
FAILS_BEFORE_WARNING = 5

log = logging.getLogger("carwatcher")


# ---------------------------------------------------------------- config

def load_config() -> dict:
    if not CONFIG.exists() and (HERE / "config.example.yaml").exists():
        import shutil
        shutil.copy(HERE / "config.example.yaml", CONFIG)
    with open(CONFIG, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    if SEARCHES_JSON.exists():
        with open(SEARCHES_JSON, encoding="utf-8") as f:
            cfg["searches"] = json.load(f)
    cfg.setdefault("searches", [])
    for s in cfg["searches"]:
        s.setdefault("sites", ["autotrader", "gumtree"])
        s.setdefault("match_any", [])
        s.setdefault("exclude", [])
    return cfg


def save_searches(searches: list[dict]):
    tmp = SEARCHES_JSON.with_suffix(".tmp")
    tmp.write_text(json.dumps(searches, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(SEARCHES_JSON)
    log.info("Searches updated from the control panel (%d search(es))", len(searches))


# ---------------------------------------------------------------- matching

def normalise(text: str) -> str:
    t = text.lower()
    t = re.sub(r"(\d)\s+d\b", r"\1d", t)   # "330 d" -> "330d"
    t = re.sub(r"\s+", " ", t)
    return f" {t} "


def has_word(text: str, word: str) -> bool:
    w = normalise(word).strip()
    return re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", text) is not None


def matches(listing: Listing, search: dict) -> tuple[bool, str]:
    text = normalise(f"{listing.title} {listing.text}")
    for bad in search["exclude"]:
        if has_word(text, bad):
            return False, f"contains '{bad}'"
    if search["match_any"] and not any(has_word(text, w) for w in search["match_any"]):
        return False, "none of the match_any words"
    p = listing.price
    if p is not None:
        if search.get("max_price") and p > search["max_price"]:
            return False, f"price £{p}"
        if search.get("min_price") and p < search["min_price"]:
            return False, f"price £{p}"
    if listing.site == "Gumtree" and listing.engine is not None:
        g = search.get("gumtree") or {}
        lo, hi = g.get("min_engine_size"), g.get("max_engine_size")
        if lo and listing.engine < float(lo) - 0.05:
            return False, f"engine {listing.engine}L"
        if hi and listing.engine > float(hi) + 0.05:
            return False, f"engine {listing.engine}L"
    y = listing.year
    if y is not None:
        if search.get("min_year") and y < search["min_year"]:
            return False, f"year {y}"
        if search.get("max_year") and y > search["max_year"]:
            return False, f"year {y}"
    return True, "match"


# ---------------------------------------------------------------- memory of seen ads

class Seen:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS seen (key TEXT PRIMARY KEY, at REAL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS seeded (key TEXT PRIMARY KEY)")
        self.db.execute("CREATE TABLE IF NOT EXISTS finds (key TEXT PRIMARY KEY, at REAL, search TEXT, "
                        "site TEXT, title TEXT, price INTEGER, details TEXT, url TEXT, image TEXT)")
        self.db.commit()

    def add_find(self, l: Listing, search_name: str):
        self.db.execute("INSERT OR REPLACE INTO finds VALUES (?,?,?,?,?,?,?,?,?)",
                        (f"{l.site}|{l.id}", time.time(), search_name, l.site, l.title, l.price,
                         " · ".join(l.details), l.url, l.image))
        self.db.commit()

    def has(self, key: str) -> bool:
        return self.db.execute("SELECT 1 FROM seen WHERE key=?", (key,)).fetchone() is not None

    def add(self, key: str):
        self.db.execute("INSERT OR IGNORE INTO seen VALUES (?, ?)", (key, time.time()))
        self.db.commit()

    def is_seeded(self, key: str) -> bool:
        return self.db.execute("SELECT 1 FROM seeded WHERE key=?", (key,)).fetchone() is not None

    def mark_seeded(self, key: str):
        self.db.execute("INSERT OR IGNORE INTO seeded VALUES (?)", (key,))
        self.db.commit()

    def tidy(self, days: int = 60):
        self.db.execute("DELETE FROM seen WHERE at < ?", (time.time() - days * 86400,))
        self.db.execute("DELETE FROM finds WHERE key NOT IN "
                        "(SELECT key FROM finds ORDER BY at DESC LIMIT 200)")
        self.db.commit()


# ---------------------------------------------------------------- Telegram

class Telegram:
    def __init__(self, cfg: dict):
        t = cfg.get("telegram", {})
        self.token = str(t.get("bot_token", ""))
        self.chat_id = str(t.get("chat_id", ""))
        self.photos = t.get("send_photos", True)
        self.panel_url = str(cfg.get("panel_url") or "").strip()
        if "PASTE" in self.panel_url or not self.panel_url.startswith("https://"):
            self.panel_url = ""
        self.get_state = None   # set by main(): -> (searches, finds, status)
        self.max_url = panel.MAX_URL

    @property
    def ready(self) -> bool:
        return bool("PASTE" not in self.token and "PASTE" not in self.chat_id
                    and self.token and self.chat_id)

    def call(self, method: str, _timeout: int = 30, **data) -> dict:
        # A fresh request each time keeps this safe to use from two threads.
        r = requests.post(f"https://api.telegram.org/bot{self.token}/{method}",
                          data=data, timeout=_timeout)
        j = r.json()
        if not j.get("ok"):
            raise RuntimeError(f"Telegram error: {j.get('description')}")
        return j

    def keyboard(self) -> str | None:
        """The '🚗 Control panel' button, carrying fresh data in its link."""
        if not (self.panel_url and self.get_state):
            return None
        searches, finds, status = self.get_state()
        url = panel.build_url(self.panel_url, searches, finds, status, self.max_url)
        return json.dumps({
            "keyboard": [[{"text": "🚗 Control panel", "web_app": {"url": url}}]],
            "resize_keyboard": True,
            "is_persistent": True,
        })

    def _send(self, method: str, panel_btn: bool, **data):
        markup = None
        if panel_btn:
            try:
                markup = self.keyboard()
            except Exception as e:
                log.warning("Couldn't build panel button: %s", e)
        while markup:
            try:
                return self.call(method, reply_markup=markup, **data)
            except RuntimeError as e:
                if "button" not in str(e).lower() and "url" not in str(e).lower():
                    raise
                if self.max_url <= 1500:
                    log.warning("Telegram didn't like the panel button (%s), sending without it", e)
                    break
                self.max_url = self.max_url // 2   # link too long: fit fewer recent finds
                log.info("Panel link too long for Telegram, shrinking to %d characters", self.max_url)
                markup = self.keyboard()
        return self.call(method, **data)

    def text(self, msg: str, panel: bool = True):
        self._send("sendMessage", panel, chat_id=self.chat_id, text=msg, parse_mode="HTML",
                   disable_web_page_preview="false")

    def listing(self, l: Listing, search_name: str):
        price = f"£{l.price:,}" if l.price else "price not shown"
        lines = [
            f"🚗 <b>New on {l.site}</b> · {html.escape(search_name)}",
            f"<b>{html.escape(l.title)}</b>",
            f"💷 {price}",
        ]
        if l.details:
            lines.append(html.escape(" · ".join(l.details)))
        lines.append(f'\n<a href="{html.escape(l.url)}">Open listing</a>')
        msg = "\n".join(lines)
        if self.photos and l.image:
            try:
                self._send("sendPhoto", True, chat_id=self.chat_id, photo=l.image,
                           caption=msg, parse_mode="HTML")
                return
            except Exception as e:
                log.debug("photo failed, sending text instead: %s", e)
        self.text(msg)


def get_chat_id(cfg: dict):
    token = str(cfg.get("telegram", {}).get("bot_token", ""))
    if "PASTE" in token or not token:
        print("Put your bot_token into config.yaml first.")
        return
    r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=30).json()
    if not r.get("ok"):
        print("Telegram said:", r.get("description"))
        return
    chats = {}
    for u in r.get("result", []):
        msg = u.get("message") or u.get("channel_post") or {}
        c = msg.get("chat")
        if c:
            chats[c["id"]] = c.get("first_name") or c.get("title") or c.get("username")
    if not chats:
        print("No messages found. Open your bot in Telegram, press Start (or send it 'hi'), "
              "then run this again.")
        return
    for cid, name in chats.items():
        print(f"chat_id: {cid}   ({name})")
    print("\nCopy that number into config.yaml as chat_id.")


# ---------------------------------------------------------------- main loop

def make_session():
    s = requests.Session(impersonate="chrome")
    s.headers.update({"accept-language": "en-GB,en;q=0.9"})
    return s


def make_sites():
    s = make_session()
    return {"autotrader": AutoTrader(s), "gumtree": Gumtree(s)}


class Status:
    """What the control panel's Status tab shows."""

    def __init__(self):
        self.started = time.time()
        self.last_check = None
        self.sent = 0
        self.rows: dict[str, dict] = {}
        self.lock = threading.Lock()

    def ok(self, search, site, n_ads, n_new, note=None):
        with self.lock:
            r = self.rows.setdefault(f"{search}|{site}", {"search": search, "site": site})
            r.update(ok=True, fails=0, at=time.time(), ads=n_ads, err=None,
                     note=note or f"{n_ads} ads checked, {n_new} new")
            r["matches"] = r.get("matches", 0) + n_new
            self.sent += n_new

    def fail(self, search, site, err) -> int:
        with self.lock:
            r = self.rows.setdefault(f"{search}|{site}", {"search": search, "site": site})
            r["fails"] = r.get("fails", 0) + 1
            r.update(ok=False, err=str(err)[:200], at=time.time(),
                     note=f"failing ({r['fails']} in a row): {str(err)[:120]}")
            return r["fails"]

    def keep_only(self, keys: set):
        with self.lock:
            for k in list(self.rows):
                if k not in keys:
                    del self.rows[k]

    def payload(self, interval: int) -> dict:
        with self.lock:
            last = time.strftime("%d %b %H:%M", time.localtime(self.last_check)) if self.last_check else "not yet"
            return {"started": int(self.started), "last": int(self.last_check or 0),
                    "last_check_text": last, "every": interval, "sent": self.sent,
                    "rows": [dict(r) for r in self.rows.values()]}


def check_once(cfg, sites, seen: Seen, tg: Telegram | None, status: Status, verbose=False) -> int:
    sent = 0
    keys = set()
    for search in cfg["searches"]:
        for site_name in search["sites"]:
            site = sites.get(site_name)
            if not site:
                log.warning("Unknown site '%s' in search '%s'", site_name, search["name"])
                continue
            key_prefix = f"{search['name']}|{site_name}"
            keys.add(key_prefix)
            was_failing = status.rows.get(key_prefix, {}).get("fails", 0) >= FAILS_BEFORE_WARNING
            try:
                listings = site.search(search)
            except (SiteError, Exception) as e:
                n = status.fail(search["name"], site_name, e)
                log.warning("%s / %s failed (%d in a row): %s", search["name"], site_name, n, e)
                if n == FAILS_BEFORE_WARNING and tg and tg.ready:
                    try:
                        tg.text(f"⚠️ Car Watcher: {site_name} has failed {FAILS_BEFORE_WARNING} times "
                                f"in a row for '{html.escape(search['name'])}'.\nLast error: "
                                f"{html.escape(str(e))[:300]}")
                    except Exception as te:
                        log.error("Couldn't send to Telegram: %s", te)
                continue
            if was_failing and tg and tg.ready:
                try:
                    tg.text(f"✅ Car Watcher: {site_name} is working again.")
                except Exception as te:
                    log.error("Couldn't send to Telegram: %s", te)

            first_time = not seen.is_seeded(key_prefix)
            new = 0
            for l in listings:
                ok, why = matches(l, search)
                if verbose:
                    mark = "MATCH" if ok else "skip "
                    price = f"£{l.price}" if l.price else "?"
                    print(f"   [{mark}] {l.title[:70]:70} {price:>7}  ({why})")
                key = f"{key_prefix}|{l.id}"
                if seen.has(key):
                    continue
                seen.add(key)
                if not ok or first_time:
                    continue
                new += 1
                seen.add_find(l, search["name"])
                log.info("NEW: %s | %s | £%s | %s", l.site, l.title, l.price, l.url)
                if tg and tg.ready:
                    try:
                        tg.listing(l, search["name"])
                        sent += 1
                    except Exception as e:
                        log.error("Couldn't send to Telegram: %s", e)
            if first_time:
                seen.mark_seeded(key_prefix)
                status.ok(search["name"], site_name, len(listings), 0,
                          note=f"started: remembered {len(listings)} existing ads")
                log.info("%s / %s: first run, remembered %d existing ads (no alerts for these)",
                         search["name"], site_name, len(listings))
            else:
                status.ok(search["name"], site_name, len(listings), new)
                log.info("%s / %s: %d ads checked, %d new matches", search["name"], site_name,
                         len(listings), new)
            time.sleep(random.uniform(2, 6))
    status.keep_only(keys)
    status.last_check = time.time()
    return sent


def recent_finds(limit: int = 40) -> list[dict]:
    db = sqlite3.connect(DB)
    try:
        rows = db.execute("SELECT at, search, site, title, price, details, url, image FROM finds "
                          "ORDER BY at DESC LIMIT ?", (limit,)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        db.close()
    return [{"t": int(at), "q": q, "s": site, "n": title, "p": price, "d": details, "u": url, "i": img}
            for at, q, site, title, price, details, url, img in rows]


def run_test(cfg):
    sites = make_sites()
    print("\n=== Checking each search once (nothing is saved, no car alerts sent) ===\n")
    for search in cfg["searches"]:
        for site_name in search["sites"]:
            print(f"-- {search['name']}  on  {site_name}")
            try:
                listings = sites[site_name].search(search)
            except Exception as e:
                print(f"   FAILED: {e}\n")
                continue
            print(f"   {len(listings)} ads on the newest page:")
            for l in listings:
                ok, why = matches(l, search)
                price = f"£{l.price}" if l.price else "?"
                print(f"   [{'MATCH' if ok else 'skip '}] {l.title[:70]:70} {price:>7}  ({why})")
                if ok:
                    print(f"           {l.url}")
            print()
    tg = Telegram(cfg)
    if tg.ready:
        try:
            tg.text("✅ Car Watcher test message. If you can read this, Telegram is set up.")
            print("Sent a test message to Telegram.")
        except Exception as e:
            print("Telegram test FAILED:", e)
    else:
        print("Telegram isn't set up yet (bot_token / chat_id still say PASTE...).")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--get-chat-id", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(message)s",
        datefmt="%d/%m %H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler(HERE / "watcher.log", encoding="utf-8")],
    )
    cfg = load_config()

    if args.get_chat_id:
        return get_chat_id(cfg)
    if args.test:
        return run_test(cfg)

    tg = Telegram(cfg)
    if not tg.ready:
        log.warning("Telegram not set up yet - matches will only be printed here.")
    seen = Seen(DB)
    sites = make_sites()
    status = Status()
    interval = int(cfg.get("check_every_seconds", 180))
    state = {"cfg": cfg}

    def get_state():
        searches = [{k: v for k, v in s.items()} for s in state["cfg"]["searches"]]
        return searches, recent_finds(), status.payload(interval)

    def on_save(searches):
        save_searches(searches)
        try:
            state["cfg"] = load_config()
        except Exception as e:
            log.error("Couldn't reload config: %s", e)

    tg.get_state = get_state
    if tg.ready:
        panel.BotListener(tg, get_state, on_save).start()
        if not tg.panel_url:
            log.info("No panel_url in config.yaml yet - the control panel button is off.")

    log.info("Car Watcher started: %d search(es), checking every ~%ds. Ctrl+C to stop.",
             len(cfg["searches"]), interval)
    if tg.ready:
        try:
            import updater as _u
            tg.text(f"🟢 Car Watcher {_u.local_version()} started - watching {len(cfg['searches'])} search(es)."
                    + ("\nTap 🚗 Control panel below any time." if tg.panel_url else ""))
        except Exception as e:
            log.error("Telegram problem: %s", e)

    import updater
    notified_version = {"v": None}

    def check_for_update():
        repo = updater.repo_from_config(state["cfg"])
        if not (repo and tg.ready):
            return
        try:
            rv = updater.remote_version(repo)
        except Exception:
            return
        if rv and rv != updater.local_version() and rv != notified_version["v"]:
            notified_version["v"] = rv
            tg.text(f"🆕 Update available: {html.escape(rv)}\nSend /update to install it.")

    loops = 0
    next_update_check = time.time() + 60
    while True:
        try:
            check_once(state["cfg"], sites, seen, tg, status, verbose=args.verbose)
        except Exception as e:
            log.exception("Unexpected error (will keep going): %s", e)
        if time.time() >= next_update_check:
            check_for_update()
            next_update_check = time.time() + 6 * 3600
        loops += 1
        if loops % 200 == 0:
            seen.tidy()
            sites = make_sites()   # fresh session now and then
        try:
            state["cfg"] = load_config()    # pick up edits without restarting
            interval = int(state["cfg"].get("check_every_seconds", 180))
        except Exception as e:
            log.error("config has a mistake, keeping the old settings: %s", e)
        time.sleep(interval + random.uniform(-0.2, 0.2) * interval)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")
