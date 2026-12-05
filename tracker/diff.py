"""
Paragraph-level diff between two versions of a direction.

Identical text is matched first (so a clause that only moved is "renumbered", not deleted and re-added),
then edited clauses by similarity (rapidfuzz), preferring the same paragraph number.
Whatever is still left is added (only in the new version) or removed (only in the old one).
Each change carries a word-level diff so the app can colour it.
"""

import difflib
import json
import re

from collections import Counter

from rapidfuzz import fuzz

from .parse import normalize

RENUMBER_MIN = 85   # similarity (0-100) to call two differently numbered paragraphs the same clause
SAME_NO_MIN = 50    # same number: lower bar, the clause was edited in place


def words_diff(before, after):
    """-> list of (op, text) with op in {'=', '-', '+'}"""
    a, b = re.findall(r"\S+", before or ""), re.findall(r"\S+", after or "")
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag == "equal":
            out.append(("=", " ".join(a[i1:i2])))
        else:
            if i2 > i1:
                out.append(("-", " ".join(a[i1:i2])))
            if j2 > j1:
                out.append(("+", " ".join(b[j1:j2])))
    return out


def _sim(x, y):
    return fuzz.ratio(normalize(x), normalize(y))


GLUED_NOTE = re.compile(r"^\d{1,2}(?=[a-z(\[]{2,})")      # "24not", "10where" after lowercasing


def bag(text):
    """Word counts used to decide if a change is material. A bare 1-2 digit number followed by a capitalised
    word ("15 That is after ...") is a footnote number and is dropped; "30 per cent" is kept."""
    raw = re.findall(r"\S+", text or "")
    keep = []
    for i, t in enumerate(raw):
        nxt = raw[i + 1] if i + 1 < len(raw) else ""
        if re.fullmatch(r"\d{1,2}[A-Za-z]?", t) and (not nxt or nxt[:1].isupper()):
            continue
        keep.append(t)
    toks = [GLUED_NOTE.sub("", t) for t in normalize(" ".join(keep)).split()]
    return Counter(t for t in toks if t)


def same_chars(x, y):
    """Same characters once spaces are ignored: catches 'RBI/2008- 09' vs 'RBI/2008-09' and words split
    differently by the PDF extractor. Any changed digit or letter still makes it differ."""
    return Counter("".join(bag(x).elements())) == Counter("".join(bag(y).elements()))


def same_words(x, y):
    """Same words in a different order: PDF tables are often extracted in a different cell order
    from one version to the next. That is a layout change, not a rule change."""
    return bag(x) == bag(y)


def material_delta(before, after):
    """Words added / removed once footnote numbers and cell order are ignored."""
    a, b = bag(before), bag(after)
    return sorted((b - a).elements()), sorted((a - b).elements())


# never call a change cosmetic if one of these words appears or disappears
MEANING_WORDS = {"not", "no", "nil", "shall", "may", "must", "only", "except", "unless", "without", "any", "all",
                 "and", "or", "minimum", "maximum", "above", "below", "less", "more", "than", "deleted"}


def _mark_layout_changes(changes):
    """Second pass over 'modified' paragraphs:
    - only footnote numbers / cell order differ                      -> 'unchanged'
    - text moved between neighbouring paragraphs (a table extracted on the other side of a boundary):
      the two paragraphs together have the same words                -> 'layout' for both
    - a handful of header words appear or vanish, no number changed  -> 'layout'
    Everything else stays 'modified' and carries added_words / removed_words."""
    mods = [c for c in changes if c["type"] in ("modified", "renumbered+modified")]
    for c in mods:
        added, removed = material_delta(c["before"], c["after"])
        c["added_words"], c["removed_words"] = added, removed
        if (not added and not removed) or same_chars(c["before"], c["after"]):
            c["type"] = "unchanged" if c["type"] == "modified" else "renumbered"
    mods = [c for c in mods if c["type"] in ("modified", "renumbered+modified")]
    for x, y in zip(mods, mods[1:]):
        if x["type"] == "layout" and y["type"] == "layout":
            continue
        if same_chars(x["before"] + " " + y["before"], x["after"] + " " + y["after"]):
            x["type"] = y["type"] = "layout"
    for c in mods:
        if c["type"] == "layout":
            continue
        delta = c["added_words"] + c["removed_words"]
        has_number = any(re.search(r"\d", t) for t in delta)
        shifted = set(c["added_words"]) <= set(bag(c["before"])) and set(c["removed_words"]) <= set(bag(c["after"]))
        if len(delta) <= 6 and not has_number and shifted and not (set(delta) & MEANING_WORDS):
            c["type"] = "layout"                 # repeated table-header words re-extracted, nothing new said


def diff_paragraphs(old, new):
    """old, new: lists of {'para_no', 'text', 'hash'} -> list of change dicts (unchanged ones included).

    1. identical text, same number            -> unchanged
    2. identical text, different number       -> renumbered
    3. remaining pairs, best match first: same number and similarity >= SAME_NO_MIN -> modified;
       different number and similarity >= RENUMBER_MIN -> renumbered+modified
    4. the rest                                -> added / removed
    """
    changes, used_o, used_n = [], set(), set()

    def take(i, j, kind, score=100.0):
        used_o.add(i)
        used_n.add(j)
        o, n = old[i], new[j]
        changes.append({"type": kind, "para_no": n["para_no"], "old_para_no": o["para_no"],
                        "before": o["text"], "after": n["text"], "similarity": round(score, 1)})

    old_idx = {}
    for i, o in enumerate(old):
        old_idx.setdefault(o["hash"], []).append(i)
    for j, n in enumerate(new):                       # 1 + 2: identical text
        cands = [i for i in old_idx.get(n["hash"], []) if i not in used_o]
        if cands:
            same = [i for i in cands if old[i]["para_no"] == n["para_no"]]
            i = (same or cands)[0]
            take(i, j, "unchanged" if same else "renumbered")

    pairs = []                                        # 3: fuzzy, best first
    for i, o in enumerate(old):
        if i in used_o:
            continue
        for j, n in enumerate(new):
            if j in used_n:
                continue
            sim = _sim(o["text"], n["text"])
            same_no = o["para_no"] == n["para_no"]
            if sim >= (SAME_NO_MIN if same_no else RENUMBER_MIN):
                pairs.append((sim + (15 if same_no else 0), sim, i, j, same_no))
    for _, sim, i, j, same_no in sorted(pairs, reverse=True):
        if i not in used_o and j not in used_n:
            if same_words(old[i]["text"], new[j]["text"]):
                take(i, j, "unchanged" if same_no else "renumbered", sim)
            else:
                take(i, j, "modified" if same_no else "renumbered+modified", sim)

    for j, n in enumerate(new):                       # 4
        if j not in used_n:
            changes.append({"type": "added", "para_no": n["para_no"], "old_para_no": None,
                            "before": None, "after": n["text"]})
    for i, o in enumerate(old):
        if i not in used_o:
            changes.append({"type": "removed", "para_no": None, "old_para_no": o["para_no"],
                            "before": o["text"], "after": None})

    order = {p["para_no"]: k for k, p in enumerate(new)}
    old_order = {p["para_no"]: k for k, p in enumerate(old)}
    changes.sort(key=lambda c: order[c["para_no"]] if c["para_no"] in order else old_order[c["old_para_no"]] + 0.5)
    _mark_layout_changes(changes)
    new_notes = {p["para_no"]: p.get("notes") for p in new}
    for c in changes:
        if c["type"] not in ("unchanged", "renumbered", "layout") and c["before"] and c["after"]:
            c["words"] = words_diff(c["before"], c["after"])
        notes = new_notes.get(c["para_no"])
        if isinstance(notes, str):
            notes = json.loads(notes or "[]")
        if notes:
            c["amendment_notes"] = notes
    return changes


def diff_versions(store, direction_id, from_date, to_date, include_layout=False):
    """Diff the versions in force on two dates. Returns a dict with the two version dates and the changes.
    'layout' changes (PDF extraction differences, no new words) are left out unless include_layout."""
    a = store.version_in_force(direction_id, from_date)
    b = store.version_in_force(direction_id, to_date)
    if not a or not b:
        return {"direction_id": direction_id, "from_version": a and a["version_date"],
                "to_version": b and b["version_date"], "changes": [],
                "note": "no version in force on " + (from_date if not a else to_date)}
    changes = diff_paragraphs(store.paragraphs(direction_id, a["version_date"]),
                              store.paragraphs(direction_id, b["version_date"]))
    changed = [c for c in changes if c["type"] != "unchanged" and (include_layout or c["type"] != "layout")]
    hidden = sum(c["type"] == "layout" for c in changes) if not include_layout else 0
    summary = {}
    for c in changed:
        summary[c["type"]] = summary.get(c["type"], 0) + 1
    return {"direction_id": direction_id, "from_version": a["version_date"], "to_version": b["version_date"],
            "summary": summary, "layout_only_hidden": hidden, "changes": changed}
