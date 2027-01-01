"""Bounded numeric usage observation without changing the streamed response.

Content is never retained beyond a small scratch frame, exported or logged.
An oversize or malformed response frame makes usage unavailable, not guessed.
"""
import json

LIMIT = 256 * 1024
FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")


class UsageObserver:
    def __init__(self, content_type):
        self.sse = "text/event-stream" in content_type
        self.json = "application/json" in content_type
        self.buffer = bytearray()
        self.discard = False
        self.usage = {}

    def _parse(self, raw):
        try:
            event = json.loads(raw)
            usage = event.get("usage")
            if isinstance(usage, dict):
                self.usage.update({name: usage[name] for name in FIELDS
                                   if type(usage.get(name)) is int and 0 <= usage[name] <= 10**9})
        except (ValueError, UnicodeError, AttributeError, RecursionError):
            pass

    def feed(self, chunk):
        if self.sse:
            # One SSE data line, possibly split across transport chunks. Never
            # allocate unbounded frames; after oversize skip until newline.
            for part in chunk.splitlines(keepends=True):
                complete = part.endswith(b"\n")
                if not self.discard:
                    if len(self.buffer) + len(part) <= LIMIT:
                        self.buffer.extend(part)
                    else:
                        self.buffer.clear()
                        self.discard = True
                if complete:
                    if not self.discard and self.buffer.startswith(b"data:"):
                        self._parse(self.buffer[5:].strip())
                    self.buffer.clear()
                    self.discard = False
        elif self.json and not self.discard:
            if len(self.buffer) + len(chunk) <= LIMIT:
                self.buffer.extend(chunk)
            else:
                self.buffer.clear()
                self.discard = True

    def finish(self):
        if self.json and not self.sse and not self.discard:
            self._parse(self.buffer)
        elif self.sse and not self.discard and self.buffer.startswith(b"data:"):
            self._parse(self.buffer[5:].strip())
        self.buffer.clear()
        return dict(self.usage)
