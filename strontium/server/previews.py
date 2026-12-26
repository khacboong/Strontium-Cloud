"""Thumbnails and document previews."""

from __future__ import annotations

import html
import io
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from PIL import Image, ImageOps

from .files import CloudError, Files

try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:  # iPhone photos then have no thumbnail
    pass

Image.MAX_IMAGE_PIXELS = 120_000_000  # refuse images built to exhaust memory
OFFICE = {"docx", "doc", "odt", "rtf", "xlsx", "xls", "ods", "pptx", "ppt", "odp"}
MAX_OFFICE = 50 * 1024 * 1024
_busy = threading.Semaphore(2)

CSS = """<style>body{font:15px/1.5 system-ui,sans-serif;color:#1c1e21;background:#fff;margin:24px}
table{border-collapse:collapse;margin:8px 0 24px}td{border:1px solid #d5d8dc;padding:4px 8px}
h2{margin-top:28px}img{max-width:100%}</style>"""


def thumbnail(files: Files, sha: str, size: int = 400) -> Path:
    size = 1600 if size > 400 else 400
    out = files.thumbs / f"{sha}-{size}.jpg"
    if out.exists():
        return out
    with _busy:
        try:
            with Image.open(files.blob(sha)) as image:
                image.draft("RGB", (size, size))  # much faster for large JPEGs
                image = ImageOps.exif_transpose(image)
                image.thumbnail((size, size))
                if image.mode in ("RGBA", "LA", "P"):
                    image = image.convert("RGBA")
                    flat = Image.new("RGB", image.size, "white")
                    flat.paste(image, mask=image.getchannel("A"))
                    image = flat
                tmp = out.with_suffix(f".{threading.get_ident()}.tmp")
                image.convert("RGB").save(tmp, "JPEG", quality=82)
                os.replace(tmp, out)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
            raise CloudError(415, "There is no picture to show for this file.", "no_preview") from e
    return out


def _find_office() -> str | None:
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    for path in (
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    ):
        if os.path.exists(path):
            return path
    return None


def document(files: Files, name: str, sha: str) -> tuple[Path, str]:
    """A PDF (when LibreOffice is installed) or a simpler HTML version of an Office file."""
    ext = name.rsplit(".", 1)[-1].lower()
    if ext not in OFFICE:
        raise CloudError(415, "This kind of file has no preview.", "no_preview")
    for suffix, mime in ((".pdf", "application/pdf"), (".html", "text/html")):
        cached = files.thumbs / f"{sha}-{ext}{suffix}"
        if cached.exists():
            return cached, mime
    source = files.blob(sha)
    if source.stat().st_size > MAX_OFFICE:
        raise CloudError(415, "This document is too large to preview.", "no_preview")
    with _busy:
        office = _find_office()
        if office:
            target = files.thumbs / f"{sha}-{ext}.pdf"
            with tempfile.TemporaryDirectory() as tmp:
                # Its own profile, so it also works while the owner has LibreOffice open.
                copy = Path(tmp) / f"document.{ext}"
                shutil.copyfile(source, copy)
                profile = (Path(tmp) / "profile").as_uri()
                command = [office, f"-env:UserInstallation={profile}", "--headless", "--norestore", "--convert-to", "pdf", "--outdir", tmp, str(copy)]  # fmt: skip
                try:
                    subprocess.run(command, timeout=90, capture_output=True, stdin=subprocess.DEVNULL, check=False)
                    result = Path(tmp) / "document.pdf"
                    if result.exists():
                        shutil.copyfile(result, target)
                        return target, "application/pdf"
                except (OSError, subprocess.TimeoutExpired):
                    pass
        try:
            body = _simple_html(ext, source)
        except CloudError:
            raise
        except Exception as e:  # the parsers raise many kinds of errors on damaged files
            raise CloudError(415, "This document couldn't be read.", "no_preview") from e
    target = files.thumbs / f"{sha}-{ext}.html"
    target.write_text(f"<!doctype html><meta charset=utf-8>{CSS}{body}", encoding="utf-8")
    return target, "text/html"


def _simple_html(ext: str, source: Path) -> str:
    data = io.BytesIO(source.read_bytes())
    if ext == "docx":
        import mammoth

        return mammoth.convert_to_html(data).value
    if ext == "xlsx":
        from openpyxl import load_workbook

        out = []
        for sheet in load_workbook(data, read_only=True, data_only=True).worksheets[:20]:
            out.append(f"<h2>{html.escape(sheet.title)}</h2><table>")
            for row in sheet.iter_rows(max_row=1000, max_col=50, values_only=True):
                cells = "".join(f"<td>{html.escape('' if v is None else str(v))}</td>" for v in row)
                out.append(f"<tr>{cells}</tr>")
            out.append("</table>")
        return "".join(out)
    if ext == "pptx":
        from pptx import Presentation

        out = []
        for number, slide in enumerate(Presentation(data).slides, 1):
            out.append(f"<h2>Slide {number}</h2>")
            for shape in slide.shapes:
                if shape.has_text_frame:
                    out += [f"<p>{html.escape(p.text)}</p>" for p in shape.text_frame.paragraphs if p.text]
        return "".join(out)
    raise CloudError(415, "Install LibreOffice on the home computer to preview this kind of document.", "no_preview")
