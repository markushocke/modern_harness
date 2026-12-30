"""Shared, bounded pre-header time budget for scoped public research.

The gateway reads local context, performs the authorized research operation,
then waits for the upstream inference response headers. Client limits must
cover those sequential stages, not just the research or model timeout alone.
The streaming body remains governed by its independent inactivity timeout.
"""

LOCAL_RETRIEVAL_TIMEOUT_SECONDS = 5
UPSTREAM_INFERENCE_TIMEOUT_SECONDS = 600
LIVE_HEADER_MARGIN_SECONDS = 30


def live_response_timeout_seconds(research_seconds: int) -> int:
    return (LOCAL_RETRIEVAL_TIMEOUT_SECONDS + research_seconds
            + UPSTREAM_INFERENCE_TIMEOUT_SECONDS + LIVE_HEADER_MARGIN_SECONDS)


def research_tool_timeout_seconds(research_seconds: int) -> int:
    # The explicit MCP research endpoint does not wait for final inference.
    return max(100, research_seconds + 10)
