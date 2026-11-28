"""Rule-based job filters and stale/ghost-posting detection."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import re
from typing import Any

from copilot.collectors.normalize import normalize_location_bucket
from copilot.config import AppConfig
from copilot.scoring.extractors import (
    convert_salary_currency,
    extract_experience_range,
    extract_salary_range,
)

_EVERGREEN_PHRASES = (
    "talent community",
    "talent network",
    "talent pool",
    "general application",
    "always looking for great talent",
    "future openings",
    "future opportunities",
    "evergreen",
    "continuous hiring",
)

_SPECIFIC_SIGNAL_WORDS = (
    "responsibilities",
    "requirements",
    "qualifications",
    "experience",
    "skills",
    "stack",
    "python",
    "java",
    "sql",
    "api",
    "engineering",
    "design",
    "build",
    "salary",
    "compensation",
)

_COUNTRY_MARKERS = {
    "united states": "us",
    "usa": "us",
    "u.s.": "us",
    "us only": "us",
    "us": "us",
    "canada": "canada",
    "uk": "uk",
    "united kingdom": "uk",
    "ireland": "ireland",
    "spain": "spain",
    "portugal": "portugal",
    "france": "france",
    "netherlands": "netherlands",
    "poland": "poland",
    "germany": "germany",
    "europe": "europe",
    "emea": "emea",
    "singapore": "singapore",
    "hong kong": "hong_kong",
    "australia": "australia",
    "japan": "japan",
    "brazil": "brazil",
    "mexico": "mexico",
    "latam": "latam",
    "india": "india",
}


@dataclass(frozen=True)
class FilterResult:
    passed: bool
    hard_fail_reasons: list[str] = field(default_factory=list)
    ghost_flags: list[str] = field(default_factory=list)
    is_ghost_suspected: bool = False
    experience_min: float | None = None
    experience_max: float | None = None
    salary_min: int | None = None
    salary_max: int | None = None
    salary_currency: str | None = None

    @property
    def all_reasons(self) -> list[str]:
        return [*self.hard_fail_reasons, *[f"ghost: {g}" for g in self.ghost_flags]]


def _parse_iso_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _phrase_matches(phrase: str, text: str) -> bool:
    clean = phrase.strip().lower()
    if not clean:
        return False
    if clean.replace(" ", "").isalnum():
        return bool(re.search(rf"\b{re.escape(clean)}\b", text, re.IGNORECASE))
    return clean in text.lower()


_INDIA_CITIES = {"bengaluru", "hyderabad", "pune", "mumbai", "delhi", "chennai", "gurugram", "noida"}


def _location_allowed(
    location: str,
    remote_type: str,
    allowed_locations: tuple[str, ...],
    remote_ok: bool,
) -> bool:
    if not allowed_locations:
        return True

    low_loc = (location or "").strip().lower()
    if not low_loc:
        # Unknown location (e.g. incomplete alert snippet): don't reject blindly.
        return True

    allowed_lower = [a.strip().lower() for a in allowed_locations if a.strip()]
    allowed_buckets = {normalize_location_bucket(a) for a in allowed_lower}
    job_bucket = normalize_location_bucket(low_loc, remote_type)

    # Explicit non-remote city/region match (ignoring generic "remote" token)
    non_remote_allowed = [a for a in allowed_lower if a != "remote"]
    non_remote_buckets = allowed_buckets - {"remote"}
    if job_bucket != "remote" and job_bucket in non_remote_buckets:
        return True
    if any(_phrase_matches(a, low_loc) for a in non_remote_allowed):
        return True

    # For remote roles (or when "remote" is in allowed_locations), reject country-pinned remote
    # postings unless that country is allowed.
    if remote_type == "remote" or "remote" in low_loc:
        if not (remote_ok or "remote" in allowed_buckets):
            return False
        mentioned_countries = {
            code for marker, code in _COUNTRY_MARKERS.items() if _phrase_matches(marker, low_loc)
        }
        if not mentioned_countries:
            return True
        allowed_countries = {
            code
            for marker, code in _COUNTRY_MARKERS.items()
            if any(_phrase_matches(marker, a) for a in allowed_lower)
        }
        if allowed_buckets & _INDIA_CITIES:
            allowed_countries.add("india")
        return bool(mentioned_countries & allowed_countries)

    return False


def _is_email_snippet(job_row: dict[str, Any]) -> bool:
    source = str(job_row.get("source") or "")
    if source.startswith("email_"):
        return True
    raw_meta = job_row.get("raw_metadata_json")
    if isinstance(raw_meta, str) and "needs_jd_enrichment" in raw_meta:
        try:
            return bool(json.loads(raw_meta).get("needs_jd_enrichment"))
        except ValueError:
            pass
    return False


def evaluate_filters(
    job_row: dict[str, Any],
    cfg: AppConfig,
    *,
    now: datetime | None = None,
) -> FilterResult:
    """Apply hard eligibility filters and stale/ghost detection to one stored job."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    title = str(job_row.get("title") or "")
    description = str(job_row.get("description") or "")
    location = str(job_row.get("location") or "")
    remote_type = str(job_row.get("remote_type") or "unknown")
    combined_text = f"{title}\n{description}"

    hard_fails: list[str] = []
    ghost_flags: list[str] = []

    # 1. Title exclusions
    for kw in cfg.filters.exclude_title_keywords:
        if _phrase_matches(kw, title):
            hard_fails.append(f"excluded title keyword '{kw}'")

    # 2. Deal-breaker phrases (from both filters and profile config)
    all_deal_breakers = (*cfg.filters.deal_breaker_phrases, *cfg.profile.deal_breakers)
    seen_db: set[str] = set()
    for phrase in all_deal_breakers:
        low_p = phrase.strip().lower()
        if not low_p or low_p in seen_db:
            continue
        seen_db.add(low_p)
        if _phrase_matches(low_p, combined_text):
            hard_fails.append(f"deal-breaker phrase '{phrase}'")

    # 3. Location check
    if not _location_allowed(
        location, remote_type, cfg.filters.allowed_locations, cfg.profile.remote_ok
    ):
        hard_fails.append(f"location mismatch '{location or remote_type}'")

    # 4. Posting age check & stale ghost check
    posted_dt = _parse_iso_dt(job_row.get("posted_at")) or _parse_iso_dt(
        job_row.get("first_seen_at")
    )
    age_days: float | None = None
    if posted_dt is not None:
        age_days = max(0.0, (current - posted_dt).total_seconds() / 86400.0)
        if age_days > cfg.filters.max_posting_age_days:
            hard_fails.append(
                f"posting age {int(age_days)}d > max {cfg.filters.max_posting_age_days}d"
            )
        if age_days >= cfg.filters.ghost_max_age_days:
            ghost_flags.append(f"stale posting ({int(age_days)}d old)")

    # 5. Experience gap check
    exp_min = job_row.get("experience_min")
    exp_max = job_row.get("experience_max")
    if exp_min is None and exp_max is None:
        exp_min, exp_max = extract_experience_range(description, title)

    max_allowed_exp = cfg.profile.experience_years + cfg.filters.max_experience_gap_years
    if cfg.filters.max_experience_years is not None:
        max_allowed_exp = min(max_allowed_exp, cfg.filters.max_experience_years)
    if exp_min is not None and exp_min > max_allowed_exp:
        hard_fails.append(
            f"requires {exp_min:g}+ yrs experience (max allowed {max_allowed_exp:g})"
        )

    # 6. Salary floor check (only when salary is disclosed or extracted)
    sal_min = job_row.get("salary_min")
    sal_max = job_row.get("salary_max")
    sal_curr = job_row.get("salary_currency")
    if sal_min is None and sal_max is None:
        sal_min, sal_max, sal_curr = extract_salary_range(
            description, default_currency=cfg.profile.salary_currency
        )

    floor = max(cfg.filters.min_salary, cfg.profile.salary_floor)
    if floor > 0:
        comparable_sal = sal_max if sal_max is not None else sal_min
        if comparable_sal is not None:
            converted = convert_salary_currency(
                int(comparable_sal), sal_curr, cfg.profile.salary_currency
            )
            if converted < floor:
                hard_fails.append(
                    f"salary {int(comparable_sal):,} {sal_curr or cfg.profile.salary_currency} "
                    f"below floor {floor:,} {cfg.profile.salary_currency}"
                )

    # 7. Ghost-posting detection (reposted count + vague/evergreen description)
    repost_count = int(job_row.get("repost_count") or 0)
    if repost_count >= cfg.filters.ghost_repost_threshold:
        ghost_flags.append(f"reposted {repost_count} times")

    low_desc = description.lower()
    if any(phrase in low_desc for phrase in _EVERGREEN_PHRASES):
        ghost_flags.append("evergreen/talent-pool boilerplate")
    elif not _is_email_snippet(job_row):
        stripped_len = len(description.strip())
        has_specifics = any(word in low_desc for word in _SPECIFIC_SIGNAL_WORDS)
        if stripped_len > 0 and stripped_len < 100 and not has_specifics:
            ghost_flags.append("vague/minimal description")

    is_ghost = bool(ghost_flags)
    passed = (not hard_fails) and (not is_ghost)

    return FilterResult(
        passed=passed,
        hard_fail_reasons=hard_fails,
        ghost_flags=ghost_flags,
        is_ghost_suspected=is_ghost,
        experience_min=exp_min,
        experience_max=exp_max,
        salary_min=sal_min,
        salary_max=sal_max,
        salary_currency=sal_curr,
    )
