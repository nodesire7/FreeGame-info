#!/usr/bin/env python3
"""Persistent Git-push clock and independent Pages verification for the publisher.

Called under the existing single-publisher flock. Only successful pushes advance
the generation clock; HTTP verification never has authority to publish or delete.
"""
import argparse
import hashlib
import json
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

STATE = "publication.json"
HOSTS = {
    "project": "https://gameinfo.gbtgame.me/",
    "account": "https://nodesire7.github.io/",
}
SNAPSHOT = "白嫖信息.json"
FEED = "feed.xml"


def atomic_write(path, content):
    path = Path(path)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        Path(name).unlink(missing_ok=True)


def load(root):
    path = root / STATE
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["version"] != 1 or set(data["sites"]) != set(HOSTS):
        raise ValueError("Unrecognized publication state")
    return data


def save(root, data):
    atomic_write(root / STATE, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def due(root, head, interval, now=None):
    now = int(time.time()) if now is None else now
    data = load(root)
    if data:
        last_head, epoch = data["source_sha"], data["pushed_at"]
    else:
        # First run after migration from the old publisher: its last confirmed
        # release also proves the two branches were successfully pushed.
        legacy = root / "last-success"
        if not legacy.exists() or not legacy.stat().st_size:
            return True
        last_head, raw_epoch = legacy.read_text().split()
        epoch = int(raw_epoch)
    return head != last_head or now - epoch >= interval


def record(root, pending, now=None):
    now = int(time.time()) if now is None else now
    previous = load(root)
    release = (pending / "release").read_text().strip()
    source_sha = (pending / "source-sha").read_text().strip()
    site = pending / "site"
    hashes = {
        name: hashlib.sha256((site / name).read_bytes()).hexdigest()
        for name in (SNAPSHOT, FEED)
    }
    if previous and previous["release"] == release:
        # Retry after a crash between durable recording and retiring pending.
        # Never reset a previously confirmed host or move its clock forward.
        if (previous["source_sha"] != source_sha
                or previous["sha256"] != hashes):
            raise ValueError("Release ID reused with different content")
        return previous
    if previous and not previous.get("verified_at"):
        print("[verify-superseded]", previous["release"], "->", release, flush=True)
    sites = {}
    for key, base in HOSTS.items():
        prior = previous["sites"].get(key, {}) if previous else {}
        sites[key] = {
            "url": base,
            "status": "pending",
            "last_checked_at": None,
            "last_verified_release": prior.get("last_verified_release"),
            "last_verified_at": prior.get("last_verified_at"),
            "detail": "Waiting for Pages",
        }
    data = {
        "version": 1,
        "release": release,
        "source_sha": source_sha,
        "pushed_at": now,
        "sha256": hashes,
        "verified_at": None,
        "sites": sites,
    }
    save(root, data)
    return data


def fetch(base, path):
    request = Request(base + path, headers={"User-Agent": "FreeGame-Publisher/1.0"})
    with urlopen(request, timeout=12) as response:
        return response.read()


def check_site(base, data, reader=fetch):
    marker = f'<meta name="freegame-build" content="{data["release"]}">'.encode()
    for path in ("", "history/", quote(SNAPSHOT), FEED):
        try:
            payload = reader(base, path)
        except (OSError, HTTPException) as exc:
            return False, f"{path or '/'}: {type(exc).__name__}"
        if path == quote(SNAPSHOT) or path == FEED:
            name = SNAPSHOT if path == quote(SNAPSHOT) else FEED
            if hashlib.sha256(payload).hexdigest() != data["sha256"][name]:
                return False, f"{name}: content not current"
        elif marker not in payload:
            return False, f"{path or '/'}: release not current"
    return True, "Home, history, JSON and RSS match"


def confirm(root, reader=fetch, now=None):
    data = load(root)
    if not data:
        return False
    if not data["verified_at"]:
        with ThreadPoolExecutor(max_workers=len(HOSTS)) as pool:
            checks = dict(zip(HOSTS, pool.map(
                lambda base: check_site(base, data, reader), HOSTS.values()
            )))
        # Recheck both until they pass in the same round, but retain each host's
        # last confirmed release if its next check is delayed or regresses.
        stamp = int(time.time()) if now is None else now
        for key, (ok, detail) in checks.items():
            site = data["sites"][key]
            site.update(status="verified" if ok else "pending",
                        last_checked_at=stamp, detail=detail)
            if ok:
                site.update(last_verified_release=data["release"],
                            last_verified_at=stamp)
            print(f"[verify:{key}] {site['status']} {data['release']}: {detail}",
                  flush=True)
        if all(ok for ok, _ in checks.values()):
            data["verified_at"] = stamp
        save(root, data)
    if data["verified_at"]:
        # Preserve compatibility with the installed loop. Use push time as the
        # interval baseline rather than letting a delayed Pages check shift it.
        content = f"{data['source_sha']} {data['pushed_at']}\n"
        last = root / "last-success"
        if not last.exists() or last.read_text() != content:
            atomic_write(last, content)
            print("[published]", data["release"], flush=True)
        return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    gate = sub.add_parser("due")
    gate.add_argument("head")
    gate.add_argument("interval", type=int)
    pushed = sub.add_parser("record")
    pushed.add_argument("pending", type=Path)
    sub.add_parser("verify")
    args = parser.parse_args()
    root = Path.cwd()
    if args.command == "due":
        print("yes" if due(root, args.head, args.interval) else "no")
    elif args.command == "record":
        record(root, args.pending)
    else:
        # Pending public verification is not a failed Git publication. Only a
        # structural local-state error should return a nonzero exit status.
        confirm(root)


if __name__ == "__main__":
    main()
