"""
Screenshot annotation pipeline — ported from V1 with zero logic changes.

Draws ruler tick marks on the screenshot edges and a crosshair at the last
click position.  All coordinates use the normalized [0, 1000] x [0, 1000]
space — the same space the vision agent reasons in.
"""
import base64
import io
import logging
import typing

from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger("sai.annotator")


def annotate_screenshot(
    image_b64: str,
    last_action: typing.Optional[dict] = None,
) -> str:
    """
    Accept a base64 JPEG/PNG screenshot, annotate it, and return base64 PNG.

    Annotations:
    - Red tick marks at [200, 400, 600, 800, 1000] on top and left edges
    - Lime-green crosshair circle at last click position (if provided)

    The image may be any resolution — all positions are derived from actual
    image dimensions, keeping the system resolution-independent.
    """
    try:
        img = Image.open(io.BytesIO(base64.b64decode(image_b64))).convert("RGB")
        draw = ImageDraw.Draw(img)
        w, h = img.size

        try:
            font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 13)
        except Exception:
            font = ImageFont.load_default()

        TICK_LEN = 12
        LABEL_PAD = 2
        TICK_STEPS = 5
        TICK_COLOR = (255, 60, 60)
        LABEL_COLOR = (255, 255, 255)
        step_norm = 1000 // TICK_STEPS

        for i in range(1, TICK_STEPS + 1):
            norm = i * step_norm
            # Top edge — X axis reference
            px = int(round((norm / 1000) * w))
            draw.line([(px, 0), (px, TICK_LEN)], fill=TICK_COLOR, width=2)
            draw.text((px + LABEL_PAD, LABEL_PAD), str(norm), fill=LABEL_COLOR, font=font)
            # Left edge — Y axis reference
            py = int(round((norm / 1000) * h))
            draw.line([(0, py), (TICK_LEN, py)], fill=TICK_COLOR, width=2)
            draw.text((LABEL_PAD, py + LABEL_PAD), str(norm), fill=LABEL_COLOR, font=font)

        # Last-click crosshair (normalized → pixel)
        if last_action and last_action.get("command") == "click":
            norm_x = float(last_action.get("x", 0))
            norm_y = float(last_action.get("y", 0))
            px = int(round((norm_x / 1000) * w))
            py = int(round((norm_y / 1000) * h))
            r = 20
            draw.ellipse([px - r, py - r, px + r, py + r], outline="lime", width=3)
            draw.line([px - r * 2, py, px + r * 2, py], fill="lime", width=2)
            draw.line([px, py - r * 2, px, py + r * 2], fill="lime", width=2)
            draw.text(
                (px + r + 5, py - 10),
                f"CLICKED ({int(norm_x)},{int(norm_y)})",
                fill="lime",
                font=font,
            )

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("utf-8")

    except Exception as exc:
        logger.error(f"annotate_screenshot failed: {exc}")
        return image_b64
