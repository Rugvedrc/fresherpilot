"""users/<id>/me.json = EVERYTHING about the user in one file: personal details, links, education, work history (with
resume bullets), projects, skills (+ near skills, also-known skills), achievements, job preferences, demographics,
standard answers, and the fixed parts of the resume (name, contact, education lines, allowed headline roles, limits).

Readers: the resume builder (`resume_builder`), the AI tailoring (`tailor`), the form filler (`applicant.load_profile`
reads its profile sections from here). `applicant_profile.json` is kept as a MIRROR (written on every save) for the
scripts that read it directly (scripts/apply_site.py, applybot); never edit the mirror, edit me.json.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

PROFILE_KEYS = ("personal", "links", "education", "job_preferences", "diversity", "custom_answers", "resume_file", "experience")
_lock = threading.Lock()


def path() -> Path:
    from fresherpilot.core import users

    return users.path("me.json")


def exists() -> bool:
    return path().exists()


def load() -> dict[str, Any]:
    return json.loads(path().read_text(encoding="utf-8"))


def save(data: dict[str, Any]) -> None:
    from fresherpilot.core import users

    with _lock:
        users.write_atomic(path(), json.dumps(data, ensure_ascii=False, indent=2))
        mirror = {k: data[k] for k in PROFILE_KEYS if k in data}
        mirror.update({k: data[k] for k in ("skills", "projects", "achievements") if k in data})
        users.write_atomic(users.path("applicant_profile.json"), json.dumps(mirror, ensure_ascii=False, indent=2))


def profile_part() -> dict[str, Any]:
    """The profile sections (what the form filler uses) + skills / projects / achievements as extra facts."""
    d = load()
    return {k: d[k] for k in PROFILE_KEYS + ("skills", "projects", "achievements") if k in d}


def update_profile(profile: dict[str, Any]) -> None:
    """A profile save from the app (Profile page / onboarding) lands in me.json; resume-only keys are kept."""
    d = load()
    for k in PROFILE_KEYS:
        if k in profile:
            if k == "experience":   # keep each entry's resume fields (id, bullets, links) when the editor drops them
                old = {(e.get("employer"), e.get("title")): e for e in d.get("experience", [])}
                merged = []
                for e in profile[k]:
                    prev = old.get((e.get("employer"), e.get("title")), {})
                    merged.append({**{x: prev[x] for x in ("id", "bullets", "resume_employer", "employer_href", "dates") if x in prev}, **e})
                d[k] = merged
            else:
                d[k] = profile[k]
    save(d)
