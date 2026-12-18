#!/usr/bin/env python3
"""Restore the canonical original VKT homepage from the committed handoff ZIP."""
from __future__ import annotations
import argparse
import re
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ARCHIVE = ROOT / "vkt-original-homepage-handoff.zip"
DEFAULT_TARGET = ROOT / "frontend" / "storefront" / "index.html"
INTEGRATION_TAG = '<script src="/storefront-integration.js" defer></script>'
REQUIRED_IDS = ("shop", "account", "cart", "virtual-tryon", "primaryNav", "q")

def valid_original(html: str) -> bool:
    return all(re.search(rf'\\bid=["\\']{re.escape(item)}["\\']', html) for item in REQUIRED_IDS)

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE)
    parser.add_argument("--source", type=Path, help="Optional original HTML file instead of the ZIP.")
    parser.add_argument("--target", type=Path, default=DEFAULT_TARGET)
    args = parser.parse_args()
    target = args.target.resolve()
    temp_path = None

    if args.source:
        source = args.source.resolve()
        if not source.is_file():
            raise SystemExit(f"Original homepage not found: {source}")
        html = source.read_text(encoding="utf-8")
    else:
        archive = args.archive.resolve()
        if not archive.is_file():
            raise SystemExit(f"Original homepage handoff ZIP not found: {archive}")
        with zipfile.ZipFile(archive) as zf:
            matches = []
            for name in zf.namelist():
                if not name.lower().endswith(".html") or name.endswith("/"):
                    continue
                try:
                    candidate = zf.read(name).decode("utf-8")
                except (UnicodeDecodeError, KeyError):
                    continue
                if valid_original(candidate):
                    matches.append((name, candidate))
            if len(matches) != 1:
                raise SystemExit(f"Expected one original VKT homepage in {archive}; found {len(matches)}.")
            member, html = matches[0]
            print(f"Using canonical homepage from ZIP: {member}")

    if not valid_original(html):
        raise SystemExit("Source is not the expected original VKT homepage; required section IDs are missing.")
    if not re.search(r"</body\\s*>", html, re.I):
        raise SystemExit("Original homepage has no closing body tag; refusing to overwrite the storefront.")

    old_backdrop = "if(e.target===m)m.classList.remove('show')"
    safe_backdrop = "if(e.target===m&&m.id!=='account')m.classList.remove('show')"
    if old_backdrop in html:
        html = html.replace(old_backdrop, safe_backdrop, 1)
    elif safe_backdrop not in html:
        raise SystemExit("Original account modal handler was not found; refusing an unsafe restore.")

    if INTEGRATION_TAG not in html:
        html = re.sub(r"</body\\s*>", INTEGRATION_TAG + "\\n</body>", html, count=1, flags=re.I)
    if INTEGRATION_TAG not in html:
        raise SystemExit("Could not attach the existing live storefront integration module.")

    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        backup = target.with_name(target.name + ".backup-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(target, backup)
        print(f"Backup created: {backup}")
    target.write_text(html, encoding="utf-8")
    written = target.read_text(encoding="utf-8")
    if INTEGRATION_TAG not in written or safe_backdrop not in written:
        raise SystemExit("Post-write validation failed; restore the timestamped backup.")
    print(f"Original VKT homepage restored: {target}")
    print("Original design, embedded media and storytelling preserved.")
    print("Live catalogue, OTP auth, cart/COD and Virtual Try-On use storefront-integration.js.")

if __name__ == "__main__":
    main()
