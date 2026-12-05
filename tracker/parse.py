"""
Turn a Master Direction PDF into numbered paragraphs.

RBI directions number their paragraphs 1, 2, 3 ... with sub-paragraphs (1), (a), (i) inside them,
and sometimes decimal numbers such as 5.2.1. A paragraph here is a top-level or decimal number
together with all the text under it, until the next number. Sub-items stay inside their parent.
Page headers/footers and the running title are dropped.
"""

import hashlib
import re

# "12. text", "12.3 text", "12.3.1. text" at the start of a line
PARA_RX = re.compile(r"^\s*(\d{1,3}(?:\.\d{1,3}){0,3})\.?\s+(?=\S)(.*)$")
# PDF text often puts the number on its own line: "4." then the text on the next line
LONE_RX = re.compile(r"^\s*(\d{1,3}(?:\.\d{1,3}){0,3})\.\s*$")
# lines that are page furniture, not content
NOISE_RX = re.compile(r"^\s*(page\s+\d+(\s+of\s+\d+)?|\d+\s*/\s*\d+|-\s*\d+\s*-|\d{1,3})\s*$", re.I)
CHAPTER_RX = re.compile(r"^\s*(chapter|part|section|annex(ure)?|appendix|schedule)\b[\s\-–—]*([ivxlcdm\d]+|[a-z])?\b",
                        re.I)


def pdf_to_text(path):
    import pymupdf
    with pymupdf.open(path) as doc:
        return "\n".join(page.get_text("text") for page in doc)


def _key(num):
    return tuple(int(x) for x in num.split("."))


def _plausible_next(prev, cand):
    """Accept a number as a new paragraph only if it plausibly follows the previous one.
    Stops amounts, years and table rows ("2025 ...", "40 per cent") from being read as paragraph numbers."""
    if prev is None:
        return cand[0] <= 3
    if cand[0] in (prev[0] + 1, prev[0] + 2) and len(cand) == 1:   # 4 -> 5 (or 6: one number lost in extraction)
        return True
    if cand[0] == prev[0] + 1 and all(x == 1 for x in cand[1:]):  # 4.3 -> 5.1
        return True
    if cand[:len(prev)] == prev and len(cand) == len(prev) + 1 and cand[-1] == 1:  # 5 -> 5.1
        return True
    if len(cand) == len(prev) and cand[:-1] == prev[:-1] and cand[-1] == prev[-1] + 1:  # 5.1 -> 5.2
        return True
    if len(cand) < len(prev) and cand[:-1] == prev[:len(cand) - 1] and cand[-1] == prev[len(cand) - 1] + 1:  # 5.2.3 -> 5.3
        return True
    return False


def clean(text):
    return re.sub(r"\s+", " ", text).strip()


# footnote markers glued to words or brackets: "exposures15,", "[***]2", "4[*****]", "10Where" -> removed for comparison
MARKER_RX = re.compile(r"(?<=[A-Za-z\]\)’'\"])\d{1,2}(?=[\s,;.)]|$)|(?<=\)\.)\d{1,2}(?=\s|$)|(?<![\w.])\d{1,2}(?=\[)|(?<![\w.,])\d{1,2}(?=[A-Z][a-z])")
DOTS_RX = re.compile(r"(\.\s?){4,}|…{2,}|(…\.?)+")
# amendment footnotes RBI prints at the page foot: "10 Substituted with effect from May 08, 2026 vide ..."
NOTE_START_RX = re.compile(r"^\s*\d{1,3}\s*(Substituted|Inserted|Deleted|Amended|Modified|Added|Omitted|Renumbered)\b"
                           r".{0,40}(w\.?e\.?f\.?|with effect from|vide)", re.I)
NOTE_END_RX = re.compile(r"(\d{4}|Directions)\s*[.)]?\s*$")


def normalize(text):
    """Text used to decide whether two versions of a paragraph are the same: drops footnote markers,
    dot leaders, hyphen spacing and case, so renumbered footnotes don't count as changes."""
    t = re.sub(r"\(\s*updated as on [^)]*\)", " ", text, flags=re.I)   # changes in every version by design
    t = DOTS_RX.sub(" ", t)
    t = MARKER_RX.sub("", t)
    t = re.sub(r"\s*-\s*", "-", t)
    return clean(t).lower()


def text_hash(text):
    return hashlib.sha1(normalize(text).encode("utf-8")).hexdigest()[:16]


def split_paragraphs(text):
    """-> list of {'para_no', 'chapter', 'text', 'hash'} in document order. Text before paragraph 1 is 'preamble'."""
    lines = text.splitlines()
    # running headers: short lines repeated on many pages
    counts = {}
    for ln in lines:
        k = ln.strip()
        if 0 < len(k) < 120:
            counts[k] = counts.get(k, 0) + 1
    repeated = {k for k, c in counts.items() if c >= 4 and not (PARA_RX.match(k) or LONE_RX.match(k))}

    paras, cur, prev, chapter = [], {"para_no": "preamble", "chapter": None, "lines": [], "notes": []}, None, None
    note = None                                  # amendment footnote being collected (can span lines)
    for ln in lines:
        s = ln.strip()
        if not s or NOISE_RX.match(s) or s in repeated:
            continue
        if DOTS_RX.search(s):                    # table-of-contents line with dot leaders
            continue
        if note is not None:
            note.append(s)
            if NOTE_END_RX.search(s) or len(note) >= 5:
                cur["notes"].append(clean(" ".join(note)))
                note = None
            continue
        if NOTE_START_RX.match(s):
            note = [s]
            if NOTE_END_RX.search(s):
                cur["notes"].append(clean(s))
                note = None
            continue
        if CHAPTER_RX.match(s) and len(s) < 120:
            chapter = s
        m = PARA_RX.match(s) or LONE_RX.match(s)
        if m and _plausible_next(prev, _key(m.group(1))):
            paras.append(cur)
            prev = _key(m.group(1))
            first = m.group(2) if m.re is PARA_RX else ""
            cur = {"para_no": m.group(1), "chapter": chapter, "lines": [first] if first else [], "notes": []}
            continue
        cur["lines"].append(s)
    if note:
        cur["notes"].append(clean(" ".join(note)))
    paras.append(cur)

    out = []
    for p in paras:
        body = clean(" ".join(p["lines"]))
        if body:
            out.append({"para_no": p["para_no"], "chapter": p["chapter"], "text": body, "hash": text_hash(body),
                        "notes": p["notes"]})
    return out


def parse_pdf(path):
    return split_paragraphs(pdf_to_text(path))
