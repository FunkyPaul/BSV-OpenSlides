"""Print pack: one A4 page per participant with Mandat (incl. login QR) and
a name badge to cut out. Pages come sorted by school."""

from __future__ import annotations

import io
from typing import Iterable

import qrcode
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from .openslides import Participant


def qr_png(data: str, box_size: int = 10) -> bytes:
    img = qrcode.make(data, box_size=box_size, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _fit(c: canvas.Canvas, text: str, font: str, size: float, max_width: float) -> float:
    while size > 8 and c.stringWidth(text, font, size) > max_width:
        size -= 1
    return size


def _cut_marks(c: canvas.Canvas, x: float, y: float, w: float, h: float) -> None:
    c.setDash(3, 3)
    c.setLineWidth(0.5)
    c.rect(x, y, w, h)
    c.setDash()


def render(
    participants: Iterable[tuple[Participant, str, str]],
    meeting_name: str,
) -> bytes:
    """participants: (participant, role label, absolute login URL)."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(f"Mandate {meeting_name}")
    W, H = A4
    count = 0

    for p, role, url in participants:
        count += 1
        qr = ImageReader(io.BytesIO(qr_png(url)))

        # ---------------- Mandat (upper half)
        top = H - 20 * mm
        c.setFont("Helvetica-Bold", 22)
        c.drawString(20 * mm, top, "Mandat")
        c.setFont("Helvetica", 12)
        c.drawString(20 * mm, top - 8 * mm, meeting_name)

        y = top - 25 * mm
        for label, value in (("Name", p.name), ("Schule", p.school or "–"), ("Funktion", role)):
            c.setFont("Helvetica", 10)
            c.drawString(20 * mm, y, label)
            c.setFont("Helvetica-Bold", 14)
            c.drawString(45 * mm, y, value)
            y -= 10 * mm

        c.setFont("Helvetica", 9)
        c.drawString(20 * mm, y - 2 * mm, "Dieses Mandat gilt als Nachweis, falls die digitale Abstimmung ausfällt.")
        c.drawString(20 * mm, y - 18 * mm, "Unterschrift Tagungsleitung: ______________________________")

        qr_size = 55 * mm
        qx, qy = W - 20 * mm - qr_size, top - qr_size - 5 * mm
        c.drawImage(qr, qx, qy, qr_size, qr_size)
        c.setFont("Helvetica-Bold", 10)
        c.drawCentredString(qx + qr_size / 2, qy - 5 * mm, "Mit dem Handy scannen")
        c.setFont("Helvetica", 9)
        c.drawCentredString(qx + qr_size / 2, qy - 10 * mm, "= automatisch in OpenSlides angemeldet")
        c.setFont("Helvetica", 7)
        c.drawCentredString(qx + qr_size / 2, qy - 15 * mm, "QR-Code nicht weitergeben.")

        c.setDash(6, 4)
        c.line(10 * mm, H / 2, W - 10 * mm, H / 2)
        c.setDash()
        c.setFont("Helvetica", 7)
        c.drawString(10 * mm, H / 2 + 2 * mm, "- - - hier abtrennen - - -")

        # ---------------- Namensschild (lower half, 90 x 55 mm, standard badge size)
        bw, bh = 90 * mm, 55 * mm
        bx, by = (W - bw) / 2, H / 2 - 25 * mm - bh
        _cut_marks(c, bx, by, bw, bh)
        size = _fit(c, p.name, "Helvetica-Bold", 22, bw - 10 * mm)
        c.setFont("Helvetica-Bold", size)
        c.drawCentredString(bx + bw / 2, by + bh / 2 + 4 * mm, p.name)
        school = p.school or ""
        size = _fit(c, school, "Helvetica", 12, bw - 10 * mm)
        c.setFont("Helvetica", size)
        c.drawCentredString(bx + bw / 2, by + bh / 2 - 6 * mm, school)
        c.setFont("Helvetica-Oblique", 9)
        c.drawCentredString(bx + bw / 2, by + 6 * mm, f"{role} · {meeting_name}")

        c.showPage()

    if count == 0:
        c.setFont("Helvetica", 14)
        c.drawString(20 * mm, H - 30 * mm, "Keine Teilnehmenden gefunden.")
        c.showPage()
    c.save()
    return buf.getvalue()
