#!/usr/bin/env python3
"""Restore the supplied original VKT homepage and wire it to the live storefront APIs.

Usage:
  python scripts/adapt_original_homepage.py --source vktsilks.html

The source file is the original design handoff. The script preserves its inline
visual/storytelling assets and only applies the integration and auth-modal hooks.
"""
from __future__ import annotations

import argparse
import re
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "vktsilks.html"
DEFAULT_ARCHIVE = ROOT / "vkt-original-homepage-handoff.zip"
DEFAULT_TARGET = ROOT / "frontend" / "storefront" / "index.html"
INTEGRATION_TAG = '<script src="/storefront-integration.js" defer></script>'


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--target", type=Path, default=DEFAULT_TARGET)
    args = parser.parse_args()

    source = args.source.resolve()
    target = args.target.resolve()
    if not source.is_file():
        raise SystemExit(
            f"Original homepage not found: {source}\n"
            "Place the supplied vktsilks.html file at the repository root or pass --source."
        )

    html = source.read_text(encoding="utf-8")
    required_ids = ("shop", "account", "cart", "virtual-tryon", "primaryNav", "q")
    missing = [item for item in required_ids if not re.search(
        rf'\bid=["\']{re.escape(item)}["\']', html
    )]
    if missing:
        raise SystemExit("Source is not the expected original VKT homepage; missing IDs: " + ", ".join(missing))
    if "</body>" not in html.lower():
        raise SystemExit("Original homepage is missing </body>; refusing to overwrite the storefront.")

    # The original modal backdrop handler must not dismiss the account form while
    # the customer is typing or deleting fields. Keep other modal backdrop behavior.
    old_backdrop = "if(e.target===m)m.classList.remove('show')"
    safe_backdrop = "if(e.target===m&&m.id!=='account')m.classList.remove('show')"
    if old_backdrop in html:
        html = html.replace(old_backdrop, safe_backdrop, 1)
    elif safe_backdrop not in html:
        raise SystemExit("Could not locate the original modal backdrop handler; refusing unsafe replacement.")

    # The original markup already has .signin-tool, .cart-tool, #shop .products,
    # .cat, and #q hooks expected by storefront-integration.js.
    if INTEGRATION_TAG not in html:
        html = re.sub(r"</body\s*>", INTEGRATION_TAG + "\n</body>", html, count=1, flags=re.I)
    if INTEGRATION_TAG not in html:
        raise SystemExit("Failed to attach the live storefront integration script.")

    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = target.with_name(target.name + ".backup-" + stamp)
        shutil.copy2(target, backup)
        print(f"Backed up current storefront to: {backup}")

    target.write_text(html, encoding="utf-8")
    written = target.read_text(encoding="utf-8")
    if temporary_source is not None:
        temporary_source.unlink(missing_ok=True)
    if INTEGRATION_TAG not in written or "m.id!=='account'" not in written:
        raise SystemExit("Post-write validation failed; restore the backup before deployment.")
    print(f"Restored original VKT homepage to: {target}")
    print("Original design and inline media preserved; catalogue, auth/OTP, cart, COD and try-on are wired by storefront-integration.js.")


if __name__ == "__main__":
    main()
