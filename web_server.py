"""Serve the local invoice demo and forward form submissions to AWS Lambda."""

import argparse
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import sys
import time
from typing import Any

from main import DEFAULT_FUNCTION_NAME, DEFAULT_REGION, invoke_invoice, make_lambda_client


DEFAULT_PORT = 8000
# The maximum burst size the page's burst button can send. The boto3 connection
# pool is sized at MAX_BURST_SIZE * 2 so that a burst does not queue in the client,
# allowing us to measure Lambda's actual scaling, not the client's queueing.
MAX_BURST_SIZE = 50
MAX_REQUEST_BYTES = 16 * 1024
WEB_DIR = Path(__file__).resolve().parent / "web"
_LOGGER = logging.getLogger(__name__)


class InvoiceRequestHandler(BaseHTTPRequestHandler):
    """Serve one static page and a same-origin endpoint for invoice PDFs."""

    server_version = "InvoiceDemo/1.0"

    def do_GET(self) -> None:
        if self.path not in ("/", "/index.html"):
            self.send_error(404)
            return

        try:
            page = (WEB_DIR / "index.html").read_bytes()
        except OSError:
            _LOGGER.exception("Could not read the invoice web page")
            self.send_error(500)
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(page)

    def do_POST(self) -> None:
        if self.path != "/api/invoices":
            self._send_json(404, {"error": "Endpoint not found."})
            return

        if self.headers.get_content_type() != "application/json":
            self._send_json(415, {"error": "Send invoice data as JSON."})
            return

        try:
            content_length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send_json(400, {"error": "A valid Content-Length header is required."})
            return

        if not 1 <= content_length <= MAX_REQUEST_BYTES:
            self._send_json(413, {"error": "The invoice request is empty or too large."})
            return

        try:
            payload = json.loads(self.rfile.read(content_length))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"error": "The request body is not valid JSON."})
            return

        if not isinstance(payload, dict):
            self._send_json(400, {"error": "The invoice request must be a JSON object."})
            return

        started = time.perf_counter()
        try:
            result = invoke_invoice(self.server.lambda_client, payload)
        except ValueError as error:
            self._send_json(400, {"error": str(error)})
            return
        except RuntimeError as error:
            if "invalid_invoice" in str(error):
                self._send_json(400, {"error": "Please check the invoice details."})
                return
            _LOGGER.exception("Lambda returned an invalid invoice response")
            self._send_json(502, {"error": "Lambda did not return a valid PDF. Check the terminal."})
            return
        except Exception:
            _LOGGER.exception("Could not invoke the invoice Lambda")
            self._send_json(502, {"error": "Could not reach Lambda. Check AWS credentials and the terminal."})
            return

        # The PDF travels as Base64 inside JSON so the page can show the
        # execution-environment telemetry next to the download link.
        self._send_json(200, {
            "ok": True,
            "filename": result.filename,
            "pdf_base64": base64.b64encode(result.pdf).decode("ascii"),
            "meta": result.meta.as_dict(),
            "round_trip_ms": round((time.perf_counter() - started) * 1000, 1),
        })

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)


class InvoiceDemoServer(ThreadingHTTPServer):
    """Keep one reusable boto3 client for local browser requests."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address: tuple[str, int], lambda_client: Any) -> None:
        self.lambda_client = lambda_client
        super().__init__(address, InvoiceRequestHandler)


def _positive_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("port must be an integer from 1 to 65535") from error
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be an integer from 1 to 65535")
    return port


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the local invoice PDF web demo")
    parser.add_argument("--port", type=_positive_port, default=DEFAULT_PORT)
    args = parser.parse_args(argv)

    try:
        region = os.environ.get("AWS_DEFAULT_REGION", DEFAULT_REGION)
        function_name = os.environ.get("INVOICE_LAMBDA_NAME", DEFAULT_FUNCTION_NAME)
        lambda_client = make_lambda_client(region, max_pool_connections=MAX_BURST_SIZE * 2)
        with InvoiceDemoServer(("127.0.0.1", args.port), lambda_client) as server:
            print(f"Invoice demo ready at http://127.0.0.1:{args.port}")
            print(f"Invoking {function_name} in {region}; press Ctrl+C to stop.")
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                print("\nInvoice demo stopped.")
        return 0
    except Exception as error:
        print(f"Could not start the invoice demo: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
