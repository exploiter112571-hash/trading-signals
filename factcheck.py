#!/usr/bin/env python3
"""Check that every figure in a model answer appears in the data it was given.

The ask/explain prompts tell Claude to use only figures from the context.
This verifies it in code instead of trusting it: each number in the answer
must match a number in the context (or the question) at the precision the
answer states, allowing the unit changes a writer makes (0.073 -> 7.3%,
-0.0036 -> -0.36%, 1796288477 seconds left alone). Anything else is flagged.

It can't tell whether a matched number is used for the right thing, and it
compares magnitudes (prose says "falls 0.36%" for -0.0036), so it won't
catch a flipped sign. It catches invented and mistyped figures.
"""

import re

# A number, optionally signed, with thousands separators, decimals, and a
# trailing % or "pt"/"bp". Dates and times are stripped before matching.
NUM = re.compile(r"(?<![\w.])([-+−]?\$?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[-+−]?\$?\d+(?:\.\d+)?)(\s?%|\s?pts?\b|\s?bp\b)?")
_MON = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"
DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?(?:\s?UTC)?\b|\b\d{1,2}:\d{2}\b"
                  rf"|\b{_MON}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?\b|\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MON}(?:\s+\d{{4}})?\b")
CITATION = re.compile(r"\[[a-z_]+\]")
YEAR = re.compile(r"^(19|20)\d{2}$")
SMALL_INT_MAX = 10  # counts like "3 days", "5 trading days" are too common to police


def numbers(text):
    """[(value, decimals, raw)] for each number in text, dates removed."""
    text = DATE.sub(" ", CITATION.sub(" ", text))
    out = []
    for m in NUM.finditer(text):
        raw = m.group(0).strip()
        s = m.group(1).replace("−", "-").replace("$", "").replace(",", "")
        try:
            v = float(s)
        except ValueError:
            continue
        dec = len(s.split(".")[1]) if "." in s else 0
        out.append((v, dec, raw))
    return out


def _matches(v, dec, pool):
    tol = 0.5 * 10 ** -dec + 1e-9
    for p in pool:
        for scale in (1, 100, 0.01, 1e-3, 1e3, 1e6, 1e-6):
            q = p * scale
            # Magnitude only: prose carries the sign in words ("falls 0.36%").
            if abs(abs(q) - abs(v)) <= tol:
                return True
    return False


def check(answer, context, question=""):
    """Returns {"checked": n, "unverified": [raw, ...]} for the answer's figures."""
    pool = {v for v, _, _ in numbers(context)} | {v for v, _, _ in numbers(question)}
    checked, bad = 0, []
    for v, dec, raw in numbers(answer):
        if dec == 0 and (abs(v) <= SMALL_INT_MAX or YEAR.match(str(int(abs(v))))):
            continue
        checked += 1
        if not _matches(v, dec, pool):
            bad.append(raw)
    return {"checked": checked, "unverified": list(dict.fromkeys(bad))}


def note(result):
    if not result["checked"]:
        return "Fact check: no figures to check."
    if not result["unverified"]:
        return f"Fact check: all {result['checked']} figures found in the data."
    return (f"Fact check: {len(result['unverified'])} of {result['checked']} figures NOT found in the data: "
            + ", ".join(result["unverified"]) + ". Treat them as unverified.")
