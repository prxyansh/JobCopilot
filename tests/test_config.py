"""Tests for YAML config loading, validation, initialization, and log redaction."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from copilot.config import ConfigError, init_workspace_files, load_config
from copilot.logging_utils import SecretRedactingFilter


def test_load_example_config_succeeds() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    cfg = load_config(repo_root / "config.example.yaml")
    assert cfg.ai.provider == "none"
    assert cfg.collectors.http_timeout_seconds == 15
    assert cfg.followup.digest_top_n == 15
    assert pytest.approx(
        cfg.scoring.weights.title_match
        + cfg.scoring.weights.skills_overlap
        + cfg.scoring.weights.text_similarity
        + cfg.scoring.weights.seniority_fit
        + cfg.scoring.weights.salary_fit
    ) == 1.0


def test_missing_config_raises_clear_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Config file not found"):
        load_config(tmp_path / "missing.yaml")


def test_invalid_ai_provider_raises_config_error(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("ai:\n  provider: openai_paid\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="ai.provider"):
        load_config(cfg_file)


def test_invalid_public_board_raises_config_error(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("collectors:\n  public_boards: [unknown_board]\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="public_boards"):
        load_config(cfg_file)


def test_secret_resolved_from_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
collectors:
  email_imap:
    enabled: true
    username: me@example.com
    password_env: TEST_IMAP_SECRET
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("TEST_IMAP_SECRET", "app-pass-1234")
    cfg = load_config(cfg_file)
    assert cfg.collectors.email_imap.resolve_password() == "app-pass-1234"


def test_dotenv_loaded_without_overriding_explicit_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DOTENV_TEST_KEY", raising=False)
    (tmp_path / ".env").write_text(
        '# comment\nDOTENV_TEST_KEY="from-dotenv"\nDOTENV_OVERRIDE="from-dotenv"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("DOTENV_OVERRIDE", "from-shell")
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "ai:\n  provider: gemini\n  gemini_api_key_env: DOTENV_TEST_KEY\n",
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    assert cfg.ai.resolve_gemini_api_key() == "from-dotenv"
    import os
    assert os.environ.get("DOTENV_OVERRIDE") == "from-shell"


def test_init_workspace_files_does_not_clobber(tmp_path: Path) -> None:
    for name in ("config.example.yaml", "master_resume.example.yaml", "answer_bank.example.yaml"):
        (tmp_path / name).write_text(f"# {name}\n", encoding="utf-8")

    created_first = init_workspace_files(tmp_path)
    assert len(created_first) == 3

    (tmp_path / "config.yaml").write_text("custom: true\n", encoding="utf-8")
    created_second = init_workspace_files(tmp_path, force=False)
    assert created_second == []
    assert (tmp_path / "config.yaml").read_text(encoding="utf-8") == "custom: true\n"


def test_secret_redacting_filter() -> None:
    flt = SecretRedactingFilter()
    record = logging.LogRecord(
        name="copilot",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Connecting with password=supersecret api_key=abc123",
        args=(),
        exc_info=None,
    )
    assert flt.filter(record)
    assert "supersecret" not in record.msg
    assert "abc123" not in record.msg
    assert "***REDACTED***" in record.msg
