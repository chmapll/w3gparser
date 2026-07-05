import json
from dataclasses import dataclass, field
from pathlib import Path

from w3g_mmd_core import (
    KingUpgradeEvent,
    LiveParseState,
    MMDEvent,
    SendEvent,
    UnitBuildEvent,
    UnitSellEvent,
)

UPGRADE_CAPS = {
    "attack": 30,
    "regen": 20,
    "hp": 20,
}
UNIT_RAWCODES_PATH = Path(__file__).with_name("unit_rawcodes.json")
SEND_RAWCODES_PATH = Path(__file__).with_name("send_rawcodes.json")


@dataclass
class UnitInfo:
    name: str
    tier: int | None


@dataclass
class SendInfo:
    name: str
    value: int | None


@dataclass
class RollState:
    rolls_by_pid: dict[int, list[list[str | None]]] = field(default_factory=dict)


def load_unit_catalog() -> dict[str, UnitInfo]:
    try:
        races = json.loads(UNIT_RAWCODES_PATH.read_text())
    except FileNotFoundError:
        return {}

    catalog = {}
    for units in races.values():
        if not isinstance(units, dict):
            continue
        for tier, (rawcode, name) in enumerate(units.items()):
            catalog[str(rawcode)] = UnitInfo(name=str(name), tier=tier)

    return catalog


def load_send_catalog() -> dict[str, SendInfo]:
    try:
        sends = json.loads(SEND_RAWCODES_PATH.read_text())
    except FileNotFoundError:
        return {}

    if not isinstance(sends, dict):
        return {}

    catalog = {}
    for rawcode, data in sends.items():
        if not isinstance(rawcode, str):
            continue

        if isinstance(data, str):
            catalog[rawcode] = SendInfo(name=data, value=None)
            continue

        if not isinstance(data, dict):
            continue

        name = data.get("name")
        value = data.get("value")
        if not isinstance(name, str):
            continue
        if not isinstance(value, int):
            value = None
        catalog[rawcode] = SendInfo(name=name, value=value)

    return catalog


def load_send_names() -> dict[str, str]:
    return {
        rawcode: info.name
        for rawcode, info in load_send_catalog().items()
    }


def team_pid_range(only_t1: bool, only_t2: bool) -> range:
    if only_t1:
        return range(0, 4)
    if only_t2:
        return range(4, 8)
    return range(0, 8)


def event_matches_team(
    event: KingUpgradeEvent | UnitBuildEvent | SendEvent | UnitSellEvent,
    only_t1: bool,
    only_t2: bool,
) -> bool:
    if event.mmd_pid is None:
        return not (only_t1 or only_t2)

    if only_t1:
        return 0 <= event.mmd_pid <= 3
    if only_t2:
        return 4 <= event.mmd_pid <= 7
    return True


def spell_matches_team(event: MMDEvent, only_t1: bool, only_t2: bool) -> bool:
    if event.pid is None:
        return not (only_t1 or only_t2)
    if only_t1:
        return event.pid == 0
    if only_t2:
        return event.pid == 1
    return True


def player_label(
    state: LiveParseState,
    mmd_pid: int | None,
    replay_player_id: int | None = None,
    verbose: bool = False,
) -> str:
    if mmd_pid is not None:
        if verbose:
            name = state.players.get(mmd_pid, f"P{mmd_pid}")
            return f"P{mmd_pid} {name}"
        return f"P{mmd_pid}"

    if replay_player_id is not None:
        if verbose:
            name = state.replay_players.get(replay_player_id)
            return (
                f"R{replay_player_id} {name}"
                if name
                else f"R{replay_player_id}"
            )
        return f"R{replay_player_id}"

    return "unknown"


def update_roll_state(
    roll_state: RollState,
    builds: list[UnitBuildEvent],
    unit_catalog: dict[str, UnitInfo],
):
    for build in sorted(builds, key=lambda event: event.raw_offset):
        if build.mmd_pid is None:
            continue

        info = unit_catalog.get(build.rawcode)
        if info is None or info.tier is None:
            continue

        player_rolls = roll_state.rolls_by_pid.setdefault(
            build.mmd_pid, [[None] * 6]
        )
        current_roll = player_rolls[-1]
        current_unit = current_roll[info.tier]

        if current_unit is None or current_unit == info.name:
            current_roll[info.tier] = info.name
        else:
            new_roll: list[str | None] = [None] * 6
            new_roll[info.tier] = info.name
            player_rolls.append(new_roll)


def render_overall_rolls(
    roll_state: RollState, only_t1: bool, only_t2: bool
) -> str | None:
    lines = []

    for pid in team_pid_range(only_t1, only_t2):
        rolls = roll_state.rolls_by_pid.get(pid)
        if not rolls:
            continue

        for roll in rolls:
            values = ", ".join(unit if unit is not None else "??" for unit in roll)
            lines.append(f"P{pid}: [{values}]")

    return "\n".join(lines) if lines else None


def render_units_section(
    state: LiveParseState,
    builds: list[UnitBuildEvent],
    unit_catalog: dict[str, UnitInfo],
) -> str | None:
    lines = []

    for build in sorted(builds, key=lambda event: event.raw_offset):
        player = player_label(state, build.mmd_pid, build.replay_player_id)
        unit = unit_catalog.get(build.rawcode)
        lines.append(f"{player}: {unit.name if unit else 'unknown unit'}")

    return "\n".join(lines) if lines else None


def render_sends_section(
    state: LiveParseState,
    sends: list[SendEvent],
    send_names: dict[str, str],
) -> str | None:
    lines = []

    for send in sorted(sends, key=lambda event: event.raw_offset):
        player = player_label(state, send.mmd_pid, send.replay_player_id)
        lines.append(f"{player}: {send_names.get(send.rawcode, send.rawcode)}")

    return "\n".join(lines) if lines else None


def render_king_upgrades_section(
    state: LiveParseState, only_t1: bool, only_t2: bool
) -> str | None:
    totals = {"attack": 0, "regen": 0, "hp": 0}

    for pid in team_pid_range(only_t1, only_t2):
        counts = state.king_upgrade_counts.get(pid, {})
        for upgrade in totals:
            totals[upgrade] += counts.get(upgrade, 0)

    if not any(totals.values()) and not state.king_spells:
        return None

    totals = {
        upgrade: min(total, UPGRADE_CAPS[upgrade])
        for upgrade, total in totals.items()
    }

    lines = [
        " / ".join(str(totals[upgrade]) for upgrade in ("hp", "attack", "regen"))
    ]

    spell_parts = []
    if only_t1 or only_t2:
        team = 0 if only_t1 else 1
        spell_parts.append(state.king_spells.get(team, "NONE"))
    else:
        spell_parts.append(f"T1 {state.king_spells.get(0, 'NONE')}")
        spell_parts.append(f"T2 {state.king_spells.get(1, 'NONE')}")
    lines.append(" | ".join(spell_parts))

    return "\n".join(lines)
