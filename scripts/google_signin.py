"""One-time: sign in to your Google account in the job runner's own Chrome profile.

    python -m scripts.google_signin

A Chrome window opens on accounts.google.com. Sign in yourself (password, 2-step: whatever Google asks). When you are in, this closes by itself.
From then on every company-site application that offers "Sign in with Google" just picks your account (no password is typed by the program).
"""
from __future__ import annotations

import glob
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "github_reader"))


def main() -> int:
    ud = next((Path(p).parent for p in glob.glob(str(ROOT / "users" / "*" / "applicant_profile.json"))), None)
    if not ud:
        print("No applicant_profile.json found")
        return 1
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(ud / "chrome_profile"), channel="chrome", headless=False,
                                                   args=["--disable-blink-features=AutomationControlled"], ignore_default_args=["--enable-automation"],
                                                   viewport={"width": 1200, "height": 820}, locale="en-IN")
        pg = ctx.pages[0] if ctx.pages else ctx.new_page()
        pg.goto("https://accounts.google.com/", wait_until="domcontentloaded")
        print("Sign in to Google in the window that opened (you have 6 minutes)...", flush=True)
        end = time.time() + 360
        ok = False
        while time.time() < end:
            try:
                if any(c["name"] in ("SID", "__Secure-1PSID") and "google" in c["domain"] for c in ctx.cookies("https://accounts.google.com")):
                    pg.wait_for_timeout(4000)   # let the sign-in finish writing its cookies
                    ok = True
                    break
                pg.wait_for_timeout(2000)
            except Exception:  # noqa: BLE001
                break
        if ok:
            marker = ud / "site_sessions" / "_google_rejected.json"
            try:
                marker.unlink()
            except OSError:
                pass
            print("Signed in. The runner will now use this Google account for 'Sign in with Google'.")
        else:
            print("Not signed in (window closed or time ran out). Run it again.")
        ctx.close()
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
