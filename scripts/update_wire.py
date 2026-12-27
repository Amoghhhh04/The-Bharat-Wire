#!/usr/bin/env python3
"""
The Bharat Wire — Free-tier RSS + Scraped Image + Gemini Press Curator
Zero external pip packages required (Python stdlib only).
"""
import datetime as dt
import hashlib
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

API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
DATA_PATH = Path("data.json")
MAX_STORIES = 16
MAX_IMAGE_FETCHES = 28

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0.0.0 Safari/537.36"
)

# Direct publisher RSS feeds give real URLs and media tags for reliable thumbnails
DIRECT_FEEDS = [
    ("The Hindu", "https://www.thehindu.com/sci-tech/technology/feeder/default.rss"),
    ("The Hindu Science", "https://www.thehindu.com/sci-tech/science/feeder/default.rss"),
    ("Livemint Tech", "https://www.livemint.com/rss/technology"),
    ("Economic Times Tech", "https://economictimes.indiatimes.com/tech/rssfeeds/13357270.cms"),
    ("Indian Express Tech", "https://indianexpress.com/section/technology/feed/"),
    ("Inc42", "https://inc42.com/feed/"),
    ("YourStory", "https://yourstory.com/feed"),
]

# Google News RSS fills niche deep-tech sectors
GNEWS_QUERIES = [
    "ISRO OR Skyroot OR Agnikul OR Pixxel space India",
    "India semiconductor chip fab Semicon",
    "India AI startup Sarvam OR Krutrim OR Neysa",
    "India quantum computing OR robotics OR biotech breakthrough",
    "India green hydrogen OR solar GW clean energy",
]

VALID_SECTORS = [
    "Aerospace",
    "AI & Cloud",
    "Semiconduct",
    "Quantum",
    "Robotics",
    "Biotech",
    "Energy",
]

JUNK_IMG_PATTERNS = (
    "logo", "favicon", "sprite", "icon", "placeholder",
    "1x1", "pixel", "avatar", "banner-default", "google.com",
    "gstatic.com", "googleusercontent.com", ".svg",
)


def fetch_url(url: str, timeout: int = 8) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-IN,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(350_000)
        return raw.decode("utf-8", errors="ignore")


def is_good_image(url: str) -> bool:
    if not url:
        return False
    u = url.strip()
    if not u.startswith("https://"):
        return False
    low = u.lower()
    if any(p in low for p in JUNK_IMG_PATTERNS):
        return False
    return True


def extract_rss_image(item: ET.Element, description: str) -> str:
    # 1. media:content / media:thumbnail
    for el in item.iter():
        tag = el.tag.lower().split("}")[-1]
        if tag in ("content", "thumbnail"):
            url = el.attrib.get("url", "").strip()
            if is_good_image(url):
                return url
        if tag == "enclosure":
            mtype = el.attrib.get("type", "").lower()
            url = el.attrib.get("url", "").strip()
            if ("image" in mtype or not mtype) and is_good_image(url):
                return url

    # 2. <img> inside description HTML
    if description:
        m = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', description, re.I)
        if m and is_good_image(html.unescape(m.group(1))):
            return html.unescape(m.group(1))
    return ""


def scrape_og_image(article_url: str) -> str:
    # Skip Google News opaque redirect URLs (blocked/return Google logo)
    if not article_url or "news.google.com" in article_url:
        return ""
    try:
        page = fetch_url(article_url, timeout=6)
    except Exception:
        return ""

    patterns = [
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
        r'<meta[^>]+name=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image(?::src)?["\']',
    ]
    for pat in patterns:
        m = re.search(pat, page, re.I)
        if m:
            candidate = html.unescape(m.group(1)).strip()
            if candidate.startswith("//"):
                candidate = "https:" + candidate
            if is_good_image(candidate):
                return candidate
    return ""


def strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(text or ""))).strip()


def parse_feed(source_label: str, feed_url: str, limit: int = 10) -> list[dict]:
    items_out = []
    try:
        xml_text = fetch_url(feed_url, timeout=10)
        root = ET.fromstring(xml_text)
    except Exception as exc:
        print(f"Feed skipped ({source_label}): {exc}")
        return items_out

    for item in root.findall(".//item")[:limit]:
        title = strip_html(item.findtext("title", ""))
        link = (item.findtext("link", "") or "").strip()
        desc_raw = item.findtext("description", "") or ""
        pub_date = (item.findtext("pubDate", "") or "").strip()
        src_el = item.find("source")
        src_name = strip_html(src_el.text if src_el is not None and src_el.text else source_label)

        if not title or not link:
            continue

        img = extract_rss_image(item, desc_raw)
        items_out.append({
            "title": title,
            "url": link,
            "snippet": strip_html(desc_raw)[:260],
            "source": src_name,
            "pubDate": pub_date[:16],
            "image": img,
        })
    return items_out


def collect_candidates() -> list[dict]:
    pool: list[dict] = []
    seen_titles: set[str] = set()

    for label, url in DIRECT_FEEDS:
        for art in parse_feed(label, url, limit=10):
            key = re.sub(r"\W+", "", art["title"].lower())[:48]
            if key and key not in seen_titles:
                seen_titles.add(key)
                pool.append(art)

    for q in GNEWS_QUERIES:
        encoded = urllib.parse.quote(q)
        gurl = f"https://news.google.com/rss/search?q={encoded}+when:3d&hl=en-IN&gl=IN&ceid=IN:en"
        for art in parse_feed("Google News", gurl, limit=6):
            key = re.sub(r"\W+", "", art["title"].lower())[:48]
            if key and key not in seen_titles:
                seen_titles.add(key)
                pool.append(art)

    # Enrich direct-feed articles that lack an RSS thumbnail via og:image
    fetches = 0
    for art in pool:
        if not art["image"] and "news.google.com" not in art["url"] and fetches < MAX_IMAGE_FETCHES:
            art["image"] = scrape_og_image(art["url"])
            fetches += 1

    # Prioritize items with verified scraped images so the front page looks rich
    pool.sort(key=lambda x: (0 if x["image"] else 1))
    print(f"Collected {len(pool)} unique headlines ({sum(1 for x in pool if x['image'])} with images).")
    return pool[:48]


def call_gemini(candidates: list[dict]) -> list[dict]:
    if not API_KEY:
        print("GEMINI_API_KEY is missing.", file=sys.stderr)
        sys.exit(1)

    compact_input = [
        {
            "idx": i,
            "title": c["title"],
            "source": c["source"],
            "pubDate": c["pubDate"],
            "snippet": c["snippet"],
            "hasImage": bool(c["image"]),
        }
        for i, c in enumerate(candidates)
    ]

    prompt = f"""You are the front-page editor of The Bharat Wire, a nostalgic broadsheet covering Indian technology, deep-tech, science, startups, energy, space, and semiconductor breakthroughs.

Select the {MAX_STORIES} MOST significant India-related tech/science/innovation headlines from the list below. Prefer items with hasImage=true when significance is similar. Avoid generic gadget reviews, celebrity gossip, or stock tips.

Return ONLY valid JSON (no markdown fences) matching this schema:
{{
  "stories": [
    {{
      "idx": 0,
      "headline": "Crisp newspaper headline (max 11 words)",
      "summary": "2 clear sentences explaining what happened and key numbers/facts from the snippet.",
      "whyItMatters": "1 sentence on why this matters for India on the global stage.",
      "sector": "Aerospace" | "AI & Cloud" | "Semiconduct" | "Quantum" | "Robotics" | "Biotech" | "Energy",
      "impactScore": 50-99,
      "location": "City or India",
      "metrics": [{{"label": "Short Label", "value": "Exact figure"}}]
    }}
  ]
}}

Rules:
- Use exact sector string "Semiconduct" (never "Semiconductors").
- Give ONLY the single biggest story impactScore 94-98.
- Spread scores naturally across 58-98 so the newspaper hierarchy looks authentic (1 lead, ~4-5 fold stories, ~5 dispatches, rest briefs).
- Include 0 to 2 metrics only when exact figures appear in the headline/snippet.

Headlines:
{json.dumps(compact_input, ensure_ascii=False)}"""

    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent?key={API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.25,
            "responseMimeType": "application/json",
        },
    }

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_text = exc.read().decode("utf-8", errors="ignore")
        print(f"Gemini HTTP error {exc.code}: {err_text}", file=sys.stderr)
        sys.exit(1)

    text = body["candidates"][0]["content"]["parts"][0]["text"].strip()
    text = re.sub(r"^```json\s*|\s*```$", "", text)
    parsed = json.loads(text)
    selected = parsed.get("stories", [])

    used_images: set[str] = set()
    final_stories = []
    for item in selected:
        idx = item.get("idx")
        if not isinstance(idx, int) or idx < 0 or idx >= len(candidates):
            continue
        src = candidates[idx]
        sector = item.get("sector", "AI & Cloud")
        if sector not in VALID_SECTORS:
            sector = "Semiconduct" if "semi" in sector.lower() else "AI & Cloud"

        img = src["image"]
        if img in used_images:
            img = ""
        elif img:
            used_images.add(img)

        score = int(max(50, min(99, int(item.get("impactScore", 75)))))
        story_id = hashlib.md5(src["url"].encode("utf-8")).hexdigest()[:12]
        final_stories.append({
            "id": story_id,
            "headline": item.get("headline", src["title"]).strip(),
            "summary": item.get("summary", src["snippet"]).strip(),
            "whyItMatters": item.get("whyItMatters", "").strip(),
            "sector": sector,
            "impactScore": score,
            "source": src["source"],
            "date": src["pubDate"] or dt.datetime.now(dt.timezone.utc).strftime("%d %b %Y"),
            "location": item.get("location", "India"),
            "url": src["url"],
            "image": img,
            "metrics": item.get("metrics", [])[:2],
        })

    final_stories.sort(key=lambda x: x["impactScore"], reverse=True)
    return final_stories


def main() -> None:
    print(f"Collecting RSS feeds & scraping publisher thumbnails...")
    candidates = collect_candidates()
    if not candidates:
        print("No RSS candidates retrieved.", file=sys.stderr)
        sys.exit(1)

    print(f"Curating edition with Gemini ({MODEL})...")
    stories = call_gemini(candidates)
    if not stories:
        print("Gemini returned 0 stories.", file=sys.stderr)
        sys.exit(1)

    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    now_ist = dt.datetime.now(ist)
    edition = {
        "meta": {
            "editionLabel": f"Vol. IV · {now_ist.strftime('%d %b')}",
            "updatedLabel": now_ist.strftime("%a, %d %b %Y · %I:%M %p IST"),
            "updatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
            "model": MODEL,
            "total": len(stories),
            "withImages": sum(1 for s in stories if s["image"]),
        },
        "stories": stories,
    }

    DATA_PATH.write_text(json.dumps(edition, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Saved {len(stories)} stories ({edition['meta']['withImages']} with scraped images) to {DATA_PATH}.")


if __name__ == "__main__":
    main()
