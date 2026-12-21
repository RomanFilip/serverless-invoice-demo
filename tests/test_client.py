"""Tests for the local Lambda invoice client."""

import base64
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from main import generate_invoices, invoke_invoice, main, make_lambda_client


class FakeLambdaClient:
    def __init__(self, response):
        self.response = response
        self.invocation = None

    def invoke(self, **kwargs):
        self.invocation = kwargs
        return self.response


def lambda_response(body, **overrides):
    response = {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(body).encode("utf-8"))}
    response.update(overrides)
    return response


class InvokeInvoiceTests(unittest.TestCase):
    def setUp(self):
        environment = mock.patch.dict(os.environ, {"INVOICE_LAMBDA_NAME": "invoice-pdf-generator"})
        environment.start()
        self.addCleanup(environment.stop)
        self.payload = {
            "invoice_id": "DEMO-1",
            "issue_date": "2026-10-18",
            "customer_name": "Demo Customer",
            "items": [{"sku": "consultation", "quantity": 2}],
        }

    def test_invoke_invoice_decodes_pdf(self):
        pdf = b"%PDF-1.4\nexample"
        client = FakeLambdaClient(lambda_response({
            "ok": True,
            "invoice_id": "DEMO-1",
            "filename": "invoice-DEMO-1.pdf",
            "content_type": "application/pdf",
            "pdf_base64": base64.b64encode(pdf).decode("ascii"),
        }))

        result = invoke_invoice(client, self.payload)

        self.assertEqual((result.filename, result.pdf), ("invoice-DEMO-1.pdf", pdf))
        self.assertEqual(client.invocation["InvocationType"], "RequestResponse")
        self.assertEqual(client.invocation["FunctionName"], "invoice-pdf-generator")
        self.assertEqual(json.loads(client.invocation["Payload"]), self.payload)

    def test_invoke_invoice_reads_execution_environment_telemetry(self):
        client = FakeLambdaClient(lambda_response({
            "ok": True,
            "invoice_id": "DEMO-1",
            "filename": "invoice-DEMO-1.pdf",
            "content_type": "application/pdf",
            "pdf_base64": base64.b64encode(b"%PDF-1.4\nexample").decode("ascii"),
            "meta": {
                "instance_id": "A1B2C3D4",
                "cold_start": True,
                "init_ms": 318.5,
                "duration_ms": 4.2,
                "invocations": 1,
                "request_id": "request-123",
                "memory_mb": 512,
            },
        }))

        meta = invoke_invoice(client, self.payload).meta

        self.assertEqual(meta.instance_id, "A1B2C3D4")
        self.assertIs(meta.cold_start, True)
        self.assertEqual(meta.init_ms, 318.5)
        self.assertEqual(meta.invocations, 1)
        self.assertEqual(meta.memory_mb, 512)

    def test_invoke_invoice_tolerates_a_response_without_telemetry(self):
        client = FakeLambdaClient(lambda_response({
            "ok": True,
            "invoice_id": "DEMO-1",
            "filename": "invoice-DEMO-1.pdf",
            "content_type": "application/pdf",
            "pdf_base64": base64.b64encode(b"%PDF-1.4\nexample").decode("ascii"),
        }))

        meta = invoke_invoice(client, self.payload).meta

        self.assertEqual(meta.instance_id, "unknown")
        self.assertIs(meta.cold_start, False)

    def test_invoke_invoice_raises_on_function_error(self):
        client = FakeLambdaClient(lambda_response(
            {"errorMessage": "Invoice generation failed"}, FunctionError="Unhandled"
        ))

        with self.assertRaisesRegex(RuntimeError, "Lambda function error"):
            invoke_invoice(client, self.payload)

    def test_invoke_invoice_raises_on_error_response(self):
        client = FakeLambdaClient(lambda_response({
            "ok": False, "error": {"code": "invalid_invoice"}
        }))

        with self.assertRaisesRegex(RuntimeError, "invalid_invoice"):
            invoke_invoice(client, self.payload)

    def test_invoke_invoice_rejects_invalid_base64(self):
        client = FakeLambdaClient(lambda_response({
            "ok": True,
            "invoice_id": "DEMO-1",
            "filename": "invoice-DEMO-1.pdf",
            "content_type": "application/pdf",
            "pdf_base64": "!!!",
        }))

        with self.assertRaisesRegex(RuntimeError, "Base64"):
            invoke_invoice(client, self.payload)

    def test_invoke_invoice_rejects_missing_base64(self):
        client = FakeLambdaClient(lambda_response({
            "ok": True,
            "invoice_id": "DEMO-1",
            "filename": "invoice-DEMO-1.pdf",
            "content_type": "application/pdf",
        }))

        with self.assertRaisesRegex(RuntimeError, "missing PDF Base64"):
            invoke_invoice(client, self.payload)

    def test_invoke_invoice_rejects_non_200_status(self):
        client = FakeLambdaClient(lambda_response({}, StatusCode=503))

        with self.assertRaisesRegex(RuntimeError, "503"):
            invoke_invoice(client, self.payload)

    def test_generate_invoices_saves_unique_pdfs_with_bounded_concurrency(self):
        class CountingLambdaClient:
            def __init__(self):
                self.lock = threading.Lock()
                self.active = 0
                self.peak = 0
                self.invoice_ids = []

            def invoke(self, **kwargs):
                request = json.loads(kwargs["Payload"])
                with self.lock:
                    self.active += 1
                    self.peak = max(self.peak, self.active)
                    self.invoice_ids.append(request["invoice_id"])
                time.sleep(0.02)
                with self.lock:
                    self.active -= 1
                return lambda_response({
                    "ok": True,
                    "invoice_id": request["invoice_id"],
                    "filename": f"invoice-{request['invoice_id']}.pdf",
                    "content_type": "application/pdf",
                    "pdf_base64": base64.b64encode(b"%PDF-1.4\nexample").decode("ascii"),
                })

        client = CountingLambdaClient()
        with tempfile.TemporaryDirectory() as temp_dir:
            paths = generate_invoices(client, count=6, parallel=3, output_dir=Path(temp_dir))
            self.assertEqual(len(paths), 6)
            self.assertEqual(len(set(paths)), 6)
            self.assertTrue(all(path.read_bytes().startswith(b"%PDF-") for path in paths))
        self.assertEqual(len(set(client.invoice_ids)), 6)
        self.assertGreater(client.peak, 1)
        self.assertLessEqual(client.peak, 3)

    def test_main_passes_cli_limits_to_one_client(self):
        lambda_client = object()
        with (
            mock.patch("main.make_lambda_client", return_value=lambda_client) as make_client,
            mock.patch("main.generate_invoices", return_value=[]) as generate,
        ):
            self.assertEqual(main(["--count", "10", "--parallel", "5"]), 0)

        make_client.assert_called_once_with(max_pool_connections=5)
        generate.assert_called_once_with(lambda_client, 10, 5)

    def test_make_lambda_client_sizes_the_pool_and_disables_retries(self):
        create_client = mock.Mock(return_value=object())
        fake_boto3 = SimpleNamespace(client=create_client)
        with (
            mock.patch.dict(sys.modules, {"boto3": fake_boto3}),
            mock.patch.dict(os.environ, {"AWS_DEFAULT_REGION": "eu-north-1"}),
        ):
            make_lambda_client(max_pool_connections=100)

        _, kwargs = create_client.call_args
        self.assertEqual(kwargs["region_name"], "eu-north-1")
        self.assertEqual(kwargs["config"].max_pool_connections, 100)
        self.assertEqual(kwargs["config"].retries, {"max_attempts": 1, "mode": "standard"})


if __name__ == "__main__":
    unittest.main()
