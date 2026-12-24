"""
Namma Space: opens a film and turns its pictures into normal colours.

iPhones and many newer phones film in HDR. OpenCV up to version 4 hands such pictures over pale. From version 5 it turns them into
normal colours itself, but there everything brighter than a white wall becomes the same white, and the small marks on the wall that
the camera path hangs on are gone. So the pictures are read as they were filmed (open_film) and get their colours here (normal).
"""

from __future__ import annotations

import io
import struct
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterator, Tuple, Union

import cv2
import numba as nb
import numpy as np

HLG, PQ = 18, 16                          # two ways to write down HDR brightness, numbers as in the film (ITU-T H.273)
WHITE, TOP = 203.0, 1000.0                # candela per square metre: a white wall, and the brightest light that still differs from white
AGAIN = b"\x4e\x01\x93\x01%c\x80"         # some encoders say it once more in front of the pictures: "the brightness is really written so"
STEPS = 4095                              # size of the tables
KNEE = 0.5                                # from this share of a white wall upwards the brightness is squeezed
# colours of HDR films to those of normal screens; blue, green, red
TO_NORMAL = np.array([[1.1187, -0.1006, -0.0182], [-0.0083, 1.1329, -0.1246], [-0.0728, -0.5876, 1.6605]], np.float32)


class _AsFilmed(io.BufferedIOBase):
    """The film on the disk, except that the numbers which name its colours are read as those of a normal film. So OpenCV leaves
    the pictures alone. The file itself is never changed."""

    def __init__(self, film: Union[str, Path], other: Dict[int, int]) -> None:
        self.file, self.other = open(film, "rb"), other

    def read(self, size: Any = -1) -> bytes:
        at, more = self.file.tell(), len(AGAIN)
        before = min(at, more)
        self.file.seek(at - before)
        data = self.file.read(-1 if size is None or size < 0 else before + size + more)
        for how in (HLG, PQ):
            data = data.replace(AGAIN % how, AGAIN % 1)
        data = data[before:] if size is None or size < 0 else data[before:before + size]
        self.file.seek(at + len(data))
        hit = [p for p in self.other if at <= p < at + len(data)]
        if hit:
            changed = bytearray(data)
            for p in hit:
                changed[p - at] = self.other[p]
            data = bytes(changed)
        return data

    def seek(self, to: int, way: int = 0) -> int:
        return self.file.seek(to, way)

    def tell(self) -> int:
        return self.file.tell()

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def close(self) -> None:
        self.file.close()
        super().close()


def _head(film: Union[str, Path]) -> Tuple[int, bytes]:
    """The part of an .mp4 or .mov file that describes it (moov), and where it starts."""
    with open(film, "rb") as f:
        end, at = f.seek(0, 2), 0
        while at + 16 <= end:
            f.seek(at)
            size, kind = struct.unpack(">I4s", f.read(8))
            size = struct.unpack(">Q", f.read(8))[0] if size == 1 else size or end - at
            if kind == b"moov":
                f.seek(at)
                return at, f.read(min(size, 1 << 28))
            at += max(size, 8)
    return 0, b""


def _places(text: bytes, word: bytes) -> Iterator[int]:
    p = text.find(word)
    while p >= 0:
        yield p
        p = text.find(word, p + 1)


def hdr(film: Union[str, Path]) -> Tuple[int, Dict[int, int]]:
    """How a film writes brightness (HLG, PQ, or 0 for a normal film), and the bytes to read differently, by their place in the file."""
    try:
        at, m = _head(film)
    except (OSError, struct.error):
        return 0, {}
    found, other = 0, {}
    for p in _places(m, b"colr"):                                      # once in the description of the file
        if m[p + 4:p + 8] in (b"nclc", b"nclx") and int.from_bytes(m[p + 10:p + 12], "big") in (HLG, PQ):
            found = int.from_bytes(m[p + 10:p + 12], "big")
            other.update({at + p + 9: 1, at + p + 11: 1})
    for word in (b"hvcC", b"av1C", b"vpcC"):                           # and once in that of the pictures, not always at a whole byte
        for p in _places(m, word):
            bits = "".join(f"{b:08b}" for b in m[p:p + min(4096, int.from_bytes(m[p - 4:p], "big")) - 4])
            for how in (HLG, PQ):
                q = bits.find(f"{9:08b}{how:08b}{9:08b}")
                if q >= 0:
                    found, bits = how, bits[:q] + f"{1:08b}{1:08b}" + bits[q + 16:]
                    other.update({at + p + b: int(bits[8 * b:8 * b + 8], 2) for b in range(q // 8, (q + 15) // 8 + 1)})
    return found, other


def open_film(film: Union[str, Path]) -> Tuple[cv2.VideoCapture, int]:
    """The opened film, and how its pictures write brightness: give that to normal(). Close it with del, not with release():
    there OpenCV lets go of _AsFilmed at a moment when Python must not be touched, and the whole program stops."""
    how, other = hdr(film)
    if not how:
        return cv2.VideoCapture(str(film)), 0
    if [int(v) for v in cv2.__version__.split(".")[:2]] < [4, 11]:     # cannot read this way, but leaves the colours alone anyway
        return cv2.VideoCapture(str(film)), how
    try:
        cap = cv2.VideoCapture(_AsFilmed(film, other), cv2.CAP_FFMPEG, [])
        if cap.isOpened():
            return cap, how
    except (cv2.error, TypeError):
        pass
    return cv2.VideoCapture(str(film)), 0


@lru_cache(maxsize=None)
def _tables(how: int) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """From a pixel to light (1 = a white wall); from the root of the strongest colour's light to the share that is left of it; and
    from the root of light to a pixel of a normal picture."""
    v = np.arange(256) / 255
    if how == HLG:
        a, b, c = 0.17883277, 0.28466892, 0.55991073
        light = 1000 * np.where(v <= 0.5, v * v / 3, (np.exp((v - c) / a) + b) / 12) ** 1.2
    else:
        e = v ** (1 / 78.84375)
        light = 10000 * (np.maximum(e - 0.8359375, 0) / (18.8515625 - 18.6875 * e)) ** (1 / 0.1593017578125)
    top = TOP / WHITE
    x = np.linspace(0, np.sqrt(top), STEPS + 1) ** 2
    s = -KNEE ** 2 * (top - 1) / (KNEE ** 2 - 2 * KNEE + top)
    t = (KNEE ** 2 - 2 * KNEE * top + top) / (top - 1)
    left = np.where(x <= KNEE, 1, (t * t + 2 * t * KNEE + KNEE ** 2) / (t - s) * (x + s) / (x + t) / np.maximum(x, KNEE))
    pixel = np.where(x <= 0.0031308, 12.92 * x, 1.055 * np.maximum(x, 1e-9) ** (1 / 2.4) - 0.055)
    return (light / WHITE).astype(np.float32), left.astype(np.float32), np.round(255 * pixel.clip(0, 1)).astype(np.uint8)


@nb.njit(cache=True, fastmath=True, nogil=True)
def _turn(img, light, left, pixel, m, top, out):
    step, none = np.float32((len(pixel) - 1) / np.sqrt(top)), np.float32(0)
    c = np.empty(3, np.float32)
    for y in range(img.shape[0]):
        for x in range(img.shape[1]):
            b, g, r = light[img[y, x, 0]], light[img[y, x, 1]], light[img[y, x, 2]]
            for i in range(3):
                c[i] = min(top, max(none, m[i, 0] * b + m[i, 1] * g + m[i, 2] * r))
            s = left[int(np.sqrt(max(c[0], c[1], c[2])) * step)]       # all three alike, so a bright yellow stays yellow
            for i in range(3):
                out[y, x, i] = pixel[int(np.sqrt(c[i] * s) * step)]


def normal(img: np.ndarray, how: int) -> np.ndarray:
    """A picture from open_film in the colours of a normal screen (blue, green, red)."""
    if not how:
        return img
    out = np.empty_like(img)
    _turn(img, *_tables(how), TO_NORMAL, np.float32(TOP / WHITE), out)
    return out
