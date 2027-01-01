"""One deployment-wide contract for supported configuration, not native capacity."""

LEGACY_CONTEXT_LIMIT = 262_144
MAX_CONTEXT_TOKENS = 1_048_576
DEFAULT_REQUEST_BYTES = 8 * 1024 * 1024
MAX_REQUEST_BYTES = 32 * 1024 * 1024
DEFAULT_INFERENCE_TIMEOUT = 600
MAX_INFERENCE_TIMEOUT = 7200


def context_ceiling(declared):
    return declared if declared is not None else LEGACY_CONTEXT_LIMIT


def validate_context(context, output, declared):
    if output >= context:
        raise ValueError("Agent output must be less than context")
    if context > context_ceiling(declared):
        raise ValueError("Agent context exceeds inference.context_limit; explicitly declare the served profile capacity")
