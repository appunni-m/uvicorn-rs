#!/usr/bin/env python3
"""Exercise the narrowly permitted Cargo lifecycle lock normalization."""

import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
import unittest

from verify_registry_crate import verify


class RegistryCrateTests(unittest.TestCase):
    def test_only_lifecycle_registry_identity_may_change(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lifecycle = root / "lifecycle.crate"
            lifecycle.write_bytes(b"verified lifecycle archive")
            checksum = hashlib.sha256(lifecycle.read_bytes()).hexdigest()
            lock = b'[[package]]\nname = "asgi-lifespan-protocol-rs"\nversion = "0.3.7"\n'
            registry = (b'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
                        + f'checksum = "{checksum}"\n'.encode())

            def archive(path, lockfile, source=b"unchanged"):
                with tarfile.open(path, "w:gz") as output:
                    for name, data in (("Cargo.lock", lockfile), (".cargo_vcs_info.json", b"source commit"),
                                       ("src/lib.rs", source)):
                        entry = tarfile.TarInfo(f"uvicorn-rs-0.3.7/{name}")
                        entry.size = len(data)
                        entry.mode = 0o644
                        output.addfile(entry, io.BytesIO(data))

            candidate, published = root / "candidate.crate", root / "published.crate"
            archive(candidate, lock)
            archive(published, lock + registry)
            verify(candidate, published, lifecycle)
            archive(candidate, lock + registry)
            verify(candidate, published, lifecycle)
            archive(candidate, lock)
            for bad_lock, source in ((lock + registry.replace(checksum.encode(), b"0" * 64), b"unchanged"),
                                     (lock + registry + b"# extra\n", b"unchanged"),
                                     (lock + registry, b"modified")):
                with self.subTest(lock=bad_lock, source=source):
                    archive(published, bad_lock, source)
                    with self.assertRaises(ValueError):
                        verify(candidate, published, lifecycle)


if __name__ == "__main__":
    unittest.main()
