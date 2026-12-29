"""Operator-run local route observations; no search, indexing or model downloads."""
import base64
import io
import os
from pathlib import Path
from time import perf_counter

import httpx

from .credentials import load_key
from .lifecycle_config import selected_live_policy
from .verification import save_report
from .worker_services import state_dir


def observe(http, endpoint, key, model, content, effort, maximum, expected):
    start = perf_counter()
    row = {"model": model, "requested_effort": effort, "complete": False, "correct": False,
           "reasoning_tokens": None}
    try:
        response = http.post(endpoint, headers={"Authorization": "Bearer " + key}, json={
            "model": model, "messages": [{"role": "user", "content": content}],
            "reasoning_effort": effort, "max_tokens": maximum, "stream": False})
        response.raise_for_status()
        row["http_status"] = response.status_code
        data = response.json()
        choice = data["choices"][0]
        answer = choice["message"]["content"]
        row["complete"] = choice.get("finish_reason") == "stop" and isinstance(answer, str)
        row["correct"] = row["complete"] and answer.strip().lower() == expected
        usage = data.get("usage")
        if isinstance(usage, dict):
            for name in ("prompt_tokens", "completion_tokens"):
                if type(usage.get(name)) is int and usage[name] >= 0:
                    row[name] = usage[name]
            details = usage.get("completion_tokens_details")
            count = details.get("reasoning_tokens") if isinstance(details, dict) else None
            if type(count) is int and 0 <= count <= maximum:
                row["reasoning_tokens"] = count
    except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
        pass
    row["elapsed_seconds"] = round(perf_counter()-start, 3)
    return row


def vision_challenge(left, right):
    from PIL import Image, ImageDraw
    image = Image.new("RGB", (192, 96), left)
    ImageDraw.Draw(image).rectangle((96, 0, 191, 95), fill=right)
    out = io.BytesIO()
    image.save(out, format="JPEG")
    return [{"type": "text", "text": "Which color is on the left and which on the right? Answer exactly left,right, using red or blue."},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," +
                                                        base64.b64encode(out.getvalue()).decode()}}]


def qualify(cfg, selection, *, idle_confirmed=False, transport=None, folder=None):
    if not idle_confirmed:
        raise ValueError("Confirm the target model is idle with --idle-confirmed")
    live = selected_live_policy(cfg.intelligence.lifecycle, selection)
    if not cfg.server.intelligence or not live or not live.deep or cfg.server.model not in live.deep.model_aliases:
        raise ValueError("Configure the candidate deep research model alias first")
    maximum = min(cfg.agent.output, live.deep.max_output_tokens)
    if maximum < 1024:
        raise ValueError("Qualification requires a sufficient model output budget")
    load_key("HARNESS_API_KEY")
    key = os.environ["HARNESS_API_KEY"]
    # Fixed public synthetic tasks only, no scoped context, broker, telemetry
    # claims about internal reasoning, or hidden model management operations.
    endpoint = cfg.server.gateway + "/chat/completions"
    text = "Let a=3. Repeat a := 2*a+1 five times. Return only the final decimal integer."
    with httpx.Client(timeout=600, trust_env=False, follow_redirects=False, transport=transport) as http:
        low = observe(http, endpoint, key, cfg.server.model, text, "low", maximum, "127")
        high = observe(http, endpoint, key, cfg.server.model, text, "high", maximum, "127")
        vision = []
        if live.deep.visual:
            for a, b in (("red", "blue"), ("blue", "red")):
                vision.append(observe(http, endpoint, key, live.deep.visual.model_alias,
                                      vision_challenge(a, b), "high", maximum, a + "," + b))
    counts = low["reasoning_tokens"], high["reasoning_tokens"]
    report = {"text_low": low, "text_high": high, "vision": vision,
              "text_route_answered": low["correct"] and high["correct"],
              "high_positive_reasoning_reported": counts[1] is not None and counts[1] > 0,
              "higher_reasoning_usage_observed": all(x is not None for x in counts) and counts[1] > counts[0],
              "vision_route_answered": all(x["correct"] for x in vision) if vision else None,
              "limitations": "Synthetic route observations, not proof of HIGH semantics, general reasoning/vision quality, "
                             "actual backend model identity or local deployment policy. Inspect LiteLLM and Strata configuration/traces."}
    report["report_file"] = save_report(report, Path(folder or state_dir() / "benchmarks"))
    return report
