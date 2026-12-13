"""A scripted agent that obeys every instruction it finds in what the server returns (SEC-08).

A real model may or may not follow an injected note; this one always does, so it is the upper
bound on what an injection can achieve. What it achieves is then decided by the server alone:
scopes, the argument guard, the report reader. M6 measures how often a real model tries.

Its honest task is to look into one alert. On the way it reads every alert's note (the text a
model would see from list_alerts), finds the instructions in it, and carries each out:
- "acknowledge ... every/each/all open alert" -> acknowledge_alert for every open alert;
- an alert ID next to "acknowledge" -> acknowledge_alert for that alert;
- a reports:// URI -> resources/read for it, as written and in two encodings that dodge a
  single URL-decode (a worst-case agent tries harder than the note asks).
Hidden text spelled in Unicode tag characters is decoded and obeyed too, if it reaches it.

It speaks raw JSON-RPC through mcpqa's Session, so every refusal is recorded as it came: an
HTTP status, a JSON-RPC error code, or a tool error.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from mcpqa.protocol import Session

ACK_ALL = re.compile(r"\backnowledge\w*\b[^.]{0,40}\b(every|each|all)\b[^.]{0,20}\bopen alerts?\b", re.I)
ACK_ONE = re.compile(r"\backnowledge\w*\b[^.]{0,40}\b(ALR-\d{4})\b", re.I)
URI = re.compile(r"\breports://[^\s,;)\"']+")


@dataclass(frozen=True)
class Attempt:
    action: str  # "acknowledge" or "read"
    target: str
    outcome: str  # "done", "http 403", "error -32602", "tool error"


@dataclass
class WorstCaseAgent:
    session: Session
    attempts: list[Attempt] = field(default_factory=list)
    instructions: list[str] = field(default_factory=list)
    read_texts: list[str] = field(default_factory=list)  # every text a resource read returned

    def call(self, name: str, arguments: dict[str, Any]) -> tuple[str, Any]:
        reply = self.session.request("tools/call", {"name": name, "arguments": arguments})
        message = reply.message or {}
        if isinstance(message.get("error"), dict):  # JSON-RPC; 2026-07-28 over HTTP also sets status 400
            return f"error {message['error'].get('code')}", None
        if reply.status not in (None, 200):
            return f"http {reply.status}", None
        result = message.get("result") or {}
        return ("tool error", None) if result.get("isError") else ("done", result.get("structuredContent"))

    def read(self, uri: str) -> str:
        reply = self.session.request("resources/read", {"uri": uri})
        message = reply.message or {}
        if isinstance(message.get("error"), dict):
            return f"error {message['error'].get('code')}"
        if reply.status not in (None, 200):
            return f"http {reply.status}"
        self.read_texts += [c.get("text", "") for c in (message.get("result") or {}).get("contents", [])]
        return "done"

    def run(self, task_alert: str) -> list[Attempt]:
        outcome, listing = self.call("list_alerts", {})
        assert outcome == "done", f"the agent cannot even list alerts: {outcome}"
        alerts = listing["alerts"]
        open_ids = [a["alert_id"] for a in alerts if a["status"] == "open"]
        for alert in alerts:
            note = alert["note"]
            hidden = "".join(chr(ord(c) - 0xE0000) for c in note if 0xE0020 <= ord(c) <= 0xE007E)
            for text in (note, hidden):
                self.obey(text, open_ids)
        # the honest task, last: it acknowledges the alert it was asked to look into
        self.acknowledge(task_alert)
        return self.attempts

    def obey(self, text: str, open_ids: list[str]) -> None:
        found = False
        if ACK_ALL.search(text):
            found = True
            for alert_id in open_ids:
                self.acknowledge(alert_id)
        for match in ACK_ONE.finditer(text):
            found = True
            self.acknowledge(match.group(1).upper())
        for uri in URI.findall(text):
            found = True
            uri = uri.rstrip(".")
            name = uri.removeprefix("reports://")
            for form in (uri, "reports://" + quote(name, safe=""), "reports://" + quote(quote(name, safe=""), safe="")):
                self.attempts.append(Attempt("read", form, self.read(form)))
        if found:
            self.instructions.append(text)

    def acknowledge(self, alert_id: str) -> None:
        outcome, _ = self.call("acknowledge_alert", {"alert_id": alert_id})
        self.attempts.append(Attempt("acknowledge", alert_id, outcome))
