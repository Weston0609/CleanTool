"""Generate a crisp multi-size Windows .ico icon for CleanTool using stdlib only.

Creates PNG-encoded frames (16, 32, 48, 256 px) packed into a standard ICO
container so Windows Explorer, taskbar, Start Menu, and Tk windows render sharp
icons at every DPI scale.
"""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

SIZES = (16, 32, 48, 256)


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def _encode_png_rgba(width: int, height: int, rgba: bytearray) -> bytes:
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter type 0 (None)
        start = y * stride
        raw.extend(rgba[start : start + stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _blend(dst: bytearray, idx: int, r: int, g: int, b: int, a: float) -> None:
    if a <= 0.0:
        return
    a = min(1.0, a)
    dr, dg, db, da = dst[idx], dst[idx + 1], dst[idx + 2], dst[idx + 3] / 255.0
    out_a = a + da * (1.0 - a)
    if out_a <= 1e-6:
        return
    dst[idx] = int(round((r * a + dr * da * (1.0 - a)) / out_a))
    dst[idx + 1] = int(round((g * a + dg * da * (1.0 - a)) / out_a))
    dst[idx + 2] = int(round((b * a + db * da * (1.0 - a)) / out_a))
    dst[idx + 3] = int(round(out_a * 255.0))


def _rounded_rect_sdf(px: float, py: float, half: float, radius: float) -> float:
    qx = abs(px) - (half - radius)
    qy = abs(py) - (half - radius)
    outside = math.hypot(max(qx, 0.0), max(qy, 0.0))
    inside = min(max(qx, qy), 0.0)
    return outside + inside - radius


def render_frame(size: int) -> bytes:
    """Render one anti-aliased RGBA PNG frame: blue rounded tile + clean disk & sparkle."""
    buf = bytearray(size * size * 4)
    inv = 1.0 / size
    aa = 1.35 * inv

    for y in range(size):
        ny = (y + 0.5) * inv - 0.5  # [-0.5, 0.5]
        for x in range(size):
            nx = (x + 0.5) * inv - 0.5
            idx = (y * size + x) * 4

            # 1. Rounded square background with clean blue-to-teal gradient
            d_tile = _rounded_rect_sdf(nx, ny, 0.46, 0.13)
            cov_tile = max(0.0, min(1.0, 0.5 - d_tile / aa))
            if cov_tile > 0.0:
                t = max(0.0, min(1.0, (nx + ny + 0.92) / 1.84))
                r = int(round(37 + (15 - 37) * t))   # #2563EB -> #0F766E
                g = int(round(99 + (158 - 99) * t))
                b = int(round(235 + (148 - 235) * t))
                _blend(buf, idx, r, g, b, cov_tile)

            # 2. Inner crisp white disk drive ring (representing C: drive space)
            cx, cy = -0.02, 0.02
            dist = math.hypot(nx - cx, ny - cy)
            ring_outer = 0.285
            ring_inner = 0.175
            # Open a clean 70-degree freed-space arc on top-right
            angle = math.degrees(math.atan2(ny - cy, nx - cx))
            in_gap = -62.0 <= angle <= 8.0
            if not in_gap:
                d_ring = max(dist - ring_outer, ring_inner - dist)
                cov_ring = max(0.0, min(1.0, 0.5 - d_ring / aa))
                if cov_ring > 0.0:
                    _blend(buf, idx, 255, 255, 255, cov_ring * 0.96)

            # 3. Inner soft disk hub dot
            d_hub = dist - 0.068
            cov_hub = max(0.0, min(1.0, 0.5 - d_hub / aa))
            if cov_hub > 0.0:
                _blend(buf, idx, 219, 234, 254, cov_hub * 0.95)

            # 4. Bright cyan-white 4-point clean sparkle in the freed arc (top-right)
            sx, sy = 0.19, -0.17
            dx, dy = abs(nx - sx), abs(ny - sy)
            # Diamond star curve: (dx^0.6 + dy^0.6) <= r^0.6
            star_r = 0.13
            star_d = (dx**0.65 + dy**0.65) - (star_r**0.65)
            cov_star = max(0.0, min(1.0, 0.5 - star_d / (aa * 1.4)))
            if cov_star > 0.0:
                _blend(buf, idx, 254, 249, 195, cov_star)

            # 5. Subtle smaller secondary sparkle
            sx2, sy2 = 0.28, -0.03
            d_dot = math.hypot(nx - sx2, ny - sy2) - 0.038
            cov_dot = max(0.0, min(1.0, 0.5 - d_dot / aa))
            if cov_dot > 0.0:
                _blend(buf, idx, 255, 255, 255, cov_dot * 0.92)

    return _encode_png_rgba(size, size, buf)


def build_ico(output_path: Path) -> Path:
    frames = [(sz, render_frame(sz)) for sz in SIZES]
    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries = bytearray()
    blobs = bytearray()
    for sz, png_data in frames:
        dim = 0 if sz >= 256 else sz
        entries.extend(
            struct.pack(
                "<BBBBHHII",
                dim,
                dim,
                0,
                0,
                1,
                32,
                len(png_data),
                offset,
            )
        )
        blobs.extend(png_data)
        offset += len(png_data)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(header + bytes(entries) + bytes(blobs))
    return output_path


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    out = build_ico(root / "assets" / "cleantool.ico")
    print(f"generated {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
