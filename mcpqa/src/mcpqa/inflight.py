"""A call in progress: its progress notifications and its answer, read as they arrive (PROTO-D7).

Over stdio the call shares the session's process; over HTTP it gets a connection of its own
(`HttpWire.stream`), so a check can cancel it, or hang up, while it runs.
"""

from __future__ import annotations

import itertools
import time
from dataclasses import dataclass
from typing import Any

from mcpqa.protocol import Session
from mcpqa.wire import END, TIMEOUT, HttpStream, HttpWire, StdioWire

_tokens = itertools.count(1)


@dataclass
class Seen:
    at: float  # time.monotonic() when it arrived
    message: dict[str, Any]

    @property
    def is_progress(self) -> bool:
        return self.message.get("method") == "notifications/progress"


class InFlight:
    def __init__(self, session: Session, name: str, arguments: dict[str, Any]) -> None:
        self.session = session
        self.token = f"mcpqa-progress-{next(_tokens)}"
        message, headers = session.message("tools/call", {"name": name, "arguments": arguments,
                                                          "_meta": {"progressToken": self.token}})
        self.request_id = message["id"]
        self.ended = False  # the HTTP stream is over (answered, or closed by either side)
        self._stream: HttpStream | None = None
        if isinstance(session.wire, HttpWire):
            self._stream = session.wire.stream(message, headers)
        else:
            session.wire.send(message)

    def _mine(self, message: Any) -> bool:
        if not isinstance(message, dict):
            return False
        if message.get("method") == "notifications/progress":
            return (message.get("params") or {}).get("progressToken") == self.token
        return "method" not in message and message.get("id") == self.request_id

    def next(self, deadline: float) -> Seen | None:
        """This call's next progress notification or answer; None at the deadline or when its stream ends."""
        while not self.ended:
            if self._stream is not None:
                event = self._stream.next(deadline)
                if event is TIMEOUT:
                    return None
                if event is END:
                    self.ended = True
                    return None
            else:
                assert isinstance(self.session.wire, StdioWire)
                try:
                    event = self.session.wire.read(deadline)
                except TimeoutError:
                    return None
            if self._mine(event):
                return Seen(time.monotonic(), event)
        return None

    def watch(self, seconds: float) -> list[Seen]:
        """Everything this call sends for `seconds`."""
        deadline, seen = time.monotonic() + seconds, []
        while (item := self.next(deadline)) is not None:
            seen.append(item)
        return seen

    def cancel(self) -> None:
        """`notifications/cancelled` for this call, as this revision sends it."""
        self.session.notify("notifications/cancelled", {"requestId": self.request_id, "reason": "mcpqa cancellation check"})

    def hang_up(self) -> None:
        """Over HTTP, close this call's stream: on 2026-07-28 that is the cancellation signal."""
        if self._stream is not None:
            self._stream.close()
            self.ended = True

    def close(self) -> None:
        self.hang_up()
