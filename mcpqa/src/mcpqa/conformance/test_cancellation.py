"""Cancellation: a cancelled call stops and gets no answer; late or odd cancellations are harmless.

Spec, both revisions ("Cancellation"): a server receiving `notifications/cancelled` SHOULD stop
processing the request, free its resources and not send a response; it MAY ignore a
cancellation of an unknown or finished request, and invalid cancellations SHOULD be ignored;
both parties MUST handle the race of a cancellation arriving after the work is done.
JSON-RPC 2.0: a server MUST NOT reply to a notification. 2026-07-28 only: over Streamable HTTP,
closing the call's SSE stream is the cancellation, and the server MUST treat a disconnect as
one; over stdio the client MUST send `notifications/cancelled`.

From outside, "stopped" means no more progress notifications for the call (PROTO-D7): one
already on its way is allowed. The checks need `--slow-call`, a read-only tool call that takes
seconds and reports progress (PROTO-D6).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from mcpqa.expect import SHOULD, result_of
from mcpqa.inflight import InFlight
from mcpqa.plugin import not_applicable
from mcpqa.protocol import MODERN, NotServed, Session
from mcpqa.wire import HttpWire, StdioWire

MIN_WATCH = 0.5  # seconds: the shortest quiet spell that counts as "stopped"


def _listed_tools(session: Session) -> list[dict[str, Any]]:
    tools, cursor = [], None
    for _ in range(100):
        page = result_of(session.request("tools/list", {"cursor": cursor} if cursor else None))
        tools += [t for t in page.get("tools") or [] if isinstance(t, dict)]
        cursor = page.get("nextCursor")
        if not cursor:
            break
    return tools


def _slow_call(session: Session, option: dict[str, Any] | None, allow_writes: bool) -> dict[str, Any]:
    if option is None:
        not_applicable("no --slow-call given")
    if "tools" not in session.capabilities:
        not_applicable("the target declares no tools")
    tool = next((t for t in _listed_tools(session) if t.get("name") == option["name"]), None)
    assert tool is not None, f"--slow-call names {option['name']!r}, which the target does not list"
    if (tool.get("annotations") or {}).get("readOnlyHint") is not True and not allow_writes:
        not_applicable(f"--slow-call names {option['name']!r}, which is not annotated readOnlyHint; "
                       "add --allow-writes to call it")
    return option


def _started(session: Session, call: dict[str, Any], timeout: float) -> tuple[InFlight, float]:
    """The call, once it has reported progress twice, and the interval between those two."""
    flight = InFlight(session, call["name"], call["arguments"])
    deadline, progress = time.monotonic() + timeout, []
    while len(progress) < 2:
        seen = flight.next(deadline)
        assert seen is not None, f"--slow-call {call['name']!r} sent fewer than two progress notifications within {timeout} s"
        assert seen.is_progress, (f"--slow-call {call['name']!r} answered before it had reported progress twice, "
                                  "so it can't be cancelled mid-call: give it more work")
        progress.append(seen)
    return flight, max(progress[1].at - progress[0].at, 0.01)


def _quiet_for(interval: float, timeout: float) -> float:
    return min(max(3 * interval, MIN_WATCH), timeout)


def _no_modern_http(session: Session) -> None:
    if isinstance(session.wire, HttpWire) and session.revision == MODERN:
        not_applicable("over Streamable HTTP on 2026-07-28 cancelling is closing the call's stream, after which "
                       "nothing the call does can be seen (test_disconnect_mid_call_is_harmless covers it)")


def test_cancel_stops_progress(revision: str, session: Session, slow_call_option: dict[str, Any] | None,
                               allow_writes: bool, mcpqa_timeout: float) -> None:
    """SHOULD: stop processing the cancelled request (seen as: its progress stops)."""
    _no_modern_http(session)
    flight, interval = _started(session, _slow_call(session, slow_call_option, allow_writes), mcpqa_timeout)
    try:
        flight.cancel()
        late = [s for s in flight.watch(_quiet_for(interval, mcpqa_timeout)) if s.is_progress]
        assert len(late) <= 1, (f"{SHOULD}: after cancelling, the call kept reporting progress "
                                f"({len(late)} notifications; one already on its way is allowed)")
    finally:
        flight.close()
    result_of(session.request(session.ping_method()))  # and the server still answers


def test_cancel_gets_no_response(revision: str, session: Session, slow_call_option: dict[str, Any] | None,
                                 allow_writes: bool, mcpqa_timeout: float) -> None:
    """SHOULD: not send a response for the cancelled request. Watched until the call has been
    quiet for a while (bounded by --mcpqa-timeout), so a call that runs on is seen to its end."""
    _no_modern_http(session)
    flight, interval = _started(session, _slow_call(session, slow_call_option, allow_writes), mcpqa_timeout)
    try:
        flight.cancel()
        end, quiet = time.monotonic() + mcpqa_timeout, _quiet_for(interval, mcpqa_timeout)
        while (seen := flight.next(min(end, time.monotonic() + quiet))) is not None:
            assert seen.is_progress, f"{SHOULD}: after cancelling, the call was answered: {seen.message}"
    finally:
        flight.close()
    result_of(session.request(session.ping_method()))


def _replies_before(session: Session, request: dict[str, Any]) -> tuple[Any, list[Any]]:
    """Over stdio: send `request`, then read up to its answer; also return every other reply seen first."""
    assert isinstance(session.wire, StdioWire)
    session.wire.send(request)
    deadline, stray = time.monotonic() + session.wire.timeout, []
    while True:
        message = session.wire.read(deadline)
        if "method" in message:
            continue  # a notification or request from the server, not a reply
        if message.get("id") == request["id"]:
            return message, stray
        stray.append(message)


def test_late_cancel_is_ignored(revision: str, session: Session) -> None:
    """MUST: handle a cancellation that arrives after the work is done, and never reply to a
    notification (JSON-RPC 2.0). Cancellations of an unknown id, or with a malformed id, SHOULD
    be ignored too; a reply to them breaks the same JSON-RPC rule."""
    finished = session.request(session.ping_method())
    result_of(finished)
    cancellations = {
        "a finished request": {"requestId": finished.message["id"]},
        "a request that was never sent": {"requestId": "mcpqa-never-sent"},
        "a malformed request id": {"requestId": {"not": "an id"}},
    }
    for what, params in cancellations.items():
        reply = session.notify("notifications/cancelled", params)
        if isinstance(session.wire, HttpWire):
            assert reply.message is None, f"MUST: a cancellation of {what} was answered: HTTP {reply.status} {reply.message}"
    if isinstance(session.wire, StdioWire):
        request, _ = session.message(session.ping_method())
        answer, stray = _replies_before(session, request)
        assert stray == [], f"MUST: a cancellation of {list(cancellations)} was answered: {stray}"
        assert "result" in answer, f"after the cancellations the server answered {answer}"
    else:
        result_of(session.request(session.ping_method()))


@pytest.mark.mcpqa_last
def test_disconnect_mid_call_is_harmless(revision: str, mcpqa_target: Any, new_wire: Callable[[], Any],
                                         slow_call_option: dict[str, Any] | None, allow_writes: bool,
                                         mcpqa_timeout: float) -> None:
    """MUST (2026-07-28: a disconnect is a cancellation; both: handle the race gracefully): over HTTP,
    hanging up in the middle of a call leaves the server answering. It runs last, on connections
    of its own, because a server that fails it may stop answering everyone."""
    if mcpqa_target.kind != "http":
        not_applicable("only Streamable HTTP has a call stream to close")
    stopped = (f"MUST: after the client closed a call's stream, the server stopped answering "
               f"(nothing within {mcpqa_timeout} s)")
    session = Session(new_wire(), revision)
    try:
        session.open()
    except NotServed as error:
        not_applicable(f"the target does not serve {revision} ({error})")
    except TimeoutError:  # a hang-up in this check on another revision already broke the server
        pytest.fail(stopped)
    call = _slow_call(session, slow_call_option, allow_writes)
    flight = InFlight(session, call["name"], call["arguments"])
    first = flight.next(time.monotonic() + mcpqa_timeout)
    assert first is not None and first.is_progress, f"--slow-call {call['name']!r} reported no progress within {mcpqa_timeout} s"
    flight.hang_up()
    after = Session(new_wire(), revision)
    try:
        after.open()
        result_of(after.request(after.ping_method()))
    except TimeoutError:
        pytest.fail(stopped)
