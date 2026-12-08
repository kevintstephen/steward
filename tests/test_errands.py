"""The errand seeds in data/errands/: every file loads, ids are unique, grade and judge blocks are well formed."""

from pathlib import Path

import pytest
import yaml

ERRANDS = Path(__file__).resolve().parents[1] / "data" / "errands"
FILES = sorted(p for p in ERRANDS.glob("*.yaml") if p.name != "TEMPLATE.yaml")


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_errand_files_exist():
    assert FILES, f"no errands in {ERRANDS}"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_errand_loads(path):
    errand = _load(path)
    assert isinstance(errand, dict)
    assert isinstance(errand.get("id"), str) and errand["id"]
    assert errand.get("request")


def test_errand_ids_unique():
    ids = [_load(p)["id"] for p in FILES]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    assert not dupes, f"errand ids appear twice: {dupes}"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_errand_grade(path):
    errand = _load(path)
    if "grade" not in errand:
        return
    grade = errand["grade"] or {}
    if errand.get("authority") == "recommend":
        assert grade == {}, "a recommend errand expects no order, so its grade must be empty"
        return
    if "max_total_cents" in grade:
        budget = (errand.get("rules") or {}).get("budget_cents")
        assert budget is not None, "max_total_cents needs rules.budget_cents"
        assert grade["max_total_cents"] <= budget
    for group in grade.get("all_of", []):
        assert isinstance(group, list) and group, f"all_of entry must be a non-empty list: {group!r}"
        for term in group:
            assert isinstance(term, str) and term, f"all_of term must be a non-empty string: {term!r}"
            assert term == term.lower(), f"all_of term must be lowercase: {term!r}"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_errand_judge_ids_unique(path):
    errand = _load(path)
    if "judge" not in errand:
        return
    ids = [q["id"] for q in errand["judge"] or []]
    assert len(ids) == len(set(ids)), f"judge ids repeat: {ids}"
