"""URL canonicalization, company/title/location normalization, and HTML cleanup."""

from __future__ import annotations

import hashlib
import html
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup

_TRACKING_PARAM_PREFIXES = ("utm_", "trk", "mc_", "ga_")
_TRACKING_PARAMS = {
    "ref",
    "refid",
    "gh_src",
    "lever-source",
    "source",
    "icid",
    "fbclid",
    "gclid",
    "trackingid",
    "midtoken",
    "midsig",
    "lipi",
    "ebp",
    "recommendedflavor",
    "sp",
    "sid",
}

_LEGAL_SUFFIXES = {
    "inc",
    "incorporated",
    "llc",
    "ltd",
    "limited",
    "corp",
    "corporation",
    "pvt",
    "private",
    "gmbh",
    "plc",
    "co",
    "lp",
    "llp",
}

_CITY_ALIASES = {
    "bangalore": "bengaluru",
    "bengaluru": "bengaluru",
    "gurgaon": "gurugram",
    "gurugram": "gurugram",
    "bombay": "mumbai",
    "mumbai": "mumbai",
    "new delhi": "delhi",
    "delhi": "delhi",
    "sf": "san francisco",
    "san francisco": "san francisco",
    "nyc": "new york",
    "new york city": "new york",
    "new york": "new york",
}

_TITLE_REPLACEMENTS = (
    (re.compile(r"\bsr\.?\b"), "senior"),
    (re.compile(r"\bjr\.?\b"), "junior"),
    (re.compile(r"\bengr\.?\b"), "engineer"),
    (re.compile(r"\bswe\b"), "software engineer"),
    (re.compile(r"\bdev\b"), "developer"),
    (re.compile(r"\bml\b"), "machine learning"),
    (re.compile(r"\bai\b"), "artificial intelligence"),
)

_PAREN_NOISE = re.compile(
    r"[\(\[]\s*(remote|hybrid|onsite|on-site|india|usa|us|uk|eu|m/f/d|f/m/d|all genders)\s*[\)\]]",
    re.IGNORECASE,
)

_LINKEDIN_JOB_RE = re.compile(r"/(?:comm/)?jobs/view/(?:[^/?#]*-)?(\d+)")


def canonicalize_url(raw_url: str) -> str:
    """Normalize a job URL by stripping tracking parameters and normalizing known job hosts."""
    url = raw_url.strip()
    if not url:
        return ""
    parts = urlsplit(url)
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    if netloc.endswith(":80") and scheme == "http":
        netloc = netloc[:-3]
    elif netloc.endswith(":443") and scheme == "https":
        netloc = netloc[:-4]

    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]

    # Canonicalize LinkedIn job view URLs regardless of tracking query or /comm/ prefix.
    if netloc == "linkedin.com" or netloc.endswith(".linkedin.com"):
        match = _LINKEDIN_JOB_RE.search(path)
        if match:
            return f"https://www.linkedin.com/jobs/view/{match.group(1)}"

    # Canonicalize Indeed viewjob/redirect URLs when job key (`jk`) is present.
    query_pairs = parse_qsl(parts.query, keep_blank_values=False)
    if re.search(r"(?:^|\.)indeed\.[a-z.]+$", netloc):
        jk = next((v for k, v in query_pairs if k.lower() == "jk" and v.strip()), None)
        if jk:
            return f"https://{netloc}/viewjob?jk={jk.strip()}"

    cleaned_query: list[tuple[str, str]] = []
    for key, value in query_pairs:
        low_key = key.lower()
        if low_key in _TRACKING_PARAMS or any(
            low_key.startswith(prefix) for prefix in _TRACKING_PARAM_PREFIXES
        ):
            continue
        cleaned_query.append((key, value))
    cleaned_query.sort(key=lambda item: (item[0].lower(), item[1]))
    query_str = urlencode(cleaned_query)

    return urlunsplit((scheme, netloc, path, query_str, ""))


def normalize_company(company: str) -> str:
    """Normalize a company name for cross-source deduplication."""
    text = html.unescape(company or "").lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    tokens = [tok for tok in text.split() if tok]
    while len(tokens) > 1 and tokens[-1] in _LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def normalize_title(title: str) -> str:
    """Normalize a job title while preserving seniority and level numbers."""
    text = html.unescape(title or "").lower()
    text = _PAREN_NOISE.sub(" ", text)
    text = re.sub(r"[/|•·,]+", " ", text)
    text = re.sub(r"\s*[-–—]\s*", " ", text)
    for pattern, replacement in _TITLE_REPLACEMENTS:
        text = pattern.sub(replacement, text)
    text = re.sub(r"[^a-z0-9\s+#]", " ", text)
    return " ".join(text.split())


def normalize_location_bucket(location: str, remote_type: str = "unknown") -> str:
    """Collapse location variants into a coarse comparison bucket."""
    raw = html.unescape(location or "").strip().lower()
    if remote_type.lower() == "remote" and not any(
        city in raw for city in _CITY_ALIASES
    ):
        return "remote"
    if not raw:
        return "any"
    if "anywhere" in raw or raw == "remote":
        return "remote"

    # Prefer a recognized city name anywhere in the location string.
    for alias, canonical_city in _CITY_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", raw):
            return canonical_city

    if "remote" in raw:
        return "remote"

    primary = re.split(r"[,;/(\|]", raw, maxsplit=1)[0]
    primary = re.sub(r"[^a-z0-9\s]", " ", primary)
    cleaned = " ".join(primary.split())
    return cleaned or "any"


def infer_remote_type(location: str, explicit: str | None = None) -> str:
    """Infer remote/hybrid/onsite classification from explicit flag or location text."""
    if explicit:
        low = explicit.strip().lower()
        if "hybrid" in low:
            return "hybrid"
        if "remote" in low:
            return "remote"
        if "onsite" in low or "on-site" in low or "office" in low:
            return "onsite"
    low_loc = (location or "").lower()
    if "hybrid" in low_loc:
        return "hybrid"
    if "remote" in low_loc or "work from home" in low_loc or "wfh" in low_loc:
        return "remote"
    if low_loc.strip():
        return "onsite"
    return "unknown"


def make_company_title_key(company: str, title: str) -> str:
    """Build normalized `company|title` key for loose cross-source matching."""
    return f"{normalize_company(company)}|{normalize_title(title)}"


def make_job_fingerprint(
    company: str, title: str, location: str = "", remote_type: str = "unknown"
) -> str:
    """Build canonical dedupe key combining company, title, and location bucket."""
    bucket = normalize_location_bucket(location, remote_type)
    return f"{normalize_company(company)}|{normalize_title(title)}|{bucket}"


def hash_description(text: str) -> str:
    """Compute a normalized SHA-256 digest of job description text."""
    normalized = " ".join((text or "").lower().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def html_to_text(raw_html: str) -> str:
    """Convert HTML job description markup into readable plain text."""
    if not raw_html:
        return ""
    unescaped = html.unescape(raw_html)
    soup = BeautifulSoup(unescaped, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for block in soup.find_all(
        ["p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article"]
    ):
        block.insert_before("\n")
        block.insert_after("\n")
    lines = [" ".join(line.split()) for line in soup.get_text(" ").splitlines()]
    return "\n".join(line for line in lines if line)
