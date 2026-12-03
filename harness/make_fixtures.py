"""Generate two small synthetic policy PDFs for harness self-tests:
  fixtures/native_policy.pdf   - text PDF
  fixtures/scanned_policy.pdf  - image-only PDF (needs OCR)
For the real baseline, pass the original corpus PDFs with --native-pdf / --scanned-pdf.
"""
import io
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

OUT = Path(__file__).parent / "fixtures"
OUT.mkdir(exist_ok=True)

NATIVE = [
    "Public housing repairs - responsibilities",
    "The Directorate is responsible for the domestic water supply in a directorate home,",
    "including taps, stop valves and pipework up to the fixtures.",
    "An inspection only records the fault. An inspection does not mean the repair is complete.",
    "A repair is complete only when the repairs team records it as completed.",
]
SCANNED = [
    "Communal doors and entry systems",
    "Faults to communal door locks are repaired by the Directorate.",
    "Urgent communal door faults are attended within five working days.",
    "Residents report communal door faults to the front desk.",
]


def native():
    c = canvas.Canvas(str(OUT / "native_policy.pdf"), pagesize=A4)
    y = 800
    for i, line in enumerate(NATIVE):
        c.setFont("Helvetica-Bold" if i == 0 else "Helvetica", 14 if i == 0 else 11)
        c.drawString(50, y, line)
        y -= 26
    c.save()


def scanned():
    img = Image.new("RGB", (1654, 2339), "white")
    d = ImageDraw.Draw(img)
    try:
        f = ImageFont.truetype("DejaVuSans.ttf", 40)
    except OSError:
        f = ImageFont.load_default()
    y = 200
    for line in SCANNED:
        d.text((120, y), line, fill="black", font=f)
        y += 90
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    c = canvas.Canvas(str(OUT / "scanned_policy.pdf"), pagesize=A4)
    from reportlab.lib.utils import ImageReader
    c.drawImage(ImageReader(buf), 0, 0, width=A4[0], height=A4[1])
    c.save()


if __name__ == "__main__":
    native(); scanned(); print("fixtures written to", OUT)
