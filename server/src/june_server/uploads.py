"""Uploaded images.

The app uploads an image, gets an ``ImageRef`` back, and from then on names the
image by its id. The bytes live under ``<data_dir>/uploads/`` (never in the
repository): one file per image, a small JSON file with its size and type, and
a thumbnail made the first time someone asks for one.
"""

from __future__ import annotations

import io
import json
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pillow_heif
from PIL import Image, ImageOps, UnidentifiedImageError

from .errors import ApiError, not_found
from .models import ImageRef

pillow_heif.register_heif_opener()

MAX_BYTES = 15 * 1024 * 1024
MAX_PIXELS = 80_000_000
THUMB_SIDE = 480

# Pillow's name for a format -> (content type, file extension)
FORMATS = {
    "JPEG": ("image/jpeg", "jpg"),
    "PNG": ("image/png", "png"),
    "HEIF": ("image/heic", "heic"),
}
CONTENT_TYPES = {content_type for content_type, _ in FORMATS.values()}

# Refuse to decode anything bigger than this, whatever its file size.
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


def invalid(message: str) -> ApiError:
    return ApiError(422, "invalid_request", message)


def inspect(data: bytes) -> tuple[int, int, str]:
    """Width and height as shown on screen, and Pillow's name for the format."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            kind = image.format
            width, height = image.size
            turned = image.getexif().get(0x0112, 1) in (5, 6, 7, 8)
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise invalid("That is not an image the server can read") from None
    if kind not in FORMATS:
        raise invalid("Images must be JPEG, PNG or HEIC")
    if width * height > MAX_PIXELS:
        raise invalid("That image has too many pixels")
    # A phone photo can be stored sideways with a note saying how to turn it.
    return (height, width, kind) if turned else (width, height, kind)


def thumbnail(data: bytes) -> tuple[bytes, str]:
    """The image with its longest side at 480 px, same shape, turned upright."""
    with Image.open(io.BytesIO(data)) as image:
        keep_png = image.format == "PNG"
        small = ImageOps.exif_transpose(image)
        small.thumbnail((THUMB_SIDE, THUMB_SIDE))
        out = io.BytesIO()
        if keep_png:
            small.save(out, "PNG", optimize=True)
            return out.getvalue(), "image/png"
        small.convert("RGB").save(out, "JPEG", quality=85)
        return out.getvalue(), "image/jpeg"


@dataclass
class _Stored:
    ref: ImageRef
    content_type: str
    path: Path | None = None  # an upload, on disk
    make: Callable[[], bytes] | None = None  # a sample, painted when first asked for
    data: bytes | None = None
    thumb: tuple[bytes, str] | None = None

    def read(self) -> bytes:
        if self.path is not None:
            return self.path.read_bytes()
        if self.data is None:
            self.data = self.make()
        return self.data


class Uploads:
    def __init__(self, data_dir: Path) -> None:
        self._folder = data_dir / "uploads"
        self._images: dict[str, _Stored] = {}
        self._lock = threading.Lock()
        if self._folder.is_dir():
            for note in sorted(self._folder.glob("img_*.json")):
                self._load(note)

    def _load(self, note: Path) -> None:
        try:
            saved = json.loads(note.read_text())
            ref = ImageRef(id=note.stem, width=saved["width"], height=saved["height"], alt=saved.get("alt"))
            path = self._folder / saved["file"]
        except (ValueError, KeyError, TypeError):
            return  # a damaged note hides one image, it does not stop the server
        if path.is_file() and path.parent == self._folder:
            self._images[ref.id] = _Stored(ref, saved["content_type"], path=path)

    # --- adding ---

    def add(self, data: bytes) -> ImageRef:
        """Keep an uploaded image. What it is comes from the bytes, not the header."""
        width, height, kind = inspect(data)
        content_type, extension = FORMATS[kind]
        ref = ImageRef(id=f"img_{secrets.token_hex(8)}", width=width, height=height)
        path = self._folder / f"{ref.id}.{extension}"
        note = {"width": width, "height": height, "content_type": content_type, "file": path.name}
        with self._lock:
            self._folder.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            (self._folder / f"{ref.id}.json").write_text(json.dumps(note))
            self._images[ref.id] = _Stored(ref, content_type, path=path)
        return ref

    def add_sample(self, ref: ImageRef, make: Callable[[], bytes]) -> None:
        """An invented JPEG that exists only in memory."""
        self._images[ref.id] = _Stored(ref, "image/jpeg", make=make)

    # --- reading ---

    def get(self, image_id: str) -> ImageRef:
        stored = self._images.get(image_id)
        if stored is None:
            raise not_found("Image")
        return stored.ref

    def refs(self, ids: list[str] | None, field: str) -> list[ImageRef] | None:
        """The images a request names. None when it names none."""
        found = []
        for image_id in dict.fromkeys(ids or []):
            if image_id not in self._images:
                raise invalid(f"{field}: no such image {image_id}")
            found.append(self._images[image_id].ref)
        return found or None

    def read(self, image_id: str, size: str) -> tuple[bytes, str]:
        """The bytes and their content type. ``size`` is ``full`` or ``thumb``."""
        stored = self._images.get(image_id)
        if stored is None:
            raise not_found("Image")
        if size != "thumb":
            return stored.read(), stored.content_type
        with self._lock:
            if stored.thumb is None and stored.path is not None:
                for kept in self._folder.glob(f"{image_id}.thumb.*"):
                    kind = "image/png" if kept.suffix == ".png" else "image/jpeg"
                    stored.thumb = (kept.read_bytes(), kind)
            if stored.thumb is None:
                stored.thumb = thumbnail(stored.read())
                if stored.path is not None:
                    extension = "png" if stored.thumb[1] == "image/png" else "jpg"
                    (self._folder / f"{image_id}.thumb.{extension}").write_bytes(stored.thumb[0])
            return stored.thumb
