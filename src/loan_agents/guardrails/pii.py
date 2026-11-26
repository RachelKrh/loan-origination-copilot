"""PII masking. Runs in the Document Store (before anything is stored) and again as an
assertion before every external model call and every audit write.

Replaces:
  PAN / Aadhaar (Verhoeff-validated) / passport-style IDs  -> [PAN] / [AADHAAR] / [ID]
  account numbers (9-18 digits)        -> XXXX<last4>
  GSTIN                                -> GSTIN#<hash8>   (stable hash, so documents can be matched)
  phone / email                        -> [PHONE] / [EMAIL]
  labelled names (Name:, Proprietor:, Partner:, Director: ...) -> PERSON_n
  labelled addresses (Address: ...) and PIN codes            -> ADDR_n / [PIN]

Regex + checksum is the CLAUDE.md fallback for Presidio; swapping in Presidio means replacing
`Masker.mask` only.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field

# --- Verhoeff checksum (Aadhaar) ------------------------------------------------------------
_D = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
      [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
      [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
      [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
_P = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
      [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
      [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]


def verhoeff_ok(num: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(num)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


# --- patterns ---------------------------------------------------------------------------------
RE_GSTIN = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")
RE_PAN = re.compile(r"\b[A-Z]{3}[ABCFGHLJPTK][A-Z]\d{4}[A-Z]\b")
RE_AADHAAR = re.compile(r"\b(\d{4})[ -]?(\d{4})[ -]?(\d{4})\b")
RE_PASSPORT = re.compile(r"(?i)\bpassport(?:\s*no\.?|\s*number)?\s*[:#]?\s*([A-Z]\d{7})\b")
RE_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
RE_PHONE = re.compile(r"(?<![\w+])(?:\+91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\w)")
RE_ACCOUNT = re.compile(r"(?<![\w.])(?<!\d,)\d{9,18}(?!\w|[,.]\d)")
RE_PIN = re.compile(r"(?i)\b(?:pin(?:\s*code)?|pincode|postal\s*code)\s*[:\-]?\s*\d{6}\b|(?<![Rr]ef )(?<![Rr]ef\. )(?<=[,\s-])\d{6}(?=\s*$)",
                    re.MULTILINE)
LABELS_PERSON = r"(?:name|proprietor|partner(?:\s*\d)?|director(?:\s*\d)?|promoter|account\s*holder|authorised\s*signatory|signatory)"
RE_PERSON = re.compile(rf"(?im)^(\s*{LABELS_PERSON}\s*[:\-]\s*)((?:(?:Mr|Mrs|Ms|Shri|Smt)\.?[ \t]+)?[A-Z][a-zA-Z.]+(?:[ \t]+[A-Z][a-zA-Z.]+){{0,3}})")
RE_ADDRESS = re.compile(r"(?im)^(\s*(?:registered\s+(?:office|address)|business\s+address|principal\s+place\s+of\s+business"
                        r"|premises|(?:registered\s*)?address|residence|office\s*address)\s*[:\-]\s*)(.+)$")
RE_PEOPLE = re.compile(r"(?im)^(\s*(?:directors\s*/\s*partners|directors|partners|designated\s+partners)\s*[:\-]\s*)(.+)$")


@dataclass
class Masker:
    """Stateful per document/application so the same name gets the same token."""
    persons: dict[str, str] = field(default_factory=dict)
    addresses: dict[str, str] = field(default_factory=dict)
    counts: Counter = field(default_factory=Counter)

    def _person(self, m: re.Match) -> str:
        name = m.group(2).strip()
        tok = self.persons.setdefault(name, f"PERSON_{len(self.persons) + 1}")
        self.counts["person"] += 1
        return m.group(1) + tok

    def _people(self, m: re.Match) -> str:
        toks = []
        for name in [x.strip() for x in re.split(r",|;| and ", m.group(2)) if x.strip()]:
            toks.append(self.persons.setdefault(name, f"PERSON_{len(self.persons) + 1}"))
            self.counts["person"] += 1
        return m.group(1) + ", ".join(toks)

    def _address(self, m: re.Match) -> str:
        addr = m.group(2).strip()
        tok = self.addresses.setdefault(addr, f"ADDR_{len(self.addresses) + 1}")
        self.counts["address"] += 1
        return m.group(1) + tok

    def _sub(self, rx: re.Pattern, kind: str, repl, text: str) -> str:
        def f(m):
            self.counts[kind] += 1
            return repl(m) if callable(repl) else repl
        return rx.sub(f, text)

    def mask(self, text: str) -> str:
        if not text:
            return text
        t = RE_PEOPLE.sub(self._people, text)
        t = RE_PERSON.sub(self._person, t)
        t = RE_ADDRESS.sub(self._address, t)
        # replace previously seen names anywhere else in the text
        for name, tok in self.persons.items():
            t = t.replace(name, tok)
            bare = re.sub(r"^(?:Mr|Mrs|Ms|Shri|Smt)\.?\s+", "", name)
            if bare != name and len(bare) > 3:
                t = t.replace(bare, tok)
        t = self._sub(RE_GSTIN, "gstin",
                      lambda m: "GSTIN#" + hashlib.sha256(m.group(0).encode()).hexdigest()[:8], t)
        t = self._sub(RE_PAN, "pan", "[PAN]", t)
        t = self._sub(RE_PASSPORT, "passport", lambda m: m.group(0).replace(m.group(1), "[ID]"), t)
        t = self._sub(RE_EMAIL, "email", "[EMAIL]", t)

        def aadhaar(m):
            digits = "".join(m.groups())
            if verhoeff_ok(digits):
                self.counts["aadhaar"] += 1
                return "[AADHAAR]"
            return m.group(0)
        t = RE_AADHAAR.sub(aadhaar, t)
        t = self._sub(RE_PHONE, "phone", "[PHONE]", t)
        t = self._sub(RE_ACCOUNT, "account", lambda m: "XXXX" + m.group(0)[-4:], t)
        t = self._sub(RE_PIN, "pin", "[PIN]", t)
        return t


def mask(text: str, masker: Masker | None = None) -> tuple[str, dict[str, int]]:
    m = masker or Masker()
    out = m.mask(text)
    return out, dict(m.counts)


def find_pii(text: str) -> list[str]:
    """Kinds of raw PII still present. Empty list == clean. Used as a hard assertion."""
    if not text:
        return []
    found = []
    if RE_PAN.search(text):
        found.append("pan")
    if RE_GSTIN.search(text):
        found.append("gstin")
    if any(verhoeff_ok("".join(m.groups())) for m in RE_AADHAAR.finditer(text)):
        found.append("aadhaar")
    if RE_EMAIL.search(text):
        found.append("email")
    if RE_PHONE.search(text):
        found.append("phone")
    if RE_ACCOUNT.search(text):
        found.append("account")
    if RE_PASSPORT.search(text):
        found.append("passport")
    return found


class PIIViolation(RuntimeError):
    pass


def assert_clean(text: str, where: str) -> None:
    kinds = find_pii(text)
    if kinds:
        raise PIIViolation(f"raw PII ({', '.join(kinds)}) blocked at {where}")
