"""Smoke tests for the Stage 1 CLI commands."""

from __future__ import annotations

from pathlib import Path
import shutil

import pytest

import yaml

from copilot.cli import main


def _disable_network_sources(cfg_path: Path) -> None:
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    data["collectors"]["public_boards"] = []
    cfg_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def test_cli_init_and_empty_list_and_health(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    for name in ("config.example.yaml", "master_resume.example.yaml", "answer_bank.example.yaml"):
        shutil.copyfile(repo_root / name, tmp_path / name)

    monkeypatch.chdir(tmp_path)
    assert main(["init"]) == 0
    assert (tmp_path / "config.yaml").exists()
    assert (tmp_path / "master_resume.yaml").exists()
    assert (tmp_path / "answer_bank.yaml").exists()
    _disable_network_sources(tmp_path / "config.yaml")

    assert main(["--config", str(tmp_path / "config.yaml"), "list"]) == 0
    assert main(["--config", str(tmp_path / "config.yaml"), "health"]) == 0
    assert main(["--config", str(tmp_path / "config.yaml"), "collect"]) == 0


def test_cli_add_url_status_and_error_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    for name in ("config.example.yaml", "master_resume.example.yaml", "answer_bank.example.yaml"):
        shutil.copyfile(repo_root / name, tmp_path / name)

    monkeypatch.chdir(tmp_path)
    assert main(["init"]) == 0
    cfg_arg = str(tmp_path / "config.yaml")
    _disable_network_sources(tmp_path / "config.yaml")

    desc_file = tmp_path / "jd.txt"
    desc_file.write_text("Build Python FastAPI microservices and PostgreSQL pipelines.", encoding="utf-8")

    # Add manual job using overrides + description file (safe offline, no network)
    rc = main(
        [
            "--config",
            cfg_arg,
            "add-url",
            "https://www.linkedin.com/jobs/view/backend-engineer-at-acme-777888/",
            "--title",
            "Backend Engineer",
            "--company",
            "Acme Corp",
            "--location",
            "Bengaluru, India",
            "--description-file",
            str(desc_file),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "INSERTED job #1" in out

    assert main(["--config", cfg_arg, "list", "--status", "new"]) == 0
    assert "Backend Engineer @ Acme Corp" in capsys.readouterr().out

    assert main(["--config", cfg_arg, "status", "1", "applied", "--note", "Applied directly"]) == 0
    assert "Updated job #1 -> applied" in capsys.readouterr().out

    assert main(["--config", cfg_arg, "list", "--status", "applied"]) == 0
    assert "[applied  ]" in capsys.readouterr().out

    # Error exit codes
    assert main(["--config", cfg_arg, "status", "999", "applied"]) == 1
    assert main(["--config", cfg_arg, "add-url", "https://example.com/job", "--description-file", str(tmp_path / "nope.txt")]) == 1
    assert main(["--config", cfg_arg, "add-url", "https://www.linkedin.com/jobs/view/12345"]) == 1


def test_cli_score_digest_and_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    for name in ("config.example.yaml", "master_resume.example.yaml", "answer_bank.example.yaml"):
        shutil.copyfile(repo_root / name, tmp_path / name)

    monkeypatch.chdir(tmp_path)
    assert main(["init"]) == 0
    cfg_arg = str(tmp_path / "config.yaml")
    _disable_network_sources(tmp_path / "config.yaml")

    jd = tmp_path / "jd_good.txt"
    jd.write_text(
        "Looking for a Backend Engineer with 2-4 years in Python, FastAPI, PostgreSQL, Docker. 22 LPA.",
        encoding="utf-8",
    )
    assert (
        main(
            [
                "--config",
                cfg_arg,
                "add-url",
                "https://careers.example/backend-1",
                "--title",
                "Backend Engineer",
                "--company",
                "ExampleCo",
                "--location",
                "Bengaluru",
                "--description-file",
                str(jd),
            ]
        )
        == 0
    )

    assert main(["--config", cfg_arg, "score"]) == 0
    assert "passed=1" in capsys.readouterr().out

    assert main(["--config", cfg_arg, "digest", "--top", "5"]) == 0
    digest_out = capsys.readouterr().out
    assert "Backend Engineer — ExampleCo" in digest_out

    assert main(["--config", cfg_arg, "run"]) == 0
    run_out = capsys.readouterr().out
    assert "Daily Job Digest" in run_out
    assert list((tmp_path / "outputs").glob("digest_*.md"))


