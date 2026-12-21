import dataclasses
import re
import unittest

import invoice


VALID_PAYLOAD = {
    "invoice_id": "INV-2026-10",
    "issue_date": "2026-10-18",
    "customer_name": "Example Customer",
    "items": [
        {"sku": "consultation", "quantity": 2},
        {"sku": "analysis", "quantity": 1},
    ],
}


class BuildInvoiceTests(unittest.TestCase):
    def test_build_invoice_computes_tax_half_up(self):
        priced = invoice.build_invoice(VALID_PAYLOAD)

        self.assertEqual(priced.subtotal_cents, 11050)
        self.assertEqual(priced.tax_cents, 2321)
        self.assertEqual(priced.total_cents, 13371)
        self.assertEqual(priced.invoice_id, "INV-2026-10")
        self.assertEqual(priced.issue_date, "2026-10-18")
        self.assertEqual(priced.customer_name, "Example Customer")
        self.assertEqual(
            priced.lines,
            (
                invoice.InvoiceLine("consultation", "Consultation", 2, 3000, 6000),
                invoice.InvoiceLine("analysis", "Data analysis report", 1, 5050, 5050),
            ),
        )
        self.assertIsInstance(priced, invoice.PricedInvoice)
        self.assertIsInstance(priced.lines, tuple)

    def test_build_invoice_rejects_unknown_sku(self):
        payload = {**VALID_PAYLOAD, "items": [{"sku": "unknown", "quantity": 1}]}

        with self.assertRaises(ValueError):
            invoice.build_invoice(payload)

    def test_build_invoice_rejects_missing_or_extra_fields(self):
        missing = dict(VALID_PAYLOAD)
        del missing["customer_name"]
        extra = {**VALID_PAYLOAD, "currency": "EUR"}

        for payload in (missing, extra):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    invoice.build_invoice(payload)

        missing_item_field = {
            **VALID_PAYLOAD,
            "items": [{"sku": "consultation"}],
        }
        extra_item_field = {
            **VALID_PAYLOAD,
            "items": [{"sku": "consultation", "quantity": 1, "price": 3000}],
        }
        for payload in (missing_item_field, extra_item_field):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    invoice.build_invoice(payload)

    def test_build_invoice_rejects_invalid_iso_date(self):
        for issue_date in ("2026-2-08", "2026-02-30", "18-10-2026"):
            with self.subTest(issue_date=issue_date):
                with self.assertRaises(ValueError):
                    invoice.build_invoice({**VALID_PAYLOAD, "issue_date": issue_date})

    def test_build_invoice_rejects_invalid_customer_name(self):
        for customer_name in ("", " " * 81, "Jos\N{LATIN SMALL LETTER E WITH ACUTE}"):
            with self.subTest(customer_name=customer_name):
                with self.assertRaises(ValueError):
                    invoice.build_invoice({**VALID_PAYLOAD, "customer_name": customer_name})

    def test_build_invoice_rejects_empty_items(self):
        with self.assertRaises(ValueError):
            invoice.build_invoice({**VALID_PAYLOAD, "items": []})

    def test_build_invoice_rejects_more_than_20_items(self):
        payload = {
            **VALID_PAYLOAD,
            "items": [{"sku": "consultation", "quantity": 1}] * 21,
        }

        with self.assertRaises(ValueError):
            invoice.build_invoice(payload)

    def test_build_invoice_rejects_invalid_quantity(self):
        for quantity in (0, 101, True, 1.0, "1"):
            with self.subTest(quantity=quantity):
                payload = {
                    **VALID_PAYLOAD,
                    "items": [{"sku": "consultation", "quantity": quantity}],
                }
                with self.assertRaises(ValueError):
                    invoice.build_invoice(payload)

    def test_invoice_dataclasses_are_immutable(self):
        priced = invoice.build_invoice(VALID_PAYLOAD)

        self.assertTrue(dataclasses.is_dataclass(priced))
        self.assertTrue(dataclasses.is_dataclass(priced.lines[0]))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            priced.total_cents = 0
        with self.assertRaises(dataclasses.FrozenInstanceError):
            priced.lines[0].quantity = 0


class RenderInvoicePdfTests(unittest.TestCase):
    def test_render_invoice_pdf_contains_header_and_total(self):
        self.assertTrue(hasattr(invoice, "render_invoice_pdf"))
        pdf = invoice.render_invoice_pdf(invoice.build_invoice(VALID_PAYLOAD))

        self.assertIsInstance(pdf, bytes)
        self.assertTrue(pdf.startswith(b"%PDF-1.4\n"))
        self.assertGreater(len(pdf), 0)

        startxref = re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", pdf)
        self.assertIsNotNone(startxref)
        xref_offset = int(startxref.group(1))
        self.assertTrue(pdf[xref_offset:].startswith(b"xref\n"))
        xref = re.match(rb"xref\n0 (\d+)\n", pdf[xref_offset:])
        self.assertIsNotNone(xref)
        object_count = int(xref.group(1))
        self.assertEqual(object_count, 6)
        entries = pdf[xref_offset + xref.end():].splitlines()[:object_count]
        self.assertEqual(entries[0], b"0000000000 65535 f ")
        for number, entry in enumerate(entries[1:], start=1):
            self.assertRegex(entry, rb"^\d{10} 00000 n $")
            self.assertTrue(pdf[int(entry[:10]) :].startswith(f"{number} 0 obj\n".encode()))
        self.assertRegex(pdf[xref_offset:], rb"trailer\s*<<\s*/Size 6\s*/Root 1 0 R\s*>>")

        self.assertIn(b"/MediaBox [0 0 595.28 841.89]", pdf)
        self.assertIn(b"/BaseFont /Helvetica", pdf)
        stream_match = re.search(rb"/Length (\d+)\s*>>\s*stream\n(.*?)\nendstream", pdf, re.S)
        self.assertIsNotNone(stream_match)
        content = stream_match.group(2)
        self.assertEqual(len(content), int(stream_match.group(1)))
        for expected in (
            b"INVOICE",
            b"INV-2026-10",
            b"2026-10-18",
            b"Example Customer",
            b"Consultation",
            b"Data analysis report",
            b"EUR 110.50",
            b"EUR 23.21",
            b"EUR 133.71",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, content)

    def test_render_invoice_pdf_escapes_pdf_string_delimiters(self):
        payload = {**VALID_PAYLOAD, "customer_name": "ACME (North) \\ Branch"}

        pdf = invoice.render_invoice_pdf(invoice.build_invoice(payload))

        self.assertIn(b"(ACME \\(North\\) \\\\ Branch) Tj", pdf)

    def test_render_invoice_pdf_preserves_printable_customer_spaces(self):
        payload = {**VALID_PAYLOAD, "customer_name": "  ACME  "}

        pdf = invoice.render_invoice_pdf(invoice.build_invoice(payload))

        self.assertIn(b"(  ACME  ) Tj", pdf)


if __name__ == "__main__":
    unittest.main()
