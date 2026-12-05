"""
Download every version of an RBI Master Direction.

RBI lists old versions at  NotificationPreVersion.aspx?id=<id>  ("Updated as on <date>" -> &Histid=<n>).
Each version page links one PDF on rbidocs.rbi.org.in. The current version lives at
NotificationUser.aspx?Id=<id>&Mode=0 and is added too.

Output: data/raw/<id>/<YYYY-MM-DD>.pdf and data/raw/<id>/manifest.json
Every file is downloaded once; re-running only fetches what is missing.
"""

import json
import os
import re
import time
from datetime import datetime
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE = "https://rbi.org.in/Scripts/"
PREV = BASE + "NotificationPreVersion.aspx?id={id}"
CURRENT = BASE + "NotificationUser.aspx?Id={id}&Mode=0"
HEADERS = {"User-Agent": "Mozilla/5.0 (circular-tracker research project)"}
PAUSE = float(os.environ.get("SCRAPE_PAUSE", "2"))  # seconds between requests, be polite

DATE_RX = re.compile(r"([A-Z][a-z]{2,8})\.?\s+(\d{1,2}),\s*(\d{4})")


def parse_date(text):
    """'Updated as on Jan 09, 2026' -> '2026-01-09' (None if no date)."""
    m = DATE_RX.search(text or "")
    if not m:
        return None
    mon, day, year = m.groups()
    try:
        return datetime.strptime(f"{mon[:3]} {day} {year}", "%b %d %Y").strftime("%Y-%m-%d")
    except ValueError:
        return None


def list_previous_versions(html, page_url=PREV):
    """Parse a previous-versions page -> [{'date', 'histid', 'url'}] sorted by date."""
    soup = BeautifulSoup(html, "html.parser")
    out = {}
    for a in soup.find_all("a", href=True):
        m = re.search(r"Histid=(\d+)", a["href"], re.I)
        if not m:
            continue
        date = parse_date(a.get_text(" ", strip=True)) or parse_date(a.find_parent().get_text(" ", strip=True))
        if date:
            out[date] = {"date": date, "histid": int(m.group(1)), "url": urljoin(page_url, a["href"])}
    return sorted(out.values(), key=lambda v: v["date"])


def find_pdf_link(html, page_url=BASE):
    """First link to a .pdf on a version page (RBI hosts them on rbidocs.rbi.org.in)."""
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.find_all("a", href=True):
        if a["href"].lower().split("?")[0].endswith(".pdf"):
            return urljoin(page_url, a["href"].strip())
    return None


def find_title(html):
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.find_all("a", href=True):
        if a["href"].lower().split("?")[0].endswith(".pdf"):
            t = a.get_text(" ", strip=True)
            if len(t) > 15:
                return t
    for tag in soup.find_all(["b", "strong", "td", "h2"]):
        t = tag.get_text(" ", strip=True)
        if "Direction" in t and 15 < len(t) < 300:
            return t
    return None


def date_from_pdf_url(url):
    """NOTIFICATION_13159_28_11_2025.PDF -> '2025-11-28' (RBI's naming, used as a fallback)."""
    m = re.search(r"_(\d{1,2})_(\d{1,2})_(\d{4})\.pdf", url or "", re.I)
    if m:
        d, mth, y = map(int, m.groups())
        return f"{y:04d}-{mth:02d}-{d:02d}"
    return None


def is_pdf(data_or_path):
    """True if the bytes (or the file) start like a PDF. RBI's PDF host may return an HTML bot-check page instead."""
    if isinstance(data_or_path, (bytes, bytearray)):
        return bytes(data_or_path[:5]) == b"%PDF-"
    try:
        with open(data_or_path, "rb") as f:
            return f.read(5) == b"%PDF-"
    except OSError:
        return False


class Fetcher:
    def __init__(self, session=None, pause=PAUSE):
        self.s = session or requests.Session()
        self.s.headers.update(HEADERS)
        self.pause = pause

    def get(self, url):
        for attempt in range(3):
            try:
                r = self.s.get(url, timeout=60)
                r.raise_for_status()
                time.sleep(self.pause)
                return r
            except requests.RequestException as e:
                print(f"  retry {attempt + 1}/3 {url}: {e}")
                time.sleep(5 * (attempt + 1))
        raise RuntimeError(f"could not fetch {url}")

    def get_pdf(self, url):
        """The PDF bytes, or None if the server answered with something that is not a PDF."""
        data = self.get(url).content
        return data if is_pdf(data) else None


def _save_manifest(manifest, path):
    manifest["versions"].sort(key=lambda x: x["date"])
    with open(path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)


def scrape_direction(direction_id, out_dir="data/raw", fetcher=None):
    """List every version and its PDF link, and download the PDFs the server hands out.
    PDFs it does not hand out are listed in MISSING.txt so you can save them from your browser."""
    fetcher = fetcher or Fetcher()
    folder = os.path.join(out_dir, str(direction_id))
    os.makedirs(folder, exist_ok=True)
    man_path = os.path.join(folder, "manifest.json")
    manifest = json.load(open(man_path, encoding="utf-8")) if os.path.exists(man_path) else {
        "direction_id": direction_id, "title": None, "versions": []}
    known = {v["date"]: v for v in manifest["versions"]}
    have = {d for d, v in known.items() if is_pdf(os.path.join(folder, v["file"]))}

    prev_url = PREV.format(id=direction_id)
    versions = list_previous_versions(fetcher.get(prev_url).text, prev_url)
    print(f"{direction_id}: {len(versions)} previous versions listed")

    cur_url = CURRENT.format(id=direction_id)
    cur_html = fetcher.get(cur_url).text
    cur_pdf = find_pdf_link(cur_html, cur_url)
    manifest["title"] = manifest["title"] or find_title(cur_html)
    cur_date = date_from_pdf_url(cur_pdf)
    if cur_pdf and cur_date and cur_date not in {v["date"] for v in versions}:
        versions.append({"date": cur_date, "histid": None, "url": cur_url, "pdf_url": cur_pdf})

    missing = []
    for v in sorted(versions, key=lambda v: v["date"]):
        if v["date"] in have:
            continue
        pdf_url = v.get("pdf_url") or known.get(v["date"], {}).get("pdf_url")
        if not pdf_url:
            html = fetcher.get(v["url"]).text
            pdf_url = find_pdf_link(html, v["url"])
            manifest["title"] = manifest["title"] or find_title(html)
        if not pdf_url:
            print(f"  {v['date']}: no PDF link found on {v['url']}, skipped")
            continue
        fname = f"{v['date']}.pdf"
        entry = {"date": v["date"], "histid": v["histid"], "page_url": v["url"], "pdf_url": pdf_url, "file": fname}
        manifest["versions"] = [x for x in manifest["versions"] if x["date"] != v["date"]] + [entry]
        data = fetcher.get_pdf(pdf_url)
        path = os.path.join(folder, fname)
        if data:
            with open(path, "wb") as f:
                f.write(data)
            print(f"  {v['date']}: saved {fname}")
        else:
            if os.path.exists(path):
                os.remove(path)                      # drop an earlier non-PDF response saved as .pdf
            missing.append(entry)
            print(f"  {v['date']}: server returned a page, not the PDF; added to MISSING.txt")
        _save_manifest(manifest, man_path)

    _save_manifest(manifest, man_path)
    miss_path = os.path.join(folder, "MISSING.txt")
    if missing:
        with open(miss_path, "w", encoding="utf-8") as f:
            f.write("Open each link in your browser, save the PDF (keep RBI's file name), then run:\n"
                    "  python -m tracker.cli import-pdfs <folder you saved them in>\n\n")
            f.writelines(m["pdf_url"] + "\n" for m in missing)
        print(f"\n{len(missing)} PDFs need a manual download. Links are in {miss_path}")
    elif os.path.exists(miss_path):
        os.remove(miss_path)
    return manifest


RBI_NAME = re.compile(r"NOTIFICATION_(\d+)_(\d{1,2})_(\d{1,2})_(\d{4})(?:\s*\(\d+\))?\.pdf$", re.I)


def import_pdfs(src_folder, out_dir="data/raw"):
    """Copy PDFs you saved from your browser (RBI names them NOTIFICATION_<id>_<dd>_<mm>_<yyyy>.PDF) into data/raw."""
    import shutil
    n = 0
    for name in sorted(os.listdir(src_folder)):
        m = RBI_NAME.search(name)
        path = os.path.join(src_folder, name)
        if not m:
            continue
        if not is_pdf(path):
            print(f"  {name}: not a real PDF, skipped")
            continue
        did, d, mth, y = int(m[1]), int(m[2]), int(m[3]), int(m[4])
        date = f"{y:04d}-{mth:02d}-{d:02d}"
        folder = os.path.join(out_dir, str(did))
        os.makedirs(folder, exist_ok=True)
        man_path = os.path.join(folder, "manifest.json")
        manifest = json.load(open(man_path, encoding="utf-8")) if os.path.exists(man_path) else {
            "direction_id": did, "title": None, "versions": []}
        old = next((v for v in manifest["versions"] if v["date"] == date), {})
        entry = dict(old, date=date, file=f"{date}.pdf")
        entry.setdefault("pdf_url", None)
        manifest["versions"] = [v for v in manifest["versions"] if v["date"] != date] + [entry]
        shutil.copyfile(path, os.path.join(folder, entry["file"]))
        _save_manifest(manifest, man_path)
        print(f"  {did} {date}: imported {name}")
        n += 1
    print(f"{n} PDFs imported")
    return n
