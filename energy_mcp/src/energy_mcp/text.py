"""Output sanitising (SEC-07): text the server returns carries no characters a reader cannot see.

The spec's tools page says servers MUST "sanitize tool outputs". Alert notes are free text
written by technicians, so they are data the server holds, not text it wrote: an injected
note can still ask a model to do something (the server cannot judge intent, and scopes are
what stop the write), but nothing in it is hidden from the person reading the same output.
Removed: format characters (zero-width, bidi controls), private use, surrogates, control
characters other than newline and tab, Unicode tag characters and variation selectors 17-256.
"""

from __future__ import annotations

import unicodedata


def _hidden(char: str) -> bool:
    code = ord(char)
    if 0xE0000 <= code <= 0xE007F or 0xE0100 <= code <= 0xE01EF:
        return True
    category = unicodedata.category(char)
    return category in ("Cf", "Co", "Cs") or (category == "Cc" and char not in "\n\t")


def visible(text: str) -> str:
    """`text` without the characters that render as nothing."""
    return "".join(c for c in text if not _hidden(c))
