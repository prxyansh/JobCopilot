"""Daily digest rendering for top-ranked filtered jobs and source health."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any


def _load_breakdown(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def format_digest_text(
    top_jobs: list[dict[str, Any]],
    health_rows: list[dict[str, Any]] | None = None,
    *,
    stats: dict[str, int] | None = None,
    now: datetime | None = None,
) -> str:
    """Format top ranked jobs into a readable Markdown daily digest."""
    dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    date_label = dt.strftime("%Y-%m-%d")

    lines = [f"# Daily Job Digest — {date_label}", ""]
    if stats:
        lines.append(
            f"Evaluated: {stats.get('evaluated', 0)} | "
            f"Passed filters: {stats.get('passed', 0)} | "
            f"Filtered out: {stats.get('filtered_out', 0)} | "
            f"Ghost suspected: {stats.get('ghost_flagged', 0)}"
        )
        lines.append("")

    if not top_jobs:
        lines.append("No eligible jobs matched your filters yet.")
    else:
        for idx, job in enumerate(top_jobs, start=1):
            bd = _load_breakdown(job.get("score_breakdown_json"))
            matched = ", ".join(bd.get("matched_skills") or []) or "none"
            missing = ", ".join(bd.get("missing_skills") or []) or "none"
            reason = bd.get("reason") or "n/a"
            loc = job.get("location") or job.get("remote_type") or "unspecified"
            sal_str = ""
            if job.get("salary_min") or job.get("salary_max"):
                lo = job.get("salary_min")
                hi = job.get("salary_max")
                curr = job.get("salary_currency") or ""
                if lo and hi:
                    sal_str = f" | Salary: {lo:,}–{hi:,} {curr}"
                elif lo or hi:
                    sal_str = f" | Salary: {(lo or hi):,} {curr}"

            lines.extend(
                [
                    f"## {idx}. [{job.get('score', 0):.1f}/100] {job['title']} — {job['company']}",
                    f"- **ID:** #{job['id']} | **Location:** {loc} | **Source:** {job['source']}{sal_str}",
                    f"- **Matched skills:** {matched}",
                    f"- **Missing skills:** {missing}",
                    f"- **Why:** {reason}",
                    f"- **Apply:** {job['apply_url']}",
                    "",
                ]
            )

    if health_rows:
        unhealthy = [r for r in health_rows if r.get("health") in {"failing", "degraded"}]
        if unhealthy:
            lines.append("## Source Health Alerts")
            for r in unhealthy:
                lines.append(
                    f"- **{r['source_name']}** ({r['health']}): {r.get('last_error') or 'unknown error'}"
                )
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_daily_digest(
    output_dir: str | Path,
    top_jobs: list[dict[str, Any]],
    health_rows: list[dict[str, Any]] | None = None,
    *,
    stats: dict[str, int] | None = None,
    now: datetime | None = None,
) -> Path:
    """Write the daily Markdown digest into `outputs/digest_YYYY-MM-DD.md`."""
    dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    digest_file = out_path / f"digest_{dt.strftime('%Y-%m-%d')}.md"
    content = format_digest_text(top_jobs, health_rows, stats=stats, now=dt)
    digest_file.write_text(content, encoding="utf-8")
    return digest_file
