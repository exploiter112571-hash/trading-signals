"""Pre-registration for the cross-theme test of the pm3-v1 method.

Question: does the frozen pm3-v1 method (docs/SIGNAL_RULE.md) work on
Polymarket themes other than the Gulf? If it shows up across several
unrelated themes, that is much stronger evidence than 7 Gulf trades. If it
does not, we learn that sooner than the forward record can tell us.

Rules of the test, fixed before any returns are looked at:

* Method: pm3-v1 unchanged. Signed, sqrt(volume)-weighted daily index built
  by research/pm_signal.py: build_index (P_MIN 0.02, 2-day end buffer, >= 3
  active markets, 60-day z-score of the 3-day sum). Trade when pm3_z >= 1.5,
  enter at the next US close, hold 5 trading days, no overlap, 5 bp a side.
  No parameter is tuned per theme.
* Per theme, only the market universe (search queries, relevance filter,
  exclusions) and the meaning of "+1" are new. The `collect` step may be run
  and these filters fixed while looking ONLY at market lists and signal
  counts, never at asset returns.
* Each theme has ONE primary asset and side, chosen from economics, not data.
  Secondary assets are reported but do not count toward the verdict.
* Period: every day with a usable signal (no in-sample/out-of-sample split is
  needed, because nothing is fitted on these themes).
* Verdict (primary assets only, Gulf excluded because the method was tuned
  there):
    - "generalises": pooled average net return beats pooled random entry
      with p < 0.05, AND at least 2 of the 3 themes beat their own random
      entry average.
    - "does not generalise": pooled p >= 0.20, or fewer than 2 themes beat
      random entry.
    - otherwise "inconclusive".
  A "does not generalise" verdict does not disprove the Gulf rule, but it
  removes the main reason to expect it to work.

Changing anything in this file after `evaluate` has been run means a new
test; record the reason in research/CROSS_THEME_RESULTS.md.
"""

COMMON_EXCLUDE = (r"price|\$\d|largest company|election|elected|president of|prime minister|world cup|fifa|"
                  r"match|vs\.|out as|minister|visit|say|tweet|mention|nobel|time person|eurovision")

THEMES = {
    "russia_ukraine": {
        "label": "Russia and Ukraine",
        "meaning": "+1 = more war (attacks, captures, ceasefire ending); -1 = peace (ceasefire, deal, talks, summits)",
        "queries": ["russia", "ukraine", "putin", "zelensky", "crimea", "kursk", "donbas", "zaporizhzhia",
                    "kremlin", "nato"],
        "relevant": r"\b(russia\w*|ukrain\w*|putin|zelensk\w*|kyiv|kiev|crimea|donbas|donetsk|luhansk|zaporizh\w*|"
                    r"kursk|kherson|kharkiv|pokrovsk|kremlin|moscow|black sea)\b",
        "direction_rules": [
            (+1, r"ceasefire (ends|broken|collapse)|(ceasefire|truce)\b.*\bends? before|resumes? (strikes|attacks|war)"),
            (-1, r"ceasefire|truce|peace|deal|agreement|accord|talks|negotiat|diplomatic|meet|summit|"
                 r"sanctions? (relief|lifted)|lift(s|ed)? sanctions|war ends?|end (of )?the war|ends? (the )?(\w+ )?war|"
                 r"conflict ends"),
            (+1, r"strike|attack|invade|invasion|capture|seize|take control|enter|offensive|nuclear|missile|drone|"
                 r"mobili[sz]|declare war|martial law|bomb|blow up|kill|assassinat|troops|article 5|sabotage"),
        ],
        "exclude": COMMON_EXCLUDE + r"|leader|navalny|chess|olympic|grand prix",
        "primary": ("EZU", -1),          # escalation is bad for euro-area equities
        "secondary": [("WEAT", +1), ("ITA", +1)],
    },
    "china_taiwan": {
        "label": "China and Taiwan (incl. US-China trade war)",
        "meaning": "+1 = more conflict (military moves, tariffs, sanctions, truce ending); -1 = de-escalation (deals, talks, tariff cuts)",
        "queries": ["china", "taiwan", "xi jinping", "beijing", "china tariff", "south china sea"],
        "relevant": r"\b(china|chinese|taiwan\w*|beijing|xi jinping|prc|south china sea|taipei)\b",
        "direction_rules": [
            (+1, r"(truce|pause|deal)\b.*\b(ends?|expires?|collapse)|reimpose"),
            (-1, r"deal|agreement|truce|pause|talks|negotiat|meet|summit|call with|visit|lower|reduce|cut|lift|"
                 r"remove|exempt|roll ?back|suspend"),
            (+1, r"invade|invasion|blockade|strike|attack|military|clash|missile|tariffs?|sanction|ban\b|"
                 r"export control|restrict|retaliat|raise|increase"),
        ],
        # "visit" is not excluded here: a Trump visit to China signals de-escalation (-1).
        "exclude": COMMON_EXCLUDE.replace("|visit|", "|") + r"|putin|russia|bitcoin|crypto|gdp|growth|recession|yuan|stock|ipo|deepseek|ai model|open ?ai|"
                                    r"tiktok|grand prix|olympic|badminton|tennis|chess",
        "primary": ("FXI", -1),          # escalation is bad for Chinese large caps
        "secondary": [("EWT", -1)],
    },
    "fed": {
        "label": "Fed rate decisions",
        "meaning": "+1 = more dovish (cuts); -1 = more hawkish (no change, hikes)",
        "queries": ["fed", "fomc", "fed rates", "interest rates", "rate cut", "fed decision"],
        "relevant": r"\b(fed|federal reserve|fomc|interest rates?|rate cuts?|rate hikes?|bps)\b",
        "direction_rules": [
            (-1, r"no change|unchanged|hold|pause|increase|hike|raise"),
            (+1, r"decrease|cut|lower|emergency"),
        ],
        "exclude": COMMON_EXCLUDE + r"|chair|nominat|powell|fired|resign|how many|exactly|\d+ (cuts|hikes|times)|"
                                    r"ecb|bank of|boe|boj|rba|snb|dissent|mortgage",
        "primary": ("TLT", +1),          # dovish shift is good for long Treasuries
        "secondary": [("IWM", +1)],
    },
}
