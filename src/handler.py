"""AWS Lambda entry point for the demo PDF invoice generator.

The handler also reports execution-environment telemetry (``meta``), which is
what makes the cold-start and burst demonstrations observable from the client.
Module-level state survives for the lifetime of one execution environment, so a
stable ``instance_id`` across responses proves the same container served them.
"""

import base64
import logging
import os
import time
import uuid

from invoice import build_invoice, render_invoice_pdf


logging.getLogger().setLevel(logging.INFO)
_LOGGER = logging.getLogger(__name__)
_MAX_PDF_BYTES = 4 * 1024 * 1024
_MAX_SIMULATED_IO_MS = 5000

# Execution-environment state. Created once per cold start, reused while warm.
_INSTANCE_ID = uuid.uuid4().hex[:8].upper()
_IMPORTED_AT = time.perf_counter()
_IS_COLD = True
_INVOCATIONS = 0


def _take_simulated_io_ms(event: dict[str, object]) -> tuple[dict[str, object], int]:
    """Split the optional demo-only delay off the invoice payload."""
    if not isinstance(event, dict) or "simulate_io_ms" not in event:
        return event, 0

    invoice_payload = {key: value for key, value in event.items() if key != "simulate_io_ms"}
    requested = event["simulate_io_ms"]
    if (
        isinstance(requested, bool)
        or not isinstance(requested, int)
        or not 0 <= requested <= _MAX_SIMULATED_IO_MS
    ):
        raise ValueError("simulate_io_ms must be an integer from 0 to 5000")
    return invoice_payload, requested


def lambda_handler(event: dict[str, object], context: object) -> dict[str, object]:
    """Validate an invoice, render its PDF, and return it as Base64 with telemetry."""
    global _IS_COLD, _INVOCATIONS

    started = time.perf_counter()
    was_cold = _IS_COLD
    # Time from module import to the first handler entry. The authoritative
    # cold-start cost is `Init Duration` in the CloudWatch REPORT line; this is
    # the part of it our own code can observe.
    init_ms = round((started - _IMPORTED_AT) * 1000, 1) if was_cold else 0.0
    _IS_COLD = False
    _INVOCATIONS += 1
    invocations = _INVOCATIONS
    request_id = getattr(context, "aws_request_id", "unknown")

    def meta(outcome: str) -> dict[str, object]:
        return {
            "instance_id": _INSTANCE_ID,
            "cold_start": was_cold,
            "init_ms": init_ms,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "invocations": invocations,
            "request_id": request_id,
            "memory_mb": int(os.environ.get("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "0")),
            "outcome": outcome,
        }

    def log(outcome: str, invoice_id: str, item_count: object) -> None:
        _LOGGER.info(
            "request_id=%s invoice_id=%s item_count=%s outcome=%s "
            "instance_id=%s cold_start=%s init_ms=%s invocations=%s",
            request_id,
            invoice_id,
            item_count,
            outcome,
            _INSTANCE_ID,
            was_cold,
            init_ms,
            invocations,
        )

    try:
        try:
            invoice_payload, simulated_io_ms = _take_simulated_io_ms(event)
            invoice = build_invoice(invoice_payload)
        except ValueError:
            log("invalid_invoice", "-", "-")
            return {"ok": False, "error": {"code": "invalid_invoice"}, "meta": meta("invalid_invoice")}

        # Stands in for the ERP or payment-gateway call a real invoicing service
        # would make. Defaults to 0 so the cold-start demo stays unpolluted.
        if simulated_io_ms:
            time.sleep(simulated_io_ms / 1000)

        if len(pdf := render_invoice_pdf(invoice)) > _MAX_PDF_BYTES:
            log("pdf_too_large", invoice.invoice_id, len(invoice.lines))
            return {"ok": False, "error": {"code": "pdf_too_large"}, "meta": meta("pdf_too_large")}

        log("ok", invoice.invoice_id, len(invoice.lines))
        return {
            "ok": True,
            "invoice_id": invoice.invoice_id,
            "filename": f"invoice-{invoice.invoice_id}.pdf",
            "content_type": "application/pdf",
            "pdf_base64": base64.b64encode(pdf).decode("ascii"),
            "meta": meta("ok"),
        }
    except Exception as error:
        _LOGGER.error(
            "request_id=%s outcome=error error_type=%s instance_id=%s",
            request_id,
            type(error).__name__,
            _INSTANCE_ID,
        )
        raise RuntimeError("Invoice generation failed") from None
