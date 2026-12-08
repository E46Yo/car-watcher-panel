"""
Control panel plumbing.

The panel is a static web page (GitHub Pages) opened from a button in your Telegram chat.
- Watcher -> panel: current searches, recent finds and status are squeezed into the
  button's link (after the #, so they never reach GitHub's servers).
- Panel -> watcher: when you press Save, Telegram delivers your edited searches to the
  bot, and the watcher picks them up here and writes searches.json.
"""
from __future__ import annotations

import base64
import json
import logging
import threading
import time
import zlib

log = logging.getLogger("carwatcher")

MAX_URL = 6000          # keep the button link comfortably short
SITES = {"autotrader", "gumtree"}
NUM_FIELDS = ("max_price", "min_price", "min_year", "max_year")
AT_FIELDS = ("make", "model", "fuel_type", "transmission", "min_engine_size", "max_engine_size")
GT_FIELDS = ("query", "make", "fuel_type", "transmission")


# ---------------------------------------------------------------- encoding

def pack(obj) -> str:
    raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode()
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    data = c.compress(raw) + c.flush()
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def unpack(s: str):
    s = s.strip()
    if s.startswith("z:"):
        s = s[2:]
    s += "=" * (-len(s) % 4)
    data = base64.urlsafe_b64decode(s)
    return json.loads(zlib.decompress(data, -15).decode())


def build_url(base_url: str, searches, finds, status, max_url: int = MAX_URL) -> str:
    """Fit as much as we can into the link: all searches + status, then as many finds as fit."""
    base_url = base_url.split("#")[0]
    n = len(finds)
    while True:
        payload = {"v": 1, "t": int(time.time()), "s": searches, "st": status, "f": finds[:n]}
        url = f"{base_url}#d={pack(payload)}"
        if len(url) <= max_url or n == 0:
            return url
        n = max(0, n - 3)


# ---------------------------------------------------------------- validation

def _num(v, as_float=False):
    if v in (None, ""):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if as_float else int(f)


def _words(v) -> list[str]:
    if isinstance(v, str):
        v = v.split(",")
    return [str(w).strip() for w in (v or []) if str(w).strip()][:60]


def clean_searches(data) -> list[dict]:
    if not isinstance(data, list):
        raise ValueError("expected a list of searches")
    out, names = [], set()
    for s in data[:20]:
        if not isinstance(s, dict):
            continue
        name = str(s.get("name", "")).strip()[:60]
        if not name:
            continue
        base, i = name, 2
        while name in names:
            name = f"{base} ({i})"
            i += 1
        names.add(name)
        c = {"name": name}
        c["sites"] = [x for x in s.get("sites", []) if x in SITES] or ["autotrader", "gumtree"]
        for k in NUM_FIELDS:
            n = _num(s.get(k))
            if n is not None and n > 0:
                c[k] = n
        at = s.get("autotrader") or {}
        c["autotrader"] = {}
        for k in AT_FIELDS:
            v = at.get(k)
            if k.endswith("engine_size"):
                v = _num(v, as_float=True)
            elif v is not None:
                v = str(v).strip()[:40]
            if v not in (None, ""):
                c["autotrader"][k] = v
        gt = s.get("gumtree") or {}
        c["gumtree"] = {k: str(gt[k]).strip()[:60] for k in GT_FIELDS if str(gt.get(k) or "").strip()}
        for k in ("min_engine_size", "max_engine_size"):
            n = _num(gt.get(k), as_float=True)
            if n:
                c["gumtree"][k] = n
        c["match_any"] = _words(s.get("match_any"))
        c["exclude"] = _words(s.get("exclude"))
        out.append(c)
    return out


# ---------------------------------------------------------------- bot listener

class BotListener(threading.Thread):
    """Long-polls Telegram for /panel, /status and saves coming back from the panel."""

    def __init__(self, tg, get_state, save_searches, rerun=None):
        super().__init__(daemon=True)
        self.rerun = rerun                  # (search name) -> None, runs in the background
        self.tg = tg
        self.get_state = get_state          # -> (searches, finds, status)
        self.save_searches = save_searches  # (list) -> None
        self.offset = None

    def run(self):
        # Skip anything that arrived while we were off.
        try:
            r = self.tg.call("getUpdates", offset=-1, timeout=0)
            if r["result"]:
                self.offset = r["result"][-1]["update_id"] + 1
        except Exception as e:
            log.warning("Telegram listener couldn't start cleanly: %s", e)
        while True:
            try:
                params = {"timeout": 50, "allowed_updates": json.dumps(["message"])}
                if self.offset:
                    params["offset"] = self.offset
                r = self.tg.call("getUpdates", _timeout=70, **params)
                for u in r.get("result", []):
                    self.offset = u["update_id"] + 1
                    self.handle(u.get("message") or {})
            except Exception as e:
                log.warning("Telegram listener: %s (retrying)", e)
                time.sleep(15)

    def handle(self, msg):
        if str((msg.get("chat") or {}).get("id")) != self.tg.chat_id:
            return  # ignore anyone who isn't you
        wad = msg.get("web_app_data")
        if wad:
            try:
                data = unpack(wad.get("data", ""))
                searches = clean_searches(data.get("s"))
                self.save_searches(searches)
                again = str(data.get("r") or "").strip()
                if again and self.rerun:
                    self.tg.text(f"✅ Saved. 🔁 Re-running \"{again}\" now, checking a few pages deep. "
                                 "This takes about a minute...", panel=False)
                    self.rerun(again)
                else:
                    self.tg.text(f"✅ Saved. Now watching {len(searches)} search(es). "
                                 "A new search sends you a list of what's already listed on its first check.",
                                 panel=True)
            except Exception as e:
                log.exception("Bad data from panel")
                self.tg.text("⚠️ Couldn't read what the panel sent, so nothing was changed. "
                             "Send /panel and try again.", panel=True)
            return
        text = (msg.get("text") or "").strip().lower()
        if text.startswith("/rerun"):
            name = (msg.get("text") or "").strip()[len("/rerun"):].strip()
            names = [x["name"] for x in self.get_state()[0]]
            if not name and len(names) == 1:
                name = names[0]
            if not name:
                self.tg.text("Which one? Send e.g.\n" + "\n".join(f"/rerun {n}" for n in names), panel=True)
            elif self.rerun:
                self.tg.text(f"🔁 Re-running \"{name}\", checking a few pages deep. "
                             "This takes about a minute...", panel=False)
                self.rerun(name)
        elif text.startswith("/update"):
            self.do_update()
        elif text.startswith("/version"):
            import updater
            self.tg.text(f"Car Watcher {updater.local_version()}", panel=True)
        elif text.startswith(("/panel", "/start", "/menu")):
            self.tg.text("Here's your control panel 👇 (the button stays at the bottom of the chat)",
                         panel=True)
        elif text.startswith("/status"):
            searches, finds, status = self.get_state()
            lines = [f"🕒 Last check: {status.get('last_check_text', 'not yet')}"]
            for row in status.get("rows", []):
                dot = "🟢" if row["ok"] else "🔴"
                lines.append(f"{dot} {row['search']} · {row['site']}: {row['note']}")
            self.tg.text("\n".join(lines), panel=True)
        else:
            self.tg.text("Commands:\n/panel - open the control panel\n/status - quick health check\n"
                         "/rerun NAME - send everything a search matches right now\n"
                         "/update - install the latest version\n/version - what you're running", panel=True)

    def do_update(self):
        import os
        import updater
        self.tg.text("⏳ Checking for updates...", panel=False)
        try:
            restart, message = updater.update()
        except Exception as e:
            log.exception("Update failed")
            self.tg.text(f"⚠️ Update failed, nothing was changed: {str(e)[:300]}", panel=True)
            return
        self.tg.text(message, panel=not restart)
        if restart:
            time.sleep(1)
            os._exit(updater.RESTART_CODE)   # run.bat / the Pi service starts us again
