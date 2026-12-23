#!/usr/bin/env python3
"""Unpack the files of an Inno Setup 6.7.0 installer without running it.

darktable's official Windows package is an Inno Setup installer. Running it
writes context-menu, App Paths and environment entries for the whole account,
and in silent mode it offers to uninstall an existing darktable. This reads the
installer instead: the setup loader's offset table, the two LZMA1 header blocks
and the LZMA2 file chunks, using the record layouts of Inno Setup 6.7.0's
Shared.Struct.pas. Every file is checked against the SHA-256 the installer
stores for it, which is taken after Inno's call-instruction filter is undone,
so a match covers the whole decode.

Only unencrypted, single-file (not disk-spanning) installers of exactly this
format version are accepted; anything else is refused. The uninstaller and its
data file, which Inno writes at install time, are not part of the payload.

  unpack_inno.py INSTALLER OUTPUT_DIR [--manifest FILE.json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import struct
import sys
import zlib
from pathlib import Path

SETUP_ID = b"Inno Setup Setup Data (6.7.0)"
OFFSET_TABLE_ID = b"rDlPtS\xcd\xe6\xd7\x7b\x0b\x2a"
ZLIB_ID = b"zlb\x1a"
APP_PREFIX = "{app}\\"
CM_LZMA2 = 4
FILE_BUFFER = 65536  # Setup's DecompressFile buffer; the call filter works per buffer

# Fixed bytes after each record's strings (packed layouts, Shared.Struct.pas 6.7.0).
HEADER_STRINGS, HEADER_ANSI, HEADER_TAIL = 39, 4, 162
RECORDS = {  # name: (strings, ansi strings, tail bytes)
    "language": (4, 4, 19),
    "custom_message": (2, 0, 4),
    "permission": (0, 1, 0),
    "type": (4, 0, 30),
    "component": (5, 0, 39),
    "task": (6, 0, 23),
    "dir": (7, 0, 27),
    "issig_key": (3, 0, 0),
    "file": (15, 1, 80),
}
LOCATION_SIZE = 89


class UnpackError(Exception):
    pass


def crc32(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def read_block(data: bytes, pos: int) -> tuple[bytes, int]:
    """Return a compressed block's decompressed bytes and the position after it."""
    stored_crc, stored_size, compressed = struct.unpack_from("<IqB", data, pos)
    if crc32(data[pos + 4:pos + 13]) != stored_crc:
        raise UnpackError(f"block header CRC mismatch at {pos}")
    pos += 13
    end = pos + stored_size
    if stored_size < 0 or end > len(data):
        raise UnpackError("block extends past the installer")
    payload = bytearray()
    while pos < end:
        chunk_crc = struct.unpack_from("<I", data, pos)[0]
        chunk = data[pos + 4:min(pos + 4 + 4096, end)]
        if crc32(chunk) != chunk_crc:
            raise UnpackError(f"block chunk CRC mismatch at {pos}")
        payload += chunk
        pos += 4 + len(chunk)
    if not compressed:
        return bytes(payload), end
    misc, dict_size = struct.unpack_from("<BI", payload, 0)
    lc, rest = misc % 9, misc // 9
    lp, pb = rest % 5, rest // 5
    decoder = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[
        {"id": lzma.FILTER_LZMA1, "dict_size": dict_size, "lc": lc, "lp": lp, "pb": pb}])
    return decoder.decompress(bytes(payload[5:])), end


class Reader:
    def __init__(self, data: bytes):
        self.data, self.pos = data, 0

    def take(self, count: int) -> bytes:
        if self.pos + count > len(self.data):
            raise UnpackError("record runs past the end of its block")
        value = self.data[self.pos:self.pos + count]
        self.pos += count
        return value

    def string(self, wide: bool) -> str:
        length = struct.unpack("<I", self.take(4))[0]
        if length > 1 << 24 or (wide and length % 2):
            raise UnpackError(f"implausible string length {length}; record layout mismatch")
        raw = self.take(length)
        return raw.decode("utf-16-le") if wide else raw.decode("latin-1")

    def record(self, strings: int, ansi: int, tail: int) -> tuple[list[str], list[str], bytes]:
        return ([self.string(True) for _ in range(strings)],
                [self.string(False) for _ in range(ansi)], self.take(tail))


def undo_call_filter(buf: bytearray, addr_offset: int) -> None:
    """Inverse of TransformCallInstructions (Compression.Base.pas) for one buffer."""
    size = len(buf)
    if size < 5:
        return
    limit, i = size - 4, 0
    while i < limit:
        if buf[i] in (0xE8, 0xE9):
            i += 1
            if buf[i + 3] in (0x00, 0xFF):
                addr = (addr_offset + i + 4) & 0xFFFFFF
                rel = (buf[i] | (buf[i + 1] << 8) | (buf[i + 2] << 16)) - addr
                rel &= 0xFFFFFFFF
                if rel & 0x800000:
                    buf[i + 3] ^= 0xFF
                buf[i] = rel & 0xFF
                buf[i + 1] = (rel >> 8) & 0xFF
                buf[i + 2] = (rel >> 16) & 0xFF
            i += 4
        else:
            i += 1


def parse(data: bytes) -> dict:
    # The loader's code also holds the ID; the table is the occurrence whose CRC holds.
    tables = []
    at = data.find(OFFSET_TABLE_ID)
    while at >= 0:
        table = data[at:at + 64]
        if len(table) == 64:
            fields = struct.unpack_from("<IqqIiqqIi", table, 12)
            if fields[0] == 2 and crc32(table[:60]) == (fields[8] & 0xFFFFFFFF):
                tables.append(fields)
        at = data.find(OFFSET_TABLE_ID, at + 1)
    if len(tables) != 1:
        raise UnpackError(f"expected one valid version-2 offset table, found {len(tables)}")
    _, total, _, _, _, offset0, offset1, _, _ = tables[0]
    if len(data) < total or offset1 == 0:
        raise UnpackError("truncated or disk-spanning installer")
    setup_id = data[offset0:offset0 + 64].rstrip(b"\0")
    if setup_id != SETUP_ID:
        raise UnpackError(f"setup data is {setup_id!r}, not {SETUP_ID!r}")
    pos = offset0 + 64
    enc_crc = struct.unpack_from("<I", data, pos)[0]
    encryption = data[pos + 4:pos + 4 + 49]
    if crc32(encryption) != enc_crc:
        raise UnpackError("encryption header CRC mismatch (layout differs)")
    if encryption[0] != 0:
        raise UnpackError("encrypted installers are not supported")
    block1, pos = read_block(data, pos + 4 + 49)
    block2, _ = read_block(data, pos)

    reader = Reader(block1)
    strings, _, tail = reader.record(HEADER_STRINGS, HEADER_ANSI, HEADER_TAIL)
    counts = struct.unpack_from("<17i", tail, 0)
    names = ["language", "custom_message", "permission", "type", "component", "task", "dir",
             "issig_key", "file", "file_location", "icon", "ini", "registry", "install_delete",
             "uninstall_delete", "run", "uninstall_run"]
    count = dict(zip(names, counts))
    compress_method, slices_per_disk = tail[143], struct.unpack_from("<i", tail, 133)[0]
    header = {"app_name": strings[0], "app_version": strings[9], "app_id": strings[2],
              "compress_method": compress_method, "slices_per_disk": slices_per_disk, "counts": count}
    if compress_method != CM_LZMA2 or slices_per_disk != 1:
        raise UnpackError(f"unexpected header (compression {compress_method}, slices {slices_per_disk})")
    for name in ("language", "custom_message", "permission", "type", "component", "task", "dir", "issig_key"):
        for _ in range(count[name]):
            reader.record(*RECORDS[name])
    files = []
    for _ in range(count["file"]):
        strs, _, tail = reader.record(*RECORDS["file"])
        location, = struct.unpack_from("<i", tail, 33 + 20)
        file_type = tail[79]
        files.append({"dest": strs[1], "source": strs[0], "location": location, "type": file_type})

    loc_reader = Reader(block2)
    locations = []
    for _ in range(count["file_location"]):
        raw = loc_reader.take(LOCATION_SIZE)
        first, last, start, sub, size, csize = struct.unpack_from("<iiqqqq", raw, 0)
        locations.append({"first_slice": first, "last_slice": last, "start": start, "suboffset": sub,
                          "size": size, "chunk_size": csize, "sha256": raw[40:72].hex(), "flags": raw[88]})
    if loc_reader.pos != len(block2):
        raise UnpackError("file location block has trailing bytes; layout mismatch")
    return {"header": header, "offset1": offset1, "files": files, "locations": locations}


def extract(data: bytes, info: dict, output: Path) -> list[dict]:
    by_location: dict[int, list[str]] = {}
    for entry in info["files"]:
        if entry["type"] != 0:  # the uninstaller, written at install time
            continue
        dest = entry["dest"]
        if not dest.startswith(APP_PREFIX) or entry["source"] or entry["location"] < 0:
            raise UnpackError(f"unsupported file entry {dest!r}")
        rel = dest[len(APP_PREFIX):].replace("\\", "/")
        if rel.startswith("/") or ".." in rel.split("/") or ":" in rel:
            raise UnpackError(f"unsafe destination {dest!r}")
        by_location.setdefault(entry["location"], []).append(rel)
    chunks: dict[int, list[int]] = {}
    for index, loc in enumerate(info["locations"]):
        if loc["flags"] & 0x08:
            raise UnpackError("encrypted chunk")
        chunks.setdefault(loc["start"], []).append(index)
    written = []
    for start in sorted(chunks):
        members = sorted(chunks[start], key=lambda i: info["locations"][i]["suboffset"])
        first = info["locations"][members[0]]
        at = info["offset1"] + start
        if data[at:at + 4] != ZLIB_ID:
            raise UnpackError(f"chunk at {start} lacks its ID")
        body = data[at + 4:at + 4 + first["chunk_size"]]
        if first["flags"] & 0x10:
            prop = body[0]
            dict_size = (2 | (prop & 1)) << (prop // 2 + 11)
            stream = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[
                {"id": lzma.FILTER_LZMA2, "dict_size": dict_size}]).decompress(body[1:])
        else:
            stream = body
        for index in members:
            loc = info["locations"][index]
            blob = bytearray(stream[loc["suboffset"]:loc["suboffset"] + loc["size"]])
            if len(blob) != loc["size"]:
                raise UnpackError(f"location {index} runs past its chunk")
            if loc["flags"] & 0x04:
                for offset in range(0, len(blob), FILE_BUFFER):
                    piece = blob[offset:offset + FILE_BUFFER]
                    undo_call_filter(piece, offset & 0xFFFFFFFF)
                    blob[offset:offset + FILE_BUFFER] = piece
            digest = hashlib.sha256(blob).hexdigest()
            if digest != loc["sha256"]:
                raise UnpackError(f"SHA-256 mismatch for location {index}")
            for rel in by_location.get(index, []):
                target = output / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    raise UnpackError(f"duplicate destination {rel}")
                target.write_bytes(blob)
                written.append({"path": rel, "sha256": digest, "size": len(blob)})
        del stream
    return sorted(written, key=lambda row: row["path"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("installer", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--manifest", type=Path, help="write the unpacked file list and hashes here")
    args = parser.parse_args(argv)
    if args.output.exists() and any(args.output.iterdir()):
        parser.error("output directory must be new or empty")
    data = args.installer.read_bytes()
    try:
        info = parse(data)
        args.output.mkdir(parents=True, exist_ok=True)
        written = extract(data, info, args.output)
    except UnpackError as exc:
        print(f"unpack_inno: {exc}", file=sys.stderr)
        return 1
    record = {"installer": str(args.installer), "installer_sha256": hashlib.sha256(data).hexdigest(),
              "setup_id": SETUP_ID.decode(), "header": info["header"],
              "skipped_uninstaller_entries": sum(1 for f in info["files"] if f["type"] != 0),
              "files": written}
    if args.manifest:
        args.manifest.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
    print(f"{info['header']['app_name']} {info['header']['app_version']}: "
          f"{len(written)} files unpacked, every one matching the installer's SHA-256")
    return 0


if __name__ == "__main__":
    sys.exit(main())
