"""Agent-shaped load against the LLM endpoint: long prompt (phase skill + code, 8–16k tokens), short answer.

Each session shares a long prefix (SOUL + phase skill), like real agent turns, so prefix caching matters.
Measures RPS, TTFT p50/p95, latency p50/p95/p99, output tokens/s per concurrency level.

    python loadtest/agent_profile.py --base-url http://localhost:8000/v1 --concurrency 1 2 4 8 16 \
        --out loadtest/results/prefix_on.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import statistics
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
CHARS_PER_TOKEN = 3.6  # rough for English/code with the Qwen tokenizer


def build_prefix() -> str:
    soul = (ROOT / "distribution/SOUL.md").read_text(encoding="utf-8")
    phase = (ROOT / "distribution/skills/phase-06/SKILL.md").read_text(encoding="utf-8")
    return soul + "\n\n" + phase


def code_chunk(target_tokens: int, rng: random.Random) -> str:
    body = (ROOT / "backend/gate_plugin/src/gate_plugin/policy.py").read_text(encoding="utf-8")
    chunk = []
    while len("".join(chunk)) < target_tokens * CHARS_PER_TOKEN:
        start = rng.randrange(0, max(len(body) - 2000, 1))
        chunk.append(body[start:start + 2000])
    return "".join(chunk)[: int(target_tokens * CHARS_PER_TOKEN)]


def percentile(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    values = sorted(values)
    k = (len(values) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


async def one_request(client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict:
    start = time.perf_counter()
    ttft = None
    tokens = 0
    async with client.stream("POST", url, headers=headers, json=body) as resp:
        resp.raise_for_status()
        async for line in resp.aiter_lines():
            if not line.startswith("data: ") or line == "data: [DONE]":
                continue
            data = json.loads(line[6:])
            if data.get("usage"):
                tokens = data["usage"].get("completion_tokens", tokens)
            delta = (data.get("choices") or [{}])[0].get("delta") or {}
            # vLLM >=0.11 emits reasoning-parser tokens as `reasoning` (`reasoning_content` in older releases).
            if ttft is None and (delta.get("content") or delta.get("reasoning") or delta.get("reasoning_content")
                                 or delta.get("tool_calls")):
                ttft = time.perf_counter() - start
    return {"latency": time.perf_counter() - start, "ttft": ttft or float("nan"), "output_tokens": tokens}


async def run_level(base_url: str, api_key: str, model: str, *, concurrency: int, requests_per_session: int,
                    prompt_tokens: tuple[int, int], max_tokens: int, seed: int) -> dict[str, Any]:
    prefix = build_prefix()
    url = base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}"}
    results: list[dict] = []

    async def session(idx: int) -> None:
        rng = random.Random(seed + idx)
        history = code_chunk(rng.randint(*prompt_tokens) - len(prefix) // int(CHARS_PER_TOKEN), rng)
        async with httpx.AsyncClient(timeout=600) as client:
            for turn in range(requests_per_session):
                body = {"model": model, "stream": True, "stream_options": {"include_usage": True},
                        "max_tokens": max_tokens, "temperature": 0.2, "messages": [
                            {"role": "system", "content": prefix},
                            {"role": "user", "content": f"Session {idx} turn {turn}. Review:\n{history}\n"
                                                        "Answer with the next tool call only."}]}
                results.append(await one_request(client, url, headers, body))
                history += code_chunk(300, rng)  # the next turn appends a tool result

    wall = time.perf_counter()
    await asyncio.gather(*(session(i) for i in range(concurrency)))
    wall = time.perf_counter() - wall
    lat = [r["latency"] for r in results]
    ttft = [r["ttft"] for r in results if r["ttft"] == r["ttft"]]
    out = sum(r["output_tokens"] for r in results)
    return {
        "concurrency": concurrency, "requests": len(results), "rps": len(results) / wall,
        "ttft_p50": percentile(ttft, 0.5), "ttft_p95": percentile(ttft, 0.95),
        "latency_p50": percentile(lat, 0.5), "latency_p95": percentile(lat, 0.95),
        "latency_p99": percentile(lat, 0.99), "output_tokens_per_s": out / wall,
        "mean_output_tokens": statistics.fmean(r["output_tokens"] for r in results) if results else 0,
    }


async def scrape_vram(base_url: str) -> dict[str, float]:
    metrics_url = base_url.rstrip("/").removesuffix("/v1") + "/metrics"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            text = (await client.get(metrics_url)).text
    except httpx.HTTPError:
        return {}
    found = {}
    for line in text.splitlines():
        for name in ("vllm:gpu_cache_usage_perc", "vllm:kv_cache_usage_perc", "vllm:gpu_prefix_cache_hit_rate"):
            if line.startswith(name):
                found[name] = float(line.rsplit(" ", 1)[-1])
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default=os.environ.get("EAI_LLM_BASE_URL", "http://localhost:8000/v1"))
    parser.add_argument("--api-key", default=os.environ.get("EAI_LLM_API_KEY", "demo-key"))
    parser.add_argument("--model", default="eai-agent")
    parser.add_argument("--concurrency", type=int, nargs="+", default=[1, 2, 4, 8, 16])
    parser.add_argument("--requests-per-session", type=int, default=4)
    parser.add_argument("--prompt-tokens", type=int, nargs=2, default=[8000, 16000])
    parser.add_argument("--max-tokens", type=int, default=256)
    parser.add_argument("--label", default="")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    levels = []
    for c in args.concurrency:
        level = asyncio.run(run_level(args.base_url, args.api_key, args.model, concurrency=c,
                                      requests_per_session=args.requests_per_session,
                                      prompt_tokens=tuple(args.prompt_tokens), max_tokens=args.max_tokens,
                                      seed=c * 1000))
        level["vllm"] = asyncio.run(scrape_vram(args.base_url))
        print(json.dumps(level))
        levels.append(level)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"label": args.label, "base_url": args.base_url, "levels": levels}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
