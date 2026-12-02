"""Case-sensitive lexical identifiers, not compiler-resolved symbols."""
import re

IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z_0-9]*(?:::[A-Za-z_][A-Za-z_0-9]*)*")

def symbols(text: str) -> list[str]:
    result = set()
    for match in IDENTIFIER.finditer(text):
        value = match.group()
        result.add(value)
        result.update(value.split("::"))
    return sorted(result)
