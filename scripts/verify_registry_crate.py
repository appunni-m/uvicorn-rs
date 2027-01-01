#!/usr/bin/env python3
"""Verify a server archive against its candidate and the published lifecycle dependency."""

import argparse
import hashlib
import json
import re
import tarfile
from pathlib import Path
from urllib.request import Request, urlopen


def contents(path: Path) -> dict:
    with tarfile.open(path, "r:gz") as archive:
        result = {}
        for member in archive:
            if member.name in result or not member.isfile():
                raise ValueError(f"unexpected archive member: {member.name}")
            stream = archive.extractfile(member)
            if stream is None:
                raise ValueError(f"unreadable archive member: {member.name}")
            result[member.name] = (member.mode, stream.read())
        return result


def verify(candidate: Path, registry: Path, lifecycle: Path) -> None:
    original, published = contents(candidate), contents(registry)
    if original.keys() != published.keys():
        raise ValueError("server archive member lists differ")
    locks = [name for name in original if name.count("/") == 1 and name.endswith("/Cargo.lock")]
    if len(locks) != 1:
        raise ValueError("expected one packaged Cargo.lock")
    lock = locks[0]
    vcs = lock.removesuffix("Cargo.lock") + ".cargo_vcs_info.json"
    if vcs not in original or original[vcs] != published[vcs]:
        raise ValueError("server archive VCS identity differs from the candidate")
    checksum = hashlib.sha256(lifecycle.read_bytes()).hexdigest()
    pattern = rb'(\[\[package\]\]\nname = "asgi-lifespan-protocol-rs"\nversion = "[^"]+"\n)'
    source = (b'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
              + f'checksum = "{checksum}"\n'.encode())
    mode, data = original[lock]
    matches = list(re.finditer(pattern, data))
    if len(matches) != 1:
        raise ValueError("expected exactly one lifecycle dependency in the candidate lock")
    match = matches[0]
    # Cargo packages the workspace path dependency without a registry source.
    # Once published, Cargo records its registry source and verified checksum.
    if data[match.end():].startswith(b"source = "):
        if not data[match.end():].startswith(source):
            raise ValueError("candidate lifecycle registry checksum differs")
        expected = data
    else:
        expected = data[:match.end()] + source + data[match.end():]
    original[lock] = (mode, expected)
    if original != published:
        differing = sorted(name for name in original if original[name] != published[name])
        raise ValueError(f"server archive differs beyond lifecycle lock normalization: {differing}")


def download(name: str, version: str, destination: Path) -> str:
    headers = {"User-Agent": "uvicorn-rs-release-verification", "Accept": "application/json"}
    base = f"https://crates.io/api/v1/crates/{name}/{version}"
    with urlopen(Request(base, headers=headers), timeout=30) as response:
        info = json.load(response)["version"]
    if info.get("yanked") is True or not re.fullmatch(r"[0-9a-f]{64}", info["checksum"]):
        raise ValueError(f"invalid or yanked registry version: {name} {version}")
    download_headers = {"User-Agent": headers["User-Agent"], "Accept": "application/octet-stream"}
    with urlopen(Request(base + "/download", headers=download_headers), timeout=30) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != info["checksum"]:
        raise ValueError(f"registry download checksum mismatch: {name} {version}")
    destination.write_bytes(data)
    return info["checksum"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("candidate", type=Path)
    parser.add_argument("registry", type=Path)
    parser.add_argument("lifecycle", type=Path)
    args = parser.parse_args()
    verify(args.candidate, args.registry, args.lifecycle)
    print("Verified server archive contents and lifecycle registry lock checksum")
