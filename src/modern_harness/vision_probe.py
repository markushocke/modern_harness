"""Explicit owner-side image grounding probe through the configured Gateway.

Fresh, randomized visual facts with known answers; no project files, remote
URLs, model downloads, context/research, or synthetic claim of domain accuracy.
"""
import asyncio
import base64
import io
import json
from pathlib import Path
import random
import time

import httpx
from PIL import Image,ImageDraw

from .research_protocol import post_json

COLORS={"red":"#db2028","blue":"#1658d5","green":"#089440","orange":"#e97910"}
SHAPES=("circle","square","triangle")
PROMPT=("Inspect the image, not the text alone. It has left and right panels separated by a vertical gray line. "
        "In each panel count the colored shapes and identify their color (red, blue, green, orange) and shape "
        "(circle, square, triangle). Reply only with JSON: {\"left\":{\"color\":...,\"shape\":...,\"count\":...},"
        "\"right\":{\"color\":...,\"shape\":...,\"count\":...}}. Do not invent an answer if the image is unavailable.")


def challenge(rng):
    colors=rng.sample(list(COLORS),2)
    shapes=rng.sample(SHAPES,2)
    counts=rng.sample((1,2,3),2)
    im=Image.new("RGB",(640,384),"white"); draw=ImageDraw.Draw(im)
    draw.rectangle((317,0,323,384),fill="#a0a0a0")
    answers={}
    for i,name in enumerate(("left","right")):
        color,shape,count=colors[i],shapes[i],counts[i]
        answers[name]={"color":color,"shape":shape,"count":count}
        for j in range(count):
            x=i*320+160; y=int((j+1)*384/(count+1)); r=34
            if shape=="circle":draw.ellipse((x-r,y-r,x+r,y+r),fill=COLORS[color])
            elif shape=="square":draw.rectangle((x-r,y-r,x+r,y+r),fill=COLORS[color])
            else:draw.polygon(((x,y-r),(x-r,y+r),(x+r,y+r)),fill=COLORS[color])
    stream=io.BytesIO();im.save(stream,format="PNG")
    return base64.b64encode(stream.getvalue()).decode(),answers


def capture_challenge(image, root, chromium):
    """Render a fresh randomized local image in native-sandboxed Chromium.

    The model receives only the browser screenshot, never the challenge answer.
    """
    import sys
    import tempfile
    from .iteration_checks import image_metrics, safe_env
    from .html_capture import CaptureFailure,LAUNCH_DETAILS
    from .verification import execute, succeeded
    from .visual_capture import read_regular
    from .tool_telemetry import observe
    with observe("browser","vision_capture"):
        with tempfile.TemporaryDirectory(prefix=".harness-vision-",dir=root) as work:
            folder=Path(work)
            artifact=folder/"artifact"; artifact.mkdir(mode=0o700)
            output=folder/"output"; output.mkdir(mode=0o700)
            (artifact/"challenge.png").write_bytes(base64.b64decode(image,validate=True))
            (artifact/"index.html").write_text('<!doctype html><meta charset="utf-8"><style>body{margin:0}img{display:block;width:640px;height:384px}</style><img src="challenge.png">')
            argv=[sys.executable,"-I","-m","modern_harness.html_capture","index.html",str(output),
                  "--browser-executable",chromium,"--deterministic","--width","640","--height","384","--times-ms","0"]
            execution=execute(argv,artifact,75,max_output=1024*1024,env=safe_env(output),telemetry_component="browser")
            if not succeeded(execution):
                reason="timeout" if execution["termination"]=="timeout" else "capture_failed"
                launch_category=None
                try:
                    detail=json.loads(read_regular(output,"capture-failure.json",512))
                    if reason!="timeout" and detail.get("reason") in ("browser_missing","browser_launch_failed",
                            "browser_navigation_failed","browser_page_failed","browser_snapshot_failed"):
                        reason=detail["reason"]
                        if reason=="browser_launch_failed" and detail.get("detail") in LAUNCH_DETAILS:
                            launch_category=detail["detail"]
                except (ValueError,OSError,AttributeError,TypeError):
                    pass
                raise CaptureFailure(reason,"Native-sandboxed browser qualification capture failed",
                                     detail=launch_category)
            image_metrics(output,(0,),640,384)
            raw=read_regular(output,"view-1.png",8*1024*1024)
            return base64.b64encode(raw).decode()


async def probe(gateway,key,alias,*,timeout=120,transport=None,rng=None,capture=None,trust_env=False):
    rng=rng or random.SystemRandom()
    result={"alias":alias,"route":"configured_gateway","samples":[],"image_grounding_verified":False,
            "domain_quality_verified":False,"note":"Randomized image grounding only; not semantic quality, native capacity or a benchmark of project artifacts."}
    if capture is not None:
        result["route"]="nono_chromium_to_configured_gateway"
        result["browser_capture_verified"]=False
    first=None
    from .tool_telemetry import trace_headers
    async with httpx.AsyncClient(base_url=gateway.removesuffix("/v1"),headers={"Authorization":"Bearer "+key,**trace_headers()},
                                 transport=transport,trust_env=trust_env,follow_redirects=False,timeout=timeout) as http:
        for i in range(2):
            image,expected=challenge(rng)
            if expected==first:
                image,expected=challenge(rng)
            if expected==first:
                raise ValueError("Distinct vision challenges required")
            first=expected
            start=time.monotonic(); row={"sample":i+1,"verified":False}
            if capture is not None:
                try:
                    image=await asyncio.to_thread(capture,image)
                    row["browser_capture"]=True
                except (ValueError,OSError,RuntimeError,TimeoutError) as exc:
                    from .html_capture import CaptureFailure
                    reason=exc.reason if isinstance(exc,CaptureFailure) else "capture_failed"
                    result["samples"].append({**row,"browser_capture":False,"reason":reason,
                                              **({"browser_detail":exc.detail} if isinstance(exc,CaptureFailure) and exc.detail else {}),
                                              "duration_ms":int((time.monotonic()-start)*1000)})
                    continue
            body={"model":alias,"stream":False,"max_tokens":512,"temperature":0,
                  "messages":[{"role":"user","content":[{"type":"text","text":PROMPT},
                    {"type":"image_url","image_url":{"url":"data:image/png;base64,"+image}}]}]}
            try:
                async with asyncio.timeout(timeout):
                    response=await post_json(http,"/v1/chat/completions",body,512*1024)
                choice=response["choices"][0]
                row["finish_reason"]=choice.get("finish_reason") if choice.get("finish_reason") in ("stop","length","content_filter","tool_calls") else "unknown"
                content=choice["message"]["content"]
                value=json.loads(content) if isinstance(content,str) and len(content)<=4096 else None
                row["verified"]=bool(row["finish_reason"]=="stop" and value==expected and
                    all(type(value[name]["count"]) is int for name in ("left","right")))
                if not row["verified"]:row["reason"]="image_answer_mismatch"
            except httpx.HTTPStatusError as exc:
                row.update(reason="http_error",http=exc.response.status_code)
            except (TimeoutError,httpx.TimeoutException):row["reason"]="timeout"
            except (ValueError,TypeError,KeyError,IndexError,AttributeError,RecursionError,httpx.HTTPError):row["reason"]="invalid_or_unavailable"
            row["duration_ms"]=int((time.monotonic()-start)*1000)
            result["samples"].append(row)
    if capture is not None:
        result["browser_capture_verified"]=all(row.get("browser_capture") is True for row in result["samples"])
    result["image_grounding_verified"]=all(row["verified"] for row in result["samples"])
    return result


def run(args,topology):
    import os
    from .credentials import load_key
    if not args.idle_confirmed:
        raise ValueError("Confirm inference services are idle before the image probe")
    if args.alias not in topology.aliases():
        raise ValueError("Vision probe requires an explicitly configured local model alias")
    if not topology.gateway.intelligence:
        raise ValueError("Vision probe requires the local Intelligence Gateway")
    load_key("HARNESS_API_KEY")
    result=asyncio.run(probe(topology.url("gateway")+"/v1",os.environ["HARNESS_API_KEY"],args.alias,
                           timeout=min(180,topology.inference.request_timeout_seconds)))
    if args.out:
        with Path(args.out).open("x") as f:json.dump(result,f,indent=2)
    print(json.dumps(result,indent=2))
    return 0 if result["image_grounding_verified"] else 1
