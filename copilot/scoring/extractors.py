"""Structured extraction of experience years, salary ranges, and technical skills."""

from __future__ import annotations

import re
from typing import Iterable

# Approximate static exchange rates to INR for cross-currency floor comparison only.
_FX_TO_INR = {
    "INR": 1.0,
    "USD": 84.0,
    "EUR": 90.0,
    "GBP": 106.0,
    "SGD": 62.0,
    "CAD": 60.0,
    "AUD": 54.0,
}

# Canonical skill name -> aliases (lowercase)
SKILL_ALIASES: dict[str, tuple[str, ...]] = {
    "Python": ("python", "python3"),
    "SQL": ("sql",),
    "PostgreSQL": ("postgresql", "postgres", "psql"),
    "MySQL": ("mysql",),
    "SQLite": ("sqlite",),
    "MongoDB": ("mongodb", "mongo"),
    "Redis": ("redis",),
    "Kafka": ("kafka", "apache kafka"),
    "Spark": ("spark", "pyspark", "apache spark"),
    "Airflow": ("airflow", "apache airflow"),
    "dbt": ("dbt",),
    "FastAPI": ("fastapi",),
    "Django": ("django",),
    "Flask": ("flask",),
    "Node.js": ("node.js", "nodejs"),
    "Express": ("express", "express.js", "expressjs"),
    "TypeScript": ("typescript",),
    "JavaScript": ("javascript", "ecmascript"),
    "React": ("react", "reactjs", "react.js"),
    "Next.js": ("next.js", "nextjs"),
    "Tailwind CSS": ("tailwind", "tailwind css", "tailwindcss"),
    "Framer Motion": ("framer motion", "framer-motion"),
    "Flutter": ("flutter",),
    "Dart": ("dart",),
    "Riverpod": ("riverpod",),
    "Java": ("java",),
    "Spring Boot": ("spring boot", "springboot"),
    "Go": ("golang",),
    "Rust": ("rust",),
    "C++": ("c++",),
    "C#": ("c#", "csharp"),
    ".NET": (".net", "dotnet", "asp.net"),
    "LangGraph": ("langgraph",),
    "Ollama": ("ollama",),
    "ChromaDB": ("chromadb", "chroma"),
    "RAG": ("rag", "retrieval augmented generation"),
    "Firebase": ("firebase",),
    "Tableau": ("tableau",),
    "Cloudinary": ("cloudinary",),
    "ISO 27001": ("iso 27001", "iso27001"),
    "Kubernetes": ("kubernetes", "k8s"),
    "Docker": ("docker",),
    "Terraform": ("terraform",),
    "AWS": ("aws", "amazon web services"),
    "GCP": ("gcp", "google cloud", "google cloud platform"),
    "Azure": ("azure", "microsoft azure"),
    "Linux": ("linux",),
    "Git": ("git",),
    "CI/CD": ("ci/cd", "ci cd", "github actions", "gitlab ci"),
    "GraphQL": ("graphql",),
    "gRPC": ("grpc",),
    "REST": ("rest", "restful", "rest api", "rest apis"),
    "PyTorch": ("pytorch",),
    "TensorFlow": ("tensorflow",),
    "Scikit-learn": ("scikit-learn", "sklearn"),
    "Pandas": ("pandas",),
    "NumPy": ("numpy",),
    "Snowflake": ("snowflake",),
    "BigQuery": ("bigquery",),
    "Databricks": ("databricks",),
    "Elasticsearch": ("elasticsearch", "opensearch"),
    "RabbitMQ": ("rabbitmq",),
    "Celery": ("celery",),
    "Playwright": ("playwright",),
    "pytest": ("pytest",),
    "Microservices": ("microservices", "microservice"),
    "ETL": ("etl", "elt"),
}

_ALIAS_TO_CANONICAL: dict[str, str] = {}
for _canon, _aliases in SKILL_ALIASES.items():
    _ALIAS_TO_CANONICAL[_canon.lower()] = _canon
    for _alias in _aliases:
        _ALIAS_TO_CANONICAL[_alias.lower()] = _canon

_EXP_RANGE_RE = re.compile(
    r"\b(\d{1,2}(?:\.\d)?)\s*(?:-|–|to)\s*(\d{1,2}(?:\.\d)?)\s*\+?\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_EXP_MIN_RE = re.compile(
    r"(?:(?:minimum|min|at\s+least|requires?)\s+)?(\d{1,2}(?:\.\d)?)\s*\+\s*(?:years?|yrs?)\b"
    r"|(?:minimum|min|at\s+least)\s+(\d{1,2}(?:\.\d)?)\s*(?:years?|yrs?)\b"
    r"|\b(\d{1,2}(?:\.\d)?)\s*(?:years?|yrs?)\s+(?:of\s+)?experience\b",
    re.IGNORECASE,
)

# Salary patterns: LPA/Lakhs (INR) and explicit currency ranges ($120k-$150k, INR 18,00,000 - 24,00,000)
_LPA_RANGE_RE = re.compile(
    r"(?:₹|rs\.?|inr)?\s*(\d{1,3}(?:\.\d{1,2})?)\s*(?:lpa|l\.p\.a\.|lakhs?|lacs?)?\s*"
    r"(?:-|–|to)\s*(?:₹|rs\.?|inr)?\s*(\d{1,3}(?:\.\d{1,2})?)\s*"
    r"(?:lpa|l\.p\.a\.|lakhs?|lacs?)\b",
    re.IGNORECASE,
)
_LPA_SINGLE_RE = re.compile(
    r"(?:₹|rs\.?|inr)?\s*(\d{1,3}(?:\.\d{1,2})?)\s*\+?\s*(?:lpa|l\.p\.a\.|lakhs?\s*(?:per\s+annum|pa|p\.a\.))\b",
    re.IGNORECASE,
)
_MONTHLY_RANGE_RE = re.compile(
    r"(?P<curr>\$|usd|₹|inr|rs\.?|€|eur|£|gbp)?\s*"
    r"(?P<min>\d[\d,]*(?:\.\d+)?)\s*(?P<min_k>[k]?)\s*"
    r"(?:-|–|to)\s*"
    r"(?P<curr2>\$|usd|₹|inr|rs\.?|€|eur|£|gbp)?\s*"
    r"(?P<max>\d[\d,]*(?:\.\d+)?)\s*(?P<max_k>[k]?)\s*"
    r"(?:/\s*(?:month|mo|m)\b|per\s+month\b|\bpm\b|\bp\.m\.?\b)",
    re.IGNORECASE,
)
_MONTHLY_SINGLE_RE = re.compile(
    r"(?P<curr>\$|usd|₹|inr|rs\.?|€|eur|£|gbp)\s*"
    r"(?P<val>\d[\d,]*(?:\.\d+)?)\s*(?P<suf>[k]?)\s*"
    r"(?:/\s*(?:month|mo|m)\b|per\s+month\b|\bpm\b|\bp\.m\.?\b)",
    re.IGNORECASE,
)
_CURRENCY_RANGE_RE = re.compile(
    r"(?P<curr>\$|usd|₹|inr|rs\.?|€|eur|£|gbp)\s*"
    r"(?P<min>\d[\d,]*(?:\.\d+)?)\s*(?P<min_k>[km]?)\s*"
    r"(?:-|–|to)\s*"
    r"(?:\$|usd|₹|inr|rs\.?|€|eur|£|gbp)?\s*"
    r"(?P<max>\d[\d,]*(?:\.\d+)?)\s*(?P<max_k>[km]?)",
    re.IGNORECASE,
)
_CURRENCY_SINGLE_RE = re.compile(
    r"(?P<curr>\$|usd|₹|inr|€|eur|£|gbp)\s*"
    r"(?P<val>\d[\d,]*(?:\.\d+)?)\s*(?P<suf>[km])\b",
    re.IGNORECASE,
)


def _normalize_currency_symbol(raw: str) -> str:
    low = raw.strip().lower().rstrip(".")
    if low in {"$", "usd"}:
        return "USD"
    if low in {"₹", "inr", "rs"}:
        return "INR"
    if low in {"€", "eur"}:
        return "EUR"
    if low in {"£", "gbp"}:
        return "GBP"
    return low.upper()


def _parse_scaled_number(num_str: str, suffix: str) -> int:
    value = float(num_str.replace(",", ""))
    suf = suffix.lower()
    if suf == "k":
        value *= 1_000
    elif suf == "m":
        value *= 1_000_000
    return int(round(value))


def convert_salary_currency(amount: int, from_currency: str | None, to_currency: str) -> float:
    """Convert salary between supported currencies using static approximate FX rates."""
    src = (from_currency or to_currency).upper()
    dst = to_currency.upper()
    if src == dst:
        return float(amount)
    src_inr = _FX_TO_INR.get(src)
    dst_inr = _FX_TO_INR.get(dst)
    if src_inr is None or dst_inr is None:
        return float(amount)
    return float(amount) * (src_inr / dst_inr)


def extract_experience_range(text: str, title: str = "") -> tuple[float | None, float | None]:
    """Extract required minimum/maximum years of experience from job text."""
    combined = f"{title}\n{text}"
    mins: list[float] = []
    maxs: list[float] = []

    for m in _EXP_RANGE_RE.finditer(combined):
        lo, hi = float(m.group(1)), float(m.group(2))
        if 0 <= lo <= hi <= 25:
            mins.append(lo)
            maxs.append(hi)

    if mins:
        return min(mins), max(maxs)

    for m in _EXP_MIN_RE.finditer(combined):
        raw_val = m.group(1) or m.group(2) or m.group(3)
        if raw_val:
            val = float(raw_val)
            if 0 <= val <= 25:
                mins.append(val)

    if mins:
        return min(mins), None
    return None, None


def extract_salary_range(
    text: str, default_currency: str = "INR"
) -> tuple[int | None, int | None, str | None]:
    """Extract annualized salary min/max and currency from job description text."""
    if not text:
        return None, None, None

    lpa_range = _LPA_RANGE_RE.search(text)
    if lpa_range:
        lo = int(round(float(lpa_range.group(1)) * 100_000))
        hi = int(round(float(lpa_range.group(2)) * 100_000))
        if 100_000 <= lo <= hi <= 50_000_000:
            return lo, hi, "INR"

    lpa_single = _LPA_SINGLE_RE.search(text)
    if lpa_single:
        val = int(round(float(lpa_single.group(1)) * 100_000))
        if 100_000 <= val <= 50_000_000:
            return val, None, "INR"

    monthly_range = _MONTHLY_RANGE_RE.search(text)
    if monthly_range:
        raw_curr = monthly_range.group("curr") or monthly_range.group("curr2")
        curr = _normalize_currency_symbol(raw_curr) if raw_curr else default_currency
        lo = _parse_scaled_number(
            monthly_range.group("min"), monthly_range.group("min_k") or monthly_range.group("max_k") or ""
        )
        hi = _parse_scaled_number(monthly_range.group("max"), monthly_range.group("max_k") or "")
        if 5_000 <= lo <= hi <= 2_000_000:
            return lo * 12, hi * 12, curr

    monthly_single = _MONTHLY_SINGLE_RE.search(text)
    if monthly_single:
        curr = _normalize_currency_symbol(monthly_single.group("curr"))
        val = _parse_scaled_number(monthly_single.group("val"), monthly_single.group("suf") or "")
        if 5_000 <= val <= 2_000_000:
            return val * 12, None, curr

    for m in _CURRENCY_RANGE_RE.finditer(text):
        curr = _normalize_currency_symbol(m.group("curr"))
        lo = _parse_scaled_number(m.group("min"), m.group("min_k") or m.group("max_k") or "")
        hi = _parse_scaled_number(m.group("max"), m.group("max_k") or "")
        # Ignore tiny non-salary numbers unless suffix or reasonable annual floor present.
        min_plausible = 150_000 if curr == "INR" else 20_000
        if lo <= hi and hi >= min_plausible:
            return lo, hi, curr

    for m in _CURRENCY_SINGLE_RE.finditer(text):
        curr = _normalize_currency_symbol(m.group("curr"))
        val = _parse_scaled_number(m.group("val"), m.group("suf"))
        min_plausible = 150_000 if curr == "INR" else 25_000
        if val >= min_plausible:
            return val, None, curr

    return None, None, None


def _term_pattern(term: str) -> re.Pattern[str]:
    escaped = re.escape(term.lower())
    # Allow symbol boundaries for tokens like C++, C#, .NET.
    prefix = r"(?<![a-z0-9_])" if term[0] in ".+#" else r"\b"
    suffix = r"(?![a-z0-9_])" if term[-1] in ".+#" else r"\b"
    return re.compile(f"{prefix}{escaped}{suffix}", re.IGNORECASE)


def normalize_skill_name(skill: str) -> str:
    """Map an alias like 'Postgres' or 'k8s' to its canonical skill label."""
    stripped = skill.strip()
    return _ALIAS_TO_CANONICAL.get(stripped.lower(), stripped)


def extract_skills_from_text(
    text: str, extra_skills: Iterable[str] = ()
) -> list[str]:
    """Find known and user-supplied skills mentioned in job text."""
    if not text:
        return []
    # Strip raw URLs so `https://...` does not falsely match `HTTPS` as a skill.
    clean_text = re.sub(r"https?://\S+", " ", text)

    found: dict[str, str] = {}
    # Match multi-word and aliased skills cleanly.
    for canonical, aliases in SKILL_ALIASES.items():
        candidates = (canonical, *aliases)
        for alias in candidates:
            if _term_pattern(alias).search(clean_text):
                found.setdefault(canonical.lower(), canonical)
                break

    # Handle case-sensitive 'Go' and 'C' separately so ordinary English words aren't matched.
    if re.search(r"\bGo\b", clean_text) and "go" not in found:
        found["go"] = "Go"
    if re.search(r"(?<![A-Za-z0-9_.+#])\bC(?![+#])\b", clean_text) and "c" not in found:
        # Match standalone 'C' in tech/list contexts like "C, C++" or "ANSI C" or "C programming"
        if re.search(r"(?:\bANSI\s+C\b|\bC\s*[,/]\s*(?:C\+\+|Python|Java)|\bC\s+(?:programming|code|static|source)\b)", clean_text):
            found["c"] = "C"

    for extra in extra_skills:
        canon = normalize_skill_name(extra)
        key = canon.lower()
        if key in found:
            continue
        if _term_pattern(extra).search(clean_text) or _term_pattern(canon).search(clean_text):
            found[key] = canon

    return list(found.values())
