"""Offline, digest-pinned tokenizer of the served model's serialized request.

No model download, remote code, chat-template execution or network call.
The actual backend serializes its own chat template; reserve overhead and
observe reported usage rather than claiming exact server prompt accounting.
"""
import hashlib
from pathlib import Path
import re

MAX_TOKENIZER_BYTES = 64 * 1024 * 1024


def verified_file(path, sha256):
    path = Path(path).expanduser().resolve(strict=True)
    if (not path.is_file() or path.stat().st_size > MAX_TOKENIZER_BYTES or
            not re.fullmatch(r"[a-f0-9]{64}", sha256)):
        raise ValueError("Invalid local tokenizer artifact")
    with path.open("rb") as stream:
        raw = stream.read(MAX_TOKENIZER_BYTES + 1)
    if len(raw) > MAX_TOKENIZER_BYTES or hashlib.sha256(raw).hexdigest() != sha256:
        raise ValueError("Tokenizer artifact SHA-256 mismatch")
    return path, raw


class OfflineTokenizer:
    def __init__(self, path, sha256):
        from tokenizers import Tokenizer
        _, raw = verified_file(path, sha256)
        self.tokenizer = Tokenizer.from_str(raw.decode("utf-8"))
        # Artifact defaults must never silently truncate or pad a request.
        self.tokenizer.no_truncation()
        self.tokenizer.no_padding()
        self.sha256 = sha256

    def __call__(self, raw):
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        try:
            return len(self.tokenizer.encode(text, add_special_tokens=False).ids)
        except Exception as exc:
            # The Rust binding may raise a generic Exception; abstain from
            # enrichment instead of treating a failed count as spare budget.
            raise ValueError("Local tokenizer could not count the request") from exc
