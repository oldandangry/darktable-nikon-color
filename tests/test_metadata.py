#!/usr/bin/env python3
"""Check the C reader, src/nikon_nef.c, on a synthetic NEF and changed copies of it.

fixtures/synthetic_z7ii_0802.nef holds authored values only. The version-9
cases rebuild it with a 166-byte 0803 colour record. Every accepted file must
give the authored values, every damaged one must be refused with the output
unchanged, and the independent Python reader (reference/nef.py) must accept
and refuse the same files. The Z 8 cases run on the reader as built by
default, which reads the Z 8, and as built with NIKON_NEF_ADMIT_Z8=0, which
refuses it; the other version-9 models read the same in both builds, and the
ZR and Z70, of which no file has been seen, are refused in both.
--sanitizers also runs the reader under ASan and UBSan."""

from __future__ import annotations

import argparse
import ctypes as ct
from pathlib import Path
import struct
import subprocess
import tempfile

from reference.nef import VERSION8_MODELS, decrypt, read_nef


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src/nikon_nef.c"
INCLUDE = ROOT / "src"
FIXTURE = ROOT / "tests/fixtures/synthetic_z7ii_0802.nef"
# enum nikon_scene_group
GROUPS = {"Z7": 0, "Z6": 1, "Z50": 2, "Z5": 3, "Z8": 4, "Z6III": 5, "Zf": 6, "Z50II": 7}
# Version-8 colour records with one layout; a record starting with a zero byte
# reads as 0800 for the Z 7 and Z 6 only.
VERSIONS = (b"0800", b"0801", b"0802", b"0228")
ZERO_READS_0800 = ("NIKON Z 7", "NIKON Z 6")
REFUSED_VERSIONS = (b"0803", b"0902", b"0229", b"0700", b"0100", b"080\0")
REFUSED_MODELS = ("NIKON ZR", "NIKON Z70", "NIKON Z 6_3", "NIKON Z 50_2", "NIKON Z 5_2", "NIKON Z 9 ",
                  "NIKON Z F", "NIKON Z5_2c", "NIKON D850", "NIKON Z 7 ", "NIKON Z7", "Nikon Z 7_2",
                  "NIKON Z fc_2")
# The version-9 models other than the Z 8, which the reader reads in every
# build, with their groups, and two it refuses: no file of theirs has been
# read (CONTRACT.md, Cameras).
VERSION9_MODELS = {"NIKON Z 9": "Z8", "NIKON Z6_3": "Z6III", "NIKON Z f": "Zf", "NIKON Z5_2": "Zf",
                   "NIKON Z5_2C": "Zf", "NIKON Z50_2": "Z50II"}
VERSION9_REFUSED = ("NIKON ZR", "NIKON Z70")
# The synthetic Z 8 record: authored Q14 body at plaintext +0x90, gate word at
# +0x3A, a different word at the 0802 layout's +0x3E, and a recognized text.
Z8_MODEL = "NIKON Z 8"
Z8_GROUP = GROUPS["Z8"]
Z8_BODY = [16100, 212, 72, 288, 15641, 455, -23, 379, 16003]
Z8_GATE, Z8_DECOY_GATE = -1301, 7777
Z8_TEXT, Z8_CODE = b"AUTO0", 20
# WB_TEXTS that are not recognized: a version-9 file with one is unsupported.
UNRECOGNIZED_TEXTS = (b"K", b"123456789012K", b"4950", b"FOO", b"")
Z8_REFUSED_VERSIONS = (b"0802", b"0800", b"0801", b"0228", b"\x00802", b"0902", b"0804", b"0903")


class Metadata(ct.Structure):
    _fields_ = [
        ("group", ct.c_int),
        ("body_q14", ct.c_int16 * 9),
        ("as_shot_rgb", ct.c_double * 3),
        ("as_shot_auxiliary", ct.c_int),
        ("as_shot_gate", ct.c_int),
    ]


# MakerNote WhiteBalance texts and their codes. An unrecognized text of a
# version-8 file gives the manual code, 3.
WB_TEXTS = [
    (b"AUTO1", 17), (b"AUTO2", 18), (b"AUTO0", 20), (b"AUTO", 0), (b"AUTO(FLASH OFF)", 0),
    (b"NATURAL AUTO", 21), (b"UNDERWATER", 19), (b"SUNNY", 3), (b"CLOUDY", 6),
    (b"PRESET", 7), (b"PRESET0", 7), (b"PRESET1", 23), (b"PRESET3", 55), (b"PRESET 3", 55),
    (b"PRESET6", 103), (b"WHITE FL", 12), (b"4950K", 8), (b"25000K", 8), (b"K", 3),
    (b"123456789012K", 3), (b"4950", 3), (b"FOO", 3), (b"", 3),
]


def _with_wb_text(raw: bytes, text: bytes, tiff_type: int = 2) -> bytes:
    """Add a fifth MakerNote entry, tag 0x0005, in the fixture's zero padding.

    The synthetic MakerNote IFD (file offset 218) has four entries and a zero
    next-IFD word at 268; bytes 272..337 are zero. The entry goes at 268, the
    next-IFD word at 280, and a text longer than four bytes at maker offset 76.
    """
    value = text + b"\0"
    if raw[268:338] != bytes(70) or len(value) > 52:
        raise AssertionError("fixture padding changed")
    mutation = bytearray(raw)
    mutation[218:220] = struct.pack("<H", 5)
    if len(value) <= 4:
        field = value.ljust(4, b"\0")
    else:
        field = struct.pack("<I", 76)
        mutation[210 + 76:210 + 76 + len(value)] = value
    mutation[268:280] = struct.pack("<HHI", 0x0005, tiff_type, len(value)) + field
    return bytes(mutation)


def _with_model(raw: bytes, model: str) -> bytes:
    """Replace the IFD0 Model value (tag 0x0110 at offset 22, value at 100..127)."""
    value = model.encode("ascii") + b"\0"
    if raw[22:26] != struct.pack("<HH", 0x0110, 2) or raw[100:112] != b"NIKON Z 7_2\0" \
            or raw[112:128] != bytes(16) or len(value) > 28:
        raise AssertionError("fixture model entry changed")
    mutation = bytearray(raw)
    mutation[26:30] = struct.pack("<I", len(value))
    mutation[100:128] = value.ljust(28, b"\0")
    return bytes(mutation)


def _with_version(raw: bytes, version: bytes) -> bytes:
    """Replace the colour-data record's four version bytes (offset 466)."""
    if raw[466:470] != b"0802" or len(version) != 4:
        raise AssertionError("fixture colour-data record changed")
    mutation = bytearray(raw)
    mutation[466:470] = version
    return bytes(mutation)


def _without_wb_terminator(raw: bytes) -> bytes:
    """Drop the terminal NUL from the count of _with_wb_text's entry (at 268)."""
    if raw[268:270] != struct.pack("<H", 0x0005):
        raise AssertionError("the file has no added WhiteBalance entry")
    mutation = bytearray(raw)
    mutation[272:276] = struct.pack("<I", struct.unpack_from("<I", raw, 272)[0] - 1)
    return bytes(mutation)


def _with_red_level(raw: bytes, numerator: int, denominator: int) -> bytes:
    """Replace the red WB_RBLevels rational (tag 0x000C, value at 370)."""
    if raw[370:378] != struct.pack("<2I", 3, 2):
        raise AssertionError("fixture WB_RBLevels changed")
    mutation = bytearray(raw)
    mutation[370:378] = struct.pack("<2I", numerator, denominator)
    return bytes(mutation)


def _maker_entry(raw: bytes, tag: int) -> bytes:
    """The value bytes of a synthetic MakerNote entry (IFD at 218, base 210)."""
    for i in range(struct.unpack_from("<H", raw, 218)[0]):
        at = 220 + 12 * i
        entry_tag, kind, count = struct.unpack_from("<HHI", raw, at)
        if entry_tag == tag:
            size = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1}[kind] * count
            start = at + 8 if size <= 4 else 210 + struct.unpack_from("<I", raw, at + 8)[0]
            return raw[start:start + size]
    raise AssertionError(f"fixture has no MakerNote tag {tag:#06x}")


def _key_stream(raw: bytes) -> bytes:
    """The colour record's key stream for the fixture's own keys, from the
    Python reader: the decryption of a zero record."""
    serial = int(_maker_entry(raw, 0x001D).rstrip(b"\0 ").decode("ascii"))
    shutter = struct.unpack("<I", _maker_entry(raw, 0x00A7))[0]
    return decrypt(b"0802" + bytes(3312), serial, shutter)


def _z8_nef(raw: bytes, stream: bytes, *, version: bytes = b"0803", length: int = 166,
            text=Z8_TEXT, model: str = Z8_MODEL, record_type: int = 7) -> bytes:
    """The synthetic file with model, colour record (offset 466, count at 260)
    and WhiteBalance text replaced."""
    plain = bytearray((37 * i + 11) & 0xFF for i in range(166))
    plain[0:4] = version
    struct.pack_into("<9h", plain, 0x90, *Z8_BODY)
    struct.pack_into("<h", plain, 0x3A, Z8_GATE)
    struct.pack_into("<h", plain, 0x3E, Z8_DECOY_GATE)
    record = bytes(plain[:4]) + bytes(a ^ b for a, b in zip(plain[4:], stream[4:166]))
    mutation = bytearray(_with_model(raw, model))
    if mutation[256:260] != struct.pack("<HH", 0x0097, 7) or mutation[466:470] != b"0802":
        raise AssertionError("fixture colour-data entry changed")
    mutation[258:260] = struct.pack("<H", record_type)
    mutation[260:264] = struct.pack("<I", length)
    mutation[466:466 + 166] = record
    result = bytes(mutation)
    return result if text is None else _with_wb_text(result, text)


def _test_z8(refusing: ct.CDLL, admitting: ct.CDLL, raw: bytes, reader) -> tuple[int, bytes]:
    """The Z 8's reader contract. Returns the case count and the valid file."""
    stream = _key_stream(raw)
    good = _z8_nef(raw, stream)
    count = 0
    status, _ = _parse(refusing, good, sentinel=True)
    if status != 2:
        raise AssertionError(f"the reader with the Z 8 switched off returned {status} for a Z 8 file")
    status, metadata = _parse(admitting, good)
    if status != 0 or metadata.group != Z8_GROUP or list(metadata.body_q14) != Z8_BODY:
        raise AssertionError(f"Z 8 0803 record: status {status}, group {metadata.group}, "
                             f"body {list(metadata.body_q14)}")
    if list(metadata.as_shot_rgb) != [1.5, 1.0, 1.75] \
            or (metadata.as_shot_auxiliary, metadata.as_shot_gate) != (Z8_CODE, Z8_GATE):
        raise AssertionError(f"Z 8 selector context {list(metadata.as_shot_rgb)}, "
                             f"{metadata.as_shot_auxiliary}, {metadata.as_shot_gate}")
    if reader(good) != (Z8_GROUP, Z8_BODY, Z8_GATE):
        raise AssertionError(f"the Python reader gives {reader(good)} for the Z 8 file")
    count += 2

    for text, code in WB_TEXTS:
        recognized = text not in UNRECOGNIZED_TEXTS
        for tiff_type in (2, 7):
            variant = _z8_nef(raw, stream, text=None)
            variant = _with_wb_text(variant, text, tiff_type)
            status, metadata = _parse(admitting, variant, sentinel=True)
            if recognized != (status == 0) or (recognized and metadata.as_shot_auxiliary != code):
                raise AssertionError(f"Z 8 WhiteBalance {text!r} type {tiff_type}: status {status}")
            if not recognized and status != 2:
                raise AssertionError(f"Z 8 unrecognized WhiteBalance {text!r} returned {status}")
            expected = (Z8_GROUP, Z8_BODY, Z8_GATE) if recognized else None
            if reader(variant) != expected:
                raise AssertionError(f"Z 8 WhiteBalance {text!r}: the Python reader gives {reader(variant)}")
            count += 1

    # TIFF ASCII ends with a NUL. A Z 8 text of type 2 without one is malformed;
    # undefined bytes (type 7) need none.
    for text, code in ((b"6100K", 8), (b"NATURAL AUTO", 21)):
        variant = _without_wb_terminator(_with_wb_text(_z8_nef(raw, stream, text=None), text, 7))
        status, metadata = _parse(admitting, variant)
        if status != 0 or metadata.as_shot_auxiliary != code or reader(variant) != (Z8_GROUP, Z8_BODY, Z8_GATE):
            raise AssertionError(f"Z 8 undefined WhiteBalance {text!r} without a NUL: status {status}")
        count += 1

    refused = [("missing WhiteBalance", _z8_nef(raw, stream, text=None), 3),
               ("WhiteBalance type", _with_wb_text(_z8_nef(raw, stream, text=None), Z8_TEXT, 3), 2),
               ("unterminated 6100K", _without_wb_terminator(_z8_nef(raw, stream, text=b"6100K")), 1),
               ("unterminated NATURAL AUTO", _without_wb_terminator(_z8_nef(raw, stream, text=b"NATURAL AUTO")), 1),
               ("record type", _z8_nef(raw, stream, record_type=2), 2)]
    refused += [(name, variant, 2) for name, variant in _damaged_headers(good)]
    refused += [(f"record length {n}", _z8_nef(raw, stream, length=n), 2) for n in (165, 167, 3316)]
    refused += [(f"version {v!r}", _z8_nef(raw, stream, version=v), 2) for v in Z8_REFUSED_VERSIONS]
    refused += [(f"0803 record of {m}", _z8_nef(raw, stream, model=m), 2)
                for m in [*VERSION8_MODELS, *VERSION9_REFUSED]]
    for name, variant, expected in refused:
        for parser in (refusing, admitting):
            status, _ = _parse(parser, variant, sentinel=True)
            if status != expected and not (parser is refusing and status == 2):
                raise AssertionError(f"Z 8 {name}: status {status}, expected {expected}")
        if reader(variant) is not None:
            raise AssertionError(f"Z 8 {name}: the Python reader accepts it")
        count += 1

    mutation = bytearray(good)
    mutation[374:378] = bytes(4)
    status, _ = _parse(admitting, bytes(mutation), sentinel=True)
    if status == 0:
        raise AssertionError("Z 8 zero WB_RBLevels denominator accepted")
    count += 1
    for length in range(len(good)):
        status, _ = _parse(admitting, good[:length], sentinel=True)
        if status == 0:
            raise AssertionError(f"accepted a truncated Z 8 input of {length} bytes")
        count += 1
    return count, good


def _test_version9_models(refusing: ct.CDLL, admitting: ct.CDLL, raw: bytes, reader) -> int:
    """The other version-9 models read the Z 8's record into their own group in
    both builds and refuse what the Z 8 refuses; the ZR and Z70 are refused."""
    stream = _key_stream(raw)
    count = 0
    for model, name in VERSION9_MODELS.items():
        good = _z8_nef(raw, stream, model=model)
        expected = (GROUPS[name], Z8_BODY, Z8_GATE)
        for parser in (refusing, admitting):
            status, metadata = _parse(parser, good, sentinel=True)
            if status != 0 or (metadata.group, list(metadata.body_q14), metadata.as_shot_gate) != expected \
                    or list(metadata.as_shot_rgb) != [1.5, 1.0, 1.75] or metadata.as_shot_auxiliary != Z8_CODE:
                raise AssertionError(f"{model} 0803 record: status {status}, group {metadata.group}")
            count += 1
        if reader(good) != expected:
            raise AssertionError(f"{model}: the Python reader gives {reader(good)}")
        refused = [("missing WhiteBalance", _z8_nef(raw, stream, model=model, text=None), 3),
                   ("unrecognized WhiteBalance", _z8_nef(raw, stream, model=model, text=b"FOO"), 2),
                   ("unterminated 6100K",
                    _without_wb_terminator(_z8_nef(raw, stream, model=model, text=b"6100K")), 1),
                   ("record length 3316", _z8_nef(raw, stream, model=model, length=3316), 2),
                   ("version 0802", _z8_nef(raw, stream, model=model, version=b"0802"), 2),
                   ("0802 record", _with_wb_text(_with_model(raw, model), Z8_TEXT), 2)]
        for label, variant, status_expected in refused:
            for parser in (refusing, admitting):
                status, _ = _parse(parser, variant, sentinel=True)
                if status != status_expected:
                    raise AssertionError(f"{model} {label}: status {status}, expected {status_expected}")
            if reader(variant) is not None:
                raise AssertionError(f"{model} {label}: the Python reader accepts it")
            count += 1
    for model in VERSION9_REFUSED:
        variant = _z8_nef(raw, stream, model=model)
        for parser in (refusing, admitting):
            status, _ = _parse(parser, variant, sentinel=True)
            if status != 2:
                raise AssertionError(f"{model} 0803 record: status {status}, expected 2")
        if reader(variant) is not None:
            raise AssertionError(f"{model}: the Python reader accepts it")
        count += 1
    return count


def _test_stored_gains(parser: ct.CDLL, raw: bytes, reader_context) -> int:
    """The as-shot gains are the binary32 values darktable's white balance stores.

    131202/65537 lies just below 1025/512 and rounds to it in binary32, so its
    Q9 key differs from the stored gain's. The reader must give the stored
    gain: activation, the saved history and every process call then agree on
    the as-shot key."""
    numerator, denominator = 131202, 65537
    stored = ct.c_float(numerator / denominator).value
    if (int(512 * numerator / denominator), int(512 * stored)) != (1024, 1025):
        raise AssertionError("the test rational no longer crosses a Q9 boundary in binary32")
    for name, good in (("Z 7_2", raw), ("Z 8", _z8_nef(raw, _key_stream(raw)))):
        variant = _with_red_level(good, numerator, denominator)
        status, metadata = _parse(parser, variant)
        if status != 0 or list(metadata.as_shot_rgb) != [stored, 1.0, 1.75]:
            raise AssertionError(f"{name}: as-shot gains {list(metadata.as_shot_rgb)}, stored as "
                                 f"{[stored, 1.0, 1.75]}")
        if reader_context(variant)["rgb"] != [stored, 1.0, 1.75]:
            raise AssertionError(f"{name}: the Python reader gives {reader_context(variant)['rgb']}")
    return 2


def _damaged_headers(good: bytes) -> list[tuple[str, bytes]]:
    """The file with one byte changed in the outer TIFF magic, the MakerNote
    signature (at 200) or the MakerNote's embedded TIFF header (at 210)."""
    cases = []
    for name, offset in (("TIFF magic", 2), ("MakerNote signature", 200), ("MakerNote version", 206),
                         ("MakerNote TIFF magic", 212), ("MakerNote IFD offset", 214)):
        mutation = bytearray(good)
        mutation[offset] ^= 1
        cases.append((name, bytes(mutation)))
    return cases


def _python_reader(temp: Path):
    """The independent Python reader, on file bytes.

    Returns a function giving (group, body, gate), or None where the reader
    refuses the file, and one giving everything it reads."""
    path = temp / "reader.nef"

    def context(raw: bytes) -> dict:
        path.write_bytes(raw)
        return read_nef(path)

    def read(raw: bytes):
        try:
            found = context(raw)
        except ValueError:
            return None
        return GROUPS[found["group"]], found["body_q14"], found["gate"]
    return read, context


def _test_models(parser: ct.CDLL, raw: bytes, reference: Metadata, reader) -> int:
    """Every version-8 model and record version decodes the same record into the model's group."""
    models = {model: GROUPS[name] for model, name in VERSION8_MODELS.items()}
    if len(models) != 9:
        raise AssertionError(f"expected nine supported models, found {len(models)}")
    count = 0
    for model, group in models.items():
        renamed = _with_model(raw, model)
        zero = b"\x00802"
        for version in VERSIONS + (zero,):
            variant = _with_version(renamed, version)
            status, metadata = _parse(parser, variant, sentinel=True)
            admitted = version != zero or model in ZERO_READS_0800
            expected = (group, list(reference.body_q14), reference.as_shot_gate) if admitted else None
            if reader(variant) != expected:
                raise AssertionError(f"{model} {version!r}: the Python reader gives {reader(variant)}, "
                                     f"expected {expected}")
            if not admitted:
                if status == 0:
                    raise AssertionError(f"{model}: a zero-led version accepted")
                count += 1
                continue
            if status != 0 or metadata.group != group:
                raise AssertionError(f"{model} {version!r}: status {status}, group {metadata.group}, expected {group}")
            for field in ("body_q14", "as_shot_rgb"):
                if list(getattr(metadata, field)) != list(getattr(reference, field)):
                    raise AssertionError(f"{model} {version!r}: {field} differs")
            if (metadata.as_shot_auxiliary, metadata.as_shot_gate) != (reference.as_shot_auxiliary,
                                                                         reference.as_shot_gate):
                raise AssertionError(f"{model} {version!r}: selector context differs")
            count += 1
        for version in REFUSED_VERSIONS:
            variant = _with_version(renamed, version)
            status, _ = _parse(parser, variant, sentinel=True)
            if status == 0:
                raise AssertionError(f"{model}: version {version!r} accepted")
            if reader(variant) is not None:
                raise AssertionError(f"{model}: the Python reader accepts version {version!r}")
            count += 1
    for model in REFUSED_MODELS:
        variant = _with_model(raw, model)
        status, _ = _parse(parser, variant, sentinel=True)
        if status != 2:
            raise AssertionError(f"unsupported model {model!r} returned {status}")
        if reader(variant) is not None:
            raise AssertionError(f"the Python reader accepts unsupported model {model!r}")
        count += 1
    return count


def _compile_library(temp: Path, refuse_z8: bool = False) -> ct.CDLL:
    """The reader as built by default, or with the Z 8 switched off. The
    default build gets no macro, so the source's own default is tested."""
    library = temp / f"libnikon_nef_{'refusing' if refuse_z8 else 'default'}.so"
    subprocess.run(
        [
            "cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", *(["-DNIKON_NEF_ADMIT_Z8=0"] if refuse_z8 else []),
            "-shared", "-fPIC", f"-I{INCLUDE}", str(SOURCE), "-lm",
            "-o", str(library),
        ],
        check=True,
    )
    parser = ct.CDLL(str(library))
    parser.nikon_nef_parse.argtypes = [ct.c_void_p, ct.c_size_t, ct.POINTER(Metadata)]
    parser.nikon_nef_parse.restype = ct.c_int
    return parser


def _parse(parser: ct.CDLL, raw: bytes, sentinel: bool = False):
    source = (ct.c_ubyte * len(raw)).from_buffer_copy(raw)
    metadata = Metadata()
    if sentinel:
        ct.memset(ct.byref(metadata), 0xA5, ct.sizeof(metadata))
    before = bytes(metadata)
    status = parser.nikon_nef_parse(source, len(raw), ct.byref(metadata))
    if status != 0 and bytes(metadata) != before:
        raise AssertionError("a rejected input partially changed parser output")
    return status, metadata


def _mutations(raw: bytes) -> list[tuple[str, bytes]]:
    cases = []

    mutation = bytearray(raw)
    mutation[0:2] = b"MM"
    cases.append(("big-endian-header", bytes(mutation)))

    mutation = bytearray(raw)
    mutation[466:470] = b"0902"
    cases.append(("unsupported-color-version", bytes(mutation)))

    mutation = bytearray(raw)
    mutation[4:8] = b"\xff\xff\xff\xff"
    cases.append(("root-offset-overflow", bytes(mutation)))

    mutation = bytearray(raw)
    mutation[264:268] = b"\xff\xff\xff\xff"
    cases.append(("maker-tag-offset-overflow", bytes(mutation)))

    mutation = bytearray(raw)
    mutation[258:260] = b"\x02\x00"
    cases.append(("color-tag-type", bytes(mutation)))

    mutation = bytearray(raw)
    mutation[374:378] = b"\x00\x00\x00\x00"
    cases.append(("zero-as-shot-denominator", bytes(mutation)))

    mutation = bytearray(raw)
    mutation[218:220] = struct.pack("<H", 5)
    mutation[268:280] = mutation[256:268]
    cases.append(("duplicate-maker-tag", bytes(mutation)))

    mutation = bytearray(raw)
    mutation[8:10] = struct.pack("<H", 4)
    mutation[46:58] = mutation[10:22]
    cases.append(("duplicate-root-tag", bytes(mutation)))

    cases.append(("wb-text-type", _with_wb_text(raw, b"AUTO1", tiff_type=3)))

    return cases + _damaged_headers(raw)


def _run_sanitizer(temp: Path, fixture: Path) -> None:
    harness = temp / "metadata_sanitizer.c"
    executable = temp / "metadata_sanitizer"
    harness.write_text(
        r'''#include "nikon_nef.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(int argc, char **argv)
{
  FILE *input;
  long length;
  unsigned char *bytes;
  nikon_nef_metadata output;
  if(argc != 2) return 2;
  input = fopen(argv[1], "rb");
  if(!input) return 3;
  if(fseek(input, 0, SEEK_END) != 0 || (length = ftell(input)) < 0
     || fseek(input, 0, SEEK_SET) != 0) return 4;
  bytes = (unsigned char *)malloc((size_t)length);
  if(!bytes || fread(bytes, 1, (size_t)length, input) != (size_t)length) return 5;
  fclose(input);
  for(size_t size = 0; size < (size_t)length; size++)
  {
    memset(&output, 0xa5, sizeof(output));
    const nikon_nef_metadata before = output;
    if(nikon_nef_parse(bytes, size, &output) == NIKON_NEF_OK) return 6;
    if(memcmp(&output, &before, sizeof(output)) != 0) return 7;
  }
  if(nikon_nef_parse(bytes, (size_t)length, &output) != NIKON_NEF_OK) return 8;
  for(size_t offset = 0; offset < (size_t)length; offset++)
  {
    const unsigned char saved = bytes[offset];
    bytes[offset] ^= 0x5a;
    (void)nikon_nef_parse(bytes, (size_t)length, &output);
    bytes[offset] = saved;
  }
  free(bytes);
  return 0;
}
''',
        encoding="utf-8",
    )
    subprocess.run(
        [
            "cc", "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            f"-I{INCLUDE}", str(harness), str(SOURCE), "-lm", "-o", str(executable),
        ],
        check=True,
    )
    subprocess.run([str(executable), str(fixture)], check=True)


def main() -> None:
    argument_parser = argparse.ArgumentParser(description=__doc__)
    argument_parser.add_argument("--sanitizers", action="store_true")
    args = argument_parser.parse_args()

    raw = FIXTURE.read_bytes()
    with tempfile.TemporaryDirectory(prefix="nikon-nef-test-") as temporary:
        temp = Path(temporary)
        parser = _compile_library(temp)
        status, metadata = _parse(parser, raw)
        if status != 0:
            raise AssertionError(f"synthetic 0211/0802 record returned {status}")
        if list(metadata.body_q14) != [16384, 1, 2, 3, 16383, 4, 5, 6, 16382]:
            raise AssertionError(f"wrong decoded Q14 body: {list(metadata.body_q14)}")
        if list(metadata.as_shot_rgb) != [1.5, 1.0, 1.75]:
            raise AssertionError(f"wrong as-shot gains: {list(metadata.as_shot_rgb)}")
        # The builder wrote -1234 at plaintext +0x3E; the fixture has no 0x0005 tag.
        if (metadata.as_shot_auxiliary, metadata.as_shot_gate) != (3, -1234):
            raise AssertionError(f"wrong as-shot selector context: "
                                 f"{metadata.as_shot_auxiliary}, {metadata.as_shot_gate}")
        if metadata.group != GROUPS["Z7"]:
            raise AssertionError(f"NIKON Z 7_2 read as group {metadata.group}")
        reader, reader_context = _python_reader(temp)
        model_cases = _test_models(parser, raw, metadata, reader)
        refusing = _compile_library(temp, refuse_z8=True)
        z8_cases, z8_file = _test_z8(refusing, parser, raw, reader)
        version9_cases = _test_version9_models(refusing, parser, raw, reader)
        stored_gain_cases = _test_stored_gains(parser, raw, reader_context)
        for text, code in WB_TEXTS:
            for tiff_type in (2, 7):
                status, variant = _parse(parser, _with_wb_text(raw, text, tiff_type))
                if status != 0 or variant.as_shot_auxiliary != code or variant.as_shot_gate != -1234:
                    raise AssertionError(f"WhiteBalance {text!r} type {tiff_type}: status {status}, "
                                         f"code {variant.as_shot_auxiliary}, expected {code}")

        truncations = 0
        for length in range(len(raw)):
            status, _ = _parse(parser, raw[:length], sentinel=True)
            if status == 0:
                raise AssertionError(f"accepted truncated input of {length} bytes")
            truncations += 1

        malformed_cases = 0
        for model in ("NIKON Z 7_2", "NIKON Z 50"):
            for name, malformed in _mutations(_with_model(raw, model)):
                status, _ = _parse(parser, malformed, sentinel=True)
                if status == 0:
                    raise AssertionError(f"accepted malformed input: {model}, {name}")
                if reader(malformed) is not None:
                    raise AssertionError(f"the Python reader accepts malformed input: {model}, {name}")
                malformed_cases += 1

        if args.sanitizers:
            _run_sanitizer(temp, FIXTURE)
            variant = temp / "synthetic_with_wb_text.nef"
            variant.write_bytes(_with_wb_text(raw, b"NATURAL AUTO"))
            _run_sanitizer(temp, variant)
            z8_path = temp / "synthetic_z8_0803.nef"
            z8_path.write_bytes(z8_file)
            _run_sanitizer(temp, z8_path)

    sanitizer_text = "; ASan/UBSan passed" if args.sanitizers else ""
    print(f"PASS: the synthetic 0802 file; {model_cases} model and version cases; {len(WB_TEXTS)} WhiteBalance texts "
          f"in two TIFF types; {stored_gain_cases} as-shot gains across a Q9 boundary in binary32; {truncations} "
          f"truncations; {malformed_cases} damaged files; {z8_cases} Z 8 0803 cases with the model switched on and "
          f"off; {version9_cases} cases of the other version-9 models; the Python reader accepts and refuses the "
          f"same files{sanitizer_text}")


if __name__ == "__main__":
    main()
