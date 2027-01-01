"""Shared bounded retrieval policy for the MCP and transparent gateway."""
import re


def validate_groups(data, repositories, limit):
    if not isinstance(data, dict) or not isinstance(data.get("groups"), list) or len(data["groups"]) != len(repositories):
        raise ValueError("Invalid knowledge groups")
    groups = []
    for rid, group in zip(repositories, data["groups"], strict=True):
        if (not isinstance(group, dict) or group.get("repository_id") != rid
                or not isinstance(group.get("results"), list) or len(group["results"]) > limit):
            raise ValueError("Invalid knowledge group scope or size")
        if any(not isinstance(row, dict) or row.get("repository_id") != rid for row in group["results"]):
            raise ValueError("Knowledge response outside registered scope")
        groups.append(group["results"])
    return groups


def interleave(groups, ranks=3):
    for rank in range(ranks):
        for group in groups:
            if rank < len(group):
                yield group[rank]


def terms(text):
    return set(re.findall(r"[^\W\d_][\w:]{3,}", text.casefold()))


def ranked_lessons(data, rid, query, limit=2):
    if not isinstance(data, dict) or data.get("scope") != rid or not isinstance(data.get("items"), list):
        raise ValueError("Invalid lesson scope")
    query_terms = terms(query)
    matches = []
    for row in data["items"][:100]:
        if not isinstance(row, dict) or row.get("repository_id") != rid:
            raise ValueError("Lesson outside registered scope")
        claim, lesson_id = row.get("claim"), row.get("id")
        if row.get("status") != "approved" or row.get("assessment") == "conflicted" or type(lesson_id) is not int or lesson_id < 1 or not isinstance(claim, str):
            continue
        overlap = len(query_terms & terms(claim))
        if overlap:
            matches.append((overlap, row))
    matches.sort(key=lambda result: -result[0])
    return [row for _, row in matches[:limit]]


def explicit_symbols(query):
    """Only explicit qualified/backtick identifiers, never guessed natural words."""
    pattern = r"(?<![\w:])[A-Za-z_]\w*(?:::[A-Za-z_]\w*)+|\x60[A-Za-z_]\w*\x60"
    values = (match.group().strip(chr(96)) for match in re.finditer(pattern, query, flags=re.ASCII))
    return list(dict.fromkeys(value for value in values if len(value) <= 128))[:3]


# RRF ranks alone do not indicate relevance. The baseline intentionally
# abstains on structural-only snippets and unrelated text instead of filling
# quotas with high-ranked noise. A domain-specific semantic threshold needs
# calibration with actual backend embeddings and is not inferred from RRF.
_GENERIC = set("find show explain please public documentation document information about how what which where when why build create implement code project source file function using current existing should need please make text result data return void class include const static struct true false this that with from into there their have were will would could does such about durch eine einen einem einer eines und oder aber über diese dieser dieses welche welcher welches nicht wird werden kann bitte finde zeige erkläre erstelle".split())


def meaningful_terms(text):
    return terms(text) - _GENERIC


def relevant_fragment(query, text, source=""):
    """Conservative automatic code-context filter; manual search remains raw."""
    if not isinstance(text, str) or not re.search(r"[^\W\d_]{2,}", text):
        return False
    identifiers = explicit_symbols(query)
    if identifiers and any(symbol in text for symbol in identifiers):
        return True
    wanted = meaningful_terms(query)
    if not wanted:
        return False
    present = meaningful_terms(text + " " + source)
    return bool(wanted & present)


def rank_relevant(query, rows, *, public=False, limit=3):
    wanted = meaningful_terms(query)
    identifiers = explicit_symbols(query)
    ranked = []
    for row in rows:
        source = "" if public else row.get("relative_path",row.get("source",""))
        if not isinstance(source,str):
            source = ""
        value = row.get("text","")
        if not relevant_fragment(query,value,source):
            continue
        direct = len(wanted & meaningful_terms(value))
        path = len(wanted & meaningful_terms(source))
        exact = sum(identifier in value for identifier in identifiers)
        ranked.append(((exact,direct,path),row))
    ranked.sort(key=lambda hit: hit[0], reverse=True)
    return [row for _,row in ranked[:limit]]


def estimated_tokens(payload):
    """Bounded conservative heuristic, NOT a provider tokenizer.

    Word/digit runs use a short average token length; punctuation, whitespace
    and Unicode bytes are charged separately. Template overhead/output reserve
    is added by the caller. Used only on explicit project-scoped requests.
    """
    import math
    raw = payload.decode("utf-8") if isinstance(payload, bytes) else str(payload)
    total = 0
    for match in re.finditer(r"[A-Za-z0-9_]+|[ \t\r\n]+|[^A-Za-z0-9_ \t\r\n]", raw):
        part = match.group()
        if part.isascii() and (part[0].isalnum() or part[0] == "_"):
            total += math.ceil(len(part)/2)
        elif part.isspace() and part.isascii():
            total += math.ceil(len(part)/2)
        else:
            total += len(part.encode("utf-8"))
    return total
