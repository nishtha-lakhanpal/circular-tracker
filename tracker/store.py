"""
SQLite version store. One row per (direction, version date, paragraph).

A version is in force from its date until the day before the next version's date.
So "as of D" = the latest version whose date <= D. Before the first version there is no rule (abstain).
"""

import json
import os
import sqlite3

from .parse import parse_pdf

SCHEMA = """
CREATE TABLE IF NOT EXISTS directions (
    id INTEGER PRIMARY KEY, regulator TEXT NOT NULL DEFAULT 'RBI', title TEXT);
CREATE TABLE IF NOT EXISTS versions (
    direction_id INTEGER NOT NULL, version_date TEXT NOT NULL, valid_to TEXT,
    pdf_url TEXT, page_url TEXT, file TEXT,
    PRIMARY KEY (direction_id, version_date));
CREATE TABLE IF NOT EXISTS paragraphs (
    direction_id INTEGER NOT NULL, version_date TEXT NOT NULL, seq INTEGER NOT NULL,
    para_no TEXT NOT NULL, chapter TEXT, text TEXT NOT NULL, hash TEXT NOT NULL,
    PRIMARY KEY (direction_id, version_date, seq));
CREATE INDEX IF NOT EXISTS ix_para ON paragraphs (direction_id, para_no);
"""


class Store:
    def __init__(self, path="data/tracker.db"):
        if os.path.dirname(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        try:                                     # databases made before amendment notes were stored
            self.db.execute("ALTER TABLE paragraphs ADD COLUMN notes TEXT")
        except sqlite3.OperationalError:
            pass

    # ---------- writing ----------
    def add_version(self, direction_id, version_date, paragraphs, title=None, regulator="RBI",
                    pdf_url=None, page_url=None, file=None):
        self.db.execute("INSERT OR IGNORE INTO directions (id, regulator, title) VALUES (?,?,?)",
                        (direction_id, regulator, title))
        if title:
            self.db.execute("UPDATE directions SET title=? WHERE id=? AND title IS NULL", (title, direction_id))
        self.db.execute("DELETE FROM paragraphs WHERE direction_id=? AND version_date=?", (direction_id, version_date))
        self.db.execute("INSERT OR REPLACE INTO versions (direction_id, version_date, pdf_url, page_url, file) "
                        "VALUES (?,?,?,?,?)", (direction_id, version_date, pdf_url, page_url, file))
        self.db.executemany(
            "INSERT INTO paragraphs (direction_id, version_date, seq, para_no, chapter, text, hash, notes) "
            "VALUES (?,?,?,?,?,?,?,?)",
            [(direction_id, version_date, i, p["para_no"], p.get("chapter"), p["text"], p["hash"],
              json.dumps(p.get("notes") or []))
             for i, p in enumerate(paragraphs)])
        self._set_valid_to(direction_id)
        self.db.commit()

    def _set_valid_to(self, direction_id):
        dates = [r[0] for r in self.db.execute(
            "SELECT version_date FROM versions WHERE direction_id=? ORDER BY version_date", (direction_id,))]
        for d, nxt in zip(dates, dates[1:] + [None]):
            self.db.execute("UPDATE versions SET valid_to=? WHERE direction_id=? AND version_date=?",
                            (nxt, direction_id, d))

    def remove_version(self, direction_id, version_date):
        self.db.execute("DELETE FROM paragraphs WHERE direction_id=? AND version_date=?", (direction_id, version_date))
        self.db.execute("DELETE FROM versions WHERE direction_id=? AND version_date=?", (direction_id, version_date))
        self._set_valid_to(direction_id)
        self.db.commit()

    def ingest_folder(self, folder):
        """Load data/raw/<id>/ (manifest.json + PDFs) written by scrape_rbi.py."""
        man = json.load(open(os.path.join(folder, "manifest.json"), encoding="utf-8"))
        n = 0
        from .scrape_rbi import is_pdf
        for v in man["versions"]:
            path = os.path.join(folder, v["file"])
            if not is_pdf(path):
                print(f"  {man['direction_id']} {v['date']}: no valid PDF yet, skipped")
                self.remove_version(man["direction_id"], v["date"])   # clear rows from an earlier bad download
                continue
            paras = parse_pdf(path)
            self.add_version(man["direction_id"], v["date"], paras, title=man.get("title"),
                             pdf_url=v.get("pdf_url"), page_url=v.get("page_url"), file=v["file"])
            print(f"  {man['direction_id']} {v['date']}: {len(paras)} paragraphs")
            n += 1
        return n

    # ---------- reading ----------
    def directions(self):
        return [dict(r) for r in self.db.execute(
            "SELECT d.id, d.regulator, d.title, COUNT(v.version_date) AS n_versions, "
            "MIN(v.version_date) AS first, MAX(v.version_date) AS last "
            "FROM directions d LEFT JOIN versions v ON v.direction_id=d.id GROUP BY d.id ORDER BY d.id")]

    def versions(self, direction_id):
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM versions WHERE direction_id=? ORDER BY version_date", (direction_id,))]

    def version_in_force(self, direction_id, as_of):
        """Version dict in force on as_of (YYYY-MM-DD), or None if the direction did not exist yet."""
        r = self.db.execute(
            "SELECT * FROM versions WHERE direction_id=? AND version_date<=? ORDER BY version_date DESC LIMIT 1",
            (direction_id, as_of)).fetchone()
        return dict(r) if r else None

    def paragraphs(self, direction_id, version_date):
        return [dict(r) for r in self.db.execute(
            "SELECT para_no, chapter, text, hash, notes FROM paragraphs WHERE direction_id=? AND version_date=? ORDER BY seq",
            (direction_id, version_date))]

    def paragraphs_as_of(self, as_of, direction_id=None):
        """Every paragraph in force on as_of, across directions (or one). Each row carries its version window."""
        sql = ("SELECT p.direction_id, d.title, p.version_date, v.valid_to, v.pdf_url, p.para_no, p.chapter, p.text "
               "FROM paragraphs p JOIN versions v ON v.direction_id=p.direction_id AND v.version_date=p.version_date "
               "JOIN directions d ON d.id=p.direction_id "
               "WHERE p.version_date<=? AND (v.valid_to IS NULL OR v.valid_to>?)")
        args = [as_of, as_of]
        if direction_id is not None:
            sql += " AND p.direction_id=?"
            args.append(direction_id)
        return [dict(r) for r in self.db.execute(sql + " ORDER BY p.direction_id, p.seq", args)]

    def paragraph_history(self, direction_id, para_no):
        """Each version's text of one paragraph number, with a flag where it changed."""
        rows = []
        for v in self.versions(direction_id):
            r = self.db.execute("SELECT text, hash FROM paragraphs WHERE direction_id=? AND version_date=? AND para_no=?",
                                (direction_id, v["version_date"], para_no)).fetchone()
            rows.append({"version_date": v["version_date"], "text": r["text"] if r else None,
                         "hash": r["hash"] if r else None})
        prev = object()
        for row in rows:
            row["changed"] = row["hash"] != prev
            prev = row["hash"]
        return rows
