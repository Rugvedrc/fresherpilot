"""What kind of page is this? Plain rules over the snapshot (no AI)."""
from __future__ import annotations

import re

SUBMITTED = re.compile(r"(application (has been |was |is )?(successfully )?(submitted|received|sent)|application sent|applied successfully|successfully applied to|thank you for (applying|your application|submitting)|successfully (applied|submitted)|"
                       r"we('| ha)ve received your application|you('ve| have) (successfully )?applied (to|for) (this|the) (job|position|role)|you('ve| have) (successfully )?applied[.!]|your application (is|has been) (complete|submitted|received)|application complete)", re.I)
CLOSED = re.compile(r"(no longer (accepting|available|open)|position (has been |is )?(filled|closed)|job (is |has been )?(closed|expired|removed|no longer)|"
                    r"(this )?(job|position|requisition|posting) (is )?(no longer|not) (available|active|open)|has (been )?expired|applications? (are |is )?closed|"
                    r"not currently accepting|page (you are looking for )?(cannot|can't|could not) be found|(page|job|job listing|listing|posting|vacancy|opening|position|requisition) (you are looking for )?(doesn't|does not|no longer) exists?|404|job not found|vacancy (is )?closed)", re.I)
ALREADY = re.compile(r"(you('ve| have) already applied|already applied (for|to) this|applied \d+ (minute|hour|day|week|month)s? ago|application submitted \d+|you applied (on|for)(?! any)(?![^.?]{0,140}\?)|you have previously applied|application (already )?(exists|in progress)|already submitted an application)", re.I)
BLOCKED = re.compile(r"(access denied|you have been blocked|request unsuccessful|pardon our interruption|unusual traffic|are you a robot|verify you are (a )?human|"
                     r"checking your browser|just a moment|attention required|press (&|and) hold|security check|"
                     r"access is temporarily restricted|detected unusual activity from your (device|network)|additional verification required)", re.I)
OTP_LABEL = re.compile(r"(verification|security|one[- ]?time|confirmation|activation|passcode|otp|authenticat)\w* ?(code|pin|password|number)?|^code$|enter (the )?code|6[- ]digit", re.I)
VERIFY_EMAIL = re.compile(r"(verify your email|check your (e-?mail|inbox)|we('| ha)ve sent (you )?(an )?(e-?mail|a link|a verification)|confirmation (e-?mail|link)|activate your account|"
                          r"click (on )?the link (in|we)|email (has been|was) sent|verification (e-?mail|link) (has been |was )?sent)", re.I)
APPLY_WORDS = re.compile(r"^(apply( now| here| for this job| for job| to this job| online| externally)?|apply manually|autofill with (my )?resume|start (your )?application|i'?m interested|apply (on|at|via|through) (the )?(company|employer)( (career|careers))?( site| website| page)?|apply (externally|on website)|"
                         r"easy apply|submit (your )?application|begin application|apply with (linkedin|resume)|use my last application|quick apply|apply for this position)$", re.I)
FINAL = re.compile(r"^(submit( your| my| the)?( application)?|send application|finish( application)?|apply|apply now|complete application|confirm( and submit)?|review and submit|submit & apply|agree and submit)$", re.I)
NEXT = re.compile(r"^(save (and|&) continue|next|continue|proceed|save and next|next step|go to next|continue to .+|save & next|save|review|next page|continue application)$", re.I)
SIGNIN_BTN = re.compile(r"^(sign ?in|log ?in|login|submit)$", re.I)
CREATE_BTN = re.compile(r"(create (an )?account|register|sign ?up|join now|get started)", re.I)


REQUEST_CODE = re.compile(r"^(get|send|request|generate|email|e-mail|resend)( me)?( an?| the| my)? (otp|code|verification code|one[- ]?time (code|password|pin)|passcode|pin)\b", re.I)


def classify(s: dict) -> str:
    text = s["text"]
    low = text.lower()
    fields = s["fields"]
    pw = [f for f in fields if f["kind"] == "password"]
    fillable = [f for f in fields if f["kind"] not in ("file",)]

    # multi-factor page (Taleo: "Access Code. Required", the code is emailed after a correct password): ONE code-labelled field, even when
    # it is a masked (password) input, and no other labelled field
    code_like = [f for f in fields if re.search(r"(access|verification|security|authentication|one[- ]?time|confirmation|sign[- ]?in|login) ?code|\botp\b|passcode", f"{f['label']} {f['name']}", re.I)]
    others = [f for f in fields if f not in code_like and f["label"].strip() and f["kind"] not in ("file",)]
    digit_boxes = len(code_like) >= 4 and all(f.get("maxlength") == 1 for f in code_like)   # Amazon: six one-digit boxes, all labelled "Enter verification code"
    if (len(code_like) == 1 or digit_boxes) and not others and not re.search(r"(new|confirm|re-?enter|current|old) ?password", " ".join(f["label"] for f in fields), re.I):
        return "otp"
    if any(re.search(r"not a robot|captcha|are you human|verify you are human|i am human", f"{f['label']} {f['name']}", re.I) for f in fields)             or any(re.search(r"captcha|security code image|refresh (the )?image", b["text"], re.I) for b in s["buttons"]):   # an unlabelled code box next to "Load new CAPTCHA" (Zoho Recruit)
        return "captcha"   # a visible "I'm not a robot" box (Indeed's final page, many forms): only the owner can tick it
    if s.get("captcha") and len(fillable) <= 4 and not any(f["kind"] == "textarea" for f in fillable):
        if BLOCKED.search(text) or len(text) < 400:
            return "captcha"
    if BLOCKED.search(text[:600]) and len(fillable) == 0:
        return "blocked"
    # "submitted" only when nothing is left to press: a review page that merely mentions submitting must not count
    forward = [b for b in s["buttons"] if not b["disabled"] and (FINAL.match(b["text"]) or NEXT.match(b["text"]) or re.match(r"^(submit|continue|next|review)\b", b["text"], re.I))]
    done_url = bool(re.search(r"(post-?apply|confirm|thank|success|submitted|applied)", s.get("url", ""), re.I))
    reviewing = any(re.match(r"^review\b", h.strip(), re.I) for h in s["headings"]) or "review" in s.get("url", "").lower()
    if SUBMITTED.search(text) and not forward and not reviewing and (done_url or not [f for f in fields if f["kind"] != "checkbox"]):
        return "submitted"
    strong = re.search(r"you('ve| have) already applied|already applied (for|to) this|already submitted an application", text, re.I)
    open_form = len([f for f in fillable if f['kind'] != 'checkbox']) >= 6   # a big empty form is not an 'already applied' page (Micron asks 'Have you applied on any previous occasions?')
    # a page with password boxes is a sign-in / create-account page (Workday LSEG, Nov 18: its privacy text matched ALREADY and a job was reported applied)
    if (ALREADY.search(text) and (strong or not (open_form or pw or len(fillable) >= 2 or re.search(r"step \d+ of \d+", text, re.I)))) or any(re.match(r"^(\W*)(applied|already applied|application submitted|view (my )?application)(\W*)$", b["text"], re.I) for b in s["buttons"]):
        return "already_applied"   # Indeed / Naukri show a greyed "Applied" button
    if CLOSED.search(text) and len(fillable) < 3 and not any(APPLY_WORDS.match(b["text"]) for b in s["buttons"] if not b["disabled"]):
        return "closed"

    if re.search(r"(user ?name (cannot|can'?t|can not) be used|user ?name (is )?(already )?(taken|in use|not available|exists)|already (an )?account|account (already )?exists|already registered|already have an account (with|for) (this|that) e-?mail|e-?mail (is )?already (in use|registered|exists)|this e-?mail (address )?is (not available|unavailable|taken))", low) and not any(f["kind"] == "password" for f in fields):
        return "account_exists"
    # one-time code: a single short input labelled like a code, or autocomplete=one-time-code, or several single-digit boxes
    boxes = [f for f in fillable if f["kind"] in ("text", "number", "code", "tel")]
    # Micron puts autocomplete="one-time-code" on EVERY text box of its 34-field form (to stop autofill): trust it only on a small page
    if any(f["autocomplete"] == "one-time-code" for f in boxes) and len(boxes) <= 6:
        return "otp"
    if boxes and not pw and len(boxes) <= 8:
        digits = [f for f in boxes if f["maxlength"] == 1]
        if len(digits) >= 4:
            return "otp"
        # Oracle Cloud HCM (Nov 26: Coherent, NOV): 6 boxes "Enter verification code digit N" WITHOUT maxlength=1 -> read as unknown facts,
        # "Needs a fact I don't have" / the runner hung until killed. Several boxes labelled as a code = a one-time-code step.
        coded = [f for f in boxes if OTP_LABEL.search(f"{f['label']} {f['name']} {f['placeholder']}")]
        if len(coded) >= 4:
            return "otp"
        if len(boxes) == 1 and OTP_LABEL.search(f"{boxes[0]['label']} {boxes[0]['name']} {boxes[0]['placeholder']}") and re.search(r"code|otp|pin|verif", f"{boxes[0]['label']} {boxes[0]['name']} {boxes[0]['placeholder']} {low[:400]}", re.I):
            return "otp"
    # a "Get OTP" / "Send code" button = a one-time-code step, never "open the link in your e-mail" (Nov 24 Roche: read as verify_email, the runner
    # fetched an old mail link, landed on the job page, pressed Apply again: 5 loops, 4.5 min)
    if not pw and len(fillable) <= 3 and any(REQUEST_CODE.match(b["text"].strip()) for b in s["buttons"] if not b["disabled"]):
        return "otp"
    if VERIFY_EMAIL.search(text[:1500]) and len(fillable) <= 2 and not pw:
        return "verify_email"

    if len(pw) == 1 and len(fillable) == 1 and re.search(r"passcode|verification code|one[- ]?time|security code|\botp\b|code (was )?sent|enter (the |your )?code|pin", f"{pw[0]['label']} {pw[0]['name']} {low[:700]}"):
        return "otp"   # the code box is masked (type=password) on some portals
    if pw:
        # One password box on a page TITLED "Sign In" is a sign-in page even when it also offers "New user / Create an
        # account" (Wipro/Taleo: the engine took it for a sign-up page and kept pressing Create account, Nov 18).
        titled_signin = bool(re.search(r"\b(sign ?in|log ?in|login)\b", s["title"].lower())) and not re.search(r"create|register|sign ?up|new (user|account)", s["title"].lower())
        if len(pw) >= 2 or not titled_signin and CREATE_BTN.search(" ".join(h for h in s["headings"]) + " " + " ".join(b["text"] for b in s["buttons"] if not b["link"])):
            if len(pw) >= 2 or re.search(r"create (an )?account|register|sign ?up|new (user|account)", " ".join(s["headings"]).lower() + " " + s["title"].lower()):
                return "create_account"
        return "signin"
    if re.search(r"^(sign ?in|log ?in)\b", " ".join(s["headings"]).lower()) and any(f["kind"] in ("email", "text") for f in fillable) and len(fillable) <= 3:
        return "signin"   # email-first sign-in (password on the next page)

    searchy = re.compile(r"search|keyword|location|filter|find (a )?jobs?|job title|query|requisition|city, state|postcode|what|where", re.I)
    appf = [f for f in fillable if f["kind"] != "checkbox" and not searchy.search(f"{f['label']} {f['name']} {f['placeholder']}")]
    if any(APPLY_WORDS.match(b["text"]) for b in s["buttons"] if not b["disabled"]) and len(appf) < 2 and not any(f["kind"] in ("file", "textarea", "radio") for f in fields):
        return "job_detail"   # a job page whose only inputs are the site's search boxes
    real = [f for f in fillable if f["kind"] not in ("checkbox",) or f["required"]]
    if len(real) >= 2 or any(f["kind"] in ("textarea", "file", "select", "radio", "combo") for f in fields):
        return "form"
    if re.search(r"(^|\.)(linkedin|naukri|indeed|internshala|wellfound|foundit)\.", s["host"] if "host" in s else "") and \
            any(re.match(r"^(sign ?in|log ?in|login|join now|sign in with email|continue with email)$", x["text"], re.I) for x in s["buttons"]) and \
            not any(APPLY_WORDS.match(x["text"]) for x in s["buttons"]):
        return "signin"   # a job portal page that only offers Sign in / Join now: the Chrome profile is logged out
    if any(APPLY_WORDS.match(b["text"]) for b in s["buttons"]):
        return "job_detail"
    if fields:
        return "form"
    if any(FINAL.match(b["text"]) or NEXT.match(b["text"]) for b in s["buttons"]):
        return "form"
    return "unknown"
