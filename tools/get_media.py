"""
get_media.py — seed the attachment pool from the command line.

    python tools/get_media.py https://example.test/a.png --pool
    python tools/get_media.py --file "C:/Users/you/Pictures/x.jpg" --pool
    python tools/get_media.py --list

Downloads (or copies) each ref through the same loader the engine uses, so a
file that lands here is a file `omega.attach_every` can actually send: same
extension whitelist, same 8 MiB ceiling, same 20 s timeout. `--pool` appends the
stored name to `media` in config.json, which is the switch that puts it in the
rotation.

    python tools/get_media.py --url ... --url ... --pool --config path.json
"""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "functions"))
sys.path.insert(0, str(ROOT / "tools"))

from paths import conf_dir  # noqa: E402

def parse() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="put files in the attachment pool")
    ap.add_argument("urls", nargs="*", help="http(s) URLs to download")
    ap.add_argument("--file", action="append", default=[], metavar="PATH",
                    help="a local file to copy in (repeatable)")
    ap.add_argument("--config", default=None, help="config.json to read/write")
    ap.add_argument("--pool", action="store_true",
                    help="append each stored file to the media list")
    ap.add_argument("--list", action="store_true", help="show the pool and exit")
    ap.add_argument("--replace", action="store_true",
                    help="overwrite a file that already exists")
    return ap.parse_args()


def main() -> int:
    args = parse()
    if args.config:
        os.environ["CONFIG_PATH"] = str(Path(args.config).resolve())

    import media  # noqa: E402  (needs CONFIG_PATH in the environment)

    folder = media.media_dir()

    if args.list:
        print(f"media dir: {folder}")
        for ref in media.refs():
            path = media._local_path(ref)
            if path is not None and path.is_file():
                print(f"  {path.name:<40} {path.stat().st_size:>9,} B")
            else:
                print(f"  {ref:<40} {'remote' if '://' in ref else 'missing':>9}")
        print(f"attach_every: {media.attach_every()}  (0 = text only)")
        return 0

    if not args.urls and not args.file:
        print("nothing to do — give a URL or --file, or use --list")
        return 2

    folder.mkdir(parents=True, exist_ok=True)
    stored: list[str] = []
    failed = 0

    for source in args.file:
        path = Path(source).expanduser()
        name = media._name_for(path.name)
        if path.suffix.lower() not in media.EXTS:
            print(f"  skip  {path.name}: not a media extension")
            failed += 1
            continue
        if not path.is_file():
            print(f"  skip  {path.name}: no such file")
            failed += 1
            continue
        target = folder / name
        if target.exists() and not args.replace:
            print(f"  keep  {name}: already in the pool ({target.stat().st_size:,} B)")
            stored.append(name)
            continue
        if path.stat().st_size > media.MAX_BYTES:
            print(f"  skip  {path.name}: over {media.MAX_BYTES // (1024 * 1024)} MiB")
            failed += 1
            continue
        shutil.copyfile(path, target)
        print(f"  copy  {name}: {target.stat().st_size:,} B")
        stored.append(name)

    if args.urls:
        import aiohttp

        async def download() -> None:
            nonlocal failed
            timeout = aiohttp.ClientTimeout(total=media.TIMEOUT_SECONDS)
            async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
                for url in args.urls:
                    loaded = await media._read_remote(session, url)
                    if loaded is None:
                        print(f"  fail  {url}: refused or unreachable")
                        failed += 1
                        continue
                    data, name = loaded
                    target = folder / name
                    if target.exists() and not args.replace:
                        print(f"  keep  {name}: already in the pool ({target.stat().st_size:,} B)")
                        stored.append(name)
                        continue
                    target.write_bytes(data)
                    print(f"  get   {name}: {len(data):,} B from {url}")
                    stored.append(name)

        asyncio.run(download())

    if not stored:
        print("nothing landed")
        return 1

    if args.pool:
        import json

        from deploy import read_config  # noqa: E402

        target = Path(os.environ.get("CONFIG_PATH") or (conf_dir() / "config.json"))
        cfg = read_config(target)
        refs = [str(ref) for ref in (cfg.get("media") or []) if str(ref).strip()]
        added = 0
        for name in stored:
            if name not in refs:
                refs.append(name)
                added += 1
        cfg["media"] = refs[: media.MAX_REFS]
        target.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        print(f"pool: +{added} -> {len(cfg['media'])} ref(s) in {target}")

    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
