"""Offline check for functions/media.py — the attachment loader.

    python tools/selftest_media.py

No socket, no child, no token use: the refs point at a real PNG in a temp
directory, and any https ref would be a network call this suite never makes.
What it pins is the part the flood depends on — every ref that survives the
whitelist becomes exactly one File, and a broken ref costs a phase nothing.

`_read_remote` is the one branch not exercised here; it is the only one that
needs the network, and a live run is where it belongs.
"""
from __future__ import annotations

import asyncio
import json
import os
import struct
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# resolve(): media.config_dir() resolves CONFIG_PATH, and on a runner whose
# %TEMP% is an 8.3 short path (RUNNER~1) the unresolved form never compares
# equal to it - five assertions fail on a machine that is working fine.
TMP = Path(tempfile.mkdtemp(prefix="nuke-media-")).resolve()
CFG = TMP / "config.json"
MEDIA = TMP / "media"

sys.path.insert(0, str(ROOT / "functions"))

fails = 0


def check(name, ok, detail=""):
    global fails
    if ok:
        print(f"  ok   {name}")
    else:
        fails += 1
        print(f"  FAIL {name}{' — ' + detail if detail else ''}")


def png(width: int = 8, height: int = 8) -> bytes:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    raw = b"".join(b"\x00" + b"\x3d\xdc\x97" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


MEDIA.mkdir(parents=True)
(MEDIA / "captured.png").write_bytes(png())
(MEDIA / "notes.txt").write_text("not media", encoding="utf-8")
(MEDIA / "big.gif").write_bytes(b"GIF89a" + b"\x00" * (9 * 1024 * 1024))

CFG.write_text(
    json.dumps(
        {
            "token": "offline",
            "media": ["captured.png", "ghost.png", "https://example.test/a/b/cool pic.png?x=1",
                      "captured.png"],
            "omega": {"attach_every": 3},
        }
    ),
    encoding="utf-8",
)
os.environ["CONFIG_PATH"] = str(CFG)
os.environ.pop("BOT_TOKEN", None)
os.environ.pop("NUKE_TOKEN", None)

import media  # noqa: E402

print("=== paths ===")
check("config dir follows CONFIG_PATH", media.config_dir() == TMP, str(media.config_dir()))
check("media dir sits beside the config", media.media_dir() == MEDIA, str(media.media_dir()))
check("an https ref is never a local path", media._local_path("https://x.test/a.png") is None)
check("a bare filename resolves into media/",
      media._local_path("captured.png") == MEDIA / "captured.png",
      str(media._local_path("captured.png")))
check("a missing filename still names a path (the read refuses it)",
      media._local_path("nope.exe") == MEDIA / "nope.exe", str(media._local_path("nope.exe")))
check("an absolute path is taken as-is",
      media._local_path(str(MEDIA / "captured.png")) == MEDIA / "captured.png")

print("=== names ===")
check("the query and fragment are stripped",
      media._name_for("https://x.test/a/b.png?size=2#frag") == "b.png",
      media._name_for("https://x.test/a/b.png?size=2#frag"))
check("spaces survive, unsafe characters do not",
      media._name_for("https://x.test/a/cool%20pic.png") == "cool pic.png",
      media._name_for("https://x.test/a/cool%20pic.png"))
check("a URL with no extension gets one",
      media._name_for("https://x.test/render") == "render.png",
      media._name_for("https://x.test/render"))
check("a trailing slash does not produce an empty name",
      media._name_for("https://x.test/dir/") == "dir.png", media._name_for("https://x.test/dir/"))
check("the name is capped at 100 characters",
      len(media._name_for("https://x.test/" + "a" * 400 + ".png")) == 100,
      str(len(media._name_for("https://x.test/" + "a" * 400 + ".png"))))

print("=== the whitelist and the ceilings ===")
check("a png is accepted", media._accept("a.png", b"1234") is not None)
check("an mp4 is accepted", media._accept("a.mp4", b"1234") is not None)
check("an exe is refused", media._accept("a.exe", b"MZ") is None)
check("no extension is refused", media._accept("a", b"1234") is None)
check("empty bytes are refused", media._accept("a.png", b"") is None)
check("one byte over the cap is refused",
      media._accept("a.png", b"\x00" * (media.MAX_BYTES + 1)) is None)
check("exactly at the cap is accepted",
      media._accept("a.png", b"\x00" * media.MAX_BYTES) is not None)

print("=== the bytes name the file ===")
# A JPEG saved as .png is the common case: Discord labels the upload from the
# bytes, so the filename and the content type disagree and some clients will
# not preview it. The suffix follows the bytes.
jpeg = b"\xff\xd8\xff\xe1" + b"\x00" * 64
accepted = media._accept("240.png", jpeg)
check("a jpeg called .png goes out as .jpg", accepted is not None and accepted[1] == "240.jpg",
      str(accepted and accepted[1]))
check("the bytes are untouched by the rename", accepted is not None and accepted[0] == jpeg)
accepted = media._accept("shot.jpeg", jpeg)
check("a .jpeg stays .jpeg", accepted is not None and accepted[1] == "shot.jpeg",
      str(accepted and accepted[1]))
accepted = media._accept("real.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
check("a real png keeps its name", accepted is not None and accepted[1] == "real.png",
      str(accepted and accepted[1]))
accepted = media._accept("clip.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
check("an mp4 keeps its name", accepted is not None and accepted[1] == "clip.mp4",
      str(accepted and accepted[1]))
accepted = media._accept("pic.png", b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 32)
check("a webp called .png goes out as .webp", accepted is not None and accepted[1] == "pic.webp",
      str(accepted and accepted[1]))
check("an unknown body keeps the configured name",
      (media._accept("blob.mp4", b"not a video") or ("", ""))[1] == "blob.mp4",
      str((media._accept("blob.mp4", b"not a video") or ("", ""))[1]))

print("=== the refs list ===")
refs = media.refs()
check("the configured refs come first", refs[:3] == [
    "captured.png", "ghost.png", "https://example.test/a/b/cool pic.png?x=1",
], str(refs))
check("a duplicate in the config is dropped", refs.count("captured.png") == 1, str(refs))
check("a media file not in the config is appended", "big.gif" in refs, str(refs))
check("a non-media file in the folder is ignored", "notes.txt" not in refs, str(refs))
check("the list is capped at MAX_REFS", len(refs) <= media.MAX_REFS)

print("=== attach_every ===")
check("reads the omega block", media.attach_every() == 3, str(media.attach_every()))
cfg = json.loads(CFG.read_text(encoding="utf-8"))
for value, want in ((0, 0), (-4, 0), (250, 100), ("7", 7), ("junk", 0), (None, 0), (2.9, 2)):
    cfg["omega"]["attach_every"] = value
    CFG.write_text(json.dumps(cfg), encoding="utf-8")
    got = media.attach_every()
    check(f"attach_every {value!r} -> {want}", got == want, str(got))
cfg.pop("omega")
CFG.write_text(json.dumps(cfg), encoding="utf-8")
check("no omega block means text only", media.attach_every() == 0, str(media.attach_every()))
cfg["omega"] = {"attach_every": 1}
CFG.write_text(json.dumps(cfg), encoding="utf-8")

print("=== load_pool ===")
# The only branch that opens a socket. It is stubbed so this suite stays
# offline; what it proves is that the https ref is routed there and that a
# refusal costs the pool nothing.
remote_calls: list[str] = []


async def fake_remote(session, ref):
    remote_calls.append(ref)
    return None


media._read_remote = fake_remote
pool = asyncio.run(media.load_pool())
names = [name for _data, name in pool]
check("the https ref was routed to the downloader",
      remote_calls == ["https://example.test/a/b/cool pic.png?x=1"], str(remote_calls))
check("only the usable local file lands", len(pool) == 1, str(names))
check("the local png is in the pool", "captured.png" in names, str(names))
check("the ref that is 9 MiB on disk is refused", "big.gif" not in names, str(names))
check("the ref that does not exist is refused", "ghost.png" not in names, str(names))
check("the https ref was not fetched offline", not any("://" in name for name in names), str(names))
check("the png bytes are the file's bytes",
      any(data == (MEDIA / "captured.png").read_bytes() for data, _n in pool))
check("a second call reuses the pool object", asyncio.run(media.load_pool()) is pool)
check("available() matches the pool", media.available() == len(pool), str(media.available()))

# A missing file used to vanish with no line at all: the pool came up one
# attachment short and nothing said which file or which folder. Name both.
import contextlib  # noqa: E402
import io  # noqa: E402

media.reset()
said = io.StringIO()
with contextlib.redirect_stdout(said):
    asyncio.run(media.load_pool())
logged = said.getvalue()
check("a missing file says where it looked", "ghost.png: not found at" in logged, logged.strip()[:160])
check("the missing line names the media folder", str(MEDIA) in logged, logged.strip()[:160])
pool = media._POOL

print("=== next_file ===")
first = media.next_file()
second = media.next_file()
check("a File comes back while the pool is loaded", first is not None and second is not None)
check("each send gets a new File object", first is not second)
check("the filename is the pool name", first.filename in names, first.filename)
check("the cursor wraps", media.next_file() is not None)
check("the bytes are intact", first.fp.read() == (MEDIA / "captured.png").read_bytes()
      or second.fp.read() == (MEDIA / "captured.png").read_bytes())


async def drain() -> None:
    media.reset()
    check("reset empties the pool", media.available() == 0, str(media.available()))
    check("next_file with an empty pool is None", media.next_file() is None)
    await media.load_pool()
    check("the pool reloads after reset", media.available() == 1, str(media.available()))


asyncio.run(drain())

print("=== the pool budget ===")
# MAX_REFS broken refs at 20 s each is eight minutes before a phase sends a
# single message. Whatever resolved inside the budget rides; the rest is
# skipped, and the next phase does not stand in the same queue again.
import contextlib  # noqa: E402
import io  # noqa: E402
import time  # noqa: E402

saved_remote = media._read_remote
saved_pool_seconds = media.POOL_SECONDS
slow_calls: list[str] = []


async def slow_remote(session, ref):
    slow_calls.append(ref)
    await asyncio.sleep(30)
    return None


async def budget_run():
    media.reset()
    media.POOL_SECONDS = 0.2
    media._read_remote = slow_remote
    started = time.perf_counter()
    pool = await media.load_pool()
    return pool, time.perf_counter() - started


said = io.StringIO()
with contextlib.redirect_stdout(said):
    pool, took = asyncio.run(budget_run())
logged = said.getvalue()
names = [name for _data, name in pool]
check("a stalled ref is cut at the pool budget", took < 3, f"{took:.2f}s")
check("what loaded before the cut rides along", names == ["captured.png"], str(names))
check("the cut says what happened", "cut at the 0.2s pool budget" in logged,
      logged.strip()[:200])
check("the pool key is remembered after a partial load",
      asyncio.run(media.load_pool()) is pool)
check("the stalled ref is not fetched twice", slow_calls == [
    "https://example.test/a/b/cool pic.png?x=1"], str(slow_calls))

media._read_remote = saved_remote
media.POOL_SECONDS = saved_pool_seconds
print()
print(f"failures: {fails}")
sys.exit(1 if fails else 0)
