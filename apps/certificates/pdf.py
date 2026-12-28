"""
A certificate as a one-page A4 PDF, written by hand: the standard PDF fonts
(Helvetica) need no font files and no PDF library. Text is centred using the
fonts' published widths; a long line is set smaller until it fits.
"""

from django.conf import settings
from django.utils import formats

from .models import Certificate

WIDTH, HEIGHT = 595.28, 841.89
TEXT_WIDTH = 470

_ASCII = list(range(32, 127))
_REGULAR = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, *[556] * 10, 278, 278,
            584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667,
            778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556,
            278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500,
            334, 260, 334, 584]
_BOLD = [278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278, *[556] * 10, 333, 333, 584,
         584, 584, 611, 975, 722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833, 722, 778, 667, 778, 722,
         667, 611, 722, 667, 944, 667, 667, 611, 333, 278, 333, 584, 556, 333, 556, 611, 556, 611, 556, 333, 611, 611,
         278, 278, 556, 278, 889, 611, 611, 611, 611, 389, 556, 333, 611, 556, 778, 556, 556, 500, 389, 280, 389, 584]
WIDTHS = {"F1": dict(zip(_ASCII, _REGULAR)), "F2": dict(zip(_ASCII, _BOLD))}

NAVY, BODY, META, GOLD = (0.04, 0.11, 0.30), (0.16, 0.23, 0.40), (0.40, 0.45, 0.60), (0.91, 0.78, 0.48)


def _encode(text: str) -> bytes:
    raw = text.encode("cp1252", errors="replace")
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def _width(text: str, font: str, size: float) -> float:
    widths = WIDTHS[font]
    return sum(widths.get(b, 556) for b in text.encode("cp1252", errors="replace")) * size / 1000


def _centred(text: str, y: float, font: str, size: float, colour) -> bytes:
    while size > 8 and _width(text, font, size) > TEXT_WIDTH:
        size -= 1
    x = (WIDTH - _width(text, font, size)) / 2
    r, g, b = colour
    return (f"{r} {g} {b} rg BT /{font} {size} Tf {x:.2f} {y:.2f} Td (".encode()
            + _encode(text) + b") Tj ET\n")


def verify_url(code: str) -> str:
    return f"{settings.CERTIFICATE_VERIFY_URL.rstrip('/')}/{code}"


def render(certificate: Certificate) -> bytes:
    issued = formats.date_format(certificate.issued_at, "j F Y")
    r, g, b = GOLD
    page = [
        f"{r} {g} {b} RG 3 w 28 28 {WIDTH - 56:.2f} {HEIGHT - 56:.2f} re S\n".encode(),
        f"{r} {g} {b} RG 0.8 w 38 38 {WIDTH - 76:.2f} {HEIGHT - 76:.2f} re S\n".encode(),
        _centred(settings.SITE_NAME.upper(), 720, "F2", 13, META),
        _centred("Certificate of Completion", 640, "F2", 30, NAVY),
        _centred("This is to certify that", 570, "F1", 14, BODY),
        _centred(certificate.holder_name, 520, "F2", 28, NAVY),
        _centred("has completed", 470, "F1", 14, BODY),
        _centred(certificate.title, 420, "F2", 22, NAVY),
    ]
    if certificate.context_title:
        page.append(_centred(f"of the {certificate.context_title}", 390, "F1", 14, BODY))
    page += [
        _centred(f"Issued on {issued}", 300, "F1", 13, BODY),
        _centred(f"Certificate {certificate.code}", 180, "F2", 11, META),
        _centred(f"Check it at {verify_url(certificate.code)}", 160, "F1", 10, META),
    ]
    content = b"".join(page)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {WIDTH} {HEIGHT}] /Contents 4 0 R "
         "/Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>").encode(),
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        b"<< /Title (" + _encode(f"Certificate {certificate.code}") + b") /Producer (JIVA) >>",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info {len(objects)} 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)
