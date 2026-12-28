"""A paid registration's receipt (design 7.24, D-201): its lines and a small
one-page PDF, drawn on each request (nothing stored). The PDF is written by
hand in plain PDF 1.4 with the built-in Helvetica, so no PDF library is
needed; text is kept to Latin-1. English only, like certificates."""

from django.utils import timezone

from .models import ProgrammeRegistration

CHANNELS = {"card": "Card", "mobile_money": "Mobile money", "bank": "Bank", "bank_transfer": "Bank transfer",
            "ussd": "USSD", "qr": "QR"}


def payment_method(r: ProgrammeRegistration) -> str:
    channel = r.payment_channel or ""
    return CHANNELS.get(channel, channel.replace("_", " ").capitalize()) or "Online payment"


def lines(r: ProgrammeRegistration) -> list[dict]:
    return r.price_lines or [{"kind": "fee", "id": None, "label": "Registration", "unit_amount_minor": r.amount_minor,
                              "quantity": 1, "amount_minor": r.amount_minor}]


def money(currency: str, minor: int | None) -> str:
    return f"{currency} {(minor or 0) / 100:,.2f}"


def _text(value: str) -> str:
    value = value.encode("latin-1", "replace").decode("latin-1")
    return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def render_pdf(r: ProgrammeRegistration) -> bytes:
    """An A5 portrait receipt."""
    width, height = 420, 595
    left, right = 40, width - 40
    ops: list[str] = []

    def write(x, y, text, size=10, bold=False, align_right=False):
        font = "F2" if bold else "F1"
        text = _text(text)
        if align_right:
            # Helvetica averages about half the font size per character.
            x = x - len(text) * size * (0.55 if bold else 0.5)
        ops.append(f"BT /{font} {size} Tf {x:.1f} {y:.1f} Td ({text}) Tj ET")

    def rule(y):
        ops.append(f"0.86 0.9 0.97 RG {left} {y} m {right} {y} l S")

    def row(y, label, value, strong=False):
        write(left, y, label)
        write(right, y, value, bold=strong, align_right=True)

    y = height - 56
    write(left, y, "JAN COSMIC FOUNDATION", 13, bold=True)
    write(right, y + 6, "Receipt", 9, align_right=True)
    write(right, y - 8, r.receipt_number or "", 12, bold=True, align_right=True)
    y -= 30
    rule(y)
    y -= 22
    paid = timezone.localtime(r.paid_at) if r.paid_at else None
    row(y, "Paid on", f"{paid.day} {paid:%b %Y, %H:%M}" if paid else "-", True)
    y -= 18
    row(y, "Method", payment_method(r), True)
    y -= 18
    row(y, "Registration", r.reference, True)
    y -= 18
    row(y, "Programme", r.programme.title[:48], True)
    y -= 14
    rule(y)
    y -= 22
    for line in lines(r):
        label = line["label"] + (f" x {line['quantity']}" if int(line.get("quantity") or 1) > 1 else "")
        row(y, label[:60], money(r.currency, line["amount_minor"]))
        y -= 18
    rule(y + 4)
    y -= 22
    write(left, y, "Total paid", 12, bold=True)
    write(right, y, money(r.currency, r.amount_paid_minor or r.amount_minor), 14, bold=True, align_right=True)
    write(left, 48, "Jan Cosmic Foundation - Accra, Ghana", 8)
    write(left, 36, "Refunds and changes are handled by your centre.", 8)

    stream = "\n".join(ops).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
        f"/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        f"<< /Title ({_text('Receipt ' + (r.receipt_number or ''))}) /Author (Jan Cosmic Foundation) >>".encode("latin-1"),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info {len(objects)} 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)
