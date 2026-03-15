import re
import json
import html
from typing import Set, List, Optional
from bs4 import BeautifulSoup

# Basic email finder + obfuscation handling
# Captures patterns like:
#  - john@example.com
#  - john [at] example [dot] com
#  - john(at)example(dot)com
OBFUSCATED_EMAIL_RE = re.compile(
    r"""
    (?:
        [\w.+-]+      # local part candidate
        \s*(?:@|\(at\)|\[at\]|\s+at\s+)\s*
        [\w.-]+
        \s*(?:\.|\(dot\)|\[dot\]|\s+dot\s+)\s*
        [a-zA-Z]{2,}
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)

PLAIN_EMAIL_RE = re.compile(
    r"""[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}""",
    re.IGNORECASE
)

# North American phones (Canada/US)
PHONE_RE = re.compile(
    r"""
    (?:
        (?:\+?1[\s.\-]?)?
        (?:\(?\d{3}\)?|\d{3})
        [\s.\-]?
        \d{3}
        [\s.\-]?
        \d{4}
    )
    """,
    re.VERBOSE
)

def _normalize_obfuscated_email(token: str) -> str:
    t = token
    t = t.replace("(at)", "@").replace("[at]", "@")
    t = re.sub(r"\bat\b", "@", t, flags=re.IGNORECASE)

    t = t.replace("(dot)", ".").replace("[dot]", ".")
    t = re.sub(r"\bdot\b", ".", t, flags=re.IGNORECASE)

    # strip odd spaces
    t = re.sub(r"\s+", "", t)
    return t

def extract_emails(html_text: str, base_url: str = "") -> Set[str]:
    emails = set()

    # mailto:
    soup = BeautifulSoup(html_text, "html.parser")
    for a in soup.select('a[href^="mailto:"]'):
        href = a.get("href") or ""
        addr = href.split("mailto:", 1)[-1].split("?")[0]
        addr = html.unescape(addr).strip()
        if addr and "@" in addr:
            emails.add(addr)

    # plain
    for m in PLAIN_EMAIL_RE.findall(html_text or ""):
        emails.add(m.strip())

    # obfuscated
    for m in OBFUSCATED_EMAIL_RE.findall(html_text or ""):
        norm = _normalize_obfuscated_email(m)
        if "@" in norm and "." in norm:
            emails.add(norm)

    # filter obvious non-emails
    emails = {e for e in emails if not e.endswith((".png", ".jpg", ".jpeg", ".gif"))}
    return emails

def extract_phones(html_text: str) -> Set[str]:
    phones = set()
    for m in PHONE_RE.findall(html_text or ""):
        phones.add(m.strip())
    return phones

def _json_ld_org_name(soup: BeautifulSoup) -> Optional[str]:
    for tag in soup.find_all("script", {"type": "application/ld+json"}):
        try:
            data = json.loads(tag.text.strip())
        except Exception:
            continue
        candidates = data if isinstance(data, list) else [data]
        for obj in candidates:
            if not isinstance(obj, dict):
                continue
            t = (obj.get("@type") or "")
            # Could be Organization, LocalBusiness, ProfessionalService, etc.
            if isinstance(t, list):
                t = " ".join(t)
            if any(kw in str(t) for kw in ["Organization", "LocalBusiness", "ProfessionalService"]):
                name = obj.get("name")
                if name:
                    return str(name).strip()
    return None

def extract_name_from_html(html_text: str, url: str = "") -> str:
    soup = BeautifulSoup(html_text or "", "html.parser")
    # JSON-LD first
    n = _json_ld_org_name(soup)
    if n:
        return n

    # OpenGraph
    og_site = soup.find("meta", property="og:site_name")
    if og_site and og_site.get("content"):
        return og_site["content"].strip()

    # Title fallback
    if soup.title and soup.title.text:
        return soup.title.text.strip().split("|")[0].split("–")[0].split("-")[0].strip()

    return ""
    
def normalize_phones_e164(phones: Set[str]) -> List[str]:
    normed = []
    for p in phones:
        digits = re.sub(r"\D", "", p)
        if len(digits) == 10:
            digits = "1" + digits
        if digits.startswith("1") and len(digits) == 11:
            normed.append(f"+{digits[0]}-{digits[1:4]}-{digits[4:7]}-{digits[7:]}")
        else:
            # Keep raw if not NANP-like
            normed.append(p)
    # de-dupe while preserving order
    seen = set()
    out = []
    for x in normed:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out