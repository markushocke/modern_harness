"""Private subprocess entry point for bounded public document/media decoding.

No URL handling, credentials, subprocesses or external references. Intended
only inside the existing isolated research broker container; resource limits
are defense in depth, not a general OS sandbox.
"""
import base64
import io
import json
import resource
import sys
import warnings

MAX_INPUT = 4 * 1024 * 1024
MAX_TEXT = 80_000
MAX_PAGES = 40
MAX_PIXELS = 12_000_000
MAX_DIMENSION = 1024
MAX_IMAGE = 512 * 1024


def limits():
    for name, value in ((resource.RLIMIT_AS, 768 * 1024 * 1024),
                        (resource.RLIMIT_CPU, 8), (resource.RLIMIT_NOFILE, 64),
                        (resource.RLIMIT_CORE, 0), (resource.RLIMIT_FSIZE, 0)):
        _, hard = resource.getrlimit(name)
        bound = value if hard == resource.RLIM_INFINITY else min(value, hard)
        resource.setrlimit(name, (bound, bound))


def extract_pdf(raw):
    import pymupdf
    if not raw.startswith(b"%PDF-"):
        raise ValueError("Invalid PDF signature")
    parts, length, truncated = [], 0, False
    with pymupdf.open(stream=raw, filetype="pdf") as document:
        if document.needs_pass or not document.is_pdf:
            raise ValueError("Encrypted or invalid PDF")
        truncated = len(document) > MAX_PAGES
        for index in range(min(len(document), MAX_PAGES)):
            page = document[index]
            text = "\n".join(line.strip() for line in page.get_text("text", sort=True).splitlines() if line.strip())
            if not text:
                continue
            block = f"[PDF page {index+1}]\n{text}\n"
            remaining = MAX_TEXT - length
            parts.append(block[:remaining])
            length += min(remaining, len(block))
            if length >= MAX_TEXT:
                truncated = True
                break
    text = "\n".join(parts)[:MAX_TEXT].strip()
    if not text:
        raise ValueError("PDF has no extractable text; OCR is not enabled")
    return {"text": text, "truncated": truncated}


def normalize_image(raw, content_type):
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    expected = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}[content_type]
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(raw)) as image:
            if (image.format != expected or image.width * image.height > MAX_PIXELS
                    or getattr(image, "n_frames", 1) != 1):
                raise ValueError("Unsupported or oversized image")
            image = ImageOps.exif_transpose(image)
            image.thumbnail((MAX_DIMENSION, MAX_DIMENSION), Image.Resampling.LANCZOS)
            rgb = image.convert("RGB")
            out = io.BytesIO()
            # New JPEG encoding strips arbitrary metadata, active content,
            # embedded files and trailing bytes from the original image.
            rgb.save(out, format="JPEG", quality=80)
            data = out.getvalue()
            if len(data) > MAX_IMAGE:
                raise ValueError("Normalized image exceeds byte limit")
            return {"data": base64.b64encode(data).decode("ascii"),
                    "width": rgb.width, "height": rgb.height}


def main():
    limits()
    if len(sys.argv) != 2:
        raise ValueError("Expected one fixed media content type")
    raw = sys.stdin.buffer.read(MAX_INPUT + 1)
    if not raw or len(raw) > MAX_INPUT:
        raise ValueError("Invalid media input size")
    kind = sys.argv[1]
    result = extract_pdf(raw) if kind == "application/pdf" else normalize_image(raw, kind)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
