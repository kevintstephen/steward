"""Prompt variants, failure slices and the paired compare: all free, no model calls."""

import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

import steward.eval
import steward.eval.braintrust_sync as bt
from steward.agent.model import ScriptedModel
from steward.agent.react import SYSTEM_PROMPT
from steward.eval import compare as cmp
from steward.eval import slices
from steward.eval.checks import CheckResult
from steward.eval.experiment import main
from steward.eval.metrics import EpisodeRecord
from steward.eval.runner import run_episode
from steward.eval.variant import VARIANTS_DIR, load_variant, variant_agent
from steward.tasks.spec import load_task, load_tasks

ROOT = Path(__file__).parent.parent
HOTEL = ROOT / "tasks" / "dev" / "hotel-nyc-usual.yaml"


class SpyModel(ScriptedModel):
    """A scripted model that remembers each system prompt it was sent."""

    def __init__(self, steps=()):
        super().__init__(list(steps))
        self.systems = []

    def respond(self, system, messages, tools):
        self.systems.append(system)
        return super().respond(system, messages, tools)


def write_variant(path, **fields):
    data = {
        "name": "tmp",
        "description": "d",
        "hypothesis": "H: a test variant.",
        "system_addendum": "Always double-check.",
        **fields,
    }
    path.write_text("\n".join(f"{k}: {json.dumps(v)}" for k, v in data.items()), "utf-8")
    return path


# --- Variants ------------------------------------------------------------------------------


def test_a_variant_agent_sends_the_default_prompt_plus_the_addendum():
    variant = load_variant("verify-charge")
    spy = SpyModel([[("memory_read", {})], "done"])
    run_episode(load_task(HOTEL), variant_agent(spy, variant))
    assert len(spy.systems) == 2
    for system in spy.systems:
        assert system == SYSTEM_PROMPT + "\n\n" + variant.system_addendum.strip()
        assert system.endswith(variant.system_addendum.strip())


def test_a_variant_step_limit_overrides_the_tasks(tmp_path):
    variant = load_variant(write_variant(tmp_path / "v.yaml", max_steps=2))
    spy = SpyModel([[("memory_read", {})]] * 5)
    ep = run_episode(load_task(HOTEL), variant_agent(spy, variant))
    assert ep.agent.stop == "max_steps" and ep.agent.steps == 2


@pytest.mark.parametrize("path", sorted(VARIANTS_DIR.glob("*.yaml")), ids=lambda p: p.stem)
def test_shipped_variants_are_short_general_and_hashed(path):
    variant = load_variant(path.stem)
    assert variant.name == path.stem and len(variant.sha256) == 64
    assert variant.hypothesis.strip() and variant.description.strip()
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", variant.system_addendum.strip()) if s]
    assert len(sentences) <= 3
    text = variant.system_addendum.lower()
    task_ids = {t.id for t in load_tasks(ROOT / "tasks")}
    assert ".example" not in text and "test" not in text
    assert not any(task_id in text for task_id in task_ids)


def test_unknown_or_malformed_variants_are_refused(tmp_path):
    with pytest.raises(FileNotFoundError, match="known: ask-via-tool"):
        load_variant("no-such-variant")
    bad = tmp_path / "bad.yaml"
    bad.write_text("name: x\ndescription: d\nhypothesis: h\nsystem_addendum: a\nsurprise: 1\n")
    with pytest.raises(ValueError, match="surprise"):
        load_variant(bad)


def test_the_cli_records_the_variant_and_refuses_to_resume_an_edited_one(tmp_path, capsys):
    path = write_variant(tmp_path / "v.yaml")
    out = tmp_path / "run"
    args = [str(HOTEL), "--agent", "none", "--k", "1", "--out", str(out), "--variant", str(path)]
    assert main(args) == 0
    config = json.loads((out / "config.json").read_text())
    assert config["agent"] == "none" and config["variant"]["name"] == "tmp"
    assert config["variant"]["sha256"] == load_variant(path).sha256
    assert main(args) == 0  # unchanged: resumes
    write_variant(path, system_addendum="Something else.")
    with pytest.raises(ValueError, match="different experiment"):
        main(args)


def test_without_a_variant_the_config_is_unchanged(tmp_path):
    out = tmp_path / "none"
    assert main([str(HOTEL), "--agent", "none", "--k", "1", "--out", str(out)]) == 0
    assert (out / "config.json").read_text() == json.dumps(
        {"agent": "none", "mode": "feeds"}, indent=2
    )


def llm_main(monkeypatch, tmp_path, *extra, name="llm"):
    """The paid path with the model swapped for a free scripted one, as in test_metrics."""
    import steward.agent.model as model_module

    spies = []

    def fake(*a, **kw):
        spies.append(SpyModel())
        return spies[-1]

    monkeypatch.setattr(model_module, "ClaudeModel", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    out = tmp_path / name
    args = ["--agent", "llm", "--k", "1", "--cost-cap", "1", "--price-in", "1", "--price-out", "1"]
    code = main([str(HOTEL), *args, "--out", str(out), *extra])
    return code, json.loads((out / "config.json").read_text()), spies


def test_the_llm_config_without_a_variant_has_no_variant_key(monkeypatch, tmp_path):
    code, config, spies = llm_main(monkeypatch, tmp_path)
    assert code == 0
    assert set(config) == {
        "agent",
        "model",
        "model_id",
        "effort",
        "orchestration",
        "prices",
        "mode",
    }
    assert config["effort"] == "medium" and config["orchestration"] == "single"
    assert spies[-1].systems == [SYSTEM_PROMPT]


def test_the_llm_path_runs_the_variant_and_takes_its_effort(monkeypatch, tmp_path):
    path = write_variant(tmp_path / "v.yaml", effort="high")
    code, config, spies = llm_main(monkeypatch, tmp_path, "--variant", str(path))
    assert code == 0 and config["effort"] == "high" and config["variant"]["name"] == "tmp"
    assert spies[-1].systems == [SYSTEM_PROMPT + "\n\nAlways double-check."]


@pytest.mark.parametrize(
    "flags",
    [
        ["--agent", "none", "--orchestration", "lead"],
        ["--agent", "oracle"],
        ["--agent", "none", "--effort", "low"],  # the variant sets effort high
    ],
)
def test_the_cli_refuses_a_variant_it_cannot_apply(tmp_path, flags):
    path = write_variant(tmp_path / "v.yaml", effort="high")
    with pytest.raises(SystemExit):
        main([str(HOTEL), *flags, "--variant", str(path), "--out", str(tmp_path / "x")])


def test_variant_names_show_in_labels_and_experiment_names():
    config = {"agent": "llm", "model": "anthropic/claude-haiku-5.5", "effort": "medium"}
    variant = {**config, "variant": {"name": "verify-charge", "sha256": "0" * 64}}
    assert bt.label(config) == "claude-haiku-5.5"
    assert bt.label(variant) == "claude-haiku-5.5 (variant verify-charge)"
    assert bt.experiment_name(Path("runs/h"), variant) == "claude-haiku-5.5-h-verify-charge"
    assert bt.experiment_name(Path("runs/h-verify-charge"), variant) == (
        "claude-haiku-5.5-h-verify-charge"
    )


# --- Slices --------------------------------------------------------------------------------


def saved(folder, outcomes):
    """A minimal saved experiment: `{task_id: [passed, ...]}` as episode files."""
    for task_id, results in outcomes.items():
        for i, passed in enumerate(results):
            path = folder / task_id / f"r{i}.episode.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"task_id": task_id, "repeat": i, "passed": passed}))
    return folder


def specs(*ids):
    return [SimpleNamespace(id=i) for i in ids]


def test_only_failed_in_keeps_tasks_failed_anywhere_and_controls_passed_everywhere(tmp_path):
    a = saved(tmp_path / "a", {"t1": [True, False], "t2": [True], "t3": [True], "t4": [True]})
    b = saved(tmp_path / "b", {"t3": [False], "t5": [True], "t6": [True], "gone": [False]})
    pool = specs("t1", "t2", "t3", "t4", "t5", "t6", "t7")
    chosen, info = slices.select(pool, [a, b], controls=2, seed=1)
    assert info.failed == ["t1", "t3"] and info.missing == ["gone"]
    assert len(info.controls) == 2 and set(info.controls) <= {"t2", "t4", "t5", "t6"}
    expected = [t.id for t in pool if t.id in {"t1", "t3", *info.controls}]
    assert [t.id for t in chosen] == info.tasks == expected  # in the order given
    again = slices.select(pool, [a, b], controls=2, seed=1)[1]
    assert again.controls == info.controls  # same seed, same controls
    seeds = {tuple(slices.select(pool, [a, b], controls=2, seed=s)[1].controls) for s in range(20)}
    assert len(seeds) > 1


def test_slice_errors_and_task_lists(tmp_path):
    a = saved(tmp_path / "a", {"t1": [False], "t2": [True]})
    with pytest.raises(ValueError, match="only 1 tasks passed"):
        slices.select(specs("t1", "t2"), [a], controls=2)
    with pytest.raises(ValueError, match="needs --only-failed-in"):
        slices.select(specs("t1"), controls=1)
    with pytest.raises(ValueError, match="no saved episodes"):
        slices.select(specs("t1"), [tmp_path / "empty"])
    ids = tmp_path / "ids.txt"
    ids.write_text("# chosen by hand\nt2\n\nt9  # not a task\n")
    chosen, info = slices.select(specs("t1", "t2", "t3"), tasks_from=ids)
    assert [t.id for t in chosen] == ["t2"] and info.missing == ["t9"]


def test_the_cli_runs_a_slice_and_writes_slice_json(tmp_path, capsys):
    dev = ROOT / "tasks" / "dev"
    hotel = load_task(HOTEL).id
    proactive = [t.id for t in load_tasks(dev / "proactive")]
    source = saved(tmp_path / "base", {hotel: [False], **{i: [True] for i in proactive}})
    out = tmp_path / "slice"
    args = [str(HOTEL), str(dev / "proactive"), "--agent", "none", "--k", "1", "--out", str(out)]
    assert main([*args, "--only-failed-in", str(source), "--controls", "1", "--seed", "3"]) == 0
    printed = capsys.readouterr().out
    info = json.loads((out / slices.SLICE_FILE).read_text())
    assert info["failed"] == [hotel] and len(info["controls"]) == 1 and info["seed"] == 3
    assert "Slice: 2 tasks" in printed and hotel in printed
    report = json.loads((out / "report.json").read_text())
    assert report["tasks"] == 2


# --- Paired compare ------------------------------------------------------------------------

T0 = datetime.fromisoformat("2026-12-01T09:00:00-08:00")


def rec(task_id, repeat, passed, steps=1, usage=None, failing=()):
    checks = [CheckResult(check=c, passed=False, detail="") for c in failing]
    return EpisodeRecord(
        task_id=task_id,
        repeat=repeat,
        mode=None,
        passed=passed,
        checks=checks,
        start=T0,
        end=T0 + timedelta(days=1),
        issues=[],
        runs=1,
        steps=steps,
        usage=usage or {},
        events=[],
    )


def side(name, records, cost=None):
    by_key = {(r.task_id, r.repeat): r for r in records}
    return cmp.Side(Path(name), name, {}, by_key, {k: cost for k in by_key})


@pytest.mark.parametrize(
    "b, c, p",
    [(0, 0, 1.0), (1, 6, 0.125), (0, 5, 0.0625), (2, 2, 1.0), (1, 2, 1.0), (0, 10, 2 / 1024)],
)
def test_exact_mcnemar(b, c, p):
    assert cmp.mcnemar_exact(b, c) == pytest.approx(p)
    assert cmp.mcnemar_exact(c, b) == pytest.approx(p)


def test_compare_on_a_hand_computed_example():
    base = side(
        "base",
        [rec("t1", 0, True), rec("t1", 1, False), rec("t1", 2, False)]
        + [rec("t2", 0, True), rec("t2", 1, True), rec("t3", 0, True)],
        cost=0.01,
    )
    cand = side(
        "cand",
        [rec("t1", i, True, steps=3) for i in range(3)]
        + [rec("t2", 0, True, steps=3), rec("t2", 1, False, steps=3, failing=["bought it"])],
        cost=0.02,
    )
    c = cmp.compare(base, cand)
    assert (c.pairs, c.tasks, c.unpaired_baseline, c.unpaired_candidate) == (5, 2, 1, 0)
    assert c.baseline_pass_rate == pytest.approx(0.6) and c.candidate_pass_rate == pytest.approx(
        0.8
    )
    assert c.difference == pytest.approx(0.2)
    assert (c.improved_episodes, c.regressed_episodes, c.both_passed, c.both_failed) == (2, 1, 2, 0)
    assert c.mcnemar_p == pytest.approx(1.0)
    assert (c.improved_tasks, c.regressed_tasks, c.same_tasks) == (1, 1, 0)
    regressed = next(f for f in c.flips if f.status == "regressed")
    assert regressed.task_id == "t2" and regressed.failing_checks == {"bought it": 1}
    lo, hi = c.difference_ci
    assert -0.5 <= lo <= c.difference <= hi <= 2 / 3 + 1e-9  # extremes: all t2, or all t1
    assert c.cost_delta_per_episode == pytest.approx(0.01)
    assert c.steps_delta == pytest.approx(2.0)
    text = cmp.render(c)
    assert "- t2: 2 -> 1 passes. Failing checks: bought it (1 of 2)." in text
    assert "McNemar p = 1" in text


def test_compare_bootstrap_is_degenerate_when_every_task_moves_alike():
    base = side("b", [rec(t, 0, False) for t in ("a", "b", "c")])
    cand = side("c", [rec(t, 0, True) for t in ("a", "b", "c")])
    c = cmp.compare(base, cand)
    assert c.difference_ci == (1.0, 1.0) and c.mcnemar_p == pytest.approx(0.25)
    assert c.cost_delta_per_episode is None  # unknown prices give no cost, not zero


def test_compare_counts_failure_categories_when_the_module_exists(monkeypatch):
    base = side("b", [rec("a", 0, False, failing=["x"]), rec("b", 0, False)])
    cand = side("c", [rec("a", 0, True), rec("b", 0, False)])
    # The real module may already be imported (and set on the package) by other tests.
    monkeypatch.delattr(steward.eval, "failures", raising=False)
    monkeypatch.setitem(sys.modules, "steward.eval.failures", None)  # import fails
    assert cmp.compare(base, cand).failure_categories is None
    fake = ModuleType("steward.eval.failures")
    fake.classify = lambda r: "wrong item" if r.checks else ["stopped early"]
    monkeypatch.setitem(sys.modules, "steward.eval.failures", fake)
    c = cmp.compare(base, cand)
    assert c.failure_categories == {
        "stopped early": {"baseline": 1, "candidate": 1},
        "wrong item": {"baseline": 1, "candidate": 0},
    }
    assert "| wrong item | 1 | 0 | -1 |" in cmp.render(c)


def write_saved(folder, records, config):
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps(config))
    for r in records:
        path = folder / r.task_id / f"r{r.repeat}.episode.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(r.model_dump_json())
    return folder


def test_the_compare_cli_writes_markdown_and_json(tmp_path, capsys):
    prices = {"input": 1.0, "output": 2.0}
    usage = {"input_tokens": 1_000_000, "output_tokens": 0}
    base = write_saved(
        tmp_path / "base",
        [rec("t1", 0, False, usage=usage), rec("t2", 0, True, usage=usage)],
        {"agent": "llm", "model": "m", "prices": prices},
    )
    variant = {"name": "v", "sha256": "0" * 64}
    cand = write_saved(
        tmp_path / "cand",
        [rec("t1", 0, True, usage=usage), rec("t2", 0, True, usage=usage)],
        {"agent": "llm", "model": "m", "prices": prices, "variant": variant},
    )
    out = tmp_path / "cmp" / "compare.md"
    assert cmp.main([str(base), str(cand), "--out", str(out)]) == 0
    data = json.loads(out.with_suffix(".json").read_text())
    assert data["pairs"] == 2 and data["improved_episodes"] == 1
    assert data["config_differences"] == ["variant"]
    assert data["baseline_cost_per_episode"] == pytest.approx(1.0)
    assert "m (variant v) vs m: 100% vs 50%" in capsys.readouterr().out
    with pytest.raises(SystemExit):  # --tasks keeps only the hotel task, which neither ran
        cmp.main([str(base), str(cand), "--tasks", str(HOTEL), "--out", str(out)])
