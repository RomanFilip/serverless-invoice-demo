"""Invoke the demo invoice Lambda and save returned PDFs locally."""

import argparse
import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
import uuid


DEFAULT_FUNCTION_NAME = "invoice-pdf-generator"
DEFAULT_REGION = "eu-north-1"
OUTPUT_DIR = Path(__file__).resolve().parent / "output"
_INVOICE_ID_PATTERN = re.compile(r"[A-Z0-9-]{1,32}\Z", re.ASCII)


@dataclass(frozen=True)
class InvocationMeta:
    """Execution-environment telemetry reported by one Lambda invocation."""

    instance_id: str
    cold_start: bool
    init_ms: float
    duration_ms: float
    invocations: int
    request_id: str
    memory_mb: int

    @classmethod
    def from_response(cls, payload: object) -> "InvocationMeta":
        """Build telemetry from a Lambda response, tolerating an older function."""
        if not isinstance(payload, dict):
            payload = {}
        return cls(
            instance_id=str(payload.get("instance_id", "unknown")),
            cold_start=bool(payload.get("cold_start", False)),
            init_ms=float(payload.get("init_ms", 0.0) or 0.0),
            duration_ms=float(payload.get("duration_ms", 0.0) or 0.0),
            invocations=int(payload.get("invocations", 0) or 0),
            request_id=str(payload.get("request_id", "unknown")),
            memory_mb=int(payload.get("memory_mb", 0) or 0),
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "instance_id": self.instance_id,
            "cold_start": self.cold_start,
            "init_ms": self.init_ms,
            "duration_ms": self.duration_ms,
            "invocations": self.invocations,
            "request_id": self.request_id,
            "memory_mb": self.memory_mb,
        }


@dataclass(frozen=True)
class InvoiceResult:
    """A validated PDF plus the telemetry of the invocation that produced it."""

    filename: str
    pdf: bytes
    meta: InvocationMeta


def make_lambda_client(region: str | None = None, max_pool_connections: int = 10) -> Any:
    """Create a boto3 Lambda client sized for the demo's concurrency.

    The botocore default pool holds ten connections, so a burst wider than that
    would queue in the client and make the demo measure boto3 instead of Lambda.
    Retries are disabled so throttled invocations stay visible rather than being
    silently retried into success.
    """
    import boto3
    from botocore.config import Config

    return boto3.client(
        "lambda",
        region_name=region or os.environ.get("AWS_DEFAULT_REGION", DEFAULT_REGION),
        config=Config(
            max_pool_connections=max(max_pool_connections, 10),
            retries={"max_attempts": 1, "mode": "standard"},
            connect_timeout=10,
            read_timeout=60,
        ),
    )


def invoke_invoice(lambda_client: Any, payload: dict[str, object]) -> InvoiceResult:
    """Synchronously invoke Lambda and validate its PDF response."""
    invoice_id = payload.get("invoice_id")
    if not isinstance(invoice_id, str) or not _INVOICE_ID_PATTERN.fullmatch(invoice_id):
        raise ValueError("invoice_id must contain 1 to 32 uppercase letters, digits, or hyphens")
    function_name = os.environ.get("INVOICE_LAMBDA_NAME", DEFAULT_FUNCTION_NAME)
    response = lambda_client.invoke(
        FunctionName=function_name,
        InvocationType="RequestResponse",
        Payload=json.dumps(payload).encode("utf-8"),
    )
    status_code = response.get("StatusCode")
    if status_code != 200:
        raise RuntimeError(f"Lambda Invoke returned HTTP status {status_code}")
    if response.get("FunctionError"):
        raise RuntimeError(f"Lambda function error: {response['FunctionError']}")

    try:
        result = json.loads(response["Payload"].read())
    except (KeyError, AttributeError, TypeError, ValueError) as error:
        raise RuntimeError("Lambda returned an invalid JSON response") from error
    if not isinstance(result, dict):
        raise RuntimeError("Lambda returned an invalid response object")
    if result.get("ok") is not True:
        error_details = result.get("error")
        code = error_details.get("code") if isinstance(error_details, dict) else None
        raise RuntimeError(f"Invoice generation failed: {code or 'unknown_error'}")

    expected_filename = f"invoice-{invoice_id}.pdf"
    if (
        result.get("invoice_id") != invoice_id
        or result.get("filename") != expected_filename
        or result.get("content_type") != "application/pdf"
    ):
        raise RuntimeError("Lambda returned inconsistent invoice metadata")

    encoded_pdf = result.get("pdf_base64")
    if not isinstance(encoded_pdf, str):
        raise RuntimeError("Lambda response is missing PDF Base64 data")
    try:
        pdf = base64.b64decode(encoded_pdf, validate=True)
    except (binascii.Error, ValueError) as error:
        raise RuntimeError("Lambda returned invalid PDF Base64 data") from error
    if not pdf.startswith(b"%PDF-"):
        raise RuntimeError("Lambda returned data without a PDF header")
    return InvoiceResult(
        filename=expected_filename,
        pdf=pdf,
        meta=InvocationMeta.from_response(result.get("meta")),
    )


def _positive_integer(value: str) -> int:
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a positive integer") from error
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def new_invoice_id() -> str:
    """Return a unique invoice identifier accepted by the function's validation."""
    return uuid.uuid4().hex.upper()


def demo_payload(invoice_id: str, simulate_io_ms: int = 0) -> dict[str, object]:
    """Build a fictional invoice; simulate_io_ms stands in for an ERP call."""
    payload: dict[str, object] = {
        "invoice_id": invoice_id,
        "issue_date": date.today().isoformat(),
        "customer_name": "University Demo Customer",
        "items": [
            {"sku": "consultation", "quantity": 2},
            {"sku": "analysis", "quantity": 1},
        ],
    }
    if simulate_io_ms:
        payload["simulate_io_ms"] = simulate_io_ms
    return payload


def generate_invoices(
    lambda_client: Any,
    count: int,
    parallel: int,
    output_dir: Path = OUTPUT_DIR,
) -> list[Path]:
    """Create unique demo invoices with at most parallel active Invoke calls."""
    if count < 1 or parallel < 1:
        raise ValueError("count and parallel must be positive integers")

    invoice_ids: set[str] = set()
    while len(invoice_ids) < count:
        invoice_ids.add(new_invoice_id())
    payloads = [demo_payload(invoice_id) for invoice_id in invoice_ids]
    output_dir.mkdir(parents=True, exist_ok=True)

    def invoke_and_save(payload: dict[str, object]) -> Path:
        result = invoke_invoice(lambda_client, payload)
        path = output_dir / result.filename
        path.write_bytes(result.pdf)
        return path

    with ThreadPoolExecutor(max_workers=min(parallel, count)) as executor:
        return list(executor.map(invoke_and_save, payloads))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate demo PDF invoices with AWS Lambda")
    parser.add_argument("--count", type=_positive_integer, default=1)
    parser.add_argument("--parallel", type=_positive_integer, default=1)
    args = parser.parse_args(argv)

    try:
        lambda_client = make_lambda_client(max_pool_connections=args.parallel)
        for path in generate_invoices(lambda_client, args.count, args.parallel):
            print(path)
        return 0
    except Exception as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
