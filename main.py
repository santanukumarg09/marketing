import os
import re
import time
import json
import math
import html
import logging
import urllib.parse as urlparse
from typing import Dict, List, Optional, Set, Tuple

import requests
import pandas as pd
import tldextract
from bs4 import BeautifulSoup
from dotenv import load_dotenv

from utils.extract import (
    extract_emails,
    extract_phones,
    extract_name_from_html,
    normalize_phones_e164,
)
from utils.net import (
    build_session,
    allowed_by_robots,
    get_contactish_links,
    safe_get_text,
)

# -------------- Configuration & Logging --------------
load_dotenv()

GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY", "").strip()
GOOGLE_CSE_ID = os.getenv("GOOGLE_CSE_ID", "").strip()
QUERY = os.getenv("QUERY", "painters in vancouver")
RESULT_PAGES = int(os.getenv("RESULT_PAGES", "2"))
OUTPUT_FILE = os.getenv("OUTPUT_FILE", "painters_vancouver.xlsx")
USER_AGENT = os.getenv("USER_AGENT", "Mozilla/5.0")
REQUEST_TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "15"))
CRAWL_DELAY_SECONDS = float(os.getenv("CRAWL_DELAY_SECONDS", "2"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

# -------------- Google Custom Search --------------
def google_search(query: str, start: int, api_key: str, cx: str) -> Dict:
    """
    Calls Google Custom Search JSON API for a given query and start index.
    """
    endpoint = "http://www.googleapis.com/customsearch/v1"
    params = {
        "key": api_key,
        "cx": cx,
        "q": query,
        "start": start,   # 1-based; 1, 11, 21, ...
        "num": 10,
        "safe": "off",
        "hl": "en",
        "lr": "lang_en"
    }
    resp = requests.get(endpoint, params=params, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def get_first_n_results(query: str, pages: int, api_key: str, cx: str) -> List[Dict]:
    results = []
    for i in range(pages):
        start = 1 + i * 10
        logging.info(f"Searching Google CSE: page {i+1} (start={start})...")
        data = google_search(query, start, api_key, cx)
        items = data.get("items", [])
        for it in items:
            results.append({
                "title": it.get("title"),
                "snippet": it.get("snippet"),
                "link": it.get("link")
            })
        time.sleep(1)  # gentle pacing for API
    return results

# -------------- Crawling & Extraction --------------
def same_site_contact_candidates(base_url: str) -> List[str]:
    """
    Generate some typical /contact* paths to try on the same site.
    """
    parsed = urlparse.urlparse(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    paths = ["/contact", "/contact-us", "/contactus", "/quote", "/estimate", "/about", "/get-in-touch"]
    return [origin + p for p in paths]

def normalize_domain(url: str) -> str:
    ext = tldextract.extract(url)
    parts = [p for p in [ext.domain, ext.suffix] if p]
    return ".".join(parts)

def fetch_and_extract(session: requests.Session, url: str) -> Tuple[Set[str], Set[str], str]:
    """
    Fetch a page, return (emails, phones, business_name_guess).
    """
    if not allowed_by_robots(url, session):
        logging.info(f"Robots disallow: {url}")
        return set(), set(), ""

    try:
        resp = session.get(url, timeout=REQUEST_TIMEOUT)
        content_type = resp.headers.get("Content-Type", "")
        if "text/html" not in content_type:
            return set(), set(), ""
        html_text = resp.text or ""
    except Exception as e:
        logging.warning(f"Fetch failed {url}: {e}")
        return set(), set(), ""

    emails = extract_emails(html_text, base_url=url)
    phones = extract_phones(html_text)
    name = extract_name_from_html(html_text, url=url)
    return emails, phones, name

def process_site(session: requests.Session, url: str) -> Dict:
    """
    Crawl the main URL and one best contact-like URL (if found).
    Deduplicate emails/phones. Respect robots.txt & delay.
    """
    result = {
        "source_url": url,
        "contact_url": "",
        "domain": normalize_domain(url),
        "business_name": "",
        "emails": set(),
        "phones": set(),
        "status": "OK",
        "notes": "",
    }

    # Main page
    emails, phones, name = fetch_and_extract(session, url)
    result["emails"] |= emails
    result["phones"] |= phones
    if name and not result["business_name"]:
        result["business_name"] = name

    time.sleep(CRAWL_DELAY_SECONDS)

    # Scan for contactish links in main page (lightweight second pass)
    contact_links = []
    try:
        resp = session.get(url, timeout=REQUEST_TIMEOUT)
        soup = BeautifulSoup(resp.text or "", "html.parser")
        contact_links = get_contactish_links(soup, base_url=url)
    except Exception as e:
        result["notes"] += f" | main contact links fail: {e}"

    # Try either discovered contact links or common candidates
    tried = set()
    for cand in contact_links + same_site_contact_candidates(url):
        if cand in tried:
            continue
        tried.add(cand)
        time.sleep(CRAWL_DELAY_SECONDS)
        e2, p2, n2 = fetch_and_extract(session, cand)
        if e2 or p2 or n2:
            if not result["contact_url"]:
                result["contact_url"] = cand
            result["emails"] |= e2
            result["phones"] |= p2
            if n2 and not result["business_name"]:
                result["business_name"] = n2
            # If we already found some contact data, one page is often enough
            # but we won't break so we accumulate more if present.

    # Normalize phones to E.164
    result["phones"] = set(normalize_phones_e164(result["phones"]))

    if not result["emails"] and not result["phones"]:
        result["status"] = "NO_CONTACT_FOUND"
    return result

# -------------- Main --------------
def main():
    if not GOOGLE_API_KEY or not GOOGLE_CSE_ID:
        raise SystemExit("Please set GOOGLE_API_KEY and GOOGLE_CSE_ID in your .env")

    session = build_session(USER_AGENT)

    # 1) Search
    results = get_first_n_results(QUERY, RESULT_PAGES, GOOGLE_API_KEY, GOOGLE_CSE_ID)
    logging.info(f"Total Google results to process: {len(results)}")

    # 2) Crawl & extract
    consolidated = {}
    for i, item in enumerate(results, 1):
        url = item["link"]
        domain = normalize_domain(url)
        if domain not in consolidated:
            logging.info(f"[{i}/{len(results)}] Processing: {url}")
            site_result = process_site(session, url)
            consolidated[domain] = site_result
        else:
            logging.info(f"Skipping duplicate domain: {domain}")
        # polite pacing
        time.sleep(CRAWL_DELAY_SECONDS)

    # 3) Save
    rows = []
    for domain, r in consolidated.items():
        rows.append({
            "Business Name": r["business_name"],
            "Domain": domain,
            "Source URL": r["source_url"],
            "Contact Page": r["contact_url"],
            "Emails": "; ".join(sorted(r["emails"])),
            "Phones": "; ".join(sorted(r["phones"])),
            "Status": r["status"],
            "Notes": r["notes"].strip(" |"),
        })
    df = pd.DataFrame(rows)
    df.to_excel(OUTPUT_FILE, index=False, engine="openpyxl")
    logging.info(f"Saved: {OUTPUT_FILE} ({len(df)} rows)")

if __name__ == "__main__":
    main()
