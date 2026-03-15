import re
import time
import urllib.parse as urlparse
from typing import List
import requests
from bs4 import BeautifulSoup
from urllib import robotparser

def build_session(user_agent: str) -> requests.Session:
    session = requests.Session()
    session.headers.update({
        "User-Agent": user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Connection": "close",
    })
    return session

def allowed_by_robots(url: str, session: requests.Session, ua: str = "*") -> bool:
    """
    Cheap robots.txt check per origin.
    """
    try:
        parsed = urlparse.urlparse(url)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        rp = robotparser.RobotFileParser()
        # Fetch robots with a separate GET to honor potential auth/redirect context
        try:
            r = session.get(robots_url, timeout=10)
            if r.status_code >= 400:
                # If robots not available, default allow
                return True
            rp.parse(r.text.splitlines())
        except Exception:
            # On failure to fetch robots, default allow
            return True
        return rp.can_fetch(ua, url)
    except Exception:
        return True

def get_contactish_links(soup: BeautifulSoup, base_url: str) -> List[str]:
    """
    Find anchors that look like contact/quote/estimate.
    Return absolute URLs.
    """
    patterns = ["contact", "quote", "estimate", "get-in-touch", "contact-us", "contactus"]
    out = []
    for a in soup.find_all("a", href=True):
        text = (a.get_text() or "").lower()
        href = a["href"].lower()
        if any(p in href for p in patterns) or any(p in text for p in patterns):
            absu = urlparse.urljoin(base_url, a["href"])
            out.append(absu)
    # dedupe
    seen = set()
    uniq = []
    for u in out:
        if u not in seen:
            seen.add(u)
            uniq.append(u)
    return uniq

def safe_get_text(response: requests.Response) -> str:
    try:
        return response.text or ""
    except Exception:
        return ""