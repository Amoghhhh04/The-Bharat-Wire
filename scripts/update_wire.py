#!/usr/bin/env python3
"""6-hour Gemini API + Google Search grounding updater for The Bharat Wire.

Uses Python standard library only (zero pip installs).
Required env var: GEMINI_API_KEY
Optional env var: GEMINI_MODEL (defaults to gemini-2.5-flash)
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data.json"
MAX_STORIES = 28
MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

VALID_SECTORS = {
    "Aerospace",
    "AI & Cloud",
    "Semiconduct",
    "Quantum",
    "Robotics",
    "Biotech",
    "Energy",
}

PROMPT_TEMPLATE = """You are the chief editor of The Bharat Wire, a global newspaper covering Indian technologies, scientific inventions, and Indian companies making global headlines.

Today's date (IST): {today_ist}

Search Google for the BIGGEST, most verifiable news from the last 24-48 hours about Indian companies, startups, labs, or institutions in:
- Aerospace
- AI & Cloud
- Semiconduct
- Quantum
- Robotics
- Biotech
- Energy

Return ONLY a valid JSON array (no markdown fences, no commentary) of 6 to 10 distinct real stories. Each object MUST have these exact keys:
- "headline": string (sharp newspaper headline)
- "subhead": string (1-sentence deck summary with concrete numbers)
- "company": string (company or institution name)
- "location": string (city in India)
- "sector": string (MUST be one of: Aerospace, AI & Cloud, Semiconduct, Quantum, Robotics, Biotech, Energy)
- "kicker": string (2-4 word uppercase-style kicker)
- "date": string (YYYY-MM-DD)
- "displayDate": string (e.g. "Dec 27, 2026")
- "tier": integer 1 to 5 (5 = historic global shockwave, 4 = major front-page breakthrough, 3 = big inside dispatch, 2 = wire brief, 1 = flash signal)
- "impactScore": integer 50 to 99 matching tier (93-99=T5, 86-92=T4, 78-85=T3, 68-77=T2, 50-67=T1)
- "stats": array of 2 to 4 objects {{"label": "...", "value": "..."}} with verified figures from the article
- "whyGlobal": string (1-2 sentences on why this matters globally)
- "body": array of 2 short factual paragraphs
- "sourceTitle": string (publication name)
- "sourceUrl": string (exact URL of the real source article)
- "tags": array of 2-3 short tags

Rules: Only include verified real news from search results. Never invent numbers or URLs. Use the exact spelling "Semiconduct" (not "Semiconductors")."""


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:64] or "story"


def call_gemini(prompt: str) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent?key={API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.2},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts).strip()
    if not text:
        raise RuntimeError(f"Empty Gemini response: {json.dumps(data)[:500]}")
    return text


def extract_json_array(raw: str) -> list[dict]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I)
    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start == -1 or end == -1 or end <= start:
        raise ValueError(f"No JSON array found in Gemini output:\n{cleaned[:500]}")
    parsed = json.loads(cleaned[start : end + 1])
    if not isinstance(parsed, list):
        raise ValueError("Expected a JSON list.")
    return parsed


def load_data() -> dict:
    if DATA_PATH.exists():
        return json.loads(DATA_PATH.read_text(encoding="utf-8"))
    return {
        "meta": {"edition": "Vol. IV · No. 1", "editionDate": "", "updatedAt": "", "cities": "Bengaluru · Hyderabad · Mumbai"},
        "stories": [],
    }


def main() -> None:
    if not API_KEY:
        print("ERROR: GEMINI_API_KEY environment variable is missing.", file=sys.stderr)
        sys.exit(1)

    now_ist = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30)))
    today_ist = now_ist.strftime("%A, %B %d, %Y")

    print(f"Calling Gemini ({MODEL}) with Google Search grounding…")
    try:
        raw = call_gemini(PROMPT_TEMPLATE.format(today_ist=today_ist))
    except urllib.error.HTTPError as e:
        print(f"Gemini HTTP error {e.code}: {e.read().decode('utf-8', 'ignore')[:600]}", file=sys.stderr)
        sys.exit(1)

    new_items = extract_json_array(raw)
    data = load_data()
    stories: list[dict] = data.get("stories", [])
    seen_urls = {str(s.get("sourceUrl", "")).split("?")[0] for s in stories if s.get("sourceUrl")}
    seen_titles = {slugify(s.get("headline", "")) for s in stories}

    added = 0
    for item in new_items:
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

    # Promote strongest headline to Tier 5 if none currently exists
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
