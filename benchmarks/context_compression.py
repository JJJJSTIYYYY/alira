"""Measure local compress() latency using real Responses SSE fixtures over mock HTTP.

Run with --input pointing to sanitized conversation JSON and --responses-dir to a
previous live-run directory containing all_compressed_messages.json and SSE files.
No authentication or network access is needed. Only the SDK HTTP transport is
replaced; request preparation, per-call SDK clients and response processing run
normally. Input loading, bot construction and output checks are outside timing.
"""

import argparse
import asyncio
import hashlib
import json
import math
import os
import platform
import statistics
import time
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path
from unittest.mock import patch

import httpx
from my_llm import Attribute, Config, TextContent
from my_llm.codec.openai.responses import transport

from alira.modules.agent.src.core.bot import AliraBot, BaseProvider, CustomProvider
from alira.modules.agent.src.shared.model.generation import Generation, generation_context
from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraCompressedMessage,
    AliraUserMessage,
    CompressedContext,
)


def make_bot(scenario):
    preset = BaseProvider.get("deepseek")
    model = replace(
        preset.get_model("deepseek-flash"),
        supports_function_calling=Config(default_value=scenario != "structured_without_tool"),
    )
    profile = replace(
        preset.get_profile(), models=Attribute(default_value=[model]),
        max_retries=Config(default_value=0),
    )
    name = f"compression-benchmark-{scenario}"
    BaseProvider.register(CustomProvider(name=name, profile=profile), replace_existing=True)
    try:
        return AliraBot(provider=name, model="deepseek-flash")
    finally:
        BaseProvider.unregister(name)


def summary_text(message):
    return "\n".join(part.text for part in message.content if isinstance(part, TextContent))


def statistics_ms(samples):
    ordered = sorted(samples)
    return {
        "min": ordered[0] / 1_000_000,
        "p50": statistics.median(ordered) / 1_000_000,
        "p95": ordered[math.ceil(len(ordered) * 0.95) - 1] / 1_000_000,
        "mean": statistics.mean(ordered) / 1_000_000,
        "max": ordered[-1] / 1_000_000,
    }


class ReplayHTTP:
    """Supply preloaded SSE bytes to a fresh real SDK client for every call."""

    def __init__(self):
        self.sdk_factory = transport.AsyncOpenAI
        self.body = b""
        self.client = None
        self.request = None
        self.handler_ns = 0
        self.calls = 0

    def handle(self, request):
        self.handler_ns = time.perf_counter_ns()
        self.request = request
        self.calls += 1
        return httpx.Response(
            200, content=self.body, headers={"content-type": "text/event-stream"},
        )

    def create_client(self, **kwargs):
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.handle))
        return self.sdk_factory(**kwargs, http_client=self.client)


async def measure(workload, history, replay):
    replay.body = workload["body"]
    previous_calls = replay.calls
    replay.handler_ns = 0
    schema = None if workload["scenario"] == "unstructured" else CompressedContext
    start = time.perf_counter_ns()
    result = await workload["bot"].compress(
        history, compress_schema=schema, api_key="offline-test",
        max_tokens=4096, reasoning=False, max_retries=0,
    )
    end = time.perf_counter_ns()

    # Checks and record serialization are deliberately outside the timed interval.
    assert replay.calls == previous_calls + 1
    assert replay.client.is_closed
    assert isinstance(result, AliraCompressedMessage)
    assert summary_text(result) == workload["expected_text"]
    body = json.loads(replay.request.content)
    expected_tools = ["build_compressed_context"] if schema and workload["scenario"] == "structured_with_tool" else []
    assert [tool["name"] for tool in body.get("tools", [])] == expected_tools
    assert all(
        f"[message_uid={message.message_uid}]".encode() in replay.request.content
        for message in history
    )
    assert body["reasoning"] == {"effort": "none"}
    workload["last_result"] = result
    return {
        "total": end - start,
        "before_mock_handler": replay.handler_ns - start,
        "after_mock_handler": end - replay.handler_ns,
    }


async def main(args):
    source_bytes = args.input.read_bytes()
    source = json.loads(source_bytes)
    history = [
        (AliraUserMessage if item["role"] == "user" else AliraAssistantMessage)(
            content=[TextContent(item["text"])], message_uid=item["message_uid"],
            node_id=f"source-{item['message_uid']}",
        )
        for item in source
    ]
    original = [message.to_record() for message in history]
    live = json.loads((args.responses_dir / "all_compressed_messages.json").read_text())
    workloads = []
    for attempt in live["attempts"]:
        if attempt["status"] != "passed":
            continue
        scenario = attempt["scenario"]
        raw = (args.responses_dir / attempt["native_response_file"]).read_bytes()
        completed = [
            json.loads(line[5:]) for line in raw.splitlines()
            if line.startswith(b"data:") and line[5:].strip() != b"[DONE]"
        ]
        completed = [event for event in completed if event["type"] == "response.completed"]
        assert len(completed) == 1
        terminal = (
            "event: response.completed\ndata: "
            + json.dumps(completed[0], ensure_ascii=False) + "\n\n"
        ).encode()
        expected = AliraCompressedMessage.from_record(attempt["AliraCompressedMessage"])
        for mode, body in [("full_sse", raw), ("terminal_only", terminal)]:
            workloads.append({
                "scenario": scenario, "mode": mode, "body": body,
                "bot": make_bot(scenario), "expected_text": summary_text(expected),
                "samples": [],
            })
    assert len(workloads) == 6, "Expected one successful fixture per compression path"
    replay = ReplayHTTP()
    generation = Generation(identity={
        "id": "compression-benchmark", "platform": "offline",
        "conversation_uid": "compression-benchmark",
    })
    with patch.object(transport, "AsyncOpenAI", replay.create_client), generation_context(generation):
        for work in workloads:
            work["first_call"] = await measure(work, history, replay)
        for _ in range(args.warmup):
            for work in workloads:
                await measure(work, history, replay)
        for iteration in range(args.iterations):
            # Rotate order so that no path is consistently measured first.
            offset = iteration % len(workloads)
            for work in workloads[offset:] + workloads[:offset]:
                work["samples"].append(await measure(work, history, replay))
            if (iteration + 1) % 10 == 0:
                print(f"Measured {iteration + 1}/{args.iterations} iterations per workload", flush=True)
    assert [message.to_record() for message in history] == original

    report = {
        "environment": {
            "python": platform.python_version(), "platform": platform.platform(),
            "my_llm": version("my-llm-py"), "openai": version("openai"),
            "httpx": version("httpx"), "gc": "enabled (normal runtime behavior)",
        },
        "input_messages": len(history),
        "input_characters": sum(len(item["text"]) for item in source),
        "input_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "iterations_per_workload": args.iterations, "warmup_per_workload": args.warmup,
        "total_mock_requests": replay.calls, "concurrency": 1,
        "notes": [
            "perf_counter_ns surrounds only await bot.compress(); validation is untimed.",
            "Real SDK client and HTTP client are created and closed for each call.",
            "Includes request serialization, SDK SSE parsing, MyLLM validation and Alira conversion.",
            "Excludes imports, bot construction, fixture I/O, network and model generation.",
            "Full SSE is replayed from memory without artificial delay or network chunk scheduling.",
            "Terminal-only preserves the same final output with a single response.completed event.",
            "before_mock_handler ends at MockTransport entry; after_mock_handler includes HTTP response creation and all response processing.",
            "First calls are recorded separately; they are not independent cold-process measurements.",
            "Percentiles are nearest-rank P95 and median P50; raw samples are nanoseconds.",
        ],
        "workloads": [],
    }
    for work in workloads:
        report["workloads"].append({
            "scenario": work["scenario"], "mode": work["mode"],
            "response_bytes": len(work["body"]),
            "sse_events": work["body"].count(b"data:"),
            "first_call_ms": {key: value / 1_000_000 for key, value in work["first_call"].items()},
            "milliseconds": {
                key: statistics_ms([sample[key] for sample in work["samples"]])
                for key in ("total", "before_mock_handler", "after_mock_handler")
            },
            "samples_ns": work["samples"],
            "checks": "All calls: one request, expected tool path and UID markers, identical summary text, closed client; input unchanged.",
            "example_AliraCompressedMessage": work["last_result"].to_record(),
        })
    args.output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
    print(f"RESULTS={args.output}")
    for work in report["workloads"]:
        stats = work["milliseconds"]["total"]
        print(f"{work['scenario']} / {work['mode']}: P50={stats['p50']:.3f} ms, P95={stats['p95']:.3f} ms")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--responses-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--iterations", type=int, default=100)
    parser.add_argument("--warmup", type=int, default=10)
    args = parser.parse_args()
    if args.iterations < 2 or args.warmup < 0:
        parser.error("iterations must be >= 2 and warmup must be >= 0")
    asyncio.run(main(args))
