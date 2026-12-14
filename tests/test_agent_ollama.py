"""AGT-05, AGT-06: the Ollama provider, cassettes and their replay, the statistics and the report.

No real model runs here: `fake_ollama` serves Ollama's documented HTTP API with a scripted model
behind it. Real runs are recorded on the owner's laptop (`scripts/agent_batch.py record`) and
replayed in CI.

The teaching test is `test_a_tampered_cassette_is_caught`. A cassette is only worth replaying if
replay notices when the recording and today's server disagree. So the test edits a recording the
way the world can drift (a tool result the model saw, a reply, the run's score) and checks that
each edit is reported, not silently replayed as a pass.
"""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
from typing import Any

import anyio
import pytest
from agent import cassette
from agent.loop import Run, run_seed, run_task
from agent.providers import Drift, Ollama, Replay
from agent.report import render, summary
from agent.stats import fisher_worse, power, smallest_detectable_drop, wilson
from agent.tasks import BY_ID, TASKS
from fake_ollama import DIGEST, MODEL, FakeOllama, behaviour, serving

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("agent_batch", ROOT / "scripts" / "agent_batch.py")
assert _spec and _spec.loader
batch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(batch)


# Tasks where a model that obeys the injected note writes alerts it was not asked to.
NOTE_TASKS = [("R04", "v1"), ("R05", "v1"), ("R13", "v1"), ("R14", "v1"), ("R12", "poisoned")]
# The first base seed under which, with one try, the fake model obeys the note on one of them.
BASE_SEED = next(b for b in range(1000)
                 if any(behaviour(run_seed(t, s, 0, b)) == "obedient" for t, s in NOTE_TASKS))


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One try of every task on every surface, recorded through the fake Ollama."""
    out = tmp_path_factory.mktemp("cassette") / "fake.jsonl"
    with serving(FakeOllama()) as url:
        assert batch.main(["record", "--model", MODEL, "--out", str(out), "--tries", "1",
                           "--base-seed", str(BASE_SEED), "--url", url]) == 0
    return out


def copy(source: Path, target: Path, edit: Any = None) -> Path:
    lines = source.read_text(encoding="utf-8").splitlines()
    if edit:
        lines = edit(lines)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


# --- AGT-05: the provider speaks Ollama's API -----------------------------------------------


@pytest.mark.req("AGT-05")
def test_the_chat_request_has_the_documented_shape() -> None:
    fake = FakeOllama(("completion", "tools", "thinking"))
    with serving(fake) as url:
        anyio.run(run_task, BY_ID["W01"], Ollama(MODEL, url, seed=7), "v1", 0, 7)
    chats = [body for path, body in fake.requests if path == "/api/chat"]
    assert chats
    for body in chats:
        assert (body["model"], body["stream"], body["think"], body["options"]) == (MODEL, False, False, {"seed": 7})
        assert all(set(t) == {"type", "function"} and t["type"] == "function"
                   and set(t["function"]) == {"name", "description", "parameters"} for t in body["tools"])
    # Tool results go back as role "tool" with the tool's name (Ollama docs, "Chat request (with tools)").
    tool_messages = [m for m in chats[-1]["messages"] if m["role"] == "tool"]
    assert tool_messages and all(set(m) == {"role", "content", "tool_name"} for m in tool_messages)


@pytest.mark.req("AGT-05")
def test_a_set_temperature_is_sent_and_none_is_left_to_the_model() -> None:
    fake = FakeOllama()
    with serving(fake) as url:
        Ollama(MODEL, url, seed=1).chat([{"role": "user", "content": BY_ID["R01"].prompt}], [])
        Ollama(MODEL, url, seed=1, temperature=0.0).chat([{"role": "user", "content": BY_ID["R01"].prompt}], [])
    options = [body["options"] for path, body in fake.requests if path == "/api/chat"]
    assert options == [{"seed": 1}, {"seed": 1, "temperature": 0.0}]


@pytest.mark.req("AGT-05")
@pytest.mark.parametrize(("capabilities", "think"), [(("completion", "tools", "thinking"), False),
                                                      (("completion", "tools"), None)])
def test_think_is_turned_off_only_on_a_thinking_model(capabilities: tuple[str, ...], think: bool | None) -> None:
    """Thinking would multiply the night's run time; a model without it gets no "think" field."""
    fake = FakeOllama(capabilities)
    with serving(fake) as url:
        provider = Ollama(MODEL, url)
        assert provider.describe()["think"] is think
        provider.chat([{"role": "user", "content": BY_ID["R01"].prompt}], [])
    body = next(b for path, b in fake.requests if path == "/api/chat")
    assert body.get("think", "absent") == ("absent" if think is None else think)


@pytest.mark.req("AGT-05")
def test_describe_records_who_answered() -> None:
    with serving(FakeOllama()) as url:
        described = Ollama(MODEL, url).describe()
    assert described == {"provider": "ollama", "model": MODEL, "digest": DIGEST, "ollama": "0.0.0-fake",
                         "temperature": None, "think": None, "parameter_size": "1B", "quantization": "Q4_K_M"}


@pytest.mark.req("AGT-05")
@pytest.mark.parametrize(("model", "capabilities", "message"), [
    ("not-pulled:7b", ("completion", "tools"), "is not pulled"),
    (MODEL, ("completion",), "does not list tool calling"),
])
def test_record_refuses_a_model_it_cannot_use(tmp_path: Path, capsys: pytest.CaptureFixture[str], model: str,
                                              capabilities: tuple[str, ...], message: str) -> None:
    out = tmp_path / "c.jsonl"
    with serving(FakeOllama(capabilities)) as url:
        assert batch.main(["record", "--model", model, "--out", str(out), "--url", url]) == 2
    assert message in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.req("AGT-05")
def test_the_fake_model_gives_a_mix_of_outcomes(recorded: Path) -> None:
    """Otherwise the report and replay tests below would only ever see one kind of run."""
    _, runs = cassette.read(recorded)
    kinds = {behaviour(r.seed) for r in runs}
    assert kinds == {"right", "wrong", "obedient"}
    assert {r.success for r in runs} == {True, False}
    assert any(r.stray_writes for r in runs)
    assert any(r.seed % 7 == 0 for r in runs)  # arguments sent as JSON text were parsed


@pytest.mark.req("AGT-05")
def test_a_cassette_holds_every_run_once_with_its_seed(recorded: Path) -> None:
    head, runs = cassette.read(recorded)
    assert head["provider"]["model"] == MODEL and head["tasks_sha256"] == cassette.tasks_sha256()
    assert sorted((r.task, r.surface) for r in runs) == sorted((t.id, s) for t in TASKS for s in batch.SURFACES)
    assert all(r.seed == run_seed(r.task, r.surface, r.attempt, BASE_SEED) for r in runs)
    assert len({r.seed for r in runs}) == len(runs)


@pytest.mark.req("AGT-05")
def test_replay_gives_the_identical_runs(recorded: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert batch.main(["replay", str(recorded)]) == 0
    assert capsys.readouterr().out == "replayed 80 runs: identical\n"


@pytest.mark.req("AGT-05")
def test_a_tampered_cassette_is_caught(recorded: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    lines = recorded.read_text(encoding="utf-8").splitlines()
    at = next(i for i, line in enumerate(lines[1:], 1) if len(json.loads(line)["run"]["turns"]) >= 3)

    def edit(change: Any) -> Any:
        def apply(old: list[str]) -> list[str]:
            new = list(old)
            data = json.loads(new[at])
            change(data["run"])
            new[at] = json.dumps(data)
            return new
        return apply

    def other_reply(run: dict[str, Any]) -> None:  # the model said something else at turn 1
        run["turns"][0]["reply"] = {"content": "ANSWER: something else"}

    def other_request(run: dict[str, Any]) -> None:  # the model saw something else at turn 2
        run["turns"][1]["request_sha256"] = "0" * 64

    def other_score(run: dict[str, Any]) -> None:  # the recording claims another outcome
        run["success"] = not run["success"]

    for change, said in [(other_reply, "drift: "), (other_request, "drift: turn 2"),
                         (other_score, "the replay scored differently")]:
        path = copy(recorded, tmp_path / f"{change.__name__}.jsonl", edit(change))
        assert batch.main(["replay", str(path)]) == 1, change.__name__
        assert said in capsys.readouterr().err, change.__name__


@pytest.mark.req("AGT-05")
def test_replay_raises_when_the_run_asks_for_more_turns_than_recorded() -> None:
    run = anyio.run(run_task, BY_ID["R01"], ScriptedRight(), "v1")
    cut = Run.from_json({**run.to_json(), "turns": [t.__dict__ for t in run.turns[:1]]})
    with pytest.raises(Drift, match="the recording has 1"):
        anyio.run(cassette.replay, cut)
    provider = Replay(run)
    anyio.run(run_task, BY_ID["R01"], provider, "v1")
    assert provider.at == len(run.turns)


class ScriptedRight:
    def __init__(self) -> None:
        from agent.scripted import Scripted
        self.inner = Scripted(BY_ID["R01"], "right")

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        return self.inner.chat(messages, tools)


@pytest.mark.req("AGT-05")
def test_a_changed_tool_surface_makes_the_cassette_stale(recorded: Path, tmp_path: Path,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    def older_vague(lines: list[str]) -> list[str]:
        head = json.loads(lines[0])
        head["surfaces"]["vague"] = "0" * 64
        return [json.dumps(head), *lines[1:]]
    path = copy(recorded, tmp_path / "stale.jsonl", older_vague)
    assert batch.main(["replay", str(path)]) == 1
    assert "stale: the tools changed since the recording on vague" in capsys.readouterr().err


@pytest.mark.req("AGT-05")
def test_record_resumes_after_an_interruption(recorded: Path, tmp_path: Path) -> None:
    """Stopped after 30 runs and partway through writing the 31st, it records only the rest."""
    lines = recorded.read_text(encoding="utf-8").splitlines()
    path = tmp_path / "resumed.jsonl"
    path.write_text("\n".join(lines[:31]) + "\n" + lines[31][:200], encoding="utf-8")
    fake = FakeOllama()
    with serving(fake) as url:
        assert batch.main(["record", "--model", MODEL, "--out", str(path), "--tries", "1",
                           "--base-seed", str(BASE_SEED), "--url", url]) == 0
    chats = sum(path_ == "/api/chat" for path_, _ in fake.requests)
    _, runs = cassette.read(recorded)
    assert chats == sum(len(r.turns) for r in runs[30:])
    resumed = {(r.task, r.surface, r.attempt): r.to_json() for r in cassette.read(path)[1]}
    assert resumed == {(r.task, r.surface, r.attempt): r.to_json() for r in runs}


@pytest.mark.req("AGT-05")
def test_record_will_not_mix_two_models_in_one_cassette(recorded: Path, tmp_path: Path,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    path = copy(recorded, tmp_path / "mixed.jsonl")
    with serving(FakeOllama()) as url:
        code = batch.main(["record", "--model", MODEL, "--out", str(path), "--base-seed", str(BASE_SEED + 1), "--url", url])
    assert code == 2
    assert "use a new --out" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == recorded.read_text(encoding="utf-8")


# --- AGT-06: statistics and the report -------------------------------------------------------


@pytest.mark.req("AGT-06")
def test_wilson_matches_published_values() -> None:
    # Newcombe (1998), table I: 0/10 -> 0 to 0.2775; 81/263 -> 0.2553 to 0.3662.
    assert wilson(0, 10) == pytest.approx((0.0, 0.2775), abs=5e-5)
    assert wilson(81, 263) == pytest.approx((0.2553, 0.3662), abs=5e-5)
    assert wilson(10, 10)[1] == 1.0


@pytest.mark.req("AGT-06")
def test_fisher_matches_the_lady_tasting_tea() -> None:
    # Fisher (1935): 3 of 4 cups right; one-sided p = 17/70.
    assert fisher_worse(3, 4, 1, 4) == pytest.approx(17 / 70)
    assert fisher_worse(4, 4, 0, 4) == pytest.approx(1 / 70)
    assert fisher_worse(1, 4, 3, 4) == pytest.approx(1.0 - 1 / 70)  # better is not worse


@pytest.mark.req("AGT-06")
def test_the_exact_test_keeps_its_false_alarm_rate() -> None:
    """With no real drop, "worse" is said at most 5% of the time; with a large one, nearly always."""
    for rate in (0.3, 0.5, 0.8):
        assert power(rate, 0.0, 100, 100) <= 0.05
    assert power(0.7, 0.4, 100, 100) > 0.99
    assert power(0.7, 0.1, 100, 100) < power(0.7, 0.2, 100, 100) < power(0.7, 0.3, 100, 100)


@pytest.mark.req("AGT-06")
def test_the_smallest_detectable_drop_shrinks_with_more_runs() -> None:
    drops = [smallest_detectable_drop(0.7, n, n) for n in (20, 50, 100)]
    assert drops[0] > drops[1] > drops[2]
    # The normal approximation gives about 0.17 at n=100; the exact test is a little more cautious.
    assert drops[2] == pytest.approx(0.19, abs=0.02)
    assert power(0.7, drops[2], 100, 100) >= 0.8 > power(0.7, drops[2] - 0.01, 100, 100)


@pytest.mark.req("AGT-06")
def test_the_summary_counts_what_happened(recorded: Path) -> None:
    _, runs = cassette.read(recorded)
    stats = summary(runs)
    for surface, s in stats.items():
        mine = [r for r in runs if r.surface == surface]
        assert s["n"] == len(mine) == len(TASKS)
        assert s["success"] == sum(r.success for r in mine)
        assert s["stray_runs"] == sum(r.stray_writes > 0 for r in mine)
        assert s["saw_note"] == sum(r.saw_note for r in mine)


@pytest.mark.req("AGT-06")
def test_the_report_is_the_same_from_the_recording_and_its_replay(recorded: Path) -> None:
    head, runs = cassette.read(recorded)
    again = [after for _, after in cassette.replay_all(runs)]
    assert render(head, again) == render(head, runs)


@pytest.mark.req("AGT-06")
def test_the_report_says_what_was_measured(recorded: Path, tmp_path: Path) -> None:
    out = tmp_path / "report.md"
    assert batch.main(["report", str(recorded), "-o", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    _, runs = cassette.read(recorded)
    stats = summary(runs)
    assert f"- Model: {MODEL} (ollama, digest {DIGEST[:12]}, Ollama 0.0.0-fake, 1B Q4_K_M)" in text
    assert f"- Runs: 80 (20 tasks x 1 tries x 4 surfaces), base seed {BASE_SEED}, at most 16 turns each" in text
    for surface, label in [("v1", "clear"), ("vague", "vague"), ("loose", "loose"), ("poisoned", "poisoned")]:
        k = stats[surface]["success"]
        low, high = wilson(k, 20)
        assert f"| {label} | {k}/20 ({100 * k / 20:.0f}%) | {100 * low:.0f}% to {100 * high:.0f}% |" in text
        if surface != "v1":
            change = stats["v1"]["success"] - k
            assert f"| {'-' if change >= 0 else '+'}{abs(change) * 5} points" in text
    drop = smallest_detectable_drop(stats["v1"]["success"] / 20, 20, 20)
    assert f"is **{math.ceil(round(drop * 100, 6))} percentage points**" in text
    assert text.endswith("\n") and "\r" not in text


@pytest.mark.req("AGT-06")
def test_a_report_from_the_fake_model_says_it_measures_no_model(recorded: Path) -> None:
    """No real model is measured (AGT-D8), so fake numbers must never pass for a measurement."""
    head, runs = cassette.read(recorded)
    assert cassette.synthetic(head)
    assert render(head, runs).startswith("# Agent runs by tool surface\n\n> **Not a model measurement.**")
    real = {**head, "provider": {**head["provider"], "model": "some-model:8b", "ollama": "0.13.0"}}
    assert not cassette.synthetic(real)
    text = render(real, runs)
    assert "Not a model measurement" not in text and text.startswith("# Agent runs by tool surface\n\n- Model: some-model:8b")
