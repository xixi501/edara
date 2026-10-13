"""Generate an original four-page PDF for offline parser acceptance, no assets."""
from __future__ import annotations
import argparse
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
import reportlab
from reportlab.lib import colors
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Table, TableStyle


def create(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    canvas.setTitle("Original offline parser acceptance fixture")
    canvas.setAuthor("E-DARA framework generated fixture")
    canvas.setFont("Helvetica-Bold", 20)
    canvas.drawString(50, 735, "Method M: reproducible evidence")
    canvas.setFont("Helvetica", 12)
    for index, line in enumerate([
        "Condition C is required for method M.",
        "The measured effect is positive when condition C holds.",
        "Repeated sentence: the control measurement is stable.",
        "This original fixture contains no external research material.",
    ]):
        canvas.drawString(50, 680 - index * 28, line)
    canvas.drawString(50, 42, "1")
    canvas.showPage()
    canvas.setFont("Helvetica-Bold", 18)
    canvas.drawString(50, 735, "Limitations and counterevidence")
    canvas.setFont("Helvetica", 12)
    for index, line in enumerate([
        "Repeated sentence: the control measurement is stable.",
        "The mechanism is restricted to the tested population.",
        "TAIL COUNTEREVIDENCE: method M fails when condition C is absent.",
    ]):
        canvas.drawString(50, 680 - index * 28, line)
    canvas.setFont("Helvetica", 10)
    canvas.drawString(50, 80, "Footnote 1. The reported result does not cover a different population.")
    canvas.drawString(50, 42, "2")
    canvas.showPage()
    scan = Image.new("RGB", (1700, 2200), "white")
    draw = ImageDraw.Draw(scan)
    font_path = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    font = ImageFont.truetype(str(font_path), 44)
    for index, line in enumerate([
        "Scanned evidence page", "SCAN FACT: condition C is required.",
        "The negative control did not improve.", "OCR confidence is not scientific certainty.",
    ]):
        draw.text((100, 150 + index * 115), line, fill="black", font=font)
    canvas.drawImage(ImageReader(scan), 0, 0, width=612, height=792)
    canvas.showPage()
    canvas.setFont("Helvetica-Bold", 18)
    canvas.drawString(50, 735, "Table 1. Effect by condition")
    table = Table([["Condition", "Effect", "Sample count"], ["C present", "+12", "40"],
                   ["C absent", "-7", "40"]], colWidths=[160, 120, 180], rowHeights=42)
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 1, colors.black),
                              ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                              ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                              ("FONTSIZE", (0, 0), (-1, -1), 13), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    table.wrapOn(canvas, 500, 500)
    table.drawOn(canvas, 50, 505)
    canvas.setFont("Helvetica", 11)
    canvas.drawString(50, 465, "Table note: effects use the same measurement units.")
    canvas.drawString(50, 435, "The C absent row is relevant counterevidence.")
    canvas.drawString(50, 42, "4")
    canvas.save()
    print(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    create(parser.parse_args().output)
