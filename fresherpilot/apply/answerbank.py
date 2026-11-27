"""The answer bank lives in ONE place: github_reader/applybot/answerbank.py (the company-site runner ships it to the reader repo).
The extension's answers (applicant.py) use the same rules through this re-export, so the two copies can never drift apart again
(Nov 24 audit: they had diverged and answered the same question differently)."""
from github_reader.applybot.answerbank import *  # noqa: F401,F403
from github_reader.applybot.answerbank import RULES, alias_match, alts, bank_answer  # noqa: F401
