#!/usr/bin/env python3
"""Assemble an aarch64 initramfs (newc cpio + gzip) straight from a tar.gz.

Extracting an aarch64 rootfs on a non-Linux host loses symlinks, device
nodes and permissions, so the archive is built in memory from the tarball
instead.  Directories are always emitted (cpio extractors want the parents
present), files can be filtered with --only.

    python3 mkinitramfs.py --root alpine.tar.gz \
        --overlay boot-overlay --only /init,/bin/busybox,/lib/ld-musl \
        --out ramdisk_thin.cpio.gz
"""
import argparse
import gzip
import io
import os
import stat
import sys
import tarfile
from pathlib import Path

MTIME = 1700000000
DROP_PREFIXES = ("lib/apk/", "var/cache/", "usr/share/man/", "usr/share/doc/",
                 "usr/share/info/", "usr/share/locale/")
DROP_EXACT = {"", ".", "dev", "proc", "sys", "run", "tmp"}

S_IFMT, S_IFREG, S_IFDIR, S_IFLNK = 0o170000, 0o100000, 0o040000, 0o120000
S_IFCHR, S_IFBLK, S_IFIFO = 0o020000, 0o060000, 0o010000


def newc(out, name, mode, data=b"", rdev=(0, 0), ino=0):
    nb = name.encode() + b"\0"
    f = (ino & 0xFFFFFFFF, mode, 0, 0, 2 if (mode & S_IFMT) == S_IFDIR else 1,
         MTIME, len(data), 0, 0, rdev[0], rdev[1], len(nb), 0)
    out += b"070701" + b"".join(b"%08X" % x for x in f) + nb
    out += b"\0" * ((-(110 + len(nb))) % 4)
    out += data + b"\0" * ((-len(data)) % 4)


def load_tar(tar_path):
    entries = {}
    with tarfile.open(tar_path, "r:*") as tf:
        by_name = {m.name.lstrip("./"): m for m in tf.getmembers()}
        for m in tf.getmembers():
            rel = m.name.lstrip("./")
            if rel in DROP_EXACT or any(rel.startswith(p) for p in DROP_PREFIXES):
                continue
            name = "/" + rel
            mode = m.mode & 0o7777
            if m.isdir():
                entries[name] = (S_IFDIR | mode, b"", (0, 0))
            elif m.issym():
                entries[name] = (S_IFLNK | 0o777, m.linkname.encode(), (0, 0))
            elif m.islnk():
                t = by_name.get(m.linkname.lstrip("./"))
                data = b""
                if t is not None and t.isreg():
                    fh = tf.extractfile(t)
                    data = fh.read() if fh else b""
                entries[name] = (S_IFREG | mode, data, (0, 0))
            elif m.ischr() or m.isblk():
                entries[name] = (S_IFCHR if m.ischr() else S_IFBLK | mode, b"",
                                 (m.devmajor, m.devminor))
            elif m.isreg():
                fh = tf.extractfile(m)
                entries[name] = (S_IFREG | mode, fh.read() if fh else b"", (0, 0))
    return entries


def apply_overlay(entries, overlay: Path):
    if not overlay or not overlay.is_dir():
        return
    for p in sorted(overlay.rglob("*")):
        rel = "/" + p.relative_to(overlay).as_posix()
        if p.is_dir():
            entries[rel] = (S_IFDIR | 0o755, b"", (0, 0))
        elif p.is_symlink():
            entries[rel] = (S_IFLNK | 0o777, os.readlink(p).encode(), (0, 0))
        else:
            mode = 0o755 if (p.stat().st_mode & stat.S_IXUSR) else 0o644
            entries[rel] = (S_IFREG | mode, p.read_bytes(), (0, 0))
        print(f"  overlay {rel}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--overlay", default=None)
    ap.add_argument("--only", default="")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    entries = load_tar(Path(a.root))
    apply_overlay(entries, Path(a.overlay) if a.overlay else None)

    keep = [s.strip() for s in a.only.split(",") if s.strip()]
    if keep:
        entries = {n: v for n, v in entries.items()
                   if (v[0] & S_IFMT) == S_IFDIR
                   or any(n == k or n.startswith(k) for k in keep)}

    buf = bytearray()
    newc(buf, ".", S_IFDIR | 0o755, ino=1)
    ino = 2
    order = sorted(entries.items(), key=lambda kv: (kv[0].count("/"), kv[0]))
    order.sort(key=lambda kv: 0 if kv[0] == "/init" else 1)
    for name, (mode, data, rdev) in order:
        newc(buf, name.lstrip("/") or ".", mode, data, rdev, ino)
        ino += 1
    newc(buf, "TRAILER!!!", 0, b"", (0, 0), ino)

    raw = bytes(buf)
    gz = io.BytesIO()
    with gzip.GzipFile(fileobj=gz, mode="wb", compresslevel=9, mtime=0) as f:
        f.write(raw)
    Path(a.out).write_bytes(gz.getvalue())
    print(f"  entries={len(entries)} cpio={len(raw):,} out={len(gz.getvalue()):,} -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
