"""A classic always-on server running the same invoice logic as the Lambda.

This is the comparison baseline for the burst demonstration. It imports
``build_invoice`` and ``render_invoice_pdf`` from ``src/invoice.py`` — the very
same code the Lambda runs — and answers with the very same JSON shape. One
process, one request at a time, exactly how a small service is first deployed.

The point of the demo is that nothing here is unfair or artificially slow: the
business logic is identical, so every difference in the measurements comes from
the execution model alone.
"""

import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sys
import time
import uuid


sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from invoice import build_invoice, render_invoice_pdf  # noqa: E402


MAX_REQUEST_BYTES = 16 * 1024
MAX_SIMULATED_IO_MS = 5000

# Process-level state, mirroring the Lambda's execution-environment telemetry.
INSTANCE_ID = uuid.uuid4().hex[:8].upper()
STARTED_AT = time.perf_counter()
_state = {"cold": True, "invocations": 0}


class InvoiceHandler(BaseHTTPRequestHandler):
    """Answer POST /invoices with the same payload shape the Lambda returns."""

    server_version = "ClassicInvoiceServer/1.0"

    def log_message(self, fmt: str, *args: object) -> None:
        """Stay quiet; per-request logging would itself distort the burst."""

    def do_GET(self) -> None:
        if self.path != "/health":
            self._send_json(404, {"ok": False, "error": {"code": "not_found"}})
            return
        self._send_json(200, {"ok": True, "instance_id": INSTANCE_ID,
                              "invocations": _state["invocations"]})

    def do_POST(self) -> None:
        if self.path != "/invoices":
            self._send_json(404, {"ok": False, "error": {"code": "not_found"}})
            return

        try:
            content_length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send_json(400, {"ok": False, "error": {"code": "bad_length"}})
            return
        if not 1 <= content_length <= MAX_REQUEST_BYTES:
            self._send_json(413, {"ok": False, "error": {"code": "too_large"}})
            return

        started = time.perf_counter()
        was_cold = _state["cold"]
        init_ms = round((started - STARTED_AT) * 1000, 1) if was_cold else 0.0
        _state["cold"] = False
        _state["invocations"] += 1
        invocations = _state["invocations"]

        def meta(outcome: str) -> dict[str, object]:
            return {
                "instance_id": INSTANCE_ID,
                "cold_start": was_cold,
                "init_ms": init_ms,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                "invocations": invocations,
                "request_id": f"local-{invocations}",
                "memory_mb": 0,
                "outcome": outcome,
            }

        try:
            payload = json.loads(self.rfile.read(content_length))
            if not isinstance(payload, dict):
                raise ValueError("payload must be an object")
            simulate_io_ms = payload.pop("simulate_io_ms", 0)
            if (
                isinstance(simulate_io_ms, bool)
                or not isinstance(simulate_io_ms, int)
                or not 0 <= simulate_io_ms <= MAX_SIMULATED_IO_MS
            ):
                raise ValueError("simulate_io_ms must be an integer from 0 to 5000")
            invoice = build_invoice(payload)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            self._send_json(400, {"ok": False, "error": {"code": "invalid_invoice"},
                                  "meta": meta("invalid_invoice")})
            return

        if simulate_io_ms:
            time.sleep(simulate_io_ms / 1000)

        pdf = render_invoice_pdf(invoice)
        self._send_json(200, {
            "ok": True,
            "invoice_id": invoice.invoice_id,
            "filename": f"invoice-{invoice.invoice_id}.pdf",
            "content_type": "application/pdf",
            "pdf_base64": base64.b64encode(pdf).decode("ascii"),
            "meta": meta("ok"),
        })

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # The client gave up waiting in the queue. That is a demo result,
            # not a server fault, so it must not take the process down.
            pass


class ClassicInvoiceServer(HTTPServer):
    """One request at a time, with a backlog deep enough to show queueing.

    HTTPServer, unlike ThreadingHTTPServer, serves requests sequentially — the
    single-process model the demo compares against. The default listen backlog
    of five would make surplus connections be refused outright; a deeper
    backlog makes them wait instead, which is the more honest comparison and
    the behaviour the latency histogram is meant to show.
    """

    allow_reuse_address = True
    request_queue_size = 256


def main() -> int:
    port = int(os.environ.get("PORT", "8080"))
    server = ClassicInvoiceServer(("0.0.0.0", port), InvoiceHandler)
    print(f"Classic invoice server on port {port}, instance {INSTANCE_ID}, one request at a time.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nClassic invoice server stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
