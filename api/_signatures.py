"""Validate signature uploads and prepare them for embedding in Word."""
import base64
import binascii
from io import BytesIO

from PIL import Image, ImageOps


MAX_SIGNATURE_BYTES = 1024 * 1024


def clean_signature(value):
    """Accept a small PNG or JPEG and store a PNG without source metadata."""
    if not isinstance(value, str) or len(value) > 4 * ((MAX_SIGNATURE_BYTES + 2) // 3):
        raise ValueError("Choose a PNG or JPEG signature image up to 1 MB.")
    if not value:
        return ""
    try:
        raw = base64.b64decode(value, validate=True)
        if len(raw) > MAX_SIGNATURE_BYTES:
            raise ValueError
        with Image.open(BytesIO(raw), formats=["PNG", "JPEG"]) as source:
            if source.width * source.height > 2_000_000 or getattr(source, "n_frames", 1) != 1:
                raise ValueError
            image = ImageOps.exif_transpose(source).convert("RGBA")
            image.thumbnail((900, 350))
            # Use a new canvas so EXIF, comments and ICC data are never copied.
            pixels = Image.new("RGBA", image.size)
            pixels.paste(image)
            out = BytesIO()
            pixels.save(out, format="PNG", optimize=True)
            if out.tell() > MAX_SIGNATURE_BYTES:
                raise ValueError
            return base64.b64encode(out.getvalue()).decode("ascii")
    except (binascii.Error, OSError, Image.DecompressionBombError, ValueError) as exc:
        raise ValueError("Choose a readable PNG or JPEG signature under 1 MB and 2 megapixels.") from exc


def add_signature_image(paragraph, signature):
    """Insert the image at a consistent maximum size without distortion."""
    from docx.shared import Cm

    raw = base64.b64decode(signature)
    with Image.open(BytesIO(raw), formats=["PNG"]) as image:
        width = min(3.8, 1.25 * image.width / image.height)
    shape = paragraph.add_run().add_picture(BytesIO(raw), width=Cm(width))
    shape._inline.docPr.set("descr", "Patent agent signature")
