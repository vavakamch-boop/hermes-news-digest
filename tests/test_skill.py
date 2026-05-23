"""Static checks on the bundled Hermes Skill.

Hermes will only load a skill when its frontmatter is well-formed and
mentions the commands it expects to invoke. We assert both here so a
typo in ``hermes-skill/SKILL.md`` fails CI loudly instead of silently
breaking the operator on deploy.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

SKILL_PATH = Path(__file__).parent.parent / "hermes-skill" / "SKILL.md"


def _split_frontmatter(text: str) -> tuple[dict, str]:
    assert text.startswith("---\n"), "SKILL.md must start with YAML frontmatter"
    _, fm, body = text.split("---", 2)
    return yaml.safe_load(fm), body


@pytest.fixture(scope="module")
def skill() -> tuple[dict, str]:
    return _split_frontmatter(SKILL_PATH.read_text(encoding="utf-8"))


def test_required_frontmatter_keys(skill: tuple[dict, str]) -> None:
    meta, _ = skill
    for key in ("name", "description", "version", "prerequisites", "metadata"):
        assert key in meta, f"frontmatter missing '{key}'"
    assert meta["name"] == "telegram-news-monitor"
    # Semantic version-ish.
    assert all(part.isdigit() for part in str(meta["version"]).split(".")[:2])


def test_frontmatter_advertises_required_commands(skill: tuple[dict, str]) -> None:
    meta, _ = skill
    cmds = set(meta["prerequisites"]["commands"])
    assert "hermes-digest" in cmds
    assert "hermes-userbot" in cmds


def test_required_env_vars_documented(skill: tuple[dict, str]) -> None:
    meta, _ = skill
    env_vars = {v["name"] for v in meta["required_environment_variables"]}
    # The set Hermes will prompt the operator for must include each piece
    # of infra the CLI / userbot rely on.
    for var in (
        "DATABASE_URL",
        "REDIS_URL",
        "OPENROUTER_API_KEY",
        "LLM_BASE_URL",
        "LLM_CHAT_MODEL",
        "TG_API_ID",
        "TG_API_HASH",
        "TG_PHONE",
    ):
        assert var in env_vars, f"frontmatter missing required_environment_variable {var}"


def test_body_mentions_each_cli_command(skill: tuple[dict, str]) -> None:
    _, body = skill
    for sample in (
        "hermes-digest user register",
        "hermes-digest channels add",
        "hermes-digest channels remove",
        "hermes-digest channels list",
        "hermes-digest digest",
        "hermes-digest stats",
        "hermes-digest bootstrap",
    ):
        assert sample in body, f"SKILL body does not document `{sample}`"


def test_body_warns_about_html_parse_mode(skill: tuple[dict, str]) -> None:
    _, body = skill
    # Hermes must know to send the digest with HTML parse mode and link
    # previews off — otherwise the inline anchors degrade and the digest
    # explodes with link cards.
    assert "parse_mode=HTML" in body
    assert "disable_web_page_preview" in body
