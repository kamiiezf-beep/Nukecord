"""Make the tiny PNG the UI suite uploads. Kept in the repo so the test needs
no image library and no network: 32x32, solid mint, valid chunks."""

import struct
import zlib
from pathlib import Path

WIDTH = HEIGHT = 32
COLOR = (61, 220, 151)


def chunk(kind: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
    )


def main() -> None:
    raw = b"".join(
        b"\x00" + bytes(COLOR) * WIDTH for _ in range(HEIGHT)
    )
    ihdr = struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    target = Path("tools/uitest/fixtures/sample.png")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(png)
    print(f"{target} — {len(png)} bytes")


if __name__ == "__main__":
    main()
