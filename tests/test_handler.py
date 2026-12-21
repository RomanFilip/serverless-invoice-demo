import base64
import importlib
import logging
import traceback
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import handler


VALID_PAYLOAD = {
    "invoice_id": "INV-2026-10",
    "issue_date": "2026-10-18",
    "customer_name": "Private Example Customer",
    "items": [
        {"sku": "consultation", "quantity": 2},
        {"sku": "analysis", "quantity": 1},
    ],
}
CONTEXT = SimpleNamespace(aws_request_id="request-123")


class LambdaHandlerTests(unittest.TestCase):
    def test_handler_enables_info_logging_on_cold_start(self):
        root_logger = logging.getLogger()
        previous_level = root_logger.level
        try:
            root_logger.setLevel(logging.WARNING)
            importlib.reload(handler)
            self.assertEqual(root_logger.level, logging.INFO)
        finally:
            root_logger.setLevel(previous_level)

    def test_lambda_handler_returns_base64_pdf(self):
        with self.assertLogs("handler", level="INFO") as captured:
            response = handler.lambda_handler(VALID_PAYLOAD, CONTEXT)

        self.assertEqual(
            set(response),
            {"ok", "invoice_id", "filename", "content_type", "pdf_base64", "meta"},
        )
        self.assertIs(response["ok"], True)
        self.assertEqual(response["invoice_id"], "INV-2026-10")
        self.assertEqual(response["filename"], "invoice-INV-2026-10.pdf")
        self.assertEqual(response["content_type"], "application/pdf")
        self.assertTrue(base64.b64decode(response["pdf_base64"], validate=True).startswith(b"%PDF-"))
        log = "\n".join(captured.output)
        for expected in ("request-123", "INV-2026-10", "item_count=2", "outcome=ok"):
            self.assertIn(expected, log)
        self.assertNotIn("Private Example Customer", log)
        self.assertNotIn("%PDF-", log)

    def test_lambda_handler_returns_invalid_invoice(self):
        payload = {**VALID_PAYLOAD, "items": [{"sku": "missing", "quantity": 1}]}

        with self.assertLogs("handler", level="INFO") as captured:
            response = handler.lambda_handler(payload, CONTEXT)

        self.assertIs(response["ok"], False)
        self.assertEqual(response["error"], {"code": "invalid_invoice"})
        self.assertEqual(response["meta"]["outcome"], "invalid_invoice")
        log = "\n".join(captured.output)
        self.assertIn("request-123", log)
        self.assertIn("outcome=invalid_invoice", log)
        self.assertNotIn("Private Example Customer", log)
        self.assertNotIn("missing", log)

    def test_lambda_handler_rethrows_unexpected_render_error(self):
        with patch.object(
            handler,
            "render_invoice_pdf",
            side_effect=RuntimeError("Private Example Customer rendering failed"),
        ):
            with self.assertLogs("handler", level="ERROR") as captured:
                with self.assertRaises(RuntimeError) as caught:
                    handler.lambda_handler(VALID_PAYLOAD, CONTEXT)

        self.assertNotIn("Private Example Customer", str(caught.exception))
        self.assertNotIn(
            "Private Example Customer",
            "".join(traceback.format_exception(caught.exception)),
        )
        self.assertEqual(len(captured.output), 1)
        self.assertIn(
            "ERROR:handler:request_id=request-123 outcome=error error_type=RuntimeError",
            captured.output[0],
        )

    def test_lambda_handler_rejects_pdf_over_4_mib(self):
        with patch.object(handler, "render_invoice_pdf", return_value=b"x" * (4 * 1024 * 1024 + 1)):
            with self.assertLogs("handler", level="INFO") as captured:
                response = handler.lambda_handler(VALID_PAYLOAD, CONTEXT)

        self.assertIs(response["ok"], False)
        self.assertEqual(response["error"], {"code": "pdf_too_large"})
        self.assertEqual(response["meta"]["outcome"], "pdf_too_large")
        log = "\n".join(captured.output)
        self.assertIn("request-123", log)
        self.assertIn("INV-2026-10", log)
        self.assertIn("outcome=pdf_too_large", log)
        self.assertNotIn("Private Example Customer", log)


class ExecutionEnvironmentTelemetryTests(unittest.TestCase):
    """Cover the ``meta`` block the cold-start demonstration depends on."""

    def setUp(self):
        # Reloading the module recreates the execution-environment state, which
        # is how a real cold start presents itself to our code.
        importlib.reload(handler)

    def test_first_invocation_is_cold_and_later_ones_are_warm(self):
        with self.assertLogs("handler", level="INFO"):
            first = handler.lambda_handler(VALID_PAYLOAD, CONTEXT)["meta"]
            second = handler.lambda_handler(VALID_PAYLOAD, CONTEXT)["meta"]

        self.assertIs(first["cold_start"], True)
        self.assertIs(second["cold_start"], False)
        self.assertGreater(first["init_ms"], 0)
        self.assertEqual(second["init_ms"], 0.0)
        self.assertEqual((first["invocations"], second["invocations"]), (1, 2))
        self.assertEqual(first["instance_id"], second["instance_id"])
        self.assertRegex(first["instance_id"], r"\A[0-9A-F]{8}\Z")

    def test_reload_creates_a_new_instance_id(self):
        with self.assertLogs("handler", level="INFO"):
            before = handler.lambda_handler(VALID_PAYLOAD, CONTEXT)["meta"]["instance_id"]
            importlib.reload(handler)
            after = handler.lambda_handler(VALID_PAYLOAD, CONTEXT)["meta"]["instance_id"]

        self.assertNotEqual(before, after)

    def test_simulated_io_delays_the_response_without_reaching_the_invoice(self):
        payload = {**VALID_PAYLOAD, "simulate_io_ms": 120}

        with self.assertLogs("handler", level="INFO"):
            response = handler.lambda_handler(payload, CONTEXT)

        self.assertIs(response["ok"], True)
        self.assertGreaterEqual(response["meta"]["duration_ms"], 120)

    def test_invalid_simulated_io_is_rejected_as_an_invalid_invoice(self):
        for value in (-1, 5001, "200", True):
            with self.subTest(value=value):
                with self.assertLogs("handler", level="INFO"):
                    response = handler.lambda_handler({**VALID_PAYLOAD, "simulate_io_ms": value}, CONTEXT)
                self.assertEqual(response["error"], {"code": "invalid_invoice"})


if __name__ == "__main__":
    unittest.main()
