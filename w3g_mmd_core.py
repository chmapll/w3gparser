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
SPELL_EVENT_RE = re.compile(r"^Event Spell\s+(.+)\s+([01])$")
SPELL_DISPLAY_NAMES = {
    "Immolation": "Immolation",
    "War Stomp": "War Stomp",
    "Thornmail": "Thornmail",
    "Choc martial": "War Stomp",
    "Onde de choc": "Shockwave",
    "Shockwave": "Shockwave",
    "Schockwelle": "Shockwave",
    "Kriegsdonner": "War Stomp",
    "Bojowe Stąpnięcie": "War Stomp",
}
SPELL_LANGUAGE_PRIORITY = {
    "Immolation": 0,
    "War Stomp": 0,
    "Thornmail": 0,
    "Shockwave": 0,
    "Choc martial": 1,
    "Onde de choc": 1,
    "Schockwelle": 1,
    "Kriegsdonner": 1,
    "Bojowe Stąpnięcie": 1,
}

KING_UPGRADE_RAWCODES = {
    b"900u": "attack",
    b"800u": "hp",
    b"A00u": "regen",
}
KING_UPGRADE_ACTION_FORMS = {
    (32, 0),
    (43, 11),
    (45, 13),
    (53, 21),
    (56, 24),
    (66, 34),
    (69, 24),
    (69, 37),
    (82, 24),
}
KING_UPGRADE_DUPLICATE_RAW_WINDOW = 1000
SEND_ACTION_FORMS = {
    (32, 0),
    (43, 11),
    (53, 21),
    (56, 24),
    (69, 11),
}
CANCEL_ORDER_PAYLOAD = bytes.fromhex("08000d0010400008000d00")
SELL_ORDER_PAYLOAD = bytes.fromhex("0a020d001040000a020d00")
UNIT_CANCEL_SUPPRESSION_RAW_WINDOW = 8192
RAW_TAIL_SIZE = max(
    4096,
    UNIT_CANCEL_SUPPRESSION_RAW_WINDOW,
    KING_UPGRADE_DUPLICATE_RAW_WINDOW,
)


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
    spell_priority: int | None = None


@dataclass
class KingUpgradeEvent:
    block: int
    raw_offset: int
    replay_player_id: int
    mmd_pid: int | None
    upgrade: str
    rawcode: str


@dataclass
class UnitBuildEvent:
    block: int
    raw_offset: int
    replay_player_id: int
    mmd_pid: int | None
    rawcode: str


@dataclass
class SendEvent:
    block: int
    raw_offset: int
    replay_player_id: int
    mmd_pid: int | None
    rawcode: str


@dataclass
class UnitCancelEvent:
    block: int
    raw_offset: int
    replay_player_id: int
    mmd_pid: int | None
    rawcode: str
    object_handle: bytes


@dataclass
class UnitSellEvent:
    block: int
    raw_offset: int
    replay_player_id: int
    mmd_pid: int | None
    rawcode: str
    object_handle: bytes


@dataclass
class MMDState:
    players: dict[int, str] = field(default_factory=dict)
    round_lumber: dict[int, dict[int, int]] = field(default_factory=dict)
    replay_players: dict[int, str] = field(default_factory=dict)
    king_upgrade_counts: dict[int, dict[str, int]] = field(default_factory=dict)
    king_spells: dict[int, str] = field(default_factory=dict)
    king_spell_priorities: dict[int, int] = field(default_factory=dict)


@dataclass
class ReplayAnalysis(MMDState):
    blocks: list[BlockInfo] = field(default_factory=list)
    events: list[MMDEvent] = field(default_factory=list)
    king_upgrades: list[KingUpgradeEvent] = field(default_factory=list)
    unit_builds: list[UnitBuildEvent] = field(default_factory=list)
    sends: list[SendEvent] = field(default_factory=list)


@dataclass
class LiveParseState(MMDState):
    blocks: list[BlockInfo] = field(default_factory=list)
    next_file_offset: int = HEADER_SIZE
    next_block_index: int = 0
    next_raw_offset: int = 0
    raw_tail: bytes = b""
    seen_events: set[tuple[int, str]] = field(default_factory=set)
    seen_king_upgrades: set[tuple[int, int, str]] = field(default_factory=set)
    seen_unit_builds: set[tuple[int, int, str]] = field(default_factory=set)
    seen_unit_cancels: set[tuple[int, int, str, bytes]] = field(default_factory=set)
    seen_unit_sells: set[tuple[int, int, str, bytes]] = field(default_factory=set)
    seen_sends: set[tuple[int, int, str]] = field(default_factory=set)
    pending_unit_builds: list[UnitBuildEvent] = field(default_factory=list)


def u32le(data: bytes, off: int) -> int:
    return struct.unpack_from("<I", data, off)[0]


def u16le(data: bytes, off: int) -> int:
    return struct.unpack_from("<H", data, off)[0]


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

    elif m := SPELL_EVENT_RE.match(payload):
        event.kind = "spell"
        event.pid = int(m.group(2))
        raw_spell = m.group(1).replace("\\ ", " ")
        event.value = SPELL_DISPLAY_NAMES.get(raw_spell, raw_spell)
        event.spell_priority = SPELL_LANGUAGE_PRIORITY.get(raw_spell, 2)
        record_king_spell(state, event)

    elif payload.startswith("Event "):
        event.kind = "Event"

    return event


def record_king_spell(state: MMDState, event: MMDEvent):
    if event.pid is None or event.value is None:
        return

    priority = event.spell_priority if event.spell_priority is not None else 2
    current_priority = state.king_spell_priorities.get(event.pid)
    if current_priority is not None and priority > current_priority:
        return

    state.king_spells[event.pid] = event.value
    state.king_spell_priorities[event.pid] = priority


def read_c_string(data: bytes, off: int, max_len: int = 64) -> tuple[str, int] | None:
    end_limit = min(len(data), off + max_len)
    end = data.find(b"\x00", off, end_limit)
    if end == -1:
        return None

    raw = data[off:end]
    if not raw:
        return None

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None

    if any(ord(ch) < 0x20 for ch in text):
        return None

    return text, end + 1


def parse_replay_players(raw: bytes) -> dict[int, str]:
    players: dict[int, str] = {}

    # Host/player record at replay start. The player id is followed by name\0.
    if len(raw) > 6 and raw[0] == 0x10:
        player_id = raw[5]
        parsed = read_c_string(raw, 6)
        if parsed:
            name, _next_off = parsed
            players[player_id] = name

    # Additional player records appear as 0x16 <replay-player-id> <name>\0.
    for i in range(max(0, min(len(raw), 8192) - 3)):
        if raw[i] != 0x16:
            continue

        player_id = raw[i + 1]
        if player_id > 27:
            continue

        parsed = read_c_string(raw, i + 2)
        if not parsed:
            continue

        name, _next_off = parsed
        if "#" not in name:
            continue

        players[player_id] = name

    return players


def mmd_pid_for_replay_player(state: MMDState, replay_player_id: int) -> int | None:
    replay_name = state.replay_players.get(replay_player_id)
    if replay_name is None:
        return None

    for pid, name in state.players.items():
        if name == replay_name:
            return pid

    return None


def iter_king_upgrade_offsets(scan: bytes, scan_base: int = 0):
    start = 0

    while True:
        off = scan.find(b"\x7a", start)
        if off == -1:
            return

        subaction = scan[off : off + 32]
        if len(subaction) < 32:
            return

        for rawcode, upgrade in KING_UPGRADE_RAWCODES.items():
            if (
                subaction[9:13] == b"lesA"
                and subaction[13:17] == rawcode
                and subaction[17:20] == b"\x10\x40\x00"
                and subaction[20:24] == rawcode
                and subaction[24:32] == b"\xff" * 8
            ):
                yield scan_base + off, upgrade, rawcode.decode("ascii")

        start = off + 1


def iter_send_offsets(scan: bytes, scan_base: int = 0):
    start = 0
    king_rawcodes = set(KING_UPGRADE_RAWCODES)

    while True:
        off = scan.find(b"\x7a", start)
        if off == -1:
            return

        subaction = scan[off : off + 32]
        if len(subaction) < 32:
            return

        rawcode = subaction[13:17]
        if (
            subaction[9:13] == b"lesA"
            and is_ascii_rawcode(rawcode)
            and rawcode not in king_rawcodes
            and subaction[17:20] == b"\x10\x40\x00"
            and subaction[20:24] == rawcode
            and subaction[24:32] == b"\xff" * 8
        ):
            yield scan_base + off, rawcode.decode("ascii")

        start = off + 1


def iter_dus_send_offsets(scan: bytes, scan_base: int = 0):
    start = 0

    while True:
        off = scan.find(b"\x7a", start)
        if off == -1:
            return

        subaction = scan[off : off + 32]
        if len(subaction) < 32:
            return

        rawcode = subaction[13:17]
        if (
            subaction[9:13] == b"dusA"
            and is_ascii_rawcode(rawcode)
            and subaction[17:20] == b"\x10\x40\x00"
            and subaction[20:24] == rawcode
            and subaction[24:32] == b"\xff" * 8
        ):
            yield scan_base + off, rawcode.decode("ascii")

        start = off + 1


def is_ascii_rawcode(rawcode: bytes) -> bool:
    return len(rawcode) == 4 and all(
        0x30 <= b <= 0x39 or 0x41 <= b <= 0x5A or 0x61 <= b <= 0x7A
        for b in rawcode
    )


def iter_unit_build_offsets(scan: bytes, scan_base: int = 0):
    start = 0

    while True:
        off = scan.find(b"\x79", start)
        if off == -1:
            return

        action = scan[off : off + 38]
        if len(action) < 38:
            return

        rawcode = action[34:38]
        if (
            action[9:13] == b"\x38\x03\x08\x00"
            and action[21] == 0x7A
            and action[30:34] == b"ubUA"
            and is_ascii_rawcode(rawcode)
        ):
            yield scan_base + off, rawcode.decode("ascii")

        start = off + 1


def iter_direct_unit_build_offsets(scan: bytes, scan_base: int = 0):
    start = 0

    while True:
        off = scan.find(b"\x7a", start)
        if off == -1:
            return

        action = scan[off : off + 17]
        if len(action) < 17:
            return

        rawcode = action[13:17]
        if action[9:13] == b"ubUA" and is_ascii_rawcode(rawcode):
            yield scan_base + off, rawcode.decode("ascii")

        start = off + 1


def iter_player_actions(scan: bytes, scan_base: int = 0):
    for record_start in range(max(0, len(scan) - 4)):
        if scan[record_start] not in (0x1E, 0x1F):
            continue
        if record_start + 5 > len(scan):
            continue

        size = u16le(scan, record_start + 1)
        body_start = record_start + 5
        body_end = body_start + size - 2

        if size < 2 or body_end > len(scan):
            continue

        actions = []
        chunk_offset = body_start
        while chunk_offset + 3 <= body_end:
            replay_player_id = scan[chunk_offset]
            action_len = u16le(scan, chunk_offset + 1)
            action_start = chunk_offset + 3
            action_end = action_start + action_len

            if action_len <= 0 or action_end > body_end:
                break

            actions.append(
                (
                    replay_player_id,
                    scan_base + action_start,
                    scan_base + action_end,
                    scan[action_start:action_end],
                )
            )
            chunk_offset = action_end
        else:
            if chunk_offset == body_end:
                yield from actions


def unit_cancel_context(action: bytes) -> tuple[str, bytes] | None:
    if (
        len(action) == 69
        and action[:2] == b"\x76\x2d"
        and action[55:57] == b"\x1a\x19"
        and is_ascii_rawcode(action[57:61])
        and action[47:55] == action[61:69]
    ):
        return action[57:61].decode("ascii"), action[61:69]

    return None


def is_unit_cancel_order(action: bytes, object_handle: bytes) -> bool:
    return (
        len(action) == 33
        and action[:2] == b"\x61\x7a"
        and action[2:10] == object_handle
        and action[10:14] == b"\x00" * 4
        and action[14:25] == CANCEL_ORDER_PAYLOAD
        and action[25:33] == b"\xff" * 8
    )


def is_unit_sell_order(action: bytes, object_handle: bytes) -> bool:
    return (
        len(action) == 43
        and action[:2] == b"\x76\x2d"
        and action[11] == 0x7A
        and action[12:20] == object_handle
        and action[20:24] == b"800A"
        and action[24:35] == SELL_ORDER_PAYLOAD
        and action[35:43] == b"\xff" * 8
    )


def parse_unit_cancels(
    state: MMDState,
    raw: bytes,
    blocks: list[BlockInfo],
    scan_base: int = 0,
) -> list[UnitCancelEvent]:
    actions = list(iter_player_actions(raw, scan_base))
    cancels: list[UnitCancelEvent] = []

    for i, (replay_player_id, action_start, _action_end, action) in enumerate(actions):
        context = unit_cancel_context(action)
        if context is None:
            continue

        rawcode, object_handle = context
        for next_replay_player_id, next_start, _next_end, next_action in actions[
            i + 1 : i + 12
        ]:
            if next_replay_player_id != replay_player_id:
                continue
            if not is_unit_cancel_order(next_action, object_handle):
                continue

            cancels.append(
                UnitCancelEvent(
                    block=block_for_raw_offset(blocks, next_start),
                    raw_offset=next_start,
                    replay_player_id=replay_player_id,
                    mmd_pid=mmd_pid_for_replay_player(state, replay_player_id),
                    rawcode=rawcode,
                    object_handle=object_handle,
                )
            )
            break

    return cancels


def parse_unit_sells(
    state: MMDState,
    raw: bytes,
    blocks: list[BlockInfo],
    scan_base: int = 0,
) -> list[UnitSellEvent]:
    actions = list(iter_player_actions(raw, scan_base))
    sells: list[UnitSellEvent] = []

    for i, (replay_player_id, action_start, _action_end, action) in enumerate(actions):
        context = unit_cancel_context(action)
        if context is None:
            continue

        rawcode, object_handle = context
        for next_replay_player_id, next_start, _next_end, next_action in actions[
            i + 1 : i + 12
        ]:
            if next_replay_player_id != replay_player_id:
                continue
            if not is_unit_sell_order(next_action, object_handle):
                continue

            sells.append(
                UnitSellEvent(
                    block=block_for_raw_offset(blocks, next_start),
                    raw_offset=next_start,
                    replay_player_id=replay_player_id,
                    mmd_pid=mmd_pid_for_replay_player(state, replay_player_id),
                    rawcode=rawcode,
                    object_handle=object_handle,
                )
            )
            break

    return sells


def find_action_for_offset(
    scan: bytes, raw_offset: int, scan_base: int = 0
) -> tuple[int, int, int, int] | None:
    local_offset = raw_offset - scan_base
    search_start = max(0, local_offset - 512)

    for record_start in range(local_offset, search_start - 1, -1):
        if scan[record_start] not in (0x1E, 0x1F):
            continue
        if record_start + 5 > len(scan):
            continue

        size = u16le(scan, record_start + 1)
        body_start = record_start + 5
        body_end = body_start + size - 2

        if size < 2 or body_end > len(scan):
            continue
        if not (body_start <= local_offset < body_end):
            continue

        chunk_offset = body_start
        while chunk_offset + 3 <= body_end:
            replay_player_id = scan[chunk_offset]
            action_len = u16le(scan, chunk_offset + 1)
            action_start = chunk_offset + 3
            action_end = action_start + action_len

            if action_end > body_end:
                break
            if action_start <= local_offset < action_end:
                return (
                    scan_base + chunk_offset,
                    replay_player_id,
                    scan_base + action_start,
                    scan_base + action_end,
                )

            chunk_offset = action_end

    return None


def parse_king_upgrades(
    state: MMDState,
    raw: bytes,
    blocks: list[BlockInfo],
    scan_base: int = 0,
) -> list[KingUpgradeEvent]:
    upgrades: list[KingUpgradeEvent] = []
    recent: dict[tuple[int, str, bytes], int] = {}

    for raw_offset, upgrade, rawcode in iter_king_upgrade_offsets(raw, scan_base):
        action = find_action_for_offset(raw, raw_offset, scan_base)
        if action is None:
            continue

        _chunk_offset, replay_player_id, action_start, action_end = action
        action_len = action_end - action_start
        rel_offset = raw_offset - action_start
        if (action_len, rel_offset) not in KING_UPGRADE_ACTION_FORMS:
            continue

        local_action_start = action_start - scan_base
        local_action_end = action_end - scan_base
        action_bytes = raw[local_action_start:local_action_end]
        duplicate_key = (replay_player_id, upgrade, action_bytes)
        previous_offset = recent.get(duplicate_key)
        if (
            previous_offset is not None
            and raw_offset - previous_offset <= KING_UPGRADE_DUPLICATE_RAW_WINDOW
        ):
            recent[duplicate_key] = raw_offset
            continue
        recent[duplicate_key] = raw_offset

        upgrades.append(
            KingUpgradeEvent(
                block=block_for_raw_offset(blocks, raw_offset),
                raw_offset=raw_offset,
                replay_player_id=replay_player_id,
                mmd_pid=mmd_pid_for_replay_player(state, replay_player_id),
                upgrade=upgrade,
                rawcode=rawcode,
            )
        )

    return upgrades


def parse_unit_builds(
    state: MMDState,
    raw: bytes,
    blocks: list[BlockInfo],
    scan_base: int = 0,
) -> list[UnitBuildEvent]:
    builds: list[UnitBuildEvent] = []

    for iterator in (
        iter_unit_build_offsets,
        iter_direct_unit_build_offsets,
    ):
        for raw_offset, rawcode in iterator(raw, scan_base):
            action = find_action_for_offset(raw, raw_offset, scan_base)
            if action is None:
                continue

            _chunk_offset, replay_player_id, action_start, action_end = action
            action_len = action_end - action_start
            rel_offset = raw_offset - action_start

            if iterator is iter_unit_build_offsets:
                if action_len != 38 or rel_offset != 0:
                    continue
            elif not (
                (action_len == 17 and rel_offset == 0)
                or (action_len == 28 and rel_offset == 11)
            ):
                continue

            builds.append(
                UnitBuildEvent(
                    block=block_for_raw_offset(blocks, raw_offset),
                    raw_offset=raw_offset,
                    replay_player_id=replay_player_id,
                    mmd_pid=mmd_pid_for_replay_player(state, replay_player_id),
                    rawcode=rawcode,
                )
            )

    builds.sort(key=lambda build: build.raw_offset)
    deduped: list[UnitBuildEvent] = []
    seen: set[tuple[int, int, str]] = set()
    for build in builds:
        key = (build.raw_offset, build.replay_player_id, build.rawcode)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(build)

    return deduped


def parse_sends(
    state: MMDState,
    raw: bytes,
    blocks: list[BlockInfo],
    scan_base: int = 0,
) -> list[SendEvent]:
    sends: list[SendEvent] = []

    for iterator, action_forms in (
        (iter_send_offsets, SEND_ACTION_FORMS),
        (iter_dus_send_offsets, {(43, 11)}),
    ):
        for raw_offset, rawcode in iterator(raw, scan_base):
            action = find_action_for_offset(raw, raw_offset, scan_base)
            if action is None:
                continue

            _chunk_offset, replay_player_id, action_start, action_end = action
            action_len = action_end - action_start
            rel_offset = raw_offset - action_start
            if (action_len, rel_offset) not in action_forms:
                continue

            sends.append(
                SendEvent(
                    block=block_for_raw_offset(blocks, raw_offset),
                    raw_offset=raw_offset,
                    replay_player_id=replay_player_id,
                    mmd_pid=mmd_pid_for_replay_player(state, replay_player_id),
                    rawcode=rawcode,
                )
            )

    sends.sort(key=lambda event: event.raw_offset)

    return sends


def suppress_cancelled_unit_builds(
    builds: list[UnitBuildEvent], cancels: list[UnitCancelEvent]
) -> list[UnitBuildEvent]:
    remaining = list(builds)

    for cancel in sorted(cancels, key=lambda event: event.raw_offset):
        for i in range(len(remaining) - 1, -1, -1):
            build = remaining[i]
            if build.raw_offset >= cancel.raw_offset:
                continue
            if build.replay_player_id != cancel.replay_player_id:
                continue
            if build.rawcode != cancel.rawcode:
                continue

            del remaining[i]
            break

    return remaining


def suppress_sold_unit_builds(
    builds: list[UnitBuildEvent], sells: list[UnitSellEvent]
) -> list[UnitBuildEvent]:
    remaining = list(builds)

    for sell in sorted(sells, key=lambda event: event.raw_offset):
        for i in range(len(remaining) - 1, -1, -1):
            build = remaining[i]
            if build.raw_offset >= sell.raw_offset:
                continue
            if build.replay_player_id != sell.replay_player_id:
                continue
            if build.rawcode != sell.rawcode:
                continue

            del remaining[i]
            break

    return remaining


def record_king_upgrade(state: MMDState, event: KingUpgradeEvent):
    if event.mmd_pid is None:
        return

    counts = state.king_upgrade_counts.setdefault(event.mmd_pid, {})
    counts[event.upgrade] = counts.get(event.upgrade, 0) + 1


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
    analysis.replay_players.update(parse_replay_players(raw))
    seen = set()
    seen_spell_payloads: set[str] = set()

    for m in MMD_RE.finditer(raw):
        raw_offset = m.start()
        record_id = int(m.group(1))
        payload = m.group(2).decode("utf-8", errors="replace").strip()

        if payload.startswith("Event Spell "):
            if payload in seen_spell_payloads:
                continue
            seen_spell_payloads.add(payload)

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

    analysis.king_upgrades = parse_king_upgrades(analysis, raw, blocks)
    for upgrade in analysis.king_upgrades:
        record_king_upgrade(analysis, upgrade)
    analysis.unit_builds = suppress_sold_unit_builds(
        suppress_cancelled_unit_builds(
            parse_unit_builds(analysis, raw, blocks),
            parse_unit_cancels(analysis, raw, blocks),
        ),
        parse_unit_sells(analysis, raw, blocks),
    )
    analysis.sends = parse_sends(analysis, raw, blocks)

    return analysis


def parse_new_live_events(
    state: LiveParseState, new_raw: bytes
) -> tuple[
    list[MMDEvent],
    list[KingUpgradeEvent],
    list[UnitBuildEvent],
    list[SendEvent],
    list[UnitSellEvent],
]:
    base_offset = state.next_raw_offset
    scan_base = base_offset - len(state.raw_tail)
    scan = state.raw_tail + new_raw

    state.replay_players.update(parse_replay_players(scan))

    events: list[MMDEvent] = []
    upgrades: list[KingUpgradeEvent] = []
    builds: list[UnitBuildEvent] = []
    sends: list[SendEvent] = []
    sells: list[UnitSellEvent] = []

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

    for upgrade in parse_king_upgrades(state, scan, state.blocks, scan_base):
        key = (upgrade.raw_offset, upgrade.replay_player_id, upgrade.rawcode)
        if key in state.seen_king_upgrades:
            continue
        state.seen_king_upgrades.add(key)
        record_king_upgrade(state, upgrade)
        upgrades.append(upgrade)

    cancels: list[UnitCancelEvent] = []
    for cancel in parse_unit_cancels(state, scan, state.blocks, scan_base):
        key = (
            cancel.raw_offset,
            cancel.replay_player_id,
            cancel.rawcode,
            cancel.object_handle,
        )
        if key in state.seen_unit_cancels:
            continue
        state.seen_unit_cancels.add(key)
        cancels.append(cancel)

    for sell in parse_unit_sells(state, scan, state.blocks, scan_base):
        key = (
            sell.raw_offset,
            sell.replay_player_id,
            sell.rawcode,
            sell.object_handle,
        )
        if key in state.seen_unit_sells:
            continue
        state.seen_unit_sells.add(key)
        sells.append(sell)

    for build in parse_unit_builds(state, scan, state.blocks, scan_base):
        key = (build.raw_offset, build.replay_player_id, build.rawcode)
        if key in state.seen_unit_builds:
            continue
        state.seen_unit_builds.add(key)
        state.pending_unit_builds.append(build)

    for send in parse_sends(state, scan, state.blocks, scan_base):
        key = (send.raw_offset, send.replay_player_id, send.rawcode)
        if key in state.seen_sends:
            continue
        state.seen_sends.add(key)
        sends.append(send)

    state.pending_unit_builds = suppress_cancelled_unit_builds(
        state.pending_unit_builds, cancels
    )
    state.pending_unit_builds = suppress_sold_unit_builds(
        state.pending_unit_builds, sells
    )

    emit_before = base_offset + len(new_raw) - UNIT_CANCEL_SUPPRESSION_RAW_WINDOW
    pending: list[UnitBuildEvent] = []
    for build in state.pending_unit_builds:
        if build.raw_offset <= emit_before:
            builds.append(build)
        else:
            pending.append(build)
    state.pending_unit_builds = pending

    state.raw_tail = scan[-RAW_TAIL_SIZE:]
    state.next_raw_offset += len(new_raw)

    return events, upgrades, builds, sends, sells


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
