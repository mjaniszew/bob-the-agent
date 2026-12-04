"""Task 28: ``SkillsEngine.list_skills()`` + ``GET /api/skills`` (read-only
skill listing for the web dashboard's Skills page)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from bob_harness.skills import SkillsEngine
from tests.test_gateway_app import HEADERS, make_app

_ALPHA_DESCRIPTION = "Alpha does " + "x" * 600  # longer than the 500-char cap


def _seed(root: Path) -> None:
    (root / "alpha").mkdir(parents=True)
    (root / "alpha" / "SKILL.md").write_text(
        f"---\nname: Alpha\ndescription: {_ALPHA_DESCRIPTION}\n---\n## Steps\n1. a\n",
        encoding="utf-8",
    )
    (root / "beta").mkdir()
    (root / "beta" / "SKILL.md").write_text(
        "---\nname: Beta\ndescription: [unbalanced\n---\nbody\n", encoding="utf-8"
    )
    (root / "gamma").mkdir()  # no SKILL.md
    (root / "delta").mkdir()
    (root / "delta" / "SKILL.md").write_text(
        "---\nname: Delta\ndescription: Second valid skill\n---\nbody\n", encoding="utf-8"
    )


def test_list_skills_only_valid_in_folder_order(cfg, tmp_volume: Path) -> None:
    _seed(tmp_volume / "skills")
    skills = SkillsEngine(cfg).list_skills()
    assert [s["slug"] for s in skills] == ["alpha", "delta"]
    alpha = skills[0]
    assert set(alpha) == {"slug", "name", "description"}
    assert alpha["name"] == "Alpha"
    # not truncated to the 57-char index cap, but capped at 500 chars
    assert alpha["description"] == _ALPHA_DESCRIPTION[:500]
    assert skills[1] == {"slug": "delta", "name": "Delta", "description": "Second valid skill"}


def test_list_skills_never_writes_index(cfg, tmp_volume: Path) -> None:
    _seed(tmp_volume / "skills")
    SkillsEngine(cfg).list_skills()
    assert not (tmp_volume / "skills" / "INDEX.md").exists()


def test_list_skills_missing_root_is_empty(cfg, tmp_volume: Path) -> None:
    assert SkillsEngine(cfg).list_skills() == []


def test_build_index_skip_rules_unchanged(cfg, tmp_volume: Path) -> None:
    _seed(tmp_volume / "skills")
    text = SkillsEngine(cfg).build_index()
    assert "- alpha: " in text and "- delta: " in text
    assert "beta" not in text and "gamma" not in text


def test_api_skills_requires_auth(cfg) -> None:
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        assert client.get("/api/skills").status_code == 401


def test_api_skills_lists_valid_skills(cfg, tmp_volume: Path) -> None:
    _seed(tmp_volume / "skills")
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        resp = client.get("/api/skills", headers=HEADERS)
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 2
    assert [s["slug"] for s in body["skills"]] == ["alpha", "delta"]


def test_api_skills_empty_and_missing_root(cfg, tmp_volume: Path) -> None:
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        assert client.get("/api/skills", headers=HEADERS).json() == {"skills": [], "count": 0}
        (tmp_volume / "skills").mkdir(parents=True, exist_ok=True)
        assert client.get("/api/skills", headers=HEADERS).json() == {"skills": [], "count": 0}


def test_api_skills_unreadable_root_is_empty_not_500(cfg, tmp_volume: Path, monkeypatch) -> None:
    (tmp_volume / "skills").mkdir(parents=True)
    real_iterdir = Path.iterdir

    def _denied(self):
        if self.name == "skills":
            raise PermissionError("denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _denied)
    assert SkillsEngine(cfg).list_skills() == []
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        resp = client.get("/api/skills", headers=HEADERS)
    assert resp.status_code == 200
    assert resp.json() == {"skills": [], "count": 0}
