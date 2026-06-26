import bisect
import re
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path

HEADER_SIZE = 0x44
MAGIC = b"Warcraft III recorded game\x1a\x00"

MMD_RE = re.compile(rb"kMMD\.Dat\x00val:(\d+)\x00([^\x00]+)\x00")
INIT_PID_RE = re.compile(r"^init pid\s+(\d+)\s+(.+)$")
VARP_RE = re.compile(r"^VarP\s+(\d+)\s+([A-Za-z0-9_]+)\s*=\s*(.+)$")
FLAGP_RE = re.compile(r"^FlagP\s+(\d+)\s+(.+)$")
ROUND_LUMBER_RE = re.compile(r"^round_lumber_(\d+)$")


@dataclass
class BlockInfo:
    index: int
    file_offset: int
    raw_offset: int
    compressed_size: int
    decompressed_size: int
    checksum: int


@dataclass
class MMDEvent:
    block: int
    raw_offset: int
    record_id: int
    payload: str
    kind: str = "unknown"
    pid: int | None = None
    var: str | None = None
    value: str | None = None


@dataclass
class MMDState:
    players: dict[int, str] = field(default_factory=dict)
    round_lumber: dict[int, dict[int, int]] = field(default_factory=dict)


@dataclass
class ReplayAnalysis(MMDState):
    blocks: list[BlockInfo] = field(default_factory=list)
    events: list[MMDEvent] = field(default_factory=list)


@dataclass
class LiveParseState(MMDState):
    blocks: list[BlockInfo] = field(default_factory=list)
    next_file_offset: int = HEADER_SIZE
    next_block_index: int = 0
    next_raw_offset: int = 0
    raw_tail: bytes = b""
    seen_events: set[tuple[int, str]] = field(default_factory=set)


def u32le(data: bytes, off: int) -> int:
    return struct.unpack_from("<I", data, off)[0]


def block_for_raw_offset(blocks: list[BlockInfo], raw_offset: int) -> int:
    starts = [b.raw_offset for b in blocks]
    i = bisect.bisect_right(starts, raw_offset) - 1
    return blocks[i].index if i >= 0 else -1


def decompress_payload(payload: bytes) -> bytes:
    dec = zlib.decompressobj()
    raw = dec.decompress(payload)
    raw += dec.flush()
    return raw


def classify_event(state: MMDState, event: MMDEvent) -> MMDEvent:
    payload = event.payload

    if m := INIT_PID_RE.match(payload):
        event.kind = "init_pid"
        event.pid = int(m.group(1))
        event.value = m.group(2)
        state.players[event.pid] = event.value

    elif m := VARP_RE.match(payload):
        event.kind = "VarP"
        event.pid = int(m.group(1))
        event.var = m.group(2)
        event.value = m.group(3).strip()

        if rm := ROUND_LUMBER_RE.match(event.var):
            round_num = int(rm.group(1))
            try:
                lumber = int(event.value)
            except ValueError:
                lumber = None

            if lumber is not None:
                state.round_lumber.setdefault(round_num, {})[event.pid] = lumber

    elif m := FLAGP_RE.match(payload):
        event.kind = "FlagP"
        event.pid = int(m.group(1))
        event.value = m.group(2).strip()

    elif payload.startswith("DefVarP "):
        event.kind = "DefVarP"

    elif payload.startswith("DefEvent "):
        event.kind = "DefEvent"

    elif payload.startswith("init version"):
        event.kind = "init_version"

    elif payload.startswith("Event "):
        event.kind = "Event"

    return event


def decompress_blocks(data: bytes) -> tuple[list[BlockInfo], bytes]:
    blocks = []
    raw_all = bytearray()

    file_off = HEADER_SIZE
    raw_off = 0
    block_index = 0

    while file_off + 12 <= len(data):
        compressed_size = u32le(data, file_off)
        decompressed_size = u32le(data, file_off + 4)
        checksum = u32le(data, file_off + 8)

        if compressed_size == 0:
            break

        payload_start = file_off + 12
        payload_end = payload_start + compressed_size

        if payload_end > len(data):
            break

        payload = data[payload_start:payload_end]

        try:
            raw = decompress_payload(payload)
        except zlib.error as e:
            raise RuntimeError(
                f"zlib failed at block {block_index}, file offset 0x{file_off:x}: {e}"
            ) from e

        if decompressed_size and len(raw) != decompressed_size:
            print(
                f"warning: block {block_index}: declared {decompressed_size}, got {len(raw)}"
            )

        blocks.append(
            BlockInfo(
                index=block_index,
                file_offset=file_off,
                raw_offset=raw_off,
                compressed_size=compressed_size,
                decompressed_size=decompressed_size,
                checksum=checksum,
            )
        )

        raw_all.extend(raw)
        raw_off += len(raw)
        file_off = payload_end
        block_index += 1

    return blocks, bytes(raw_all)


def parse_mmd(raw: bytes, blocks: list[BlockInfo]) -> ReplayAnalysis:
    analysis = ReplayAnalysis(blocks=blocks)
    seen = set()

    for m in MMD_RE.finditer(raw):
        raw_offset = m.start()
        record_id = int(m.group(1))
        payload = m.group(2).decode("utf-8", errors="replace").strip()

        dedup_key = (raw_offset, record_id, payload)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        event = MMDEvent(
            block=block_for_raw_offset(blocks, raw_offset),
            raw_offset=raw_offset,
            record_id=record_id,
            payload=payload,
        )

        analysis.events.append(classify_event(analysis, event))

    return analysis


def parse_new_mmd_events(state: LiveParseState, new_raw: bytes) -> list[MMDEvent]:
    base_offset = state.next_raw_offset
    scan_base = base_offset - len(state.raw_tail)
    scan = state.raw_tail + new_raw

    events: list[MMDEvent] = []

    for m in MMD_RE.finditer(scan):
        absolute_raw_offset = scan_base + m.start()

        if absolute_raw_offset < base_offset:
            continue

        record_id = int(m.group(1))
        payload = m.group(2).decode("utf-8", errors="replace").strip()

        key = (record_id, payload)
        if key in state.seen_events:
            continue
        state.seen_events.add(key)

        event = MMDEvent(
            block=block_for_raw_offset(state.blocks, absolute_raw_offset),
            raw_offset=absolute_raw_offset,
            record_id=record_id,
            payload=payload,
        )

        events.append(classify_event(state, event))

    state.raw_tail = scan[-4096:]
    state.next_raw_offset += len(new_raw)

    return events


def try_read_complete_blocks(path: Path, state: LiveParseState) -> bytes:
    data = path.read_bytes()

    if len(data) < HEADER_SIZE:
        return b""

    raw_out = bytearray()
    off = state.next_file_offset

    while off + 12 <= len(data):
        compressed_size = u32le(data, off)
        decompressed_size = u32le(data, off + 4)
        checksum = u32le(data, off + 8)

        if compressed_size == 0:
            break

        payload_start = off + 12
        payload_end = payload_start + compressed_size

        if payload_end > len(data):
            break

        payload = data[payload_start:payload_end]

        try:
            raw = decompress_payload(payload)
        except zlib.error:
            break

        state.blocks.append(
            BlockInfo(
                index=state.next_block_index,
                file_offset=off,
                raw_offset=state.next_raw_offset + len(raw_out),
                compressed_size=compressed_size,
                decompressed_size=decompressed_size,
                checksum=checksum,
            )
        )

        raw_out.extend(raw)

        off = payload_end
        state.next_file_offset = off
        state.next_block_index += 1

    return bytes(raw_out)


def dump_block(path: Path, block_index: int):
    data = path.read_bytes()
    off = HEADER_SIZE

    for i in range(block_index + 1):
        compressed_size = u32le(data, off)
        decompressed_size = u32le(data, off + 4)
        checksum = u32le(data, off + 8)

        payload_start = off + 12
        payload_end = payload_start + compressed_size

        if payload_end > len(data):
            raise RuntimeError("incomplete block")

        payload = data[payload_start:payload_end]
        raw = decompress_payload(payload)

        if i == block_index:
            print(f"block:             {i}")
            print(f"file offset:       0x{off:x}")
            print(f"compressed size:   {compressed_size}")
            print(f"decompressed size: {decompressed_size}")
            print(f"checksum field:    0x{checksum:08x}")
            print()

            for m in re.finditer(rb"[\x20-\x7e]{4,}", raw):
                s = m.group().decode("ascii", errors="replace")
                print(f"{m.start():04x}: {s}")

            return

        off = payload_end
