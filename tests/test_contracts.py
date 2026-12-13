"""CONT-01..04: mcpqa's contract checks pass on energy_mcp, and each contract broken copy fails exactly its checks.

The same comparison as `tests/test_conformance.py`, for the `mcpqa.contracts` suite: per check
and revision, a broken copy fails its own checks with its own reason, and nothing else changes.
check_meter's steps take no time here, so fuzzing it costs no more than the other tools.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from energy_mcp.variants import VARIANTS
from servers import McpqaReport, authenticated_http_server, run_mcpqa

ENERGY = [sys.executable, "-m", "energy_mcp", "--check-step-seconds", "0"]
BARE = [sys.executable, str(Path(__file__).with_name("bare_stdio_server.py"))]
CONTRACTS = {name: v for name, v in VARIANTS.items() if v.suite == "contracts"}
CATCHABLE = frozenset().union(*(v.expected_failures for v in CONTRACTS.values()))
EXAMPLES = ("--contract-examples", "25")


def run(workdir: Path, argv: list[str], *extra: str) -> McpqaReport:
    return run_mcpqa(workdir, "stdio:" + json.dumps(argv), *EXAMPLES, *extra, suite="contracts")


@pytest.fixture(scope="module")
def clean(tmp_path_factory: pytest.TempPathFactory) -> McpqaReport:
    return run(tmp_path_factory.mktemp("clean"), ENERGY)


@pytest.mark.req("CONT-04")
def test_clean_server_passes_over_stdio(clean: McpqaReport) -> None:
    assert clean.failed == set(), clean.output[-3000:]
    assert clean.skipped == {}
    assert clean.passed == CATCHABLE, "a contract check without a broken copy, or one that didn't run"
    assert {revision for _, revision in clean.outcomes} == {"2025-11-25", "2026-07-28"}


@pytest.mark.req("CONT-04")
def test_clean_server_passes_over_http(tmp_path: Path) -> None:
    log = tmp_path / "server.log"
    with authenticated_http_server(tmp_path, "--rate-limit", "10000", "--check-step-seconds", "0", log=log) as (url, token):
        report = run_mcpqa(tmp_path / "run", url, "--token-env", "MCPQA_TOKEN", *EXAMPLES,
                           env={"MCPQA_TOKEN": token}, suite="contracts")
    server_log = log.read_text(encoding="utf-8", errors="replace")
    assert report.failed == set(), report.output[-3000:] + "\n--- server log ---\n" + server_log[-4000:]
    assert report.passed == CATCHABLE and report.skipped == {}


@pytest.mark.req("CONT-04")
@pytest.mark.parametrize("name", sorted(CONTRACTS))
def test_contract_checks_catch_their_broken_copies(clean: McpqaReport, tmp_path: Path, name: str) -> None:
    variant = CONTRACTS[name]
    report = run(tmp_path, [*ENERGY, "--variant", name])
    expected = {key for key in clean.runs("passed") if key[0] in variant.expected_failures}
    assert report.runs("failed") == expected, report.output[-3000:]
    for key in expected:
        assert variant.expected_message in report.messages[key], (key, report.messages[key][-1500:])
    assert report.runs("skipped") == set()


@pytest.mark.req("CONT-03")
def test_bare_sdk_server_accepts_what_its_schema_forbids(tmp_path: Path) -> None:
    """F-02, found from outside: the bare SDK coerces "7" and true to integers. Its tool has no
    readOnlyHint, so the run needs --allow-writes (the tool only returns its argument)."""
    report = run(tmp_path, BARE, "--allow-writes")
    assert report.failed == {"test_invalid_inputs_are_refused"}, report.output[-3000:]
    for revision in ("2025-11-25", "2026-07-28"):
        message = report.messages[("test_invalid_inputs_are_refused", revision)]
        assert 'count accepted n = "7"' in message and "count accepted n = true" in message, message[-1500:]
    assert report.passed == {"test_published_schemas_are_valid", "test_valid_inputs_get_valid_results"}


@pytest.mark.req("CONT-04")
def test_every_broken_copy_belongs_to_a_tested_suite() -> None:
    assert {v.suite for v in VARIANTS.values()} == {"conformance", "contracts", "scan"}
    assert all(v.transport == "stdio" and v.expected_message for v in CONTRACTS.values())
    assert {v.requirement for v in CONTRACTS.values()} == {"CONT-01", "CONT-02", "CONT-03"}
