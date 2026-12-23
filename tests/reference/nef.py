"""An independent Python reader of the Nikon NEF fields the module uses.

It reads the MakerNote with the standard library, decrypts the colour record
and refuses the same files as the C reader, ``src/nikon_nef.c``
(``test_metadata.py`` runs both on the same files). A camera's serial number
and shutter count are the record's keys; they are used and not returned.

The two translation tables and the decryption are ExifTool's: Nikon.pm of
ExifTool 12.76 by Phil Harvey, distributed under the Artistic License or
GPL-1+.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import struct

import numpy as np


XLAT0 = bytes.fromhex(
    "c1bf6d0d59c5139d83616b4fc77f3d3d5359e3c7e92f95a7951fdf7f2b29c70d"
    "df07ef71893d133d3b13fb0d89c1651fb30d6b29e3fbefa36b477f9535a7474f"
    "c7f1599535112961f13db32b0d4389c19d9d8965f1e9dfbf3d7f5397e5e99517"
    "1d3d8bfbc7e367a707f171a753b52989e52ba71729e94fc5656d6bef0d89492f"
    "b34353651d49a3138959ef6bef651d0b5913e34f9db329432b071d95595947fb"
    "e5e961472f357f177fef7f959571d3a30b71a3ad0b3bb5fba3bf4f831dade92f"
    "7165a3e507353d0db5e9e5473b9def35a3bfb3df53d397534971073561712f43"
    "2f11df1797fb953b7f6bd325bfadc7c5c5b58bef2fd3076b25499525496d71c7")
XLAT1 = bytes.fromhex(
    "a7bcc9ad91df85e5d478d517467c294c4d03e925681186b3bdf76f6122a22634"
    "2abe1e4614689d4418c240f47e5f1bad0b94b667b40be1ea959c66dce75d6c05"
    "dad5df7aeff6db1f824cc06847a1bdee3950564adddfa5f8c6daca90ca01429d"
    "8b0c7343750594de24b38034e52cdc9b3fca3345d0db5ff552c321dae222726b"
    "3ed05ba8878c065d0fdd091993d0b9fc8b0f8460331c9b45f1f0a3943a127733"
    "4d4478283c9efd655716946bfb59d0c82236dbd2639843a1048786f7a626bbd6"
    "594dbf6a2eaa2befe678b64ee02fdc7cbe5719327e2ad0b8ba29003c527da849"
    "3b2deb2549faa3aa39a7c5a7501136fbc6674af5a512657eb0dfaf4eb3617f2f")
KEY_START = 4

# The supported EXIF models and their colour groups.
VERSION8_MODELS = {
    "NIKON Z 7": "Z7", "NIKON Z 7_2": "Z7", "NIKON Z 6": "Z6", "NIKON Z 6_2": "Z6", "NIKON D780": "Z6",
    "NIKON Z 50": "Z50", "NIKON Z fc": "Z50", "NIKON Z 30": "Z50", "NIKON Z 5": "Z5"}
VERSION9_MODELS = {
    "NIKON Z 8": "Z8", "NIKON Z 9": "Z8", "NIKON Z6_3": "Z6III", "NIKON Z f": "Zf", "NIKON Z5_2": "Zf",
    "NIKON Z5_2C": "Zf", "NIKON Z50_2": "Z50II"}
MODELS = {**VERSION8_MODELS, **VERSION9_MODELS}
# The version-8 record's versions; the Z 7 and Z 6 also read one whose first byte is 0 as 0800.
VERSION8_RECORDS = (b"0800", b"0801", b"0802", b"0228")
ZERO_READS_0800 = ("NIKON Z 7", "NIKON Z 6")
RECORD_0802_LENGTH, RECORD_0803_LENGTH = 3316, 166

# WhiteBalance texts and their codes, prefixes in this order.
WB_TEXT_CODES = (("AUTO1", 17), ("AUTO2", 18), ("AUTO0", 20), ("AUTO", 0), ("NATURAL AUTO", 21),
                 ("INCANDESCENT", 1), ("FLUORESCENT", 2), ("SUNNY", 3), ("FLASH", 4), ("SHADE", 5),
                 ("CLOUDY", 6), ("WHITE PRESET", 7), ("PRESET0", 7), ("PRESET1", 23), ("PRESET2", 39),
                 ("PRESET3", 55), ("PRESET4", 71), ("PRESET5", 87), ("PRESET6", 103), ("APPCUSTOM", 9),
                 ("SODIUM LAMP", 10), ("WARM WHT FL", 11), ("WHITE FL", 12), ("COOL WHT FL", 13),
                 ("DAY WHITE FL", 14), ("DAYLIGHT FL", 15), ("MERCURY LAMP", 16), ("UNDERWATER", 19),
                 ("PRESET 1", 23), ("PRESET 2", 39), ("PRESET 3", 55), ("PRESET", 7))


def recognized_wb_text_code(text: str) -> int | None:
    """The code of a WhiteBalance text, or None for an unrecognized one."""
    for pattern, code in WB_TEXT_CODES:
        if text.startswith(pattern):
            return code
    digits = len(text) - len(text.lstrip("0123456789"))
    return 8 if 0 < digits < 12 and text[digits:digits + 1] == "K" else None


def wb_text_code(text: str) -> int:
    """A version-8 file's code: unrecognized text gives the manual code 3."""
    code = recognized_wb_text_code(text)
    return 3 if code is None else code


def decrypt(record: bytes, serial: int, shutter: int) -> bytes:
    """A colour record's plaintext; the first four bytes, its version, are not encrypted."""
    key = 0
    for shift in (0, 8, 16, 24):
        key ^= (shutter >> shift) & 0xFF
    step, state, count = XLAT0[serial & 0xFF], XLAT1[key], 0x60
    plain = bytearray(record)
    for offset in range(KEY_START, len(plain)):
        state = (state + step * count) & 0xFF
        count = (count + 1) & 0xFF
        plain[offset] ^= state
    return bytes(plain)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_nef(path: Path) -> dict:
    """One NEF's model, colour group, body matrix, as-shot gains, WhiteBalance
    code and gate word, with the colour record's file offset and the raw
    as-shot levels. Raises ValueError for a file the module does not support."""
    data = path.read_bytes()

    def entries(base: int, offset: int) -> dict:
        """tag -> a list of (file offset of the value, value bytes, TIFF type, count)."""
        if base + offset + 2 > len(data):
            raise ValueError("an IFD lies outside the file")
        count = struct.unpack_from("<H", data, base + offset)[0]
        if base + offset + 2 + 12 * count > len(data):
            raise ValueError("an IFD lies outside the file")
        rows = {}
        for i in range(count):
            at = base + offset + 2 + 12 * i
            tag, kind, items = struct.unpack_from("<HHI", data, at)
            size = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1}.get(kind, 0) * items
            start = at + 8 if size <= 4 else base + struct.unpack_from("<I", data, at + 8)[0]
            rows.setdefault(tag, []).append((start, data[start:start + size] if start + size <= len(data) else None,
                                             kind, items))
        return rows

    def one(rows: dict, tag: int, kinds: tuple, items: int | None = None) -> tuple:
        """The offset, value and type of a tag present once, with its TIFF type and count."""
        found = rows.get(tag, [])
        if len(found) != 1 or found[0][1] is None or found[0][2] not in kinds or items not in (None, found[0][3]):
            raise ValueError(f"tag {tag:#06x} is missing, repeated, truncated or of another type or count")
        return found[0][:3]

    def ascii_text(rows: dict, tag: int) -> str:
        value = one(rows, tag, (2,))[1]
        if value[-1:] != b"\0":
            raise ValueError(f"ASCII tag {tag:#06x} does not end with a NUL")
        return value[:-1].decode("ascii")

    if data[:4] != b"II*\0" or len(data) < 8:
        raise ValueError("not a little-endian TIFF file")
    root = entries(0, struct.unpack_from("<I", data, 4)[0])
    if ascii_text(root, 0x010F) != "NIKON CORPORATION":
        raise ValueError("not a Nikon file")
    model = ascii_text(root, 0x0110)
    if model not in MODELS:
        raise ValueError(f"{model}: not a supported model")
    version9 = model in VERSION9_MODELS
    exif = entries(0, struct.unpack("<I", one(root, 0x8769, (4,), 1)[1])[0])
    maker_offset, maker, _ = one(exif, 0x927C, (7,))
    if maker[:18] != b"Nikon\0\2\21\0\0" + b"II*\0\10\0\0\0":
        raise ValueError(f"{model}: not a little-endian Nikon MakerNote of version 0211")
    tags = entries(maker_offset + 10, 8)
    serial_text = ascii_text(tags, 0x001D)
    if not (serial_text.isascii() and serial_text.isdigit()):
        raise ValueError(f"{model}: the serial-number key is not decimal digits")
    serial = int(serial_text)
    if serial > 0xFFFFFFFF:
        raise ValueError(f"{model}: the serial-number key does not fit 32 bits")
    shutter = struct.unpack("<I", one(tags, 0x00A7, (4,), 1)[1])[0]
    record_offset, record, _ = one(tags, 0x0097, (7,))
    levels = struct.unpack("<8I", one(tags, 0x000C, (5,), 4)[1])
    if 0 in levels[1::2] or 0 in (levels[0], levels[2]):
        raise ValueError(f"{model}: WB_RBLevels hold a zero denominator or gain")
    # NEFCompression, for the checks that need to know darktable's loader: its
    # own tag, or in newer files the word at byte 10 of tag 0x0051.
    own, block = (tags.get(tag, [(0, None, 0, 0)])[0][1] for tag in (0x0093, 0x0051))
    word = own if own else (block or b"")[10:12]
    compression = struct.unpack("<H", word)[0] if len(word) == 2 else None
    # A WhiteBalance text is ASCII or undefined bytes.
    text = None
    if 0x0005 in tags:
        _, value, kind = one(tags, 0x0005, (2, 7))
        if version9 and kind == 2 and value[-1:] != b"\0":
            raise ValueError(f"{model}: the ASCII WhiteBalance text does not end with a NUL")
        text = value.split(b"\0")[0].decode("ascii", "replace")
    if version9:
        if record[:4] != b"0803" or len(record) != RECORD_0803_LENGTH:
            raise ValueError(f"{model}: colour record {record[:4]!r} of {len(record)} bytes is not a 166-byte 0803")
        if text is None or recognized_wb_text_code(text) is None:
            raise ValueError(f"{model}: WhiteBalance text {text!r} is missing or not recognized")
        body_offset, gate_offset = 0x90, 0x3A
    else:
        if record[:4] not in VERSION8_RECORDS and not (model in ZERO_READS_0800 and record[0] == 0):
            raise ValueError(f"{model}: colour record version {record[:4]!r} is not supported")
        if len(record) != RECORD_0802_LENGTH:
            raise ValueError(f"{model}: colour record of {len(record)} bytes, expected {RECORD_0802_LENGTH}")
        body_offset, gate_offset = 0x2C, 0x3E
    plain = decrypt(record, serial, shutter)
    return {"model": model, "group": MODELS[model], "colour_version": record[:4].decode("ascii", "replace"),
            "record_file_offset": record_offset, "wb_levels": list(levels),
            "body_q14": list(struct.unpack_from("<9h", plain, body_offset)),
            # As darktable's white balance stores them, in binary32.
            "rgb": [float(np.float32(levels[0] / levels[1])), 1.0, float(np.float32(levels[2] / levels[3]))],
            "auxiliary": 3 if text is None else wb_text_code(text),
            "gate": struct.unpack_from("<h", plain, gate_offset)[0],
            "white_balance_text": text, "nef_compression": compression}
