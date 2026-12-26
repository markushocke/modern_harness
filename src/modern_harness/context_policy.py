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
