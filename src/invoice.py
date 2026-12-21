"""Validation and deterministic pricing for demo invoices."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
import re


_INVOICE_FIELDS = frozenset({"invoice_id", "issue_date", "customer_name", "items"})
_ITEM_FIELDS = frozenset({"sku", "quantity"})
_CATALOG = {
    "consultation": ("Consultation", 3000),
    "analysis": ("Data analysis report", 5050),
}
_INVOICE_ID_PATTERN = re.compile(r"[A-Z0-9-]{1,32}\Z", re.ASCII)
_DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z", re.ASCII)


@dataclass(frozen=True)
class InvoiceLine:
    """A validated invoice line with all monetary values stored in cents."""

    sku: str
    description: str
    quantity: int
    unit_price_cents: int
    line_total_cents: int


@dataclass(frozen=True)
class PricedInvoice:
    """An immutable, validated invoice with integer-cent totals."""

    invoice_id: str
    issue_date: str
    customer_name: str
    lines: tuple[InvoiceLine, ...]
    subtotal_cents: int
    tax_cents: int
    total_cents: int


def build_invoice(payload: Mapping[str, object]) -> PricedInvoice:
    """Validate an invoice payload and price it using the fixed demo catalog."""
    if not isinstance(payload, Mapping):
        raise ValueError("Invoice payload must be an object")
    if set(payload) != _INVOICE_FIELDS:
        raise ValueError("Invoice payload must contain exactly the required fields")

    invoice_id = payload["invoice_id"]
    if not isinstance(invoice_id, str) or not _INVOICE_ID_PATTERN.fullmatch(invoice_id):
        raise ValueError("invoice_id must contain 1 to 32 uppercase letters, digits, or hyphens")

    issue_date = payload["issue_date"]
    if not isinstance(issue_date, str) or not _DATE_PATTERN.fullmatch(issue_date):
        raise ValueError("issue_date must use YYYY-MM-DD format")
    try:
        date.fromisoformat(issue_date)
    except ValueError as error:
        raise ValueError("issue_date must be a valid calendar date") from error

    customer_name = payload["customer_name"]
    if (
        not isinstance(customer_name, str)
        or not 1 <= len(customer_name) <= 80
        or any(character < " " or character > "~" for character in customer_name)
    ):
        raise ValueError("customer_name must be 1 to 80 printable ASCII characters")

    items = payload["items"]
    if not isinstance(items, list) or not 1 <= len(items) <= 20:
        raise ValueError("items must contain between 1 and 20 entries")

    lines = []
    for item in items:
        if not isinstance(item, Mapping) or set(item) != _ITEM_FIELDS:
            raise ValueError("Each item must contain exactly sku and quantity")

        sku = item["sku"]
        if not isinstance(sku, str) or sku not in _CATALOG:
            raise ValueError("sku is not present in the demo catalog")

        quantity = item["quantity"]
        if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= 100:
            raise ValueError("quantity must be an integer from 1 to 100")

        description, unit_price_cents = _CATALOG[sku]
        lines.append(
            InvoiceLine(
                sku=sku,
                description=description,
                quantity=quantity,
                unit_price_cents=unit_price_cents,
                line_total_cents=unit_price_cents * quantity,
            )
        )

    priced_lines = tuple(lines)
    subtotal_cents = sum(line.line_total_cents for line in priced_lines)
    tax_cents = (subtotal_cents * 2100 + 5000) // 10000
    return PricedInvoice(
        invoice_id=invoice_id,
        issue_date=issue_date,
        customer_name=customer_name,
        lines=priced_lines,
        subtotal_cents=subtotal_cents,
        tax_cents=tax_cents,
        total_cents=subtotal_cents + tax_cents,
    )


def render_invoice_pdf(invoice: PricedInvoice) -> bytes:
    """Render a validated demo invoice as one uncompressed A4 PDF page."""
    def money(cents: int) -> str:
        return f"EUR {cents // 100}.{cents % 100:02d}"

    commands = []

    def draw(text: str, x: int, y: int, size: int = 10) -> None:
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"BT /F1 {size} Tf {x} {y} Td ({escaped}) Tj ET")

    draw("INVOICE", 50, 790, 20)
    draw(f"Invoice ID: {invoice.invoice_id}", 50, 760)
    draw(f"Issue date: {invoice.issue_date}", 50, 742)
    draw("Customer:", 50, 714)
    for index, start in enumerate(range(0, len(invoice.customer_name), 42)):
        draw(invoice.customer_name[start : start + 42], 50, 694 - index * 15)

    draw("Description", 50, 644)
    draw("Qty", 292, 644)
    draw("Unit price", 350, 644)
    draw("Line total", 470, 644)
    for index, line in enumerate(invoice.lines):
        y = 623 - index * 18
        draw(line.description, 50, y)
        draw(str(line.quantity), 292, y)
        draw(money(line.unit_price_cents), 350, y)
        draw(money(line.line_total_cents), 470, y)

    draw("Subtotal", 350, 207)
    draw(money(invoice.subtotal_cents), 470, 207)
    draw("VAT 21%", 350, 188)
    draw(money(invoice.tax_cents), 470, 188)
    draw("Total", 350, 160, 12)
    draw(money(invoice.total_cents), 470, 160, 12)

    stream = "\n".join(commands).encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595.28 841.89] "
         b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{number} 0 obj\n".encode("ascii"))
        pdf.extend(body)
        pdf.extend(b"\nendobj\n")

    xref_offset = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return bytes(pdf)
