#!/usr/bin/env python3
"""6-hour Free-Tier updater for The Bharat Wire.

1. Fetches fresh Indian tech/invention headlines from Google News RSS (free, no key).
2. Sends them to Gemini API (gemini-3.5-flash-lite) WITHOUT Google Search grounding
   to rank magnitude (Tier 1-5 / score 50-99), summarize, and output clean JSON.
3. Fetches each article's og:image / twitter:image thumbnail automatically.
4. Deduplicates and saves to data.json.

Stdlib only — zero pip installs required.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data.json"
MAX_STORIES = 28
MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

FEEDS = [
    ("Aerospace",   "India space startup OR Skyroot OR Agnikul OR Pixxel OR ISRO OR Dhruva Space"),
    ("AI & Cloud",  "Indian AI startup OR Sarvam AI OR Neysa OR IndiaAI OR foundation model India"),
    ("Semiconduct", "India semiconductor OR Semicon India OR Micron OR Tata Electronics chip"),
    ("Quantum",     "India quantum computing OR QpiAI OR National Quantum Mission"),
    ("Robotics",    "India robotics startup OR CynLr OR physical AI India OR drone defense India"),
    ("Biotech",     "India biotech breakthrough OR ImmunoACT OR CAR-T India OR medtech India"),
    ("Energy",      "India green hydrogen OR green ammonia SECI OR EV battery breakthrough India"),
]

VALID_SECTORS = {s for s, _ in FEEDS}


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:64] or "story"


def clean_html(raw: str) -> str:
    no_tags = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", html.unescape(no_tags)).strip()


def fetch_og_image(article_url: str, timeout: int = 8) -> str | None:
    try:
        req = urllib.request.Request(
            article_url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; TheBharatWireBot/1.0)"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            chunk = resp.read(250_000).decode("utf-8", errors="ignore")
        for pat in (
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
            r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
        ):
            m = re.search(pat, chunk, flags=re.I)
            if m and m.group(1).startswith(("http://", "https://")):
                return m.group(1).replace("http://", "https://", 1)
    except Exception:
        pass
    return None


def fetch_all_rss() -> list[dict]:
    items: list[dict] = []
    seen: set[str] = set()
    for sector, query in FEEDS:
        encoded = urllib.parse.quote(query)
        url = f"https://news.google.com/rss/search?q={encoded}+when:2d&hl=en-IN&gl=IN&ceid=IN:en"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "TheBharatWireBot/1.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                xml_bytes = resp.read()
            root = ET.fromstring(xml_bytes)
        except Exception as exc:
            print(f"[warn] RSS failed for {sector}: {exc}")
            continue

        for entry in root.findall("./channel/item")[:4]:
            title_raw = (entry.findtext("title") or "").strip()
            link = (entry.findtext("link") or "").strip()
            source = (entry.findtext("source") or "News Wire").strip()
            pub_raw = (entry.findtext("pubDate") or "").strip()
            desc = clean_html(entry.findtext("description") or "")
            title = re.sub(r"\s+-\s+[^-]+$", "", title_raw).strip() or title_raw
            if not title or not link:
                continue
            key = slugify(title)
            if key in seen:
                continue
            seen.add(key)
            try:
                pub_dt = email.utils.parsedate_to_datetime(pub_raw)
            except Exception:
                pub_dt = dt.datetime.now(dt.timezone.utc)
            items.append({
                "sector": sector,
                "headline": title,
                "sourceTitle": source,
                "sourceUrl": link,
                "summary": desc[:260],
                "date": pub_dt.strftime("%Y-%m-%d"),
                "displayDate": pub_dt.strftime("%b %d, %Y").replace(" 0", " "),
            })
    return items


def call_gemini(raw_items: list[dict]) -> list[dict]:
    prompt = (
        "You are the editor of The Bharat Wire (a newspaper covering Indian tech, "
        "inventions, and companies making global headlines).\n\n"
        "From the raw headlines below, pick the 8 to 12 most important Indian tech/"
        "science/company stories. Do NOT invent URLs, facts, or numbers — only use "
        "what appears in each input item.\n\n"
        "Return ONLY a valid JSON array (no markdown fences) where each object has:\n"
        '- "headline": exact cleaned headline\n'
        '- "subhead": concise 1-sentence summary\n'
        '- "company": company, startup, or agency name (or source if unclear)\n'
        '- "location": Indian city if mentioned, else "India"\n'
        '- "sector": exact sector from input (keep "Semiconduct" exact)\n'
        '- "kicker": 2-4 word kicker\n'
        '- "date": YYYY-MM-DD from input\n'
        '- "displayDate": from input\n'
        '- "tier": integer 1-5 (5=biggest global shockwave, 4=major breakthrough, 3=big dispatch, 2=brief, 1=flash)\n'
        '- "impactScore": integer 50-99 matching tier (93-99=T5, 86-92=T4, 78-85=T3, 68-77=T2, 50-67=T1)\n'
        '- "stats": array of 1-2 objects {"label":"...","value":"..."} from input text\n'
        '- "whyGlobal": 1 sentence on why it matters globally\n'
        '- "body": array of 1-2 short factual sentences\n'
        '- "sourceTitle": from input\n'
        '- "sourceUrl": EXACT sourceUrl from input\n'
        '- "tags": array of 2 short tags\n\n'
        f"RAW HEADLINES:\n{json.dumps(raw_items, ensure_ascii=False)}"
    )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent?key={API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        res = json.loads(resp.read().decode("utf-8"))

    parts = res.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    start, end = cleaned.find("["), cleaned.rfind("]")
    if start == -1 or end == -1 or end <= start:
        raise ValueError(f"No JSON array returned:\n{cleaned[:400]}")
    return json.loads(cleaned[start : end + 1])


def load_data() -> dict:
    if DATA_PATH.exists():
        return json.loads(DATA_PATH.read_text(encoding="utf-8"))
    return {
        "meta": {"edition": "Vol. IV · No. 1", "editionDate": "", "updatedAt": "", "cities": "Bengaluru · Hyderabad · Mumbai"},
        "stories": [],
    }


def main() -> None:
    if not API_KEY:
        print("ERROR: GEMINI_API_KEY is missing.", file=sys.stderr)
        sys.exit(1)

    now_ist = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30)))
    raw_items = fetch_all_rss()
    print(f"Fetched {len(raw_items)} raw RSS headlines.")
    if not raw_items:
        print("No RSS items found; keeping existing data.json.")
        return

    print(f"Curating with Gemini ({MODEL}, Free-tier mode)…")
    try:
        curated = call_gemini(raw_items)
    except urllib.error.HTTPError as e:
        print(f"Gemini HTTP error {e.code}: {e.read().decode('utf-8', 'ignore')[:600]}", file=sys.stderr)
        sys.exit(1)

    data = load_data()
    stories: list[dict] = data.get("stories", [])
    seen_urls = {str(s.get("sourceUrl", "")).split("?")[0] for s in stories if s.get("sourceUrl")}
    seen_titles = {slugify(s.get("headline", "")) for s in stories}

    added = 0
    for item in curated:
        headline = str(item.get("headline", "")).strip()
        src_url = str(item.get("sourceUrl", "")).strip()
        sector = str(item.get("sector", "AI & Cloud")).strip()
        if sector not in VALID_SECTORS:
            sector = "AI & Cloud"
        if not headline or not src_url.startswith("http"):
            continue
        norm_url = src_url.split("?")[0]
        norm_title = slugify(headline)
        if norm_url in seen_urls or norm_title in seen_titles:
            continue

        tier = max(1, min(5, int(item.get("tier", 2))))
        score = max(50, min(99, int(item.get("impactScore", 70))))
        date_str = str(item.get("date", now_ist.strftime("%Y-%m-%d"))).strip()
        image_url = fetch_og_image(src_url)

        stories.append({
            "id": f"{norm_title}-{date_str}",
            "tier": tier,
            "impactScore": score,
            "sector": sector,
            "company": str(item.get("company", "India Tech")).strip(),
            "location": str(item.get("location", "India")).strip(),
            "date": date_str,
            "displayDate": str(item.get("displayDate", now_ist.strftime("%b %d, %Y"))).strip(),
            "kicker": str(item.get("kicker", "Wire Dispatch")).strip(),
            "headline": headline,
            "subhead": str(item.get("subhead", "")).strip(),
            "image": image_url,
            "stats": item.get("stats", []) if isinstance(item.get("stats"), list) else [],
            "whyGlobal": str(item.get("whyGlobal", "")).strip(),
            "body": item.get("body", []) if isinstance(item.get("body"), list) else [str(item.get("subhead", ""))],
            "sourceTitle": str(item.get("sourceTitle", "News Wire")).strip(),
            "sourceUrl": src_url,
            "tags": item.get("tags", [sector]) if isinstance(item.get("tags"), list) else [sector],
        })
        seen_urls.add(norm_url)
        seen_titles.add(norm_title)
        added += 1

    stories.sort(key=lambda s: (int(s.get("tier", 1)), int(s.get("impactScore", 0)), str(s.get("date", ""))), reverse=True)
    if stories and not any(int(s.get("tier", 0)) == 5 for s in stories):
        stories[0]["tier"] = 5
    stories = stories[:MAX_STORIES]

    data["meta"] = {
        "edition": f"Vol. IV · No. {now_ist.timetuple().tm_yday}",
        "editionDate": now_ist.strftime("%A, %B %d, %Y · %I:%M %p IST").replace(" 0", " "),
        "updatedAt": now_ist.strftime("%Y-%m-%d %H:%M IST"),
        "cities": "Bengaluru · Hyderabad · Mumbai",
    }
    data["stories"] = stories
    DATA_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Done. Added {added} new stories. Total saved: {len(stories)}.")


if __name__ == "__main__":
    main()
