"""
Self-update from your GitHub repository.

/update in Telegram -> download the latest code from your repo, check it, swap in the new
files and restart. Your settings and history are never touched.
"""
from __future__ import annotations

import io
import logging
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

from curl_cffi import requests

log = logging.getLogger("carwatcher")
HERE = Path(__file__).resolve().parent
RESTART_CODE = 3

# Never overwritten or deleted by an update.
KEEP = {"config.yaml", "searches.json", "seen.db", "watcher.log", ".gitignore", "gumtree_state.json"}
KEEP_DIRS = {"venv", "debug", "backup", "__pycache__", ".git"}
# Launch scripts are left alone: Windows reads .bat files while they run,
# so changing one mid-run can confuse it.
KEEP_SUFFIXES = {".bat", ".sh"}


def repo_from_config(cfg: dict) -> str | None:
    """'yourname/car-watcher-panel', from github_repo or worked out from panel_url."""
    repo = str(cfg.get("github_repo") or "").strip().strip("/")
    if re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        return repo
    m = re.match(r"https://([\w-]+)\.github\.io/([\w.-]+)", str(cfg.get("panel_url") or ""))
    return f"{m.group(1)}/{m.group(2)}" if m else None


def local_version() -> str:
    try:
        return (HERE / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"


def remote_version(repo: str) -> str | None:
    r = requests.get(f"https://raw.githubusercontent.com/{repo}/main/VERSION?t={int(time.time())}", timeout=20)
    return r.text.strip() if r.status_code == 200 else None


def _download(repo: str) -> dict[str, bytes]:
    r = requests.get(f"https://codeload.github.com/{repo}/zip/refs/heads/main", timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"GitHub returned HTTP {r.status_code} for {repo}")
    files = {}
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            parts = Path(info.filename).parts[1:]          # drop "repo-main/"
            if not parts or ".." in parts or parts[0].startswith("/"):
                continue
            files["/".join(parts)] = z.read(info)
    return files


def _wanted(rel: str) -> bool:
    p = Path(rel)
    if p.parts[0] in KEEP_DIRS or rel in KEEP or p.suffix in KEEP_SUFFIXES:
        return False
    return True


def update() -> tuple[bool, str]:
    """Returns (restart_needed, message for Telegram)."""
    from watcher import load_config   # late import avoids a circle
    repo = repo_from_config(load_config())
    if not repo:
        return False, "I don't know which GitHub repository to update from. Add panel_url to config.yaml."
    old_v = local_version()
    # Always compare the real files: GitHub caches the little VERSION file for a few
    # minutes, so it can't be trusted on its own right after a change.
    files = {k: v for k, v in _download(repo).items() if _wanted(k)}
    if "watcher.py" not in files:
        raise RuntimeError("the download doesn't look like Car Watcher (no watcher.py)")

    # Make sure every Python file at least compiles before touching anything.
    for rel, data in files.items():
        if rel.endswith(".py"):
            compile(data.decode("utf-8"), rel, "exec")

    old_reqs = (HERE / "requirements.txt").read_bytes() if (HERE / "requirements.txt").exists() else b""

    # Back up what we're about to replace.
    backup = HERE / "backup" / time.strftime("%Y%m%d-%H%M%S")
    changed = []
    for rel, data in files.items():
        dest = HERE / rel
        if dest.exists() and dest.read_bytes() == data:
            continue
        if dest.exists():
            (backup / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dest, backup / rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".new")
        tmp.write_bytes(data)
        tmp.replace(dest)
        changed.append(rel)

    if not changed:
        return False, f"Already up to date ({old_v})."

    if files.get("requirements.txt", old_reqs) != old_reqs:
        log.info("Requirements changed, installing...")
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", str(HERE / "requirements.txt")],
                       check=False, timeout=600)

    _prune_backups()
    nv = local_version()
    log.info("Updated %s -> %s: %s", old_v, nv, ", ".join(changed))
    return True, f"✅ Updated to {nv}\nChanged: {', '.join(changed)}\nRestarting now..."


def _prune_backups(keep: int = 5):
    root = HERE / "backup"
    if not root.exists():
        return
    for old in sorted(root.iterdir())[:-keep]:
        shutil.rmtree(old, ignore_errors=True)
