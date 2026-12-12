"""PROTO-11: energy_mcp stops a cancelled check_meter on every transport and revision, and never
answers a cancelled call; F-18: the bare SDK does answer one over HTTP on 2025-11-25.

"Stopped" is read from the server's own log (`check_meter MTR-0001 cancelled after step N`),
which an outside checker can't see: over HTTP on 2026-07-28 that is the only evidence.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from mcpqa.inflight import InFlight
from mcpqa.protocol import LEGACY, MODERN, REVISIONS, Session
from mcpqa.wire import HttpWire, StdioWire
from servers import authenticated_http_server, bare_http_server

pytestmark = pytest.mark.req("PROTO-11")

STEP = ("--check-step-seconds", "0.2")
CHECK = ("check_meter", {"meter_id": "MTR-0001"})
CANCELLED = "check_meter MTR-0001 cancelled after step "


def started(session: Session, name: str, arguments: dict) -> InFlight:
    """The call, once it has reported progress twice."""
    flight = InFlight(session, name, arguments)
    deadline = time.monotonic() + 10
    progress = [flight.next(deadline), flight.next(deadline)]
    assert all(seen is not None and seen.is_progress for seen in progress), progress
    return flight


def answers(flight: InFlight, seconds: float) -> list[dict]:
    return [seen.message for seen in flight.watch(seconds) if not seen.is_progress]


def test_f18_bare_sdk_answers_a_cancelled_call_over_legacy_http(tmp_path: Path) -> None:
    """Characterization pin: mcp 2.3.0 answers -32800 on the cancelled call's stream (the spec: SHOULD NOT)."""
    with bare_http_server(Path(__file__).with_name("bare_http_server.py"), tmp_path / "bare.log") as url:
        with HttpWire(url, timeout=10) as wire:
            session = Session(wire, LEGACY)
            session.open()
            flight = started(session, "slow", {})
            flight.cancel()
            seen = answers(flight, 3)
            flight.close()
    assert [m.get("error", {}).get("code") for m in seen] == [-32800], seen


@pytest.mark.parametrize("rev", REVISIONS)
def test_cancelled_check_meter_stops_over_stdio(tmp_path: Path, rev: str) -> None:
    log = tmp_path / "stderr.log"
    with open(log, "w", encoding="utf-8") as stderr, \
            StdioWire([sys.executable, "-m", "energy_mcp", *STEP], timeout=10, stderr=stderr) as wire:
        session = Session(wire, rev)
        session.open()
        flight = started(session, *CHECK)
        flight.cancel()
        assert answers(flight, 1.0) == []
    assert CANCELLED in log.read_text(encoding="utf-8")


@pytest.mark.parametrize("rev", REVISIONS)
def test_cancelled_check_meter_stops_over_http(tmp_path: Path, rev: str) -> None:
    """2025-11-25: notifications/cancelled, and no -32800 (the edge drops it, PROTO-D8);
    2026-07-28: closing the call's stream is the cancellation."""
    log = tmp_path / "stderr.log"
    with authenticated_http_server(tmp_path, "--rate-limit", "10000", *STEP, log=log) as (url, token):
        with HttpWire(url, token=token, timeout=10) as wire:
            session = Session(wire, rev)
            session.open()
            flight = started(session, *CHECK)
            if rev == MODERN:
                flight.hang_up()
                time.sleep(1.0)  # the server sees the disconnect and cancels; nothing to read any more
            else:
                flight.cancel()
                assert answers(flight, 1.5) == []
                assert flight.ended, "the cancelled call's stream should end"
            flight.close()
            assert "result" in (session.request(session.ping_method()).message or {})
    assert CANCELLED in log.read_text(encoding="utf-8")


def test_a_call_that_is_not_cancelled_finishes(tmp_path: Path) -> None:
    log = tmp_path / "stderr.log"
    with open(log, "w", encoding="utf-8") as stderr, \
            StdioWire([sys.executable, "-m", "energy_mcp", *STEP], timeout=10, stderr=stderr) as wire:
        session = Session(wire, MODERN)
        session.open()
        flight = InFlight(session, *CHECK)
        seen = flight.watch(4)
    progress = [s.message["params"]["progress"] for s in seen if s.is_progress]
    final = [s.message for s in seen if not s.is_progress]
    assert progress == list(range(1, 11))
    assert len(final) == 1 and final[0]["result"]["structuredContent"]["steps"] == 10
    assert CANCELLED not in log.read_text(encoding="utf-8")
