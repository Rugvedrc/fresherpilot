"""Sign in to a job portal WITH GOOGLE (owner, Nov 20: "if the sign in with google option is there, use my google account").

Used as a fallback, not first: the portal's own e-mail sign-in is faster and does not trigger Google's security checks. It is used when the portal
offers only social sign-in, or when the e-mail sign-in cannot be used (refused and not recoverable). The account is the profile e-mail; the password comes
from GOOGLE_PASSWORD (.env, never logged). A 2-step prompt, a "this browser may not be secure" page or a CAPTCHA ends in `needs_you` (never guessed past).

sign_in(run, snap) -> None (signed in: the portal page continues) | (status, detail)."""
from __future__ import annotations

import os
import re
import time

from . import actions as act

GOOGLE_BTN = re.compile(r"^(sign|log) ?in with google$|^continue with google$|^google$", re.I)


def _marker() -> "Path | None":
    from pathlib import Path

    from . import brain

    return (Path(brain.MEM_DIR).parent / "site_sessions" / "_google_rejected.json") if brain.MEM_DIR is not None else None


def rejected_recently(hours: float = 24) -> bool:
    """Google refused the stored password: no further tries for a day (every wrong password counts against the owner's Google account)."""
    m = _marker()
    try:
        return bool(m and m.exists() and time.time() - m.stat().st_mtime < hours * 3600)
    except OSError:
        return False


def mark_rejected() -> None:
    m = _marker()
    try:
        if m:
            m.parent.mkdir(exist_ok=True)
            m.write_text("{}", encoding="utf-8")
    except OSError:
        pass


def has_google(snap: dict) -> dict | None:
    if rejected_recently():
        return None   # the portal's own sign-in is used until the Google password in .env is fixed
    return next((b for b in snap["buttons"] if GOOGLE_BTN.match(b["text"].strip()) and not b["disabled"]), None)


def _google_page(ctx):
    for p in ctx.pages:
        try:
            if not p.is_closed() and "accounts.google." in p.url:
                return p
        except Exception:  # noqa: BLE001
            continue
    return None


def sign_in(run, snap: dict):
    btn = has_google(snap)
    if not btn:
        return "needs_you", "No 'Sign in with Google' button on this page"
    email = run.email
    pw = os.environ.get("GOOGLE_PASSWORD", "")
    run.log("signing in with Google (the portal's e-mail sign-in is not usable)")
    run._in_google = True
    try:
        return _flow(run, snap, btn, email, pw)
    finally:
        run._in_google = False


def _flow(run, snap, btn, email, pw):
    run.press(snap, btn)
    t0 = time.time()
    end = t0 + 150
    typed_email = typed_pw = False
    seen = False
    while time.time() < end:
        run.page.wait_for_timeout(1500)
        gp = _google_page(run.ctx)
        if gp is None and not seen and time.time() - t0 > 20:
            # Dec 5 Ensemble: the button opened nothing and 150 s went by waiting for a Google page that never came
            return "needs_you", "the Google sign-in page never opened"
        seen = seen or gp is not None
        if gp is None:
            if typed_email or typed_pw:
                run.log("Google sign-in finished, back on the portal")
                try:
                    run.page = [p for p in run.ctx.pages if not p.is_closed() and "accounts.google." not in p.url][-1]
                except IndexError:
                    pass
                return None
            continue
        try:
            body = (gp.inner_text("body", timeout=3000) or "").lower()
        except Exception:  # noqa: BLE001
            continue
        sig = gp.url.split("?")[0][-40:] + "|" + body[:90]
        if sig != getattr(run, "_g_sig", ""):   # one log line per distinct Google page (no typed values, no password)
            run._g_sig = sig
            run.log("google page: " + gp.url.split("?")[0][-50:] + " | " + re.sub(r"\s+", " ", body)[:110])
        if "wrong password" in body or "your password was changed" in body:
            mark_rejected()
            return "needs_you", "Google rejected the stored password (GOOGLE_PASSWORD in .env): update it; Google sign-in is paused for 24 h"
        if re.search(r"this browser or app may not be secure|couldn.t sign you in|verify it.s you", body):
            return "needs_you", "Google refused the automated browser (security check): sign in with Google by hand in the open window"
        if re.search(r"captcha|type the text|i.m not a robot", body):
            return "blocked", "Google shows a CAPTCHA: needs you"
        if re.search(r"2-step|2‑step|check your phone|enter the code|verification code|tap yes", body):
            run.log("Google asks for 2-step verification: waiting up to 2 minutes for you to approve it")
            t2 = time.time() + 120
            while time.time() < t2 and _google_page(run.ctx) is not None:
                run.page.wait_for_timeout(2000)
            continue
        # account chooser: the row with our e-mail
        try:
            row = gp.locator(f"[data-identifier='{email}'], [data-email='{email}']").first
            if row.is_visible(timeout=600):
                act.click(gp, row)
                typed_email = True
                continue
        except Exception:  # noqa: BLE001
            pass
        # e-mail box
        try:
            box = gp.locator("#identifierId, input[name=identifier], input[type=email]").first
            if box.is_visible(timeout=600) and not typed_email:
                box.fill(email)
                gp.keyboard.press("Enter")
                typed_email = True
                continue
        except Exception:  # noqa: BLE001
            pass
        # password box
        try:
            pbox = gp.locator("input[name=Passwd], input[type=password]").first
            if pbox.is_visible(timeout=600):
                if not pw:
                    return "needs_you", "Google asks for the password and GOOGLE_PASSWORD is not set"
                if typed_pw:
                    return "needs_you", "Google did not accept the password: sign in with Google by hand"
                pbox.fill(pw)
                gp.keyboard.press("Enter")
                typed_pw = True
                continue
        except Exception:  # noqa: BLE001
            pass
        # consent / continue screens
        for name in (r"^(continue|allow|next|yes|confirm|i understand|done)$",):
            try:
                b = gp.get_by_role("button", name=re.compile(name, re.I)).first
                if b.is_visible(timeout=500):
                    act.click(gp, b)
                    typed_email = True
                    break
            except Exception:  # noqa: BLE001
                continue
    return "needs_you", "Google sign-in did not finish in time"
