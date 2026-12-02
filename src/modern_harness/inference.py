"""Client-side inference checks; no backend lifecycle implementation."""
import json
import time
import httpx

PROMPT = "Write a short Python function that returns the sum of two integers."

def list_models(client):
    response = client.get("/models")
    response.raise_for_status()
    return [entry["id"] for entry in response.json()["data"]]

def measure(client, model, prompt=PROMPT, max_tokens=128, clock=time.monotonic):
    start = clock()
    first = None
    content = []
    usage = {}
    finished = False
    done = False
    with client.stream("POST", "/chat/completions", json={
        "model": model, "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens, "temperature": 0, "stream": True,
        "stream_options": {"include_usage": True},
    }) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                done = True
                break
            event = json.loads(data)
            if event.get("error"):
                raise RuntimeError(str(event["error"]))
            usage.update(event.get("usage") or {})
            for choice in event.get("choices", []):
                delta = choice.get("delta") or {}
                text = delta.get("content") or ""
                reasoning = delta.get("reasoning_content") or ""
                if (text or reasoning) and first is None:
                    first = clock()
                if text:
                    content.append(text)
                if choice.get("finish_reason") is not None:
                    finished = True
    end = clock()
    if not finished or not done or first is None or not content:
        raise RuntimeError("Incomplete or empty SSE response")
    tokens = usage.get("completion_tokens")
    return {"model": model, "ttft_seconds": first-start, "elapsed_seconds": end-start,
            "completion_tokens": tokens, "prompt_tokens": usage.get("prompt_tokens"),
            "end_to_end_tokens_per_second": tokens/(end-start) if tokens is not None and end>start else None}

def check_tools(client, model):
    response = client.post("/chat/completions", json={
        "model": model, "messages": [{"role": "user", "content": "Call the add tool with a=2 and b=3."}],
        "tools": [{"type":"function","function":{"name":"add","description":"Add two integers",
                   "parameters":{"type":"object","properties":{"a":{"type":"integer"},"b":{"type":"integer"}},
                                 "required":["a","b"]}}}],
        "tool_choice": "required", "temperature":0, "max_tokens":256,
    })
    response.raise_for_status()
    message = response.json()["choices"][0]["message"]
    calls = message.get("tool_calls") or []
    if not any(call["function"]["name"] == "add" and json.loads(call["function"]["arguments"]) == {"a":2,"b":3} for call in calls):
        raise RuntimeError(f"{model}: expected structured add tool call")
    return {"model":model, "tool_call":"ok"}

def benchmark(client, models, repetitions=2, prompt=PROMPT, max_tokens=128, tools=False):
    available = list_models(client)
    missing = set(models)-set(available)
    if missing:
        raise ValueError(f"Unknown models: {sorted(missing)}")
    results = []
    for model in models:
        for i in range(repetitions):
            results.append({"sample":i+1, **measure(client, model, prompt, max_tokens)})
        if tools:
            results.append(check_tools(client, model))
    return results
