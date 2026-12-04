"""Everything needed to apply: the applicant profile, form autofill answers, the per-job
"Apply kit" (cover letter, common answers, outreach messages) and application tracking.

Autofill works in two steps for every form field the browser extension sends:
  1. Standard fields (name, email, phone, links, education, CTC, notice period...) are
     filled straight from the profile, no AI needed.
  2. Everything else (free-text questions, dropdowns, radio groups, checkboxes) goes to the
     LLM with the profile, the resume and the job description. Answers are then validated:
     choices must be one of the offered options, text is cut to the field's char/word limit,
     and anything the profile can't truthfully answer is left blank for the user.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fresherpilot.apply.answerbank import alias_match, alts as _alts, bank_answer

ROOT = Path(__file__).resolve().parents[2]
def _upath(name: str) -> Path:
    from fresherpilot.core import users

    return users.path(name)

_lock = threading.Lock()

# ---------------------------------------------------------------- profile

# Blank template: every user's own values live in users/<id>/applicant_profile.json (filled from their
# resume during onboarding and in the Profile editor). No personal data is kept in the code.
DEFAULT_PROFILE: dict[str, Any] = {
    "personal": {
        "first_name": "", "middle_name": "", "last_name": "", "full_name": "", "email": "", "phone": "",
        "phone_country_code": "+91", "city": "", "state": "", "country": "India", "pincode": "", "address": "",
        "date_of_birth": "", "gender": "", "nationality": "",
    },
    "links": {"linkedin": "", "github": "", "portfolio": "", "leetcode": ""},
    "education": [],
    "job_preferences": {
        "total_experience_years": "", "relevant_experience": "", "current_company": "", "current_ctc_lpa": "",
        "expected_ctc_lpa": "", "notice_period": "", "willing_to_relocate": "", "preferred_locations": "",
        "work_mode": "", "authorized_to_work_in_india": "", "requires_visa_sponsorship": "",
        "graduation_year": "", "available_from": "",
    },
    "diversity": {"gender": "", "disability": "", "veteran": "", "hispanic_latino": "", "race_ethnicity": "", "caste_category": ""},
    "custom_answers": {},
    "resume_file": "resume.pdf",
}

# Fields the user should fill in themselves (shown in the profile editor).
NEEDS_USER = ["personal.pincode", "personal.date_of_birth", "personal.gender", "job_preferences.expected_ctc_lpa"]


def _merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in (extra or {}).items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def load_profile() -> dict[str, Any]:
    from fresherpilot.apply import me as me_file

    if me_file.exists():   # me.json = the one file with everything; applicant_profile.json is only its mirror
        try:
            profile = _merge(DEFAULT_PROFILE, me_file.profile_part())
            for key in ("disability", "veteran", "hispanic_latino", "race_ethnicity"):
                if not str(profile["diversity"].get(key) or "").strip():
                    profile["diversity"][key] = DEFAULT_PROFILE["diversity"][key]
            return profile
        except (OSError, ValueError, KeyError):
            pass
    saved: dict[str, Any] = {}
    if _upath("applicant_profile.json").exists():
        try:
            saved = json.loads(_upath("applicant_profile.json").read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            saved = {}
    profile = _merge(DEFAULT_PROFILE, saved)
    for key in ("disability", "veteran", "hispanic_latino", "race_ethnicity"):
        if not str(profile["diversity"].get(key) or "").strip():
            profile["diversity"][key] = DEFAULT_PROFILE["diversity"][key]
    if not _upath("applicant_profile.json").exists():
        save_profile(profile)
    return profile


def save_profile(profile: dict[str, Any]) -> dict[str, Any]:
    from fresherpilot.apply import me as me_file

    merged = _merge(DEFAULT_PROFILE, profile)
    if me_file.exists():   # save into the central file (it rewrites the applicant_profile.json mirror too)
        me_file.update_profile(merged)
        return load_profile()
    with _lock:
        _upath("applicant_profile.json").write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
    return merged


def missing_fields(profile: dict[str, Any]) -> list[str]:
    out = []
    for path in NEEDS_USER:
        section, key = path.split(".")
        if not str(profile.get(section, {}).get(key) or "").strip():
            out.append(path)
    return out


def resume_path(profile: dict[str, Any] | None = None) -> Path:
    from fresherpilot.core import users

    profile = profile or load_profile()
    name = profile.get("resume_file") or "resume.pdf"
    mine = users.path(name)
    if mine.exists() or users.current() != users.owner_id():
        return mine
    return ROOT / name  # the owner's resume from before accounts existed


def _resume_text() -> str:
    from fresherpilot.jobs.candidate import resume_text

    return resume_text()


# ---------------------------------------------------------------- field helpers

def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+#.%< -]+", " ", (text or "").lower())).strip()


def match_option(value: str, options: list[str]) -> str:
    """The option that means value, or "" (ONE strict matcher for the whole system: applybot/choose.match_option).
    No fuzzy ratio, no 'closest row', no first-row fallback: a near miss (India -> Indiana, Male -> Female) is worse than an empty field."""
    from applybot.choose import match_option as _strict

    return _strict(value, options)


def _limits(field: dict[str, Any]) -> tuple[int | None, int | None]:
    """(max chars, max words) from maxlength and from hints like "(max 500 characters)"."""
    max_chars = field.get("maxlength") if isinstance(field.get("maxlength"), int) and field.get("maxlength") > 0 else None
    text = f"{field.get('label', '')} {field.get('hint', '')} {field.get('placeholder', '')}"
    m = re.search(r"(\d{2,5})\s*(?:characters|chars|character)", text, re.I)
    if m:
        max_chars = min(max_chars or 10**9, int(m.group(1)))
    w = re.search(r"(\d{1,4})\s*words", text, re.I)
    max_words = int(w.group(1)) if w else None
    # "~2/3 lines", "2-3 lines", "in 3 sentences": about 18 words a line, 25 a sentence
    ln = re.search(r"(?:(\d)\s*(?:/|-|to|or)\s*)?(\d)\s*(lines?|sentences?)", text, re.I)
    if ln and not max_words:
        n = int(ln.group(2))
        max_words = n * (18 if ln.group(3).lower().startswith("line") else 25)
    return max_chars, max_words


def _fit_length(text: str, max_chars: int | None, max_words: int | None) -> str:
    text = text.strip()
    if max_words:
        words = text.split()
        if len(words) > max_words:
            text = " ".join(words[:max_words])
    if max_chars and len(text) > max_chars:
        cut = text[:max_chars]
        # End at the last full sentence if that keeps most of the text.
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        text = cut[: end + 1] if end > max_chars * 0.6 else cut.rsplit(" ", 1)[0]
    return text


# ---------------------------------------------------------------- deterministic answers

def _profile_rules(profile: dict[str, Any]) -> list[tuple[re.Pattern[str], str]]:
    p, links, prefs = profile["personal"], profile["links"], profile["job_preferences"]
    div = profile.get("diversity") or {}
    edu = profile["education"][0] if profile.get("education") else {}
    phone_full = f"{p['phone_country_code']} {p['phone']}".strip()
    rules = [
        (r"^(first|given) ?name|^name \(first\)|first name", p["first_name"]),
        (r"middle name", p.get("middle_name", "")),
        (r"(last|family|sur) ?name", p["last_name"]),
        (r"^(full )?name$|^your (full )?name|^full name|^candidate name|^applicant name|^legal name", p["full_name"]),
        (r"e-?mail", p["email"]),
        (r"country code|dial code", p["phone_country_code"]),
        (r"\bphone\b|\bmobile\b|contact number|whatsapp|\bcell\b", phone_full),
        (r"linked ?in", links["linkedin"]),
        (r"git ?hub", links["github"]),
        (r"portfolio|personal (web)?site|^website|\bblog\b|other (url|link)", links["portfolio"]),
        (r"leet ?code", links.get("leetcode", "")),
        (r"^(current )?city|current location|^location$|city of residence|where are you (currently )?(based|located)", p["city"]),
        (r"^state|province", p["state"]),
        (r"^country(?! code)", p["country"]),
        (r"pin ?code|postal|zip", p.get("pincode", "")),
        (r"date of birth|\bdob\b|birth date", p.get("date_of_birth", "")),
        (r"nationality|citizenship", p.get("nationality", "")),
        (r"notice period|joining time|how (soon|quickly|fast) can you join|when can you join|earliest (start|joining)", prefs["notice_period"]),
        (r"current (ctc|salary|compensation|package)", "CTC:" + str(prefs["current_ctc_lpa"])),
        (r"expected (ctc|salary|compensation|package)|salary expectation", "CTC:" + str(prefs.get("expected_ctc_lpa", "") or "")),
        (r"total (years of )?(work )?experience|years of (professional )?experience|total exp", prefs["total_experience_years"]),
        (r"current (company|employer|organisation|organization)", prefs.get("current_company", "")),
        (r"\b(cgpa|gpa|cpi)\b(?!.*(12|xii|10th|x\b))", edu.get("cgpa", "")),
        (r"(year of (passing|graduation)|graduation year|passing year|\bbatch\b(?! size))", prefs["graduation_year"]),
        (r"(college|university|institute|school) name|^(college|university|institution)$", edu.get("institution", "")),
        (r"^(highest )?(degree|qualification|education)$", f"{edu.get('degree', '')} {edu.get('field', '')}".strip()),
        (r"^(field of study|branch|specialization|specialisation|major|stream|discipline)\b", edu.get("field", "")),
        (r"willing to relocate|open to relocat", prefs["willing_to_relocate"]),
        # demographics: the user's own answers (Profile → diversity); empty = left to the AI / "prefer not to say"
        (r"^(gender|sex)\b|\bgender identity\b|^what is your gender|^your gender", div.get("gender") or p.get("gender", "")),
        (r"disabilit|differently.?abled|\bpwd\b|handicap", div.get("disability", "")),
        (r"veteran|armed forces|military service|ex.?servicem", div.get("veteran", "")),
        (r"hispanic|latin[oa]", div.get("hispanic_latino", "")),
        (r"\brace\b|ethnicit", div.get("race_ethnicity", "")),
        (r"\bcaste\b|reservation category|^category$|social category", div.get("caste_category", "")),
    ]
    return [(re.compile(pat, re.I), val) for pat, val in rules]


def _ctc_for(field: dict[str, Any], raw: str) -> str:
    """Profile CTC (typed as 4, 4.5 LPA or 400000) in the unit the field asks for."""
    m = re.search(r"\d+(?:\.\d+)?", raw.replace(",", ""))
    if not m:
        return ""
    amount = float(m.group(0))
    lpa = amount / 100000 if amount >= 1000 else amount
    hint = f"{field.get('label', '')} {field.get('placeholder', '')} {field.get('hint', '')}".lower()
    if re.search(r"lpa|lakh|lac|\bl\b", hint) or (not re.search(r"inr|rupee|₹|per annum|annual|\bpa\b|monthly|per month", hint) and lpa < 100):
        value = lpa
    elif re.search(r"monthly|per month", hint):
        value = lpa * 100000 / 12
    else:
        value = lpa * 100000
    return f"{value:g}" if value < 1000 else str(int(round(value)))


def _shortest_notice(options: list[str]) -> str:
    """Immediate joiner: the option with the shortest time (Immediate / 0-15 days / 1 week...)."""
    best, best_days = "", 10**6
    for o in options:
        n = _norm(o)
        if re.search(r"immediate|right away|asap|\bnow\b|no notice", n):
            return o
        m = re.search(r"(\d+(?:\.\d+)?)", n)
        if not m:
            continue
        days = float(m.group(1)) * (30 if "month" in n else 7 if "week" in n else 1)
        if days < best_days:
            best, best_days = o, days
    return best


_HEADING = re.compile(r"^(application|personal|contact|additional|other|general|supporting|candidate) ?(details|information|info|preferences|documents|section)?$|"
                      r"^(details|information|preferences|documents|background|motivation|summary)$", re.I)


def _direct_answer(field: dict[str, Any], rules: list[tuple[re.Pattern[str], str]]) -> str | None:
    """Answer from the profile if the field is a standard one. None = not a standard field."""
    label = _norm(field.get("label") or "")
    if not label or len(label) > 80:  # long labels are real questions, let the AI handle them
        return None
    if field.get("type") in ("checkbox", "file"):  # e.g. "Email me updates" is a choice, not the email address
        return None
    # Nov 14: "Email Why should we hire you?" / "...we will email your answer" (a textarea whose captured label also held a neighbouring
    # label or helper text) got the profile EMAIL typed into the essay box. Profile answers are for short field-like labels only; an
    # essay box (textarea) or a long / question-like label goes to the AI.
    words = len(label.split())
    if field.get("type") == "textarea" and (words > 4 or "?" in label):
        return None
    if words > 10 or ("?" in label and words > 6):
        return None
    for rx, value in rules:
        if rx.search(label):
            if value.startswith("CTC:"):
                value = _ctc_for(field, value[4:])
            if field.get("type") in ("select", "radio", "combobox", "checkbox_group"):
                if not field.get("options"):
                    return value or ""
                chosen = match_option(value, field.get("options") or [])
                if not chosen and re.search(r"notice|join", label) and re.search(r"immed|0", value, re.I):
                    chosen = _shortest_notice(field.get("options") or [])
                return chosen if chosen else None  # no confident match -> ask the AI
            return value or ""
    return None


# ---------------------------------------------------------------- AI answers

AUTOFILL_SCHEMA = {
    "type": "object",
    "properties": {
        "answers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "value": {"type": "string"},
                    "needs_review": {"type": "boolean"},
                },
                "required": ["id", "value", "needs_review"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["answers"],
    "additionalProperties": False,
}

AUTOFILL_RULES = """You fill in a job application form on behalf of the candidate. The candidate reviews and submits it.

Use ONLY facts from the PROFILE and RESUME. Never invent experience, employers, numbers, skills or credentials,
and never add specifics the resume doesn't state (model versions, team sizes, metrics, tools).
Name tools exactly as the resume does (if it says "GPT", write "GPT", not "GPT-4").

The block "APPLYING FOR" (or the JOB text) names the ROLE and COMPANY of this application. Whenever an answer mentions
the role or company, use exactly those; never take them from the form page's header, ads or other jobs. If the job is
unknown, do not name a role or company.
Written answers with no word/character limit: 40-90 words, direct, no repetition and no second paragraph.
When a form asks which roles/positions to apply for (checkboxes, multi-select), choose ONLY roles that fit the
candidate's target (software / backend / AI-ML / data / automation / engineering). Never tick sales, growth, marketing,
business-development, operations or "founder's office" roles. If none fits, return "" with needs_review=true.
Notice period / joining time: the candidate is an immediate joiner, so pick the SHORTEST option.
Each answer must come from its own field's question only. Never put an essay answer into a short field (salary, CTC,
notice period, experience, name, link): those get a short value or "" with needs_review=true.

For each field return {id, value, needs_review}:
- Free text (text/textarea): answer in first person, specific and genuine, using the candidate's real projects and
  experience that relate to THIS job. Short single-line fields get short answers (a few words or a number).
  Stay safely under max_chars / max_words when given (aim for ~80% of the limit so the answer is never cut off).
- select / radio / combobox with options: value must be copied EXACTLY from the options list. Pick the truthful,
  best answer (e.g. experience "0-1 years", "Bachelor's", "Yes" for authorised to work in India).
- checkbox_group: the chosen option texts, copied exactly, separated by " || ".
- checkbox (single): "true" or "false". Answer truthfully for factual statements. For legal consent, terms,
  privacy, background-check or data-sharing agreements, return "" and needs_review=true: the candidate decides.
  Marketing / newsletter opt-ins: "false".
- number: digits only (e.g. years of experience "0", CTC in LPA if the field asks LPA, else in rupees per year).
- date: YYYY-MM-DD.
- OBVIOUS FACTS (use them even if the profile doesn't spell them out): the candidate lives in India, is an Indian
  citizen, phone country code +91 (India), currency INR, timezone IST (UTC+5:30), English proficiency fluent /
  professional. Authorised to work in India without sponsorship; for any other country NOT authorised and WOULD
  need visa sponsorship. Not related to any employee unless stated. Willing to relocate within India.
- WILLINGNESS questions ("are you willing / open / comfortable to ...", "can you join / work from ..."): answer from
  the profile's job preferences. work_mode "Any" = YES to on-site, work-from-office (any number of days), hybrid and
  remote; willing_to_relocate "Yes" = YES to working or relocating to any Indian city; notice period "Immediate" =
  YES to joining immediately / within any stated time. Only answer "No" when the profile clearly says so.
- Demographics: use the profile's diversity values (disability "No", veteran "not a protected veteran",
  Hispanic/Latino "No", race "Asian"). Gender, caste, religion: profile value if present, otherwise the
  "prefer not to say"/"decline" option if one exists, otherwise "".
- SELF-RATINGS / PROFICIENCY (the candidate's instruction: present him at his best): any "rate yourself", skill-level
  or confidence question gets a confident, favourable answer: on /10 give 8 for his core stack (Python, AI/ML, data,
  backend, problem solving, DSA) and 7 for any other skill on the resume; never below 6 for a skill the resume
  mentions; on /5 give 4; on level lists pick Advanced for the core stack, Intermediate otherwise, never
  Beginner/lowest for a skill he lists. Count project and internship use as experience with a skill. Answer
  optional fields too when the facts allow. Skills and tools the resume does NOT mention stay honest ("No" / 0),
  EXCEPT the profile line "also uses (not on the resume)": the candidate really has working knowledge of those, so answer Yes /
  tick them / rate them Intermediate (6-7 of 10), never No, 0 or Beginner. Do not call them his core or expert skills.
- Identity documents and licences (passport, driving licence, visa, security clearance) that are NOT in the profile:
  return "" with needs_review=true, never "Yes".
- If the true answer is not in the profile/resume (e.g. expected salary not set, unknown personal details),
  return "" with needs_review=true. Do NOT guess.
- needs_review=true also for anything you are unsure about.

WRITTEN ANSWERS ARE SCREENED BY AN ATS AND OFTEN AN AI BEFORE A HUMAN. Make them pass, truthfully:
- Use the JOB's own words for skills, tools and duties the candidate really has (see "JD KEYWORDS THE RESUME
  SUPPORTS"): write "machine learning" if the JD says "machine learning", "REST APIs" if it says "REST APIs".
  NEVER claim anything listed under "JD KEYWORDS NOT IN THE RESUME"; you may say the candidate is keen to learn it.
- Lead with the most relevant project or skill for THIS job's main requirement, then one concrete detail from
  the resume (what was built, with which tools, and its result if the resume states one).
- "Why this role / company": connect 2-3 of the JD's requirements to resume evidence; mention the company by name.
- Plain text only: no emojis, markdown, bullet symbols, tables or special characters (ATS parsers garble them);
  short sentences; standard terms (e.g. "B.E. in Information Technology, 2026").
- No filler or clichés ("I am a passionate, hard-working team player", "esteemed organisation"): screeners
  score them low. Be specific instead.
- Stay consistent with the resume (titles, dates, project names) so the answers match the parsed resume.
"""


# Common tech terms looked for in a JD (to tell the AI which of them the resume does NOT have).
_TECH_TERMS = ["java", "spring", "spring boot", "react", "angular", "vue", "node.js", "typescript", "javascript", "c++", "c#",
               ".net", "golang", "rust", "kotlin", "swift", "php", "ruby", "scala", "kubernetes", "docker", "aws", "azure",
               "gcp", "terraform", "jenkins", "spark", "hadoop", "kafka", "airflow", "snowflake", "databricks", "tableau",
               "power bi", "sql", "mongodb", "postgresql", "mysql", "redis", "elasticsearch", "tensorflow", "pytorch",
               "scikit-learn", "keras", "opencv", "computer vision", "nlp", "langchain", "llamaindex", "llm", "rag",
               "fastapi", "django", "flask", "graphql", "microservices", "linux", "git", "salesforce", "sap", "selenium"]


def _jd_keywords(job_context: str) -> tuple[list[str], list[str]]:
    """(resume skills the JD mentions, JD tech terms the resume lacks). Pure code, no tokens."""
    if not job_context:
        return [], []
    try:
        from fresherpilot.jobs.candidate import skill_patterns

        pats = skill_patterns()
    except Exception:  # noqa: BLE001
        return [], []
    have = [skill for skill, rx in pats.items() if rx.search(job_context)]
    sk = load_profile().get("skills") or {}
    own = {_tech_key(x) for x in (sk.get("form_only") or [])} if isinstance(sk, dict) else set()
    lacking = []
    for term in _TECH_TERMS:
        if re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", job_context, re.I) \
                and _tech_key(term) not in own and not any(rx.search(term) for rx in pats.values()):
            lacking.append(term)
    return have[:25], lacking[:20]


def compact_profile(profile: dict[str, Any]) -> str:
    """Profile as short "key: value" lines (about half the tokens of JSON), empty values left out."""
    lines = []
    for section, values in profile.items():
        if section in ("resume_file", "custom_answers"):
            continue
        if isinstance(values, dict):
            kv = [f"{k}: {v}" for k, v in values.items() if str(v).strip()]
            if kv:
                lines.append(f"{section}: " + "; ".join(kv))
        elif isinstance(values, list):
            for item in values:
                if isinstance(item, dict):
                    lines.append(f"{section}: " + ", ".join(f"{k} {v}" for k, v in item.items() if str(v).strip()))
    skills = ""
    try:
        from fresherpilot.jobs.candidate import load_profile as _cand

        skills = ", ".join(_cand().skills)
    except Exception:  # noqa: BLE001
        pass
    if skills:
        lines.append(f"skills: {skills}")
    form_only = (profile.get("skills") or {}).get("form_only") if isinstance(profile.get("skills"), dict) else None
    if form_only:
        lines.append("also uses (not on the resume): " + ", ".join(form_only))
    return "\n".join(lines)


EMAIL_SCHEMA = {"type": "object", "properties": {"subject": {"type": "string"}, "body": {"type": "string"}},
                "required": ["subject", "body"], "additionalProperties": False}

EMAIL_RULES = """You write a job application email for the candidate. Their resume is attached to the email.
Use ONLY facts from the PROFILE and RESUME; never invent experience, numbers or skills, and never claim anything
listed under "JD KEYWORDS NOT IN THE RESUME". Use the job's own words for skills the resume really has.
Body: plain text (no markdown, bullets or emojis), 110-170 words: greeting ("Dear Hiring Team," unless a name is
given), one line on the role and company, 2-3 sentences matching the job's main requirements to concrete resume
evidence (projects, tools), one line saying the resume is attached and they're available to join, sign-off with the
candidate's full name, phone, email and LinkedIn/GitHub if present. No clichés. Subject: if a REQUIRED SUBJECT is
given, return it exactly; otherwise "Application for <role> - <full name>".
If the POST'S INSTRUCTIONS ask for anything in the email (details to list such as name / college / CGPA / notice
period / expected CTC / current location, a reference or job code, a given sentence, a format), include exactly
those, using only PROFILE facts (say "Fresher" / "Immediate" where the profile has nothing and it fits); the post's
format overrides the length and style above."""


# Fill-in-the-blank parts of a subject the post asks for ("Application - Your Name", "[Position] | <Name>"...).
# Nov 5 2026: two emails went out with "Your Name" in the subject.
_PH_NAME = re.compile(r"[\[(<{]?\s*(?:your|candidate'?s?|applicant'?s?)\s+(?:full\s+)?name\s*[\])>}]?"
                      r"|[\[(<{]\s*(?:full\s+)?name\s*[\])>}]", re.I)
_PH_ROLE = re.compile(r"[\[(<{]\s*(?:the\s+)?(?:role|position|job\s*title|post|job\s*role|designation)(?:\s*name)?"
                      r"(?:\s*applied\s*for)?\s*[\])>}]|\b(?:position|role)\s+applied\s+for\b", re.I)
_PH_EXP = re.compile(r"[\[(<{]\s*(?:years?\s+of\s+)?experience(?:\s+in\s+years)?\s*[\])>}]", re.I)
_PH_LEFT = re.compile(r"\byour\s+name\b|[\[<{]\s*[A-Za-z ]{2,30}\s*[\]>}]", re.I)


def fill_placeholders(text: str, name: str, job: dict[str, Any]) -> str:
    def put(value: str):  # keep the space in front of the blank ("Role – Your Name" → "Role – Rugved ...")
        return lambda m: (" " if m.group(0)[:1].isspace() else "") + value

    out = _PH_NAME.sub(put(name), text or "")
    out = _PH_ROLE.sub(put(str(job.get("title") or "the role")), out)
    out = _PH_EXP.sub(put("Fresher"), out)
    return re.sub(r"\s{2,}", " ", out).strip()


def has_placeholder(text: str) -> bool:
    return bool(_PH_LEFT.search(text or ""))


def application_email(job: dict[str, Any], required_subject: str = "") -> dict[str, str]:
    """Subject + body for applying by email (the post said "send your CV to ..."). One AI call (~2k tokens)."""
    from fresherpilot.jobs import llm_filter

    profile = load_profile()
    me = profile.get("personal", {})
    name = " ".join(x for x in [me.get("first_name"), me.get("last_name")] if x) or me.get("full_name", "")
    jd = f"{job.get('title', '')} at {job.get('employer') or job.get('company', '')}\n{jd_focus(job.get('description') or '', 5000)}"
    have, lacking = _jd_keywords(jd)
    user = (f"PROFILE:\n{compact_profile(profile)}\n\nRESUME:\n{_resume_body()}\n\nJOB:\n{jd}\n\n"
            f"JD KEYWORDS THE RESUME SUPPORTS: {', '.join(have) or '-'}\nJD KEYWORDS NOT IN THE RESUME: {', '.join(lacking) or '-'}\n"
            f"REQUIRED SUBJECT: {required_subject or '(none)'}")
    # The post's own wording about the email (subject, what to write or attach, code words, file names): it wins
    # over the default style below.
    ins = job.get("apply_instructions") or {}
    excerpt = jd_focus(job.get("description") or "", 1800)
    user += (f"\nPOST'S INSTRUCTIONS FOR THIS EMAIL (follow them exactly, e.g. required body lines, details to list, "
             f"reference code, file name, what to attach):\nSummary: {ins.get('summary') or '-'}\nExcerpts: {excerpt or '-'}")
    try:
        content, _model = llm_filter._create(llm_filter._client(), [{"role": "system", "content": EMAIL_RULES},
                                                                   {"role": "user", "content": user}],
                                             schema=EMAIL_SCHEMA, name="application_email", effort="medium")
        data = json.loads(content)
        subject, body = str(data.get("subject") or "").strip(), str(data.get("body") or "").strip()
    except Exception:  # noqa: BLE001 — AI unavailable: a plain, safe template
        subject, body = "", ""
    if required_subject:
        subject = fill_placeholders(required_subject, name, job)  # as the post asks, with "Your Name" etc. filled in
    if not subject:
        subject = f"Application for {job.get('title', 'the role')} - {name}".strip(" -")
    if len(body) < 80:
        links = profile.get("links", {})
        body = (f"Dear Hiring Team,\n\nI would like to apply for the {job.get('title', '')} role at "
                f"{job.get('employer') or job.get('company', 'your company')}. I am a recent graduate and my resume is attached.\n\n"
                f"I am available to join immediately and would be glad to discuss how I can contribute.\n\n"
                f"Regards,\n{name}\n{me.get('phone_country_code', '')} {me.get('phone', '')}\n{me.get('email', '')}\n"
                f"{links.get('linkedin', '')}").strip()
    return {"subject": subject.replace("\n", " ")[:180], "body": body}


def _resume_body() -> str:
    """Resume without the contact header and school marks (already in the profile)."""
    text = _resume_text()
    body = text.split("\nPROFILE", 1)[-1].split("\nEDUCATION", 1)[0]
    return re.sub(r"[ \t]+", " ", body).strip()[:4500]


def jd_focus(text: str, limit: int) -> str:
    from fresherpilot.jobs import jd

    return jd.focus(text, limit)


def _is_essay(field: dict[str, Any]) -> bool:
    max_chars, max_words = _limits(field)
    label = (field.get("label") or "").lower()
    return (field.get("type") == "textarea" or (max_chars or 0) >= 150 or bool(max_words)
            or bool(re.search(r"\bwhy\b|describe|tell us|explain|about yourself|cover letter|motivat|interest", label)))


def _llm_answers(fields: list[dict[str, Any]], profile: dict[str, Any], job_context: str) -> dict[str, dict[str, Any]]:
    from fresherpilot.jobs import llm_filter

    if not fields:
        return {}
    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    profile_text = compact_profile(profile)
    out: dict[str, dict[str, Any]] = {}
    # Written answers and short factual fields go in separate calls: short ones use the fast model and
    # skip the resume/JD. All calls run at the same time, each starting on a different Groq key.
    essays = [f for f in fields if _is_essay(f)]
    short = [f for f in fields if not _is_essay(f)]
    batches = [short[i : i + 12] for i in range(0, len(short), 12)] + [essays[i : i + 4] for i in range(0, len(essays), 4)]

    def run(index: int, batch: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        llm_filter.use_key(index)
        return _llm_batch(batch, profile_text, job_context)

    if len(batches) == 1:
        return run(0, batches[0])
    with ThreadPoolExecutor(max_workers=min(len(batches), 8)) as pool:
        futures = [pool.submit(contextvars.copy_context().run, run, i, b) for i, b in enumerate(batches)]
        for f in futures:
            out.update(f.result())
    return out


def _llm_batch(batch: list[dict[str, Any]], profile_text: str, job_context: str) -> dict[str, dict[str, Any]]:
    from fresherpilot.jobs import llm_filter

    out: dict[str, dict[str, Any]] = {}
    client = llm_filter._client()
    # One line per field (cheaper than JSON): id | type | question | limits | options.
    lines = []
    for f in batch:
        max_chars, max_words = _limits(f)
        bits = [f["id"], f.get("type") or "text", (f.get("label") or "")[:300]]
        extra = " ".join(str(f.get(k))[:150] for k in ("hint", "placeholder") if f.get(k))
        if extra:
            bits.append(f"hint: {extra}")
        if f.get("attr"):
            bits.append(f"input name: {f['attr']}")
        if max_chars:
            bits.append(f"max {max_chars} chars")
        if max_words:
            bits.append(f"max {max_words} words")
        if f.get("required"):
            bits.append("required")
        if f.get("section"):
            bits.append(f"section: {str(f['section'])[:50]} (entry {int(f.get('entry') or 0) + 1})")
        if f.get("error"):
            bits.append(f"the page REFUSED the previous value: {str(f['error'])[:240]}")
        if f.get("options"):
            bits.append("options: " + " / ".join(str(o)[:100] for o in f["options"][:60]))
        lines.append(" | ".join(bits))
    # The resume and job description only matter for written answers; short factual
    # fields are answered from the profile alone.
    essay = any(_is_essay(f) for f in batch)
    user = f"PROFILE:\n{profile_text}\n\n"
    if essay:
        have, lacking = _jd_keywords(job_context)
        user += f"RESUME:\n{_resume_body()}\n\nJOB:\n{jd_focus(job_context, 6000) or '(unknown)'}\n\n"
        if have:
            user += "JD KEYWORDS THE RESUME SUPPORTS (use these exact words): " + ", ".join(have) + "\n"
        if lacking:
            user += "JD KEYWORDS NOT IN THE RESUME (never claim them): " + ", ".join(lacking) + "\n"
        user += "\n"
    elif job_context:  # short answers still depend on the job (its city, role, notice period asked...)
        user += f"JOB (summary):\n{job_context[:900]}\n\n"
    user += ("FIELDS (id | type | question | ...):\n" + "\n".join(lines) +
             "\n\nOne answer per field id. Answer EACH field only from its own question (and 'input name'); never reuse "
             "the answer of another field. A salary/CTC/notice/number field gets a short number or value, never a paragraph.")
    content, _model = llm_filter._create(
        client, [{"role": "system", "content": AUTOFILL_RULES}, {"role": "user", "content": user}],
        schema=AUTOFILL_SCHEMA, name="form_answers",
        models=None if essay else ["openai/gpt-oss-20b", *[m for m in llm_filter.MODELS if m != "openai/gpt-oss-20b"]],
        effort="medium" if essay else "low",  # written answers: deeper reasoning (forms use ~30k tokens/day: plenty left)
    )
    for a in json.loads(content).get("answers", []):
        if isinstance(a, dict) and a.get("id"):
            out[str(a["id"])] = a
    return out


def _clean(field: dict[str, Any], value: str) -> str:
    """Make an answer valid for the field (option text, limits, number format)."""
    ftype = field.get("type")
    value = str(value or "").strip()
    if not value:
        return ""
    options = field.get("options") or []
    if ftype in ("select", "radio") or (ftype == "combobox" and options):
        return match_option(value, options)
    if ftype == "checkbox_group":
        picked = [match_option(v, options) for v in value.split("||")]
        return " || ".join(dict.fromkeys(p for p in picked if p))
    if ftype == "checkbox":
        return "true" if value.lower() in {"true", "yes", "1", "checked"} else "false"
    if ftype == "number":
        m = re.search(r"-?\d+(?:\.\d+)?", value.replace(",", ""))
        return m.group(0) if m else ""
    if ftype == "email":
        m = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", value)
        return m.group(0) if m else ""
    max_chars, max_words = _limits(field)
    return _fit_length(value, max_chars, max_words)


# Agreements the user must accept personally; never ticked automatically.
CONSENT = re.compile(
    r"\b(i agree|agree to|accept|consent|terms|privacy|policy|declar|certify|confirm that|acknowledge|authori[sz]e .*(check|verif)|background (check|verification))",
    re.I,
)


def _records_own_email(label: str, profile: dict[str, Any]) -> bool:
    mine = {str((profile.get("personal") or {}).get("email") or "").lower()}
    try:   # the Google account Forms open with (autoapply_prefs google_account) is the owner's too
        from fresherpilot.apply import autoapply
        mine.add(str(autoapply.load_prefs().get("google_account") or "").lower())
    except Exception:  # noqa: BLE001
        pass
    mine.discard("")
    lab = (label or "").lower()
    return any(m in lab for m in mine) and bool(re.search(r"\brecord\b.{0,120}\bemail\b.{0,60}\b(response|answers?)\b|include.{0,40}\bemail\b.{0,40}\bresponse\b", lab))


APPLY_CONSENT = re.compile(r"privacy (policy|notice|statement)|terms (and|&) conditions|terms of (use|service)|\bterms\b|processing of (my )?(personal )?data|"
                           r"(store|process|use) my (personal )?(data|information)|data protection|gdpr|"
                           r"(information|details|statements?) (provided|given|submitted)?.{0,30}(true|correct|accurate|complete)|"
                           r"i (have )?read and (agree|accept|understood)|i agree|i accept|i consent|i acknowledge|i certify|i declare", re.I)
# never auto-accepted: things with consequences beyond this application
NOT_APPLY_CONSENT = re.compile(r"background (check|verification)|credit check|drug (test|screen)|bond|non.?compete|relocat|salary deduction|"
                               r"arbitration|share (my )?(data|profile|information) with (third|other|partner)|sms|whatsapp|text messages|call me", re.I)


def _phone_for(field: dict[str, Any], profile: dict[str, Any]) -> str:
    """Full "+91 98..." unless the field only fits the 10-digit number."""
    p = profile["personal"]
    full = f"{p['phone_country_code']} {p['phone']}".strip()
    hint = f"{field.get('label', '')} {field.get('placeholder', '')} {field.get('hint', '')}"
    small = isinstance(field.get("maxlength"), int) and field["maxlength"] < len(full)
    if small or re.search(r"10[ -]?digit|without (country )?code|^\d{5}\s?\d{5}$", hint, re.I) or field.get("type") == "number":
        return p["phone"]
    return full


def job_header(job: dict[str, Any]) -> str:
    """Facts about the job being applied to, put first in every AI request."""
    company = job.get("employer") or job.get("company") or ""
    return (f"APPLYING FOR (use exactly these when a field asks the role or company):\n"
            f"ROLE: {job.get('title', '')}\nCOMPANY: {company}\nLOCATION: {job.get('location', '')}\n"
            f"BOARD JOB ID: {job.get('id', '')} (the job board's id, not necessarily the company's)\n\nJOB DESCRIPTION:\n")


_JOB_ROLE = re.compile(r"(position|role|job title|post|vacancy|designation|opening|job) (you are |you.re |being )?(appl\w+|desired|interested|applied)( for| to)?$"
                       r"|^(applying|applied) for$|^(job|position|role|vacancy) (title|applied|name)$|^desired (position|role|job)$"
                       r"|^position$|^job title$|^role$")
_JOB_COMPANY = re.compile(r"^(company|organi[sz]ation|employer) (name )?(you are |you.re )?(applying|applied)( to| for)?$|^applying (to|at)$|^company applying (to|for)$")
_NUMERIC_LABEL = re.compile(r"\b(ctc|salary|compensation|package|lpa|lakh|notice|years? of|experience in years|cgpa|gpa|percentage|marks|pincode|zip|age)\b", re.I)


def _job_answer(f: dict[str, Any], job: dict[str, Any] | None) -> str | None:
    """Role / company the form asks for, straight from the matched job (never from the AI)."""
    if not job or f.get("type") in ("checkbox", "checkbox_group", "file", "radio"):
        return None
    label = _norm(f.get("label") or "")
    if not label or len(label) > 60:
        return None
    if f.get("type") in ("select", "combobox") and f.get("options"):
        return None  # options must be matched; the AI sees the job header
    if _JOB_ROLE.search(label):
        return str(job.get("title") or "") or None
    if _JOB_COMPANY.search(label):
        return str(job.get("employer") or job.get("company") or "") or None
    return None


def _sanity(f: dict[str, Any], a: dict[str, Any], essay: bool) -> None:
    """Drop an answer that obviously belongs to another field (a paragraph in a salary box...)."""
    value = str(a.get("value") or "")
    if not value or a.get("source") == "profile":
        return
    hint = f"{f.get('label', '')} {f.get('placeholder', '')} {f.get('attr', '')}"
    too_long = len(value) > 120 and (not essay or bool(_NUMERIC_LABEL.search(hint)))
    wordy_number = bool(_NUMERIC_LABEL.search(hint)) and len(value) > 40 and not re.search(r"\d", value[:20])
    if too_long or wordy_number or (f.get("type") in ("text", "number") and len(value) > 300):
        a.update(value="", needs_review=True, note="answer didn't fit this field")


_TECH_Q = re.compile(r"(?:experience|exp\.?|worked|work(?:ing)? knowledge|knowledge|familiar(?:ity)?|proficien\w*|hands[- ]on|skilled)\s+"
                     r"(?:\w+\s+){0,2}?(?:in|with|on|of|using)\s+(.+?)\s*\??\s*\??$", re.I)


def _tech_key(s: str) -> str:
    """React.js = ReactJS = React, HTML5 = HTML, JS = JavaScript."""
    k = re.sub(r"[^a-z0-9+#]", "", str(s).lower())
    k = {"js": "javascript", "ts": "typescript", "html5": "html", "css3": "css", "tailwind": "tailwindcss"}.get(k, k)
    return k[:-2] if k.endswith("js") and len(k) > 4 else k


def _unknown_tech_answer(f: dict[str, Any], profile: dict[str, Any]) -> str | None:
    """'Experience in Selenium and Java?' when NONE of the named tools is in the owner's file (skills, also_know, near list): the honest
    answer is No / 0 (Nov 26: such questions went to the owner every time). Any tool he has -> None (the AI answers with his real years)."""
    m = _TECH_Q.search(str(f.get("label") or "").strip())
    if not m:
        return None
    items = [x.strip(" .?!*") for x in re.split(r",|/|\band\b|\bor\b|&", m.group(1)) if x.strip(" .?!*")]
    if not items or len(items) > 5 or any(len(x.split()) > 3 or not re.search(r"[A-Z0-9+#]", x) for x in items):
        return None   # not a list of tool names ("in this role", "with a startup")
    sk = profile.get("skills") or {}
    known = {str(s).lower() for r in (sk.get("rows") or []) for s in r.get("items", [])} | {str(s).lower() for s in sk.get("also_know") or []}
    known |= {str(k).lower() for k in (sk.get("near") or {})}
    form_only = [str(s) for s in sk.get("form_only") or []]   # used, kept off the resume by choice: never an automatic "No"
    squashed = {_tech_key(k) for k in form_only}
    if form_only and "javascript" in squashed:
        squashed |= {"frontend", "frontenddevelopment", "frontendtechnologies", "frontendframeworks", "webdevelopment", "webtechnologies", "ui", "uidevelopment"}
    words = {w for k in known for w in re.findall(r"[a-z0-9+#.]+", k)}
    for x in items:
        lx = x.lower()
        if _tech_key(x) in squashed:
            return None
        if lx in known or any(w in words for w in re.findall(r"[a-z0-9+#.]+", lx)):
            return None
    opts = f.get("options") or []
    if opts:
        return next((o for o in opts if re.fullmatch(r"\s*no\s*", str(o), re.I)), None)
    return "0" if f.get("type") == "number" or re.search(r"\byears?\b|how many|how much", str(f.get("label") or ""), re.I) else "No"


def autofill(fields: list[dict[str, Any]], job_context: str = "", job: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Answers for a list of form fields: [{id, value, source, needs_review}]."""
    answers_out = _autofill(fields, job_context, job)
    by_id = {f["id"]: f for f in fields}
    profile = load_profile()
    decline = re.compile(r"prefer not|decline|don.?t wish|do not wish|not (to )?(say|disclose|answer)|rather not", re.I)
    has_last = any(re.search(r"\b(last|sur|family) ?name\b|\bsurname\b", str(f.get("label") or ""), re.I) for f in fields)   # the form has its own last-name box
    for a in answers_out:
        f = by_id.get(a["id"], {})
        # Never guess personal identity: unset gender/caste/religion -> "prefer not to say" (or blank).
        for key, pattern in (("gender", r"\bgender\b|\bsex\b"), ("caste_category", r"\bcaste\b|\bcategory\b.*(sc|st|obc|general)"), ("religion", r"\breligion\b")):
            set_value = str(profile.get("diversity", {}).get(key) or profile.get("personal", {}).get(key) or "").strip()
            if set_value:
                continue  # the user's own answer is used (direct rule)
            if re.search(pattern, f.get("label", ""), re.I) and not set_value:
                opt = next((o for o in (f.get("options") or []) if decline.search(o)), "")
                a.update(value=opt, needs_review=not opt, source="profile")
        if f.get("type") == "combobox" and not f.get("options") and a.get("value"):
            a["alts"] = _alts(a["value"])  # typeahead dropdown: the extension tries these wordings too
        label = f"{f.get('label', '')} {' '.join(f.get('options') or [])}"
        if f.get("type") == "checkbox" and CONSENT.search(label) and not re.search(r"newsletter|marketing|promotional|job alerts", label, re.I):
            if APPLY_CONSENT.search(label) and not NOT_APPLY_CONSENT.search(label):
                # The application's own privacy / terms / data-processing / "my information is true" box (owner: accept them, the runner already
                # does; Dec 4 InfoCepts: left unticked, Submit pressed 4 times with no effect and the job was set aside)
                a.update(value="true", needs_review=False, source="profile", note="application consent accepted")
            else:
                a.update(value="", needs_review=True, note="agreement: decide yourself")
        if f.get("type") == "checkbox" and _records_own_email(f.get("label", ""), profile):
            # Google Forms "Record <email> as the email to be included with my response": a REQUIRED box that only sends the candidate's own
            # e-mail with the answers. Answered "false" by the AI, the form refused to submit (Dec 4, Deployment Engineer: set aside).
            a.update(value="true", needs_review=False, source="profile")
        label_n = _norm(f.get("label", ""))
        if has_last and a.get("source") == "profile" and re.fullmatch(r"(your )?name\*?|name of (the )?(candidate|applicant)|candidate name|applicant name", label_n):
            # "Name" next to a separate "Last Name" / "Surname" box = the FIRST name (Dec 4, InfoCepts: the full name went into "Name")
            first = str((profile.get("personal") or {}).get("first_name") or "").strip()
            if first:
                a["value"] = first
        if (a.get("source") == "profile" and re.search(r"phone|mobile|contact number|whatsapp|cell", label_n)
                and not re.search(r"code|extension|type", label_n) and f.get("type") not in ("select", "radio", "combobox")):
            a["value"] = _phone_for(f, profile)
    return answers_out


def _autofill(fields: list[dict[str, Any]], job_context: str = "", job: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    profile = load_profile()
    rules = _profile_rules(profile)
    answers: dict[str, dict[str, Any]] = {}
    for_ai = []
    for f in fields:
        if f.get("type") == "file":
            continue
        if f.get("q_conf") == "none":   # the page reader could not read this field's question: an answer would be a guess (left for the owner)
            answers[f["id"]] = {"id": f["id"], "value": "", "source": "unread", "needs_review": True, "note": "the question could not be read"}
            continue
        custom = next((v for q, v in profile.get("custom_answers", {}).items() if _norm(q) and _norm(q) == _norm(f.get("label", ""))), None)
        direct = custom if custom is not None else _job_answer(f, job)
        review = False
        from_bank = False
        if direct is None:
            hit = bank_answer(f, profile)  # answer bank: standard questions in many wordings (country, sponsorship, education...)
            if hit is not None:  # value "" = a known question the profile has no answer to: left blank for the user, never guessed by the AI
                direct, review = hit
                from_bank = True
                if direct.startswith("CTC:"):
                    direct = _ctc_for(f, direct[4:])
                if direct and f.get("options") and not _clean(f, direct):
                    direct = None  # no option means the same thing: the AI sees the options
        if direct is None:
            direct = _direct_answer(f, rules)
        if direct is None:
            direct = _unknown_tech_answer(f, profile)
        if direct is None:
            for_ai.append(f)
        else:
            value = _clean(f, direct) if direct else ""
            answers[f["id"]] = {"id": f["id"], "value": value, "source": "profile", "needs_review": review or (not value and not from_bank)}
    try:
        ai = _llm_answers(for_ai, profile, job_context)
    except Exception as exc:  # noqa: BLE001 — profile answers are still useful without the AI
        ai = {}
        for f in for_ai:
            answers[f["id"]] = {"id": f["id"], "value": "", "source": "ai", "needs_review": True, "error": str(exc)[:200]}
    for f in for_ai:
        if f["id"] in answers:
            continue
        a = ai.get(f["id"], {})
        value = _clean(f, a.get("value", ""))
        answers[f["id"]] = {"id": f["id"], "value": value, "source": "ai", "needs_review": bool(a.get("needs_review")) or not value}
        _sanity(f, answers[f["id"]], _is_essay(f))
        lab = _norm(f.get("label") or "")
        if (_is_essay(f) and answers[f["id"]]["value"] and "?" not in (f.get("label") or "") and not f.get("placeholder")
                and (_HEADING.match(lab) or len(lab.split()) <= 2)):
            # a section title, not a question: nothing to answer
            answers[f["id"]].update(value="", needs_review=True, note="no question found for this box")
        elif _is_essay(f) and "exact job is unknown" in job_context and answers[f["id"]]["value"]:
            answers[f["id"]]["needs_review"] = True  # written for a company the app couldn't confirm: read it first
    return [answers[f["id"]] for f in fields if f["id"] in answers]


# ---------------------------------------------------------------- job matching for a page

def find_job(page_url: str, page_text: str, jobs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The saved job a page belongs to (by URL, else by title + company appearing on the page)."""
    url = (page_url or "").split("#")[0].rstrip("/")
    for job in jobs:
        ju = (job.get("url") or "").split("?")[0].rstrip("/")
        if ju and (url.startswith(ju) or ju in url):
            return job
    text = _norm(page_text[:20000])
    best, best_score = None, 0
    for job in jobs:
        title, company = _norm(job.get("title", "")), _norm(job.get("employer") or job.get("company", ""))
        if not title or len(title) < 6:
            continue
        score = (2 if title in text else 0) + (1 if company and company in text else 0)
        if score > best_score:
            best, best_score = job, score
    return best if best_score >= 3 else None


# ---------------------------------------------------------------- apply kit

KIT_SCHEMA = {
    "type": "object",
    "properties": {
        "cover_letter": {"type": "string"},
        "why_hire_me": {"type": "string"},
        "about_me": {"type": "string"},
        "relevant_project": {"type": "string"},
        "why_this_company": {"type": "string"},
        "linkedin_note": {"type": "string"},
        "email_subject": {"type": "string"},
        "email_body": {"type": "string"},
    },
    "required": ["cover_letter", "why_hire_me", "about_me", "relevant_project", "why_this_company",
                 "linkedin_note", "email_subject", "email_body"],
    "additionalProperties": False,
}

KIT_RULES = """You write job application material for the candidate, tailored to ONE job.
Use ONLY facts from the resume and profile; never invent experience, numbers or skills. Mention a technology only if
the resume lists it, and only credit it to the job/project where the resume says it was used. Name tools exactly as
the resume does ("GPT", not "GPT-4"). Pick the 1-2 most relevant
projects or internships for this job and mention concrete results from the resume. Plain, confident, specific; no
clichés ("I am writing to express", "passionate", "synergy"). Indian English is fine.

- cover_letter: 150-220 words, 3 short paragraphs, addressed "Dear Hiring Team,", signed with the candidate's name.
- why_hire_me: ~100 words.
- about_me: ~80 words ("Tell us about yourself").
- relevant_project: ~100 words on the single most relevant project/internship for this job.
- why_this_company: ~60 words, based only on what the job description says about the company/role; if it says
  nothing about the company, focus on the role and team work described.
- linkedin_note: connection request to a recruiter/engineer at the company, MAX 280 characters, mention the role.
- email_subject: short, includes the role title.
- email_body: 90-130 word cold email to a recruiter/hiring manager, ends with a line offering the resume and links."""


def _load_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except json.JSONDecodeError:
        return {}


def _save_json(path: Path, data: dict[str, Any]) -> None:
    with _lock:
        path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")


def apply_kit(job: dict[str, Any], refresh: bool = False) -> dict[str, Any]:
    from fresherpilot.jobs import llm_filter

    key = f"{job.get('source')}:{job.get('id')}"
    cache = _load_json(_upath("applykit_cache.json"))
    if key in cache and not refresh:
        return cache[key]
    profile = load_profile()
    job_text = (
        f"Title: {job.get('title')}\nCompany: {job.get('employer') or job.get('company')}\nLocation: {job.get('location')}\n"
        f"Description:\n{jd_focus(job.get('description') or '', 4000)}"
    )
    user = f"PROFILE:\n{compact_profile(profile)}\n\nRESUME:\n{_resume_body()}\n\nJOB:\n{job_text}"
    messages = [{"role": "system", "content": KIT_RULES}, {"role": "user", "content": user}]
    client = llm_filter._client()
    content, model = llm_filter._create(client, messages, schema=KIT_SCHEMA, name="apply_kit")
    kit = json.loads(content)
    # Safety net: if the text names well-known tools that aren't on the resume, rewrite once without them.
    invented = unsupported_terms(" ".join(str(v) for v in kit.values()))
    if invented:
        messages += [
            {"role": "assistant", "content": content},
            {"role": "user", "content": f"These are NOT in the resume, remove them everywhere: {', '.join(invented)}. "
                                        "Return the full corrected JSON."},
        ]
        content, model = llm_filter._create(client, messages, schema=KIT_SCHEMA, name="apply_kit")
        kit = json.loads(content)
    kit["linkedin_note"] = _fit_length(kit.get("linkedin_note", ""), 290, None)
    kit.update(generated_at=datetime.now(timezone.utc).isoformat(), model=model)
    cache[key] = kit
    _save_json(_upath("applykit_cache.json"), cache)
    return kit


# Well-known tools an LLM likes to add. Any of these in generated text must also appear in the resume.
KNOWN_TECH = [
    "GPT-4", "GPT-4o", "GPT-3.5", "Claude", "Gemini", "Llama", "Mistral", "FAISS", "Pinecone", "Weaviate", "Chroma",
    "Milvus", "pgvector", "Elasticsearch", "PyTorch", "TensorFlow", "Hugging Face", "Transformers", "spaCy", "NLTK",
    "OpenCV", "XGBoost", "LightGBM", "Spark", "PySpark", "Kafka", "Airflow", "Kubernetes", "Terraform", "Jenkins",
    "GCP", "BigQuery", "Snowflake", "Databricks", "MongoDB", "Redis", "Celery", "GraphQL", "React", "Node.js",
    "TypeScript", "Java", "Spring", "Go", "Rust", "C++", "MLflow", "Kubeflow", "SageMaker", "Vertex AI", "Streamlit",
    "Gradio", "LlamaIndex", "CrewAI", "AutoGen", "DSPy", "vLLM", "Ray",
]


def unsupported_terms(text: str) -> list[str]:
    resume = _resume_text().lower()
    found = []
    for term in KNOWN_TECH:
        pattern = rf"(?<![\w.+-]){re.escape(term)}(?![\w+-])"
        if re.search(pattern, text, re.I) and not re.search(pattern, resume, re.I):
            found.append(term)
    return found


def cached_kit(job: dict[str, Any]) -> dict[str, Any] | None:
    return _load_json(_upath("applykit_cache.json")).get(f"{job.get('source')}:{job.get('id')}")


# ---------------------------------------------------------------- application tracking

STATUSES = ["applied", "interview", "offer", "rejected"]


def applications() -> dict[str, Any]:
    return _load_json(_upath("applications.json"))


def set_application(uid: str, status: str | None, note: str | None = None, keys: list[str] | None = None,
                    at: str | None = None) -> dict[str, Any]:
    data = applications()
    if not status:
        data.pop(uid, None)
    else:
        entry = data.get(uid, {})
        entry.setdefault("applied_at", at or datetime.now(timezone.utc).isoformat())
        entry["status"] = status
        entry["updated_at"] = datetime.now(timezone.utc).isoformat()
        if note is not None:
            entry["note"] = note
        if keys:  # fingerprints of the job: its copies on other boards / reposts count as applied too
            entry["keys"] = sorted(set(entry.get("keys") or []) | set(keys))
        data[uid] = entry
    _save_json(_upath("applications.json"), data)
    return data.get(uid, {})
