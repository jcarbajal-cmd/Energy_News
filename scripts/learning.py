"""Self-learning company watchlist.

Every run, the collector looks at press releases that are clearly about energy or
mining (they came from an energy-category feed, or they matched a sector rule) and
remembers the companies named in them, e.g.

    "CALGARY, AB /CNW/ - Advantage Energy Ltd. (TSX: AAV) announces ..."
        -> name "Advantage Energy", ticker "TSX:AAV", alias "Advantage"
           (the alias is learned because the headline starts "Advantage Announces ...")

Later headlines that name a learned company or ticker are kept and tagged with that
company's sub-sector, even when they contain no energy words and come from a
keyword search with no summary (e.g. Google News).

The learned list is stored in data/learned_companies.json (on the `data` branch),
so it keeps growing across runs. Hand-maintained config/companies.yaml still wins.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

EXCHANGES = (r"NYSE American|NYSE Arca|NYSE|NASDAQ|Nasdaq|TSX-?V|TSXV|TSX|ASX|LSE|AIM|OTCQX|OTCQB|OTC|CSE|"
             r"JSE|NZX|SGX|HKEX|Oslo|OSE|Euronext|XETRA|Frankfurt|FSE|B3|BMV|BVL|SIX|AMEX")
NAME_TICKER_RE = re.compile(
    r"([A-Z][\w&.,'’\- ]{1,90}?)\s*\(\s*(?:(?:" + EXCHANGES + r")\s*:\s*\$?[A-Z][A-Z0-9.\-]{0,8}"
    r"(?:\s*[;,/]\s*(?:and\s+)?(?:" + EXCHANGES + r")\s*:\s*\$?[A-Z][A-Z0-9.\-]{0,8})*)\s*\)")
TICKER_RE = re.compile(r"\b(" + EXCHANGES + r")\s*:\s*\$?([A-Z][A-Z0-9]{0,6}(?:\.[A-Z]{1,2})?)\b")
LEAD_JUNK_RE = re.compile(
    r"^.*?(?:/\s*(?:PRNewswire|CNW|GLOBE NEWSWIRE|Globe Newswire|BUSINESS WIRE|ACCESS Newswire|ACCESSWIRE)[^/]*/|"
    r"\((?:BUSINESS WIRE|GLOBE NEWSWIRE|ACCESSWIRE|ACCESS Newswire|Marketwired)\)\s*)\s*[-–—]*\s*", re.I)
SUFFIX_RE = re.compile(
    r"[\s,]+(?:Ltd\.?|Limited|Inc\.?|Incorporated|Corp\.?|Corporation|Co\.|plc|PLC|P\.L\.C\.|LLC|L\.L\.C\.|"
    r"L\.P\.|LP|S\.A\.(?:B\. de C\.V\.)?|SA|N\.V\.|NV|AG|ASA|AB(?:\s*\(publ\))?|SE|S\.p\.A\.|SpA|Oyj|A/S|"
    r"Pty\.?(?:\s*Ltd\.?)?|Berhad|Bhd\.?|Tbk|K\.K\.)\.?$")
PRESS_VERBS = (r"(?:Announces|Announce|Reports|Report|Declares|Provides|Completes|Closes|Enters|Prices|Files|Updates|"
               r"Confirms|Receives|Signs|Agrees|Acquires|Sells|Launches|Appoints|Names|Expands|Secures|Commences|"
               r"Achieves|Delivers|Increases|Raises|Issues|Releases|Schedules|Extends|Amends|Terminates|Intends|"
               r"Begins|Starts|Strikes|Discovers|Intersects|Drills|Produces|Awarded|Wins|Joins|Partners|to)")
GENERIC = {"the company", "company", "the corporation", "corporation", "shares", "common shares", "the fund",
           "the trust", "the partnership", "the issuer", "we", "our", "today", "investors", "shareholders"}
BAD_WORDS = re.compile(r"\b(?:Law|LLP|Attorneys?|Lawyers?|Investor Alert|Shareholder|Class Action|"
                       r"Rosen|Pomerantz|Levi|Faruqi|Bragar|Bronstein|Kessler|Glancy|Schall|Gainey|Investigation|"
                       r"Kaplan Fox|Robbins|Hagens Berman|Bernstein|Block & Leviton|Kirby McInerney|Portnoy|"
                       r"Johnson Fistel|Howard G\. Smith|Frank R\. Cruz|Gross Law|Halper Sadeh|Monteverde)\b", re.I)


def clean_name(raw: str) -> str | None:
    s = raw.strip()
    s = LEAD_JUNK_RE.sub("", s)
    # keep only the last clause before the parenthesis (drop datelines, "today", "and", etc.)
    s = re.split(r"\s[-–—]{1,2}\s|--|\.\s|;\s", s)[-1]
    s = re.sub(r"^(?:today|and|by|from|with|that|of|for|as|said|announced that|announces that|the)\s+", "", s, flags=re.I)
    # "[Law firm] Alerts X", "to Acquire X", "Agrees to Acquire X": keep what follows the verb
    s = re.split(r"\b(?:Alerts?|Reminds?|Encourages?|Notifies|Investigat\w*|Announces|Acquires?|Acquisition of|"
                 r"Completes?|Agrees?|Merge[sd]? with|Combine[sd]? with|Invests? in|Partners? with|Shareholders of|"
                 r"Investors (?:of|in))\s+", s)[-1]
    s = re.sub(r"[’']s$", "", s.strip())          # possessive: "Expion Energy's" -> "Expion Energy"
    s = re.sub(r"^\W+|\W+$", "", s)
    s = re.sub(r"\s+", " ", s)
    for _ in range(2):
        s = SUFFIX_RE.sub("", s).strip(" ,")
    words = s.split()
    if not words or len(words) > 7 or len(s) < 3:
        return None
    if s.lower() in GENERIC or BAD_WORDS.search(s):
        return None
    if not words[0][0].isupper():
        return None
    if sum(1 for w in words if w[:1].isupper() or w[:1].isdigit() or w in {"&", "and", "of"}) < len(words) * 0.6:
        return None   # mostly lower-case words: a sentence fragment, not a name
    return s


def norm_ticker(ex: str, tk: str) -> str:
    ex = ex.upper().replace("TSX-V", "TSXV")
    return f"{ex}:{tk.upper()}"


class Learned:
    def __init__(self, path: Path, settings: dict | None = None):
        self.path = path
        self.settings = settings or {}
        self.block = set()
        for b in self.settings.get("learned_blocklist", []) or []:
            b = str(b).strip()
            self.block.add(b.lower())
            self.block.add(SUFFIX_RE.sub("", b).strip(" ,").lower())   # "Acme Corp" also blocks "Acme"
        self.data: dict = {}
        if path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8")).get("companies", {})
            except Exception:
                self.data = {}
        self.changed = False
        self._reclean()
        self._compile()

    def _reclean(self):
        fixed = {}
        for key, e in self.data.items():
            name = clean_name(e.get("name", ""))
            if not name or name.lower() in self.block:
                self.changed = True
                continue
            k = name.lower()
            if k != key or name != e.get("name"):
                self.changed = True
            if k in fixed:   # merge duplicates
                f = fixed[k]
                f["tickers"] = sorted(set(f["tickers"]) | set(e.get("tickers", [])))
                f["aliases"] = sorted(set(f["aliases"]) | set(e.get("aliases", [])))
                for sub, v in e.get("votes", {}).items():
                    f["votes"][sub] = f["votes"].get(sub, 0) + v
                f["hits"] += e.get("hits", 0)
                f["first_seen"] = min(f["first_seen"], e.get("first_seen", f["first_seen"]))
                f["last_seen"] = max(f["last_seen"], e.get("last_seen", f["last_seen"]))
            else:
                fixed[k] = dict(e, name=name)
        self.data = fixed

    # ── matching ──────────────────────────────────────────────
    def _best_sub(self, e: dict) -> str | None:
        votes = dict(e.get("votes", {}))
        if len(votes) > 1:
            votes.pop("transition/general", None)
        return max(votes, key=votes.get) if votes else None

    def _compile(self):
        self.by_ticker, names, aliases = {}, {}, {}
        for key, e in self.data.items():
            if key in self.block or e.get("name", "").lower() in self.block:
                continue
            sub = self._best_sub(e)
            if not sub:
                continue
            for t in e.get("tickers", []):
                self.by_ticker[t] = sub
            names[e["name"]] = sub
            for a in e.get("aliases", []):
                aliases[a] = sub
        self.name_sub = names
        self.alias_sub = aliases
        def rx(words, tail=""):
            if not words:
                return None
            parts = sorted((re.escape(w) for w in words), key=len, reverse=True)
            return re.compile(r"(?<![\w&])(" + "|".join(parts) + r")" + tail)
        self.name_re = rx(names, r"(?![\w&])")
        self.alias_re = (re.compile(r"^(" + "|".join(sorted((re.escape(a) for a in aliases), key=len, reverse=True))
                                    + r")(?:,?\s+(?:Inc|Corp|Ltd|plc)\.?)?\s+" + PRESS_VERBS + r"\b")
                         if aliases else None)

    def match(self, title: str, summary: str) -> list[str]:
        """Sub-sectors suggested by learned companies named in this headline."""
        text = f"{title} . {summary}"
        found = []
        for ex, tk in TICKER_RE.findall(text):
            sub = self.by_ticker.get(norm_ticker(ex, tk))
            if sub and sub not in found:
                found.append(sub)
        if self.name_re:
            for m in self.name_re.finditer(text):
                sub = self.name_sub.get(m.group(1))
                if sub and sub not in found:
                    found.append(sub)
        if self.alias_re:
            m = self.alias_re.match(title.strip())
            if m:
                sub = self.alias_sub.get(m.group(1))
                if sub and sub not in found:
                    found.append(sub)
        return found

    # ── learning ──────────────────────────────────────────────
    ENERGY_NAME = re.compile(r"\b(?:Energy|Energies|Oil|Gas|Petroleum|Petro\w*|Resources|Mining|Mines|Minerals|Metals|"
                             r"Gold|Silver|Copper|Lithium|Uranium|Nickel|Cobalt|Graphite|Power|Solar|Wind|Hydro|Nuclear|"
                             r"Renewables?|Exploration|Royalt(?:y|ies)|Pipelines?|Midstream|Drilling|LNG|Utilit(?:y|ies)|"
                             r"Electric|Carbon|Hydrogen|Fuels?|Refining|Offshore|Battery|Batteries|Grid)\b", re.I)

    def learn(self, title: str, summary: str, subsector: str, when: str, require_energy_name: bool = False) -> int:
        """Remember companies named as 'Name (EXCH: TICK)' in an energy release. Returns how many were new."""
        text = f"{summary} {title}"
        # drop parentheticals that are not tickers, e.g. ("Advantage" or the "Corporation")
        text = re.sub(r"\((?![^)]*(?:" + EXCHANGES + r")\s*:)[^)]{0,120}\)", " ", text)
        text = re.sub(r"[“”\"]", "", text)
        added = 0
        for m in NAME_TICKER_RE.finditer(text):
            name = clean_name(m.group(1))
            if not name:
                continue
            key = name.lower()
            if key in self.block:
                continue
            if require_energy_name and not self.ENERGY_NAME.search(name) and key not in self.data:
                continue   # weak evidence (only the word "energy" matched): learn only energy-sounding names
            tks = [norm_ticker(ex, tk) for ex, tk in TICKER_RE.findall(m.group(0))]
            e = self.data.get(key)
            if not e:
                e = self.data[key] = {"name": name, "aliases": [], "tickers": [], "votes": {},
                                      "first_seen": when, "last_seen": when, "hits": 0}
                added += 1
            for t in tks:
                if t not in e["tickers"]:
                    e["tickers"].append(t)
            e["votes"][subsector] = e["votes"].get(subsector, 0) + 1
            e["hits"] += 1
            e["last_seen"] = max(e["last_seen"], when)
            # Short alias: the headline opens with the company's first word, then a press-release verb
            first = name.split()[0]
            if (len(name.split()) > 1 and len(first) >= 4 and first not in e["aliases"]
                    and re.match(r"^" + re.escape(first) + r"(?:,?\s+(?:Inc|Corp|Ltd|plc)\.?)?\s+" + PRESS_VERBS + r"\b",
                                 title.strip())):
                e["aliases"].append(first)
            self.changed = True
        return added

    def prune(self, now_iso: str, keep_days: int = 365, max_size: int = 6000):
        import datetime as dt
        cutoff = (dt.datetime.strptime(now_iso, "%Y-%m-%dT%H:%M:%SZ") - dt.timedelta(days=keep_days)
                  ).strftime("%Y-%m-%dT%H:%M:%SZ")
        before = len(self.data)
        self.data = {k: v for k, v in self.data.items() if v.get("last_seen", "") >= cutoff and k not in self.block}
        if len(self.data) > max_size:
            keep = sorted(self.data.items(), key=lambda kv: (kv[1].get("hits", 0), kv[1].get("last_seen", "")),
                          reverse=True)[:max_size]
            self.data = dict(keep)
        if len(self.data) != before:
            self.changed = True

    def refresh(self):
        self._compile()

    def save(self, now_iso: str):
        self.path.write_text(json.dumps({"updated": now_iso, "count": len(self.data), "companies": self.data},
                                        ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    def summary(self, n: int = 15) -> dict:
        recent = sorted(self.data.values(), key=lambda e: e.get("first_seen", ""), reverse=True)[:n]
        return {"count": len(self.data),
                "recent": [{"name": e["name"], "tickers": e.get("tickers", [])[:2], "subsector": self._best_sub(e),
                            "first_seen": e.get("first_seen")} for e in recent]}
