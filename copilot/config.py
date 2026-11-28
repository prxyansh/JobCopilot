"""Configuration loading, validation, and initialization for Job Copilot."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
from typing import Any

import yaml


class ConfigError(ValueError):
    """Raised when configuration is missing or invalid."""


@dataclass(frozen=True)
class ProfileConfig:
    name: str = ""
    email: str = ""
    phone: str = ""
    linkedin_url: str = ""
    github_url: str = ""
    target_roles: tuple[str, ...] = ()
    experience_years: float = 0.0
    preferred_locations: tuple[str, ...] = ()
    remote_ok: bool = True
    salary_floor: int = 0
    salary_currency: str = "INR"
    skills: tuple[str, ...] = ()
    deal_breakers: tuple[str, ...] = ()


@dataclass(frozen=True)
class PathsConfig:
    db_path: Path
    log_path: Path
    master_resume_path: Path
    answer_bank_path: Path
    output_dir: Path
    browser_profile_dir: Path


@dataclass(frozen=True)
class AIConfig:
    provider: str = "none"
    gemini_model: str = "gemini-3-flash-preview"
    gemini_api_key_env: str = "GEMINI_API_KEY"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.2"
    ollama_embed_model: str = "nomic-embed-text"

    def resolve_gemini_api_key(self) -> str | None:
        return os.environ.get(self.gemini_api_key_env) or None


@dataclass(frozen=True)
class RSSFeedConfig:
    name: str
    url: str


@dataclass(frozen=True)
class CareerPageConfig:
    name: str
    url: str
    max_links: int = 20


@dataclass(frozen=True)
class EmailIMAPConfig:
    enabled: bool = False
    host: str = "imap.gmail.com"
    port: int = 993
    username: str = ""
    password_env: str = "COPILOT_IMAP_PASSWORD"
    folder: str = "INBOX"
    lookback_days: int = 7
    max_messages: int = 100
    allowed_senders: tuple[str, ...] = ("linkedin.com", "naukri.com", "indeed.com")

    def resolve_password(self) -> str | None:
        return os.environ.get(self.password_env) or None


@dataclass(frozen=True)
class CollectorsConfig:
    http_timeout_seconds: int = 15
    max_retries: int = 3
    retry_backoff_seconds: float = 1.5
    user_agent: str = "JobCopilot/0.1 (+local personal job tracker)"
    greenhouse_slugs: tuple[str, ...] = ()
    lever_slugs: tuple[str, ...] = ()
    ashby_slugs: tuple[str, ...] = ()
    workable_slugs: tuple[str, ...] = ()
    smartrecruiters_slugs: tuple[str, ...] = ()
    recruitee_slugs: tuple[str, ...] = ()
    public_boards: tuple[str, ...] = ()
    rss_feeds: tuple[RSSFeedConfig, ...] = ()
    career_pages: tuple[CareerPageConfig, ...] = ()
    email_imap: EmailIMAPConfig = field(default_factory=EmailIMAPConfig)


@dataclass(frozen=True)
class FiltersConfig:
    allowed_locations: tuple[str, ...] = ()
    exclude_title_keywords: tuple[str, ...] = ()
    max_posting_age_days: int = 30
    max_experience_gap_years: float = 2.0
    max_experience_years: float | None = None
    min_salary: int = 0
    deal_breaker_phrases: tuple[str, ...] = ()
    ghost_repost_threshold: int = 3
    ghost_max_age_days: int = 60


@dataclass(frozen=True)
class ScoringWeights:
    title_match: float = 0.25
    skills_overlap: float = 0.30
    text_similarity: float = 0.20
    seniority_fit: float = 0.15
    salary_fit: float = 0.10


@dataclass(frozen=True)
class ScoringConfig:
    weights: ScoringWeights = field(default_factory=ScoringWeights)


@dataclass(frozen=True)
class FollowupConfig:
    remind_after_days: int = 7
    digest_top_n: int = 15


@dataclass(frozen=True)
class AppConfig:
    config_path: Path
    base_dir: Path
    profile: ProfileConfig
    paths: PathsConfig
    ai: AIConfig
    collectors: CollectorsConfig
    filters: FiltersConfig
    scoring: ScoringConfig
    followup: FollowupConfig


def _as_str_tuple(value: Any, field_name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ConfigError(f"Expected a list for '{field_name}', got {type(value).__name__}.")
    return tuple(str(item).strip() for item in value if str(item).strip())


def _resolve_path(base_dir: Path, raw_path: str) -> Path:
    candidate = Path(raw_path).expanduser()
    if candidate.is_absolute():
        return candidate
    return (base_dir / candidate).resolve()


def _require_mapping(raw: Any, section: str) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"Section '{section}' must be a YAML mapping.")
    return raw


def _load_dotenv(env_path: Path) -> None:
    """Populate os.environ from a local .env file without overriding explicit exports."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, val)


def load_config(config_path: str | Path = "config.yaml") -> AppConfig:
    """Load and validate configuration from a YAML file."""
    path = Path(config_path).expanduser().resolve()
    if not path.exists():
        raise ConfigError(
            f"Config file not found at '{path}'. "
            "Run `python -m copilot init` or copy `config.example.yaml` to `config.yaml`."
        )

    try:
        raw_data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Failed to parse YAML in '{path}': {exc}") from exc

    if raw_data is None:
        raw_data = {}
    if not isinstance(raw_data, dict):
        raise ConfigError(f"Top-level YAML in '{path}' must be a mapping.")

    base_dir = path.parent
    _load_dotenv(base_dir / ".env")

    profile_raw = _require_mapping(raw_data.get("profile"), "profile")
    profile = ProfileConfig(
        name=str(profile_raw.get("name", "")).strip(),
        email=str(profile_raw.get("email", "")).strip(),
        phone=str(profile_raw.get("phone", "")).strip(),
        linkedin_url=str(profile_raw.get("linkedin_url", "")).strip(),
        github_url=str(profile_raw.get("github_url", "")).strip(),
        target_roles=_as_str_tuple(profile_raw.get("target_roles"), "profile.target_roles"),
        experience_years=float(profile_raw.get("experience_years", 0.0)),
        preferred_locations=_as_str_tuple(
            profile_raw.get("preferred_locations"), "profile.preferred_locations"
        ),
        remote_ok=bool(profile_raw.get("remote_ok", True)),
        salary_floor=int(profile_raw.get("salary_floor", 0)),
        salary_currency=str(profile_raw.get("salary_currency", "INR")).strip().upper(),
        skills=_as_str_tuple(profile_raw.get("skills"), "profile.skills"),
        deal_breakers=_as_str_tuple(profile_raw.get("deal_breakers"), "profile.deal_breakers"),
    )
    if profile.experience_years < 0:
        raise ConfigError("profile.experience_years cannot be negative.")
    if profile.salary_floor < 0:
        raise ConfigError("profile.salary_floor cannot be negative.")

    paths_raw = _require_mapping(raw_data.get("paths"), "paths")
    paths = PathsConfig(
        db_path=_resolve_path(base_dir, str(paths_raw.get("db_path", "data/jobs.db"))),
        log_path=_resolve_path(base_dir, str(paths_raw.get("log_path", "data/copilot.log"))),
        master_resume_path=_resolve_path(
            base_dir, str(paths_raw.get("master_resume_path", "master_resume.yaml"))
        ),
        answer_bank_path=_resolve_path(
            base_dir, str(paths_raw.get("answer_bank_path", "answer_bank.yaml"))
        ),
        output_dir=_resolve_path(base_dir, str(paths_raw.get("output_dir", "outputs"))),
        browser_profile_dir=_resolve_path(
            base_dir, str(paths_raw.get("browser_profile_dir", ".playwright_profile"))
        ),
    )

    ai_raw = _require_mapping(raw_data.get("ai"), "ai")
    provider = str(ai_raw.get("provider", "none")).strip().lower()
    if provider not in {"none", "gemini", "ollama"}:
        raise ConfigError("ai.provider must be one of: 'none', 'gemini', 'ollama'.")
    ai = AIConfig(
        provider=provider,
        gemini_model=str(ai_raw.get("gemini_model", "gemini-2.5-flash")).strip(),
        gemini_api_key_env=str(ai_raw.get("gemini_api_key_env", "GEMINI_API_KEY")).strip(),
        ollama_base_url=str(ai_raw.get("ollama_base_url", "http://localhost:11434")).strip(),
        ollama_model=str(ai_raw.get("ollama_model", "llama3.2")).strip(),
        ollama_embed_model=str(ai_raw.get("ollama_embed_model", "nomic-embed-text")).strip(),
    )

    col_raw = _require_mapping(raw_data.get("collectors"), "collectors")
    rss_raw = col_raw.get("rss_feeds") or []
    if not isinstance(rss_raw, list):
        raise ConfigError("collectors.rss_feeds must be a list.")
    rss_feeds: list[RSSFeedConfig] = []
    for idx, entry in enumerate(rss_raw):
        if isinstance(entry, str):
            rss_feeds.append(RSSFeedConfig(name=f"rss-{idx + 1}", url=entry.strip()))
        elif isinstance(entry, dict):
            url = str(entry.get("url", "")).strip()
            if not url:
                raise ConfigError(f"collectors.rss_feeds[{idx}] is missing 'url'.")
            name = str(entry.get("name", f"rss-{idx + 1}")).strip()
            rss_feeds.append(RSSFeedConfig(name=name, url=url))
        else:
            raise ConfigError(f"collectors.rss_feeds[{idx}] must be a string or mapping.")

    pages_raw = col_raw.get("career_pages") or []
    if not isinstance(pages_raw, list):
        raise ConfigError("collectors.career_pages must be a list.")
    career_pages: list[CareerPageConfig] = []
    for idx, entry in enumerate(pages_raw):
        if isinstance(entry, str):
            career_pages.append(CareerPageConfig(name=f"career-{idx + 1}", url=entry.strip()))
        elif isinstance(entry, dict):
            url = str(entry.get("url", "")).strip()
            if not url:
                raise ConfigError(f"collectors.career_pages[{idx}] is missing 'url'.")
            name = str(entry.get("name", f"career-{idx + 1}")).strip()
            max_links = int(entry.get("max_links", 20))
            career_pages.append(CareerPageConfig(name=name, url=url, max_links=max_links))
        else:
            raise ConfigError(f"collectors.career_pages[{idx}] must be a string or mapping.")

    imap_raw = _require_mapping(col_raw.get("email_imap"), "collectors.email_imap")
    email_imap = EmailIMAPConfig(
        enabled=bool(imap_raw.get("enabled", False)),
        host=str(imap_raw.get("host", "imap.gmail.com")).strip(),
        port=int(imap_raw.get("port", 993)),
        username=str(imap_raw.get("username", "")).strip(),
        password_env=str(imap_raw.get("password_env", "COPILOT_IMAP_PASSWORD")).strip(),
        folder=str(imap_raw.get("folder", "INBOX")).strip(),
        lookback_days=int(imap_raw.get("lookback_days", 7)),
        max_messages=int(imap_raw.get("max_messages", 100)),
        allowed_senders=_as_str_tuple(
            imap_raw.get("allowed_senders", ["linkedin.com", "naukri.com", "indeed.com"]),
            "collectors.email_imap.allowed_senders",
        ),
    )
    if email_imap.port <= 0 or email_imap.lookback_days <= 0 or email_imap.max_messages <= 0:
        raise ConfigError("collectors.email_imap port, lookback_days, and max_messages must be > 0.")

    collectors = CollectorsConfig(
        http_timeout_seconds=int(col_raw.get("http_timeout_seconds", 15)),
        max_retries=int(col_raw.get("max_retries", 3)),
        retry_backoff_seconds=float(col_raw.get("retry_backoff_seconds", 1.5)),
        user_agent=str(
            col_raw.get("user_agent", "JobCopilot/0.1 (+local personal job tracker)")
        ).strip(),
        greenhouse_slugs=_as_str_tuple(
            col_raw.get("greenhouse_slugs"), "collectors.greenhouse_slugs"
        ),
        lever_slugs=_as_str_tuple(col_raw.get("lever_slugs"), "collectors.lever_slugs"),
        ashby_slugs=_as_str_tuple(col_raw.get("ashby_slugs"), "collectors.ashby_slugs"),
        workable_slugs=_as_str_tuple(col_raw.get("workable_slugs"), "collectors.workable_slugs"),
        smartrecruiters_slugs=_as_str_tuple(
            col_raw.get("smartrecruiters_slugs"), "collectors.smartrecruiters_slugs"
        ),
        recruitee_slugs=_as_str_tuple(col_raw.get("recruitee_slugs"), "collectors.recruitee_slugs"),
        public_boards=tuple(
            b.lower()
            for b in _as_str_tuple(col_raw.get("public_boards"), "collectors.public_boards")
        ),
        rss_feeds=tuple(rss_feeds),
        career_pages=tuple(career_pages),
        email_imap=email_imap,
    )
    if collectors.http_timeout_seconds <= 0:
        raise ConfigError("collectors.http_timeout_seconds must be > 0.")
    if collectors.max_retries < 0 or collectors.retry_backoff_seconds < 0:
        raise ConfigError("collectors.max_retries and retry_backoff_seconds must be >= 0.")
    valid_boards = {"remotive", "arbeitnow", "remoteok", "himalayas", "jobicy"}
    unknown_boards = [b for b in collectors.public_boards if b not in valid_boards]
    if unknown_boards:
        raise ConfigError(
            f"Unknown collectors.public_boards entries: {', '.join(unknown_boards)}. "
            f"Valid options: {', '.join(sorted(valid_boards))}."
        )

    filters_raw = _require_mapping(raw_data.get("filters"), "filters")
    raw_max_exp = filters_raw.get("max_experience_years")
    max_exp_years = float(raw_max_exp) if raw_max_exp is not None else None
    if max_exp_years is not None and max_exp_years < 0:
        raise ConfigError("filters.max_experience_years cannot be negative.")
    filters = FiltersConfig(
        allowed_locations=_as_str_tuple(
            filters_raw.get("allowed_locations"), "filters.allowed_locations"
        ),
        exclude_title_keywords=_as_str_tuple(
            filters_raw.get("exclude_title_keywords"), "filters.exclude_title_keywords"
        ),
        max_posting_age_days=int(filters_raw.get("max_posting_age_days", 30)),
        max_experience_gap_years=float(filters_raw.get("max_experience_gap_years", 2.0)),
        max_experience_years=max_exp_years,
        min_salary=int(filters_raw.get("min_salary", profile.salary_floor)),
        deal_breaker_phrases=_as_str_tuple(
            filters_raw.get("deal_breaker_phrases"), "filters.deal_breaker_phrases"
        ),
        ghost_repost_threshold=int(filters_raw.get("ghost_repost_threshold", 3)),
        ghost_max_age_days=int(filters_raw.get("ghost_max_age_days", 60)),
    )

    scoring_raw = _require_mapping(raw_data.get("scoring"), "scoring")
    weights_raw = _require_mapping(scoring_raw.get("weights"), "scoring.weights")
    raw_weights = {
        "title_match": float(weights_raw.get("title_match", 0.25)),
        "skills_overlap": float(weights_raw.get("skills_overlap", 0.30)),
        "text_similarity": float(weights_raw.get("text_similarity", 0.20)),
        "seniority_fit": float(weights_raw.get("seniority_fit", 0.15)),
        "salary_fit": float(weights_raw.get("salary_fit", 0.10)),
    }
    if any(v < 0 for v in raw_weights.values()):
        raise ConfigError("scoring.weights values must be >= 0.")
    weight_total = sum(raw_weights.values())
    if weight_total <= 0:
        raise ConfigError("scoring.weights must sum to a positive value.")
    normalized = {k: v / weight_total for k, v in raw_weights.items()}
    scoring = ScoringConfig(weights=ScoringWeights(**normalized))

    followup_raw = _require_mapping(raw_data.get("followup"), "followup")
    followup = FollowupConfig(
        remind_after_days=int(followup_raw.get("remind_after_days", 7)),
        digest_top_n=int(followup_raw.get("digest_top_n", 15)),
    )
    if followup.remind_after_days <= 0 or followup.digest_top_n <= 0:
        raise ConfigError("followup.remind_after_days and digest_top_n must be > 0.")

    return AppConfig(
        config_path=path,
        base_dir=base_dir,
        profile=profile,
        paths=paths,
        ai=ai,
        collectors=collectors,
        filters=filters,
        scoring=scoring,
        followup=followup,
    )


def init_workspace_files(target_dir: str | Path = ".", force: bool = False) -> list[Path]:
    """Copy `*.example.yaml` templates into personal config files if not yet present."""
    root = Path(target_dir).resolve()
    pairs = [
        ("config.example.yaml", "config.yaml"),
        ("master_resume.example.yaml", "master_resume.yaml"),
        ("answer_bank.example.yaml", "answer_bank.yaml"),
    ]
    created: list[Path] = []
    for src_name, dst_name in pairs:
        src = root / src_name
        dst = root / dst_name
        if not src.exists():
            raise ConfigError(f"Template file missing: '{src}'.")
        if dst.exists() and not force:
            continue
        shutil.copyfile(src, dst)
        created.append(dst)
    return created
