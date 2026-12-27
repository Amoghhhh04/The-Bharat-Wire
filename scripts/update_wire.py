#!/usr/bin/env python3
"""
The Bharat Wire — Free-tier RSS + Verified Publisher Photos + Multi-Paragraph Gemini Curator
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
MAX_PAGE_FETCHES = 34

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# Direct publisher RSS feeds supply real URLs, real photos, and scrapeable article text
DIRECT_FEEDS = [
    ("The Hindu", "https://www.thehindu.com/sci-tech/technology/feeder/default.rss"),
    ("The Hindu Science", "https://www.thehindu.com/sci-tech/science/feeder/default.rss"),
    ("Livemint Tech", "https://www.livemint.com/rss/technology"),
    ("Economic Times Tech", "https://economictimes.indiatimes.com/tech/rssfeeds/13357270.cms"),
    ("Indian Express Tech", "https://indianexpress.com/section/technology/feed/"),
    ("Inc42", "https://inc42.com/feed/"),
    ("YourStory", "https://yourstory.com/feed"),
    ("Business Standard Tech", "https://www.business-standard.com/rss/technology-108.rss"),
]

# Google News RSS fills niche deep-tech sectors (text-only fallback unless image resolves)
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
    "1x1", "pixel", "avatar", "banner-default", "default-img",
    "google.com", "gstatic.com", "googleusercontent.com", ".svg",
    "no-image", "blank.", "spacer",
)


def fetch_text(url: str, timeout: int = 8) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-IN,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(450_000).decode("utf-8", errors="ignore")


def is_good_image_url(url: str) -> bool:
    if not url:
        return False
    u = url.strip()
    if not u.startswith("https://"):
        return False
    low = u.lower()
    return not any(p in low for p in JUNK_IMG_PATTERNS)


def verify_image_live(url: str) -> bool:
    if not is_good_image_url(url):
        return False
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": UA, "Accept": "image/*,*/*;q=0.8"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "image/" not in ctype or "svg" in ctype:
                return False
            sample = resp.read(16_384)
            return len(sample) >= 4_000  # reject tiny tracking pixels / broken icons
    except Exception:
        return False


def strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(text or ""))).strip()


def extract_rss_image(item: ET.Element, description: str) -> str:
    for el in item.iter():
        tag = el.tag.lower().split("}")[-1]
        if tag in ("content", "thumbnail"):
            url = el.attrib.get("url", "").strip()
            if is_good_image_url(url):
                return url
        if tag == "enclosure":
            mtype = el.attrib.get("type", "").lower()
            url = el.attrib.get("url", "").strip()
            if ("image" in mtype or not mtype) and is_good_image_url(url):
                return url

    if description:
        m = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', description, re.I)
        if m:
            candidate = html.unescape(m.group(1)).strip()
            if is_good_image_url(candidate):
                return candidate
    return ""


def scrape_article_page(url: str) -> tuple[str, str]:
    """Return (image_url, article_excerpt) from a publisher page."""
    if not url or "news.google.com" in url:
        return "", ""
    try:
        page = fetch_text(url, timeout=7)
    except Exception:
        return "", ""

    img = ""
    img_patterns = [
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
        r'<meta[^>]+name=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image(?::src)?["\']',
        r'"image"\s*:\s*\[\s*"(https://[^"]+)"',
        r'"image"\s*:\s*"(https://[^"]+)"',
    ]
    for pat in img_patterns:
        m = re.search(pat, page, re.I)
        if m:
            cand = html.unescape(m.group(1)).strip()
            if cand.startswith("//"):
                cand = "https:" + cand
            if is_good_image_url(cand):
                img = cand
                break

    # Extract opening real article paragraphs for grounded multi-paragraph reporting
    cleaned = re.sub(r"<(script|style|noscript|header|footer|nav|aside)[^>]*>.*?</\1>", " ", page, flags=re.I | re.S)
    paras = []
    for raw_p in re.findall(r"<p[^>]*>(.*?)</p>", cleaned, flags=re.I | re.S):
        txt = strip_html(raw_p)
        low = txt.lower()
        if len(txt) < 85:
            continue
        if any(skip in low for skip in ("cookie", "subscribe", "copyright", "all rights reserved", "follow us", "sign up", "read more")):
            continue
        paras.append(txt)
        if len(paras) >= 5:
            break

    excerpt = " ".join(paras)[:1400]
    return img, excerpt


def parse_feed(source_label: str, feed_url: str, limit: int = 10) -> list[dict]:
    items_out = []
    try:
        xml_text = fetch_text(feed_url, timeout=10)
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

        # Also check content:encoded if present
        content_encoded = ""
        for el in item:
            if el.tag.lower().endswith("encoded") and el.text:
                content_encoded = el.text
                break

        img = extract_rss_image(item, desc_raw + " " + content_encoded)
        snippet = strip_html(desc_raw or content_encoded)[:360]
        items_out.append({
            "title": title,
            "url": link,
            "snippet": snippet,
            "excerpt": "",
            "source": src_name,
            "pubDate": pub_date[:16],
            "image": img,
        })
    return items_out


def collect_candidates() -> list[dict]:
    pool: list[dict] = []
    seen_titles: set[str] = set()

    for label, url in DIRECT_FEEDS:
        for art in parse_feed(label, url, limit=9):
            key = re.sub(r"\W+", "", art["title"].lower())[:48]
            if key and key not in seen_titles:
                seen_titles.add(key)
                pool.append(art)

    for q in GNEWS_QUERIES:
        encoded = urllib.parse.quote(q)
        gurl = f"https://news.google.com/rss/search?q={encoded}+when:3d&hl=en-IN&gl=IN&ceid=IN:en"
        for art in parse_feed("Google News", gurl, limit=5):
            key = re.sub(r"\W+", "", art["title"].lower())[:48]
            if key and key not in seen_titles:
                seen_titles.add(key)
                pool.append(art)

    # Enrich direct publisher articles with verified photo + opening paragraphs
    fetches = 0
    for art in pool:
        if "news.google.com" in art["url"] or fetches >= MAX_PAGE_FETCHES:
            continue
        page_img, excerpt = scrape_article_page(art["url"])
        fetches += 1
        if excerpt:
            art["excerpt"] = excerpt
        if not art["image"] and page_img:
            art["image"] = page_img

    # Verify scraped image URLs actually serve real image bytes (> 4 KB)
    verified = 0
    for art in pool:
        if art["image"]:
            if verify_image_live(art["image"]):
                verified += 1
            else:
                art["image"] = ""

    # Prioritize articles with both real images and real excerpt paragraphs
    pool.sort(key=lambda x: (0 if x["image"] else 1, 0 if len(x["excerpt"]) > 150 else 1))
    print(f"Collected {len(pool)} unique headlines ({verified} verified live photos).")
    return pool[:46]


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
            "excerpt": c["excerpt"][:900],
            "hasImage": bool(c["image"]),
        }
        for i, c in enumerate(candidates)
    ]

    prompt = f"""You are the managing editor of The Bharat Wire, a serious printed broadsheet newspaper covering Indian technology, deep-tech, science, startups, space, energy, and semiconductors.

Select the {MAX_STORIES} MOST significant India-related tech/science/innovation headlines below. Strongly prefer items with hasImage=true and rich excerpts when significance is comparable. Skip gadget sales, promo listicles, and stock tips.

For EVERY story, write factual multi-paragraph newspaper copy grounded strictly in the provided title, snippet, and excerpt (do NOT invent quotes, dates, or statistics not present in the source text).

Return ONLY valid JSON matching this schema:
{{
  "stories": [
    {{
      "idx": 0,
      "headline": "Crisp broadsheet headline (max 12 words)",
      "summary": "One crisp italic standfirst sentence summarizing the news.",
      "paragraphs": [
        "Lead paragraph stating who, what, where, and key reported numbers.",
        "Second paragraph giving operational or industry context from the excerpt.",
        "Third paragraph (include when excerpt supports it) detailing next steps or broader impact."
      ],
      "whyItMatters": "1 clear editorial sentence on global significance for India.",
      "sector": "Aerospace" | "AI & Cloud" | "Semiconduct" | "Quantum" | "Robotics" | "Biotech" | "Energy",
      "impactScore": 50-99,
      "location": "City or India",
      "metrics": [{{"label": "Short Label", "value": "Exact figure"}}]
    }}
  ]
}}

Rules:
- Use exact sector spelling "Semiconduct" (never "Semiconductors").
- Give ONLY the single biggest story impactScore 94-98 so the front page has one clear lead banner.
- Spread scores naturally across 58-98.
- Write 3-4 paragraphs for the lead story, 2-3 paragraphs for major features, and 2 concise paragraphs for briefs.
- Include metrics ONLY when exact figures appear in the source text.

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
        with urllib.request.urlopen(req, timeout=55) as resp:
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

        paras = [str(p).strip() for p in (item.get("paragraphs") or []) if str(p).strip()]
        if not paras and src["snippet"]:
            paras = [src["snippet"]]

        score = int(max(50, min(99, int(item.get("impactScore", 75)))))
        story_id = hashlib.md5(src["url"].encode("utf-8")).hexdigest()[:12]
        final_stories.append({
            "id": story_id,
            "headline": item.get("headline", src["title"]).strip(),
            "summary": item.get("summary", paras[0] if paras else src["snippet"]).strip(),
            "paragraphs": paras[:4],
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
    print("Collecting RSS feeds, scraping publisher text & verifying real photos...")
    candidates = collect_candidates()
    if not candidates:
        print("No RSS candidates retrieved.", file=sys.stderr)
        sys.exit(1)

    print(f"Curating multi-paragraph edition with Gemini ({MODEL})...")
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
    print(f"Saved {len(stories)} stories ({edition['meta']['withImages']} with verified real photos) to {DATA_PATH}.")


if __name__ == "__main__":
    main()
