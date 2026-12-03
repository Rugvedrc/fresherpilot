"""Account recovery for portals where our email already has an account but we do not know its credentials (Taleo / UHG, Nov 18):
  1. "Forgot your user name?"  -> enter the email -> the portal mails the username -> read it from Gmail
  2. "Forgot your password?"   -> enter username + email -> the portal mails a reset link -> open it
  3. set the new password (the one in .env: GOOGLE_PASSWORD, else the per-portal derived one) -> sign in with it.
Owner-approved action ("do forgot username, then forgot password and use the password in my env"). Nothing typed is logged."""
from __future__ import annotations

import re
import time

from . import actions as act
from . import brain, cloud, mail
from .snap import locate, snapshot

LINK_USER = re.compile(r"forgot(ten)? (your )?(user ?name|login|username)", re.I)
LINK_PASS = re.compile(r"forgot(ten)? (your )?(password|pass ?word)", re.I)
SUBMIT = re.compile(r"^(validate|ok|submit|send|continue|next|reset( password)?|save( (changes|password))?|confirm|change( my)? password|update( password)?|set( new)? password|finish|done|apply|create password|activate)$", re.I)
NOT_SUBMIT = re.compile(r"cancel|back|privacy|e-?verify|poster|google|sign ?in|new user|guest|home|dashboard", re.I)


def _submit_button(snap: dict):
    """The submit-like button: a known wording first, else the only enabled button that is not cancel / back / footer."""
    btn = next((b for b in snap["buttons"] if SUBMIT.match(b["text"].strip()) and not b["disabled"]), None)
    if btn:
        return btn
    rest = [b for b in snap["buttons"] if not b["disabled"] and not NOT_SUBMIT.search(b["text"])]
    return rest[0] if len(rest) == 1 else None
USER_IN_MAIL = re.compile(r"(?:user ?name|login (?:id|name))\s*(?:is|:|-|=)?\s*[:\-=]?\s*([A-Za-z0-9][A-Za-z0-9._@+-]{2,60})", re.I)
ACCESS_CODE = re.compile(r"(?:access code|temporary password|one[- ]time password)\s*(?:is\s*)?[:=]\s*([^\s<>]{4,40})", re.I)
NOT_A_NAME = {"is", "and", "for", "the", "your", "to", "has", "was", "will", "can", "you", "that", "this", "with", "request", "reminder", "recovery"}


def _find_link(snap: dict, rx: re.Pattern):
    return next((b for b in snap["buttons"] if rx.search(b["text"])), None) or None


def _click_text(page, rx: re.Pattern) -> bool:
    try:
        loc = page.get_by_text(rx).first
        if loc.is_visible(timeout=2000):
            act.click(page, loc)
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        loc = page.get_by_role("link", name=rx).first
        act.click(page, loc)
        return True
    except Exception:  # noqa: BLE001
        return False


def _fill_and_submit(run, fields_by: dict[str, str]) -> bool:
    """Fill the visible text fields by label word (user name / email), press the submit-like button."""
    run.settle(600)
    snap = snapshot(run.page)
    for f in snap["fields"]:
        label = f"{f['label']} {f['name']}".lower()
        if f["kind"] in ("password",):
            continue
        for key, val in fields_by.items():
            if key in label and val and not f["value"]:
                act.set_text(run.page, locate(snap, f["id"]), val)
                break
    run.page.wait_for_timeout(400)
    snap = snapshot(run.page)   # AFTER typing: portals keep Submit disabled until the form is valid, the first snapshot still showed it disabled
    btn = next((b for b in snap["buttons"] if SUBMIT.match(b["text"].strip()) and not b["disabled"]), None) or _submit_button(snap)
    if btn:
        act.click(run.page, locate(snap, btn["id"]))
        return True
    try:   # no button we know: Enter in the form submits it
        run.page.keyboard.press("Enter")
        return True
    except Exception:  # noqa: BLE001
        return False


def _identifier_first(run, host: str, since: float) -> tuple[str, str] | None | bool:
    """Amazon Jobs / Microsoft-style sign-in: page 1 asks ONLY for the e-mail (Continue), page 2 asks for the password and carries "Forgot password".
    Reset = a mailed ONE-TIME CODE, then a new-password page. Returns False when the page is not of this kind (the classic flow runs), None when the new
    password is set and the sign-in page is open again, or (status, detail) when it cannot be done. Owner-approved ("use the password in my env"); nothing
    typed is logged."""
    snap = snapshot(run.page)
    if any(f["kind"] == "password" for f in snap["fields"]) or any(LINK_USER.search(b["text"]) or LINK_PASS.search(b["text"]) for b in snap["buttons"]):
        # already on the password page (or a classic page): only the forgot link is missing here when it is not shown
        if not any(f["kind"] == "password" for f in snap["fields"]):
            return False
    else:
        text_fields = [f for f in snap["fields"] if f["kind"] in ("text", "email")]
        if len(text_fields) != 1 or not any(re.match(r"^(continue|next)$", b["text"].strip(), re.I) for b in snap["buttons"]):
            return False
        run.log("account recovery: e-mail-first sign-in: giving the e-mail, then looking for 'forgot password'")
        if not _fill_and_submit(run, {"email": run.email}):
            return "needs_you", f"{host}: couldn't submit the e-mail on the first sign-in page"
        run.settle(2500)
    from urllib.parse import urlparse

    hosts = {host, (urlparse(run.page.url).hostname or host).removeprefix("www.")}   # the e-mail page and the password page are often on DIFFERENT hosts (passport.amazon.jobs / idprism)
    snap = snapshot(run.page)
    if not _find_link(snap, LINK_PASS) and not _click_text(run.page, LINK_PASS):
        return "needs_you", f"{host}: no 'forgot password' link on the password page"
    if _find_link(snap, LINK_PASS):
        act.click(run.page, locate(snap, _find_link(snap, LINK_PASS)["id"]))
    run.settle(2000)
    if not brain.budget_left(host, "reset"):
        return "needs_you", f"{host}: a password reset was already requested today: not requesting another (each one mails you a new code)"
    t1 = time.time() - 30
    snap = snapshot(run.page)
    if not any(f["kind"] in ("code", "text", "number") and re.search(r"code|otp", f"{f['label']} {f['name']}", re.I) for f in snap["fields"]):
        btn = _submit_button(snap)   # "Reset password" page asking to confirm the e-mail: press its one button
        if btn:
            if any(f["kind"] in ("text", "email") and not f["value"] and "mail" in f"{f['label']} {f['name']}".lower() for f in snap["fields"]):
                _fill_and_submit(run, {"email": run.email})
            else:
                act.click(run.page, locate(snap, btn["id"]))
            run.settle(2500)
    brain.ledger_add(host, "reset")
    run.log("account recovery: reset requested, waiting for the one-time code in Gmail")
    got = mail.wait(host, t1, want="code", minutes=4, brands=[run.job.get("company", "")], loose=True)
    if not got:
        return "needs_you", f"{host}: the reset code did not arrive in Gmail within 4 minutes"
    code = got[1]
    snap = snapshot(run.page)
    boxes = [f for f in snap["fields"] if f["kind"] in ("code", "text", "number") and not f["value"]]
    coded = [f for f in boxes if re.search(r"code|otp|verif", f"{f['label']} {f['name']}", re.I)] or (boxes if len(boxes) == 1 else [])
    if not coded:
        return "needs_you", f"{host}: no field for the reset code on the page"
    if len(coded) >= 4 and all(f.get("maxlength") == 1 for f in coded[:4]):   # one digit per box: click the first, the page moves on by itself
        act.click(run.page, locate(snap, coded[0]["id"]))
        run.page.keyboard.type(code, delay=80)
    else:
        act.set_text(run.page, locate(snap, coded[0]["id"]), code)
    btn = _submit_button(snap)
    if btn:
        act.click(run.page, locate(snap, btn["id"]))
    else:
        run.page.keyboard.press("Enter")
    run.settle(2500)
    pws = cloud.passwords_for(host)
    for idx, pw in enumerate(pws):
        snap = snapshot(run.page)
        pw_fields = [f for f in snap["fields"] if f["kind"] == "password"]
        if not pw_fields:
            return "needs_you", f"{host}: no new-password page after the code"
        for f in pw_fields:
            act.set_text(run.page, locate(snap, f["id"]), pw)
        run.page.wait_for_timeout(600)
        snap = snapshot(run.page)   # AFTER typing: the submit button stays disabled until both boxes are valid (a snapshot from before saw it greyed out)
        btn = _submit_button(snap)
        if not btn:
            run.log("account recovery: new-password page buttons: " + ", ".join(f"{b['text'][:22]}{'(off)' if b['disabled'] else ''}" for b in snap["buttons"][:10]))
            return "needs_you", f"{host}: the new-password page has no submit button I know"
        act.click(run.page, locate(snap, btn["id"]))
        run.settle(2500)
        after = snapshot(run.page)
        if after["errors"] and idx + 1 < len(pws):
            run.log("account recovery: the portal refused that password, trying the other one")
            continue
        if after["errors"]:
            return "needs_you", f"{host}: the portal refused the new password"
        hosts.add((urlparse(run.page.url).hostname or host).removeprefix("www."))
        run.pw_override = {**getattr(run, "pw_override", {}), **{h: pw for h in hosts}}   # every host of this login uses the password that was just set
        run.log("account recovery: new password set")
        return None
    return "needs_you", f"{host}: couldn't set a new password"



def recover(run, host: str, since: float) -> tuple[str, str] | None:
    """Returns None when new credentials are in place (run.usernames[host], run.pw_override[host]) and the sign-in page is open again,
    or (status, detail) when it cannot be done."""
    brands = [run.job.get("company", "")]
    email = run.email
    login_url = run.page.url
    first = _identifier_first(run, host, since)   # e-mail-first portals (Amazon Jobs): code + new password
    if first is not False:
        if first is None:   # restart from the JOB link: its Apply button opens a sign-in with the portal's own session parameters (the bare login address showed an empty page)
            run.page.goto(run.job.get("url") or login_url, wait_until="domcontentloaded", timeout=40000)
            run.settle(1200)
        return first
    # 1) the user name
    username = getattr(run, "usernames", {}).get(host, "")
    if not username:
        run.log("account recovery: asking the portal for the user name")
        # Workday (and similar) accounts are keyed by the e-mail: there is no user-name flow to try (it cost 3 minutes of waiting for a mail that never comes)
        has_user_link = False if re.search(r"myworkday(jobs|site)\.com$", host) else _click_text(run.page, LINK_USER)
        if not has_user_link:
            # Workday, Greenhouse-style and most modern portals have no "forgot user name": the e-mail IS the user name. Go straight to the password reset.
            run.log("account recovery: no 'forgot user name' link: the e-mail is the user name")
            got = None
            t0 = time.time()
        else:
            t0 = time.time() - 30
            if not _fill_and_submit(run, {"email": email}):
                return "needs_you", f"{host}: couldn't submit the 'forgot user name' form"
            got = mail.wait_mail(host, t0, brands, minutes=2, pattern=r"user ?name\s*(is|:|=)|(forgot|forgotten|reminder|recover)\w*.{0,40}user ?name")
        if got and not re.search(r"locked|suspend|disabled", got[0], re.I):
            m = USER_IN_MAIL.search(got[1])
            username = (m.group(1).strip(".,;:") if m and m.group(1).lower() not in NOT_A_NAME else "")
        if username:
            run.log("account recovery: got the user name from the mail")
        else:
            # no user-name mail (Taleo sends none for some accounts): many portals use the email itself as the user name,
            # and "this user name cannot be used to create a candidate" said exactly that
            username = email
            run.log("account recovery: no user-name mail, trying the email as the user name")
        run.usernames = {**getattr(run, "usernames", {}), host: username}
        if has_user_link:   # only the user-name flow left the sign-in page
            run.page.goto(login_url, wait_until="domcontentloaded", timeout=40000)
            run.settle(800)
    # 2) the password reset link. A reset mail from the last 20 minutes is REUSED (every request mails the owner and the newest
    #    code replaces the older ones: Nov 18, five reset mails in a row from repeated runs).
    RESET_PAT = r"https?://\S*(reset|password|passwd|forgot|access)\S*"
    got = mail.wait_mail(host, time.time() - 1200, brands, minutes=0.05, pattern=RESET_PAT)
    if got:
        run.log("account recovery: a recent reset email is already in Gmail, using it (no new request)")
    else:
        if not brain.budget_left(host, "reset"):
            return "needs_you", f"{host}: a password-reset e-mail was already requested today and no usable one is in Gmail: not requesting another (every request replaces the code and mails you)"
        run.log("account recovery: asking the portal to reset the password")
        snap = snapshot(run.page)
        if not any(LINK_PASS.search(b["text"]) for b in snap["buttons"]) and not _click_text(run.page, LINK_PASS):
            return "needs_you", f"{host}: no 'forgot password' link found"
        _click_text(run.page, LINK_PASS) if "password" not in run.page.url.lower() else None
        run.settle(800)
        t1 = time.time() - 30
        if not _fill_and_submit(run, {"user name": username, "username": username, "email": email}):
            return "needs_you", f"{host}: couldn't submit the 'forgot password' form"
        brain.ledger_add(host, "reset")   # charged only now: the form really went out (a failed attempt used to burn the whole day's allowance)
        got = mail.wait_mail(host, t1, brands, minutes=6, pattern=RESET_PAT)
    link = ""
    if got:
        urls = [u.rstrip(".,;)") for u in re.findall(r"https?://[^\s\"'<>)]+", got[1]) if re.search(r"reset|password|passwd|forgot|access", u, re.I) and not mail.BAD_LINK.search(u)]
        link = urls[0] if urls else ""
    if not link:
        req = cloud.otp_request(0, "link", f"{host}: open the password-reset email and send me its link", host)
        link = cloud.otp_wait(req, 0, 8) or ""
    if not link.startswith("http"):
        return "needs_you", f"{host}: the password-reset email didn't arrive (or no link in it)"
    # 3) the new password. Taleo's mail carries a temporary ACCESS CODE: sign in with user name + that code, then it asks for the
    #    code again plus the new password twice. Other portals open a "set new password" page straight from the link.
    run.log("account recovery: opening the reset link")
    access = ""
    if got:
        found = ACCESS_CODE.findall(got[1])   # "Password / Access Code : <code>": the LAST labelled value is the code
        access = found[-1].strip(".,;") if found else ""
    run.page.goto(link, wait_until="domcontentloaded", timeout=40000)
    run.settle(1000)
    pws = cloud.passwords_for(host)
    if access:
        snap = snapshot(run.page)
        for f in snap["fields"]:
            lab = f"{f['label']} {f['name']}".lower()
            if f["kind"] == "password":
                act.set_text(run.page, locate(snap, f["id"]), access)
            elif f["kind"] in ("text", "email") and not f["value"] and ("user" in lab or "mail" in lab):
                act.set_text(run.page, locate(snap, f["id"]), username)
        btn = next((b for b in snap["buttons"] if re.match(r"^(sign ?in|log ?in|login|continue|next|ok|submit)$", b["text"].strip(), re.I) and not b["disabled"]), None)
        if not btn:
            return "needs_you", f"{host}: the access-code sign-in page has no sign-in button I know"
        run.log("account recovery: signing in with the access code from the mail")
        act.click(run.page, locate(snap, btn["id"]))
        run.settle(1500)
    for idx, pw in enumerate(pws):   # the .env password first; if the portal rejects it (rules), the derived one
        snap = snapshot(run.page)
        pw_fields = [f for f in snap["fields"] if f["kind"] == "password"]
        if not pw_fields:
            break
        if access and len(pw_fields) >= 3:   # access code, new password, confirm
            values = [access, pw, pw] + [pw] * (len(pw_fields) - 3)
        else:
            values = [pw] * len(pw_fields)
        for f, val in zip(pw_fields, values):
            act.set_text(run.page, locate(snap, f["id"]), val)
        for f in snap["fields"]:   # a "user name / email" box on the same page
            lab = f"{f['label']} {f['name']}".lower()
            if f["kind"] in ("text", "email") and not f["value"] and ("user" in lab):
                act.set_text(run.page, locate(snap, f["id"]), username)
            elif f["kind"] in ("text", "email") and not f["value"] and "mail" in lab:
                act.set_text(run.page, locate(snap, f["id"]), email)
        btn = _submit_button(snap)
        if not btn:
            run.log("account recovery: new-password page buttons: " + ", ".join(b["text"][:24] for b in snap["buttons"][:10]) + " | fields: " + ", ".join(f"{f['kind']}:{f['label'][:20]}" for f in snap["fields"][:8]))
            return "needs_you", f"{host}: the new-password page has no submit button I know"
        act.click(run.page, locate(snap, btn["id"]))
        run.settle(1500)
        after = snapshot(run.page)
        if after["errors"] and idx + 1 < len(pws):
            run.log("account recovery: the portal refused that password, trying the other one")
            continue
        if after["errors"]:
            return "needs_you", f"{host}: the portal refused the new password"
        run.pw_override = {**getattr(run, "pw_override", {}), host: pw}
        run.log("account recovery: new password set")
        break
    else:
        return "needs_you", f"{host}: couldn't set a new password"
    run.page.goto(login_url, wait_until="domcontentloaded", timeout=40000)
    run.settle(800)
    return None
