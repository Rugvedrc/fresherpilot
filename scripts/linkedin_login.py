"""One-time login for the SECOND (throwaway) LinkedIn account that only reads job listings.

    python -m scripts.linkedin_login

Opens a separate Chrome window with its own profile folder (linkedin_profile/, never committed). YOU type the e-mail and password
of the throwaway account in that window (this program never sees them); when LinkedIn shows the feed the window closes by itself and
the login stays saved in that folder. Use ONLY the throwaway account here, never your real one.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

PROFILE = Path(__file__).resolve().parent.parent / "linkedin_profile"


def main() -> None:
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(PROFILE), headless=False, viewport={"width": 1100, "height": 800})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.linkedin.com/login")
        print("Log in to the THROWAWAY LinkedIn account in the window that opened (waiting up to 10 minutes)...", flush=True)
        end = time.time() + 600
        while time.time() < end:
            if any(c["name"] == "li_at" and c["domain"].endswith("linkedin.com") for c in ctx.cookies()) and "/login" not in page.url and "/checkpoint" not in page.url:
                time.sleep(3)
                print("Logged in. Saved. You can close this.", flush=True)
                ctx.close()
                return
            time.sleep(2)
        print("Timed out waiting for the login.", flush=True)
        ctx.close()
        sys.exit(1)


if __name__ == "__main__":
    main()
