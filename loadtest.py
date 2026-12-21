"""Measure invoice generation under a burst, against Lambda or a classic server.

Both targets run the identical business logic from ``src/invoice.py``, so any
difference in the numbers comes from the execution model, not from the code.

    # the classic single-process server
    python loadtest.py --target http --url http://127.0.0.1:8080/invoices \
        --requests 200 --concurrency 100 --simulate-io-ms 200

    # the same work on Lambda
    AWS_DEFAULT_REGION=eu-north-1 python loadtest.py --target lambda \
        --requests 200 --concurrency 100 --simulate-io-ms 200
"""

import argparse
import csv
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

from main import InvocationMeta, demo_payload, invoke_invoice, make_lambda_client, new_invoice_id


RESULTS_DIR = Path(__file__).resolve().parent / "results"
_MAX_SIMULATED_IO_MS = 5000
_HISTOGRAM_BUCKETS = 12
_HISTOGRAM_WIDTH = 46


@dataclass(frozen=True)
class Attempt:
    """One measured request, successful or not."""

    index: int
    latency_ms: float
    outcome: str
    instance_id: str
    cold_start: bool

    @property
    def ok(self) -> bool:
        return self.outcome == "ok"


@dataclass(frozen=True)
class Report:
    """Aggregated results of one burst against one target."""

    label: str
    attempts: tuple[Attempt, ...]
    wall_ms: float

    @property
    def successes(self) -> tuple[Attempt, ...]:
        return tuple(attempt for attempt in self.attempts if attempt.ok)

    def percentile(self, fraction: float) -> float:
        """Nearest-rank percentile over successful requests only."""
        latencies = sorted(attempt.latency_ms for attempt in self.successes)
        if not latencies:
            return 0.0
        rank = max(1, min(len(latencies), round(fraction * len(latencies) + 0.5)))
        return latencies[rank - 1]

    def count(self, outcome: str) -> int:
        return sum(1 for attempt in self.attempts if attempt.outcome == outcome)

    @property
    def unique_instances(self) -> int:
        return len({attempt.instance_id for attempt in self.successes if attempt.instance_id != "unknown"})

    @property
    def cold_starts(self) -> int:
        return sum(1 for attempt in self.successes if attempt.cold_start)


def _invoke_via_lambda(client, payload: dict[str, object], index: int) -> Attempt:
    from botocore.exceptions import ClientError, ConnectTimeoutError, ReadTimeoutError

    started = time.perf_counter()
    try:
        result = invoke_invoice(client, payload)
    except (ReadTimeoutError, ConnectTimeoutError):
        return Attempt(index, (time.perf_counter() - started) * 1000, "timeout", "unknown", False)
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "ClientError")
        outcome = "throttled" if code in ("TooManyRequestsException", "ThrottlingException") else f"error:{code}"
        return Attempt(index, (time.perf_counter() - started) * 1000, outcome, "unknown", False)
    except Exception as error:
        return Attempt(index, (time.perf_counter() - started) * 1000, f"error:{type(error).__name__}", "unknown", False)

    latency_ms = (time.perf_counter() - started) * 1000
    return Attempt(index, latency_ms, "ok", result.meta.instance_id, result.meta.cold_start)


def _invoke_via_http(url: str, payload: dict[str, object], index: int, timeout: float) -> Attempt:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read())
    except (socket.timeout, TimeoutError):
        return Attempt(index, (time.perf_counter() - started) * 1000, "timeout", "unknown", False)
    except urllib.error.HTTPError as error:
        return Attempt(index, (time.perf_counter() - started) * 1000, f"error:http{error.code}", "unknown", False)
    except urllib.error.URLError as error:
        reason = error.reason
        outcome = "timeout" if isinstance(reason, (socket.timeout, TimeoutError)) else f"error:{type(reason).__name__}"
        return Attempt(index, (time.perf_counter() - started) * 1000, outcome, "unknown", False)
    except Exception as error:
        return Attempt(index, (time.perf_counter() - started) * 1000, f"error:{type(error).__name__}", "unknown", False)

    latency_ms = (time.perf_counter() - started) * 1000
    if not isinstance(result, dict) or result.get("ok") is not True:
        return Attempt(index, latency_ms, "error:rejected", "unknown", False)
    meta = InvocationMeta.from_response(result.get("meta"))
    return Attempt(index, latency_ms, "ok", meta.instance_id, meta.cold_start)


def run_burst(
    label: str,
    requests: int,
    concurrency: int,
    simulate_io_ms: int,
    invoke,
) -> Report:
    """Release every worker at once, then measure each request independently."""
    barrier = threading.Barrier(min(concurrency, requests))
    payloads = [demo_payload(new_invoice_id(), simulate_io_ms) for _ in range(requests)]

    def task(item: tuple[int, dict[str, object]]) -> Attempt:
        index, payload = item
        if index < concurrency:
            try:
                barrier.wait(timeout=30)
            except threading.BrokenBarrierError:
                pass
        return invoke(payload, index)

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=min(concurrency, requests)) as executor:
        attempts = list(executor.map(task, enumerate(payloads)))
    wall_ms = (time.perf_counter() - started) * 1000
    return Report(label=label, attempts=tuple(attempts), wall_ms=wall_ms)


def _histogram(report: Report) -> list[str]:
    latencies = [attempt.latency_ms for attempt in report.successes]
    if not latencies:
        return ["  (no successful requests to plot)"]

    low, high = min(latencies), max(latencies)
    if high - low < 1e-6:
        high = low + 1.0
    width = (high - low) / _HISTOGRAM_BUCKETS
    counts = [0] * _HISTOGRAM_BUCKETS
    for latency in latencies:
        bucket = min(_HISTOGRAM_BUCKETS - 1, int((latency - low) / width))
        counts[bucket] += 1

    peak = max(counts)
    lines = []
    for bucket, count in enumerate(counts):
        start = (low + bucket * width) / 1000
        end = (low + (bucket + 1) * width) / 1000
        bar = "█" * round(count / peak * _HISTOGRAM_WIDTH) if count else ""
        lines.append(f"  {start:6.2f}–{end:6.2f} s | {bar} {count or ''}".rstrip())
    return lines


def print_report(report: Report) -> None:
    total = len(report.attempts)
    successes = len(report.successes)
    print()
    print(f"=== {report.label} ===")
    print(f"  requests          {total} in {report.wall_ms / 1000:.2f} s wall clock")
    print(f"  successful        {successes} / {total}")
    print(f"  timeouts          {report.count('timeout')}")
    print(f"  throttled         {report.count('throttled')}")
    other = total - successes - report.count("timeout") - report.count("throttled")
    if other:
        codes = sorted({a.outcome for a in report.attempts if not a.ok and a.outcome not in ("timeout", "throttled")})
        print(f"  other failures    {other}  ({', '.join(codes)})")
    if successes:
        print(f"  p50 / p95 / p99   {report.percentile(.50) / 1000:.2f} s / "
              f"{report.percentile(.95) / 1000:.2f} s / {report.percentile(.99) / 1000:.2f} s")
        print(f"  slowest           {max(a.latency_ms for a in report.successes) / 1000:.2f} s")
        print(f"  throughput        {successes / (report.wall_ms / 1000):.1f} req/s")
        print(f"  unique instances  {report.unique_instances}   (cold starts: {report.cold_starts})")
    print()
    print("  latency distribution")
    for line in _histogram(report):
        print(line)


def write_csv(report: Report, directory: Path = RESULTS_DIR) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = directory / f"{report.label}-{stamp}.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["index", "latency_ms", "outcome", "instance_id", "cold_start"])
        for attempt in sorted(report.attempts, key=lambda item: item.index):
            writer.writerow([
                attempt.index,
                f"{attempt.latency_ms:.1f}",
                attempt.outcome,
                attempt.instance_id,
                int(attempt.cold_start),
            ])
    return path


def _bounded_integer(low: int, high: int):
    def parse(value: str) -> int:
        try:
            number = int(value)
        except ValueError as error:
            raise argparse.ArgumentTypeError(f"must be an integer from {low} to {high}") from error
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"must be an integer from {low} to {high}")
        return number

    return parse


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Burst-test invoice generation")
    parser.add_argument("--target", choices=("lambda", "http"), default="lambda")
    parser.add_argument("--url", default="http://127.0.0.1:8080/invoices",
                        help="endpoint of the classic server when --target http")
    parser.add_argument("--requests", type=_bounded_integer(1, 2000), default=200)
    parser.add_argument("--concurrency", type=_bounded_integer(1, 500), default=100)
    parser.add_argument("--simulate-io-ms", type=_bounded_integer(0, _MAX_SIMULATED_IO_MS), default=200,
                        help="stand-in for the ERP call a real invoicing service would make")
    parser.add_argument("--timeout", type=float, default=10.0, help="per-request client timeout in seconds")
    parser.add_argument("--label", default=None)
    parser.add_argument("--no-csv", action="store_true")
    args = parser.parse_args(argv)

    if args.concurrency > args.requests:
        args.concurrency = args.requests

    try:
        if args.target == "lambda":
            client = make_lambda_client(max_pool_connections=args.concurrency)

            def invoke(payload: dict[str, object], index: int) -> Attempt:
                return _invoke_via_lambda(client, payload, index)
        else:
            def invoke(payload: dict[str, object], index: int) -> Attempt:
                return _invoke_via_http(args.url, payload, index, args.timeout)

        label = args.label or ("lambda" if args.target == "lambda" else "classic-server")
        print(f"Sending {args.requests} requests, {args.concurrency} at a time, "
              f"{args.simulate_io_ms} ms simulated ERP call per request…")
        report = run_burst(label, args.requests, args.concurrency, args.simulate_io_ms, invoke)
        print_report(report)
        if not args.no_csv:
            print(f"\n  csv               {write_csv(report)}")
        return 0
    except Exception as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
