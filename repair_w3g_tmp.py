#!/usr/bin/env python3
import argparse
import struct
import zlib
from pathlib import Path

from replay_paths import resolve_replay_path

HEADER_SIZE = 0x44
MAGIC = b"Warcraft III recorded game\x1a\x00"

DEFAULT_PRODUCT = b"PX3W"
DEFAULT_VERSION = 0x2774
DEFAULT_BUILD = 0x800017E5
DEFAULT_FLAGS = 0x0001C3A9


def parse_blocks(data: bytes):
    off = HEADER_SIZE
    blocks = 0
    decompressed_total = 0

    while off < len(data):
        if off + 12 > len(data):
            raise ValueError(f"truncated block header at offset 0x{off:x}")

        compressed_size, decompressed_size, block_crc = struct.unpack_from("<III", data, off)
        block_end = off + 12 + compressed_size

        if compressed_size <= 0:
            raise ValueError(f"invalid compressed block size at offset 0x{off:x}")

        if block_end > len(data):
            raise ValueError(
                f"block at 0x{off:x} claims end 0x{block_end:x}, "
                f"but file ends at 0x{len(data):x}"
            )

        blocks += 1
        decompressed_total += decompressed_size
        off = block_end

    return blocks, decompressed_total


def build_header(
    file_size: int,
    decompressed_size: int,
    block_count: int,
    product: bytes,
    version: int,
    build: int,
    flags: int,
):
    if len(product) != 4:
        raise ValueError("product must be exactly 4 bytes, e.g. PX3W")

    header = bytearray(HEADER_SIZE)

    header[0x00:0x1C] = MAGIC
    struct.pack_into("<I", header, 0x1C, HEADER_SIZE)
    struct.pack_into("<I", header, 0x20, file_size)
    struct.pack_into("<I", header, 0x24, 1)
    struct.pack_into("<I", header, 0x28, decompressed_size)
    struct.pack_into("<I", header, 0x2C, block_count)
    header[0x30:0x34] = product
    struct.pack_into("<I", header, 0x34, version)
    struct.pack_into("<I", header, 0x38, build)
    struct.pack_into("<I", header, 0x3C, flags)

    crc = zlib.crc32(header) & 0xFFFFFFFF
    struct.pack_into("<I", header, 0x40, crc)

    return bytes(header)


def repair_temp_replay(input_path: Path, output_path: Path, args):
    data = input_path.read_bytes()

    if len(data) <= HEADER_SIZE:
        raise ValueError("file too small")

    payload = data[HEADER_SIZE:]

    block_count, decompressed_size = parse_blocks(data)

    header = build_header(
        file_size=len(data),
        decompressed_size=decompressed_size,
        block_count=block_count,
        product=args.product.encode("ascii"),
        version=int(args.version, 0),
        build=int(args.build, 0),
        flags=int(args.flags, 0),
    )

    output_path.write_bytes(header + payload)

    print(f"input:              {input_path}")
    print(f"output:             {output_path}")
    print(f"file size:          {len(data)}")
    print(f"compressed blocks:  {block_count}")
    print(f"decompressed size:  {decompressed_size}")


def main():
    parser = argparse.ArgumentParser(
        description="Repair a Warcraft III TempReplay .w3g by rebuilding its header."
    )

    parser.add_argument("input", type=Path)
    parser.add_argument("-o", "--output", type=Path)

    parser.add_argument("--product", default=DEFAULT_PRODUCT.decode("ascii"))
    parser.add_argument("--version", default=hex(DEFAULT_VERSION))
    parser.add_argument("--build", default=hex(DEFAULT_BUILD))
    parser.add_argument("--flags", default=hex(DEFAULT_FLAGS))

    args = parser.parse_args()

    input_path = resolve_replay_path(args.input)
    output_path = (
        resolve_replay_path(args.output)
        if args.output
        else input_path.with_name(input_path.stem + "_repaired.w3g")
    )

    repair_temp_replay(input_path, output_path, args)


if __name__ == "__main__":
    main()
