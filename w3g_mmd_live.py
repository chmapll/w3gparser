#!/usr/bin/env python3
import argparse
import json
import time
from pathlib import Path

from replay_paths import resolve_replay_path
from w3g_mmd_core import (
    KingUpgradeEvent,
    LiveParseState,
    MMDEvent,
    UnitBuildEvent,
    parse_new_live_events,
    try_read_complete_blocks,
)

UPGRADE_LABELS = {
    "attack": "A",
    "regen": "R",
    "hp": "H",
}
UNIT_RAWCODES_PATH = Path(__file__).with_name("unit_rawcodes.json")


def load_unit_names() -> dict[str, str]:
    try:
        races = json.loads(UNIT_RAWCODES_PATH.read_text())
    except FileNotFoundError:
        return {}

    names = {}
    for units in races.values():
        if not isinstance(units, dict):
            continue
        for rawcode, name in units.items():
            names[str(rawcode)] = str(name)

    return names


def render_round_snapshot(state: LiveParseState) -> str:
    if not state.round_lumber:
        return "Waiting for round_lumber data..."

    latest_round = max(state.round_lumber)
    values = state.round_lumber[latest_round]

    lines = []
    lines.append(f"Round {latest_round}")
    lines.append("")

    for group_start, group_end in ((0, 3), (4, 7)):
        group = [
            (pid, values[pid])
            for pid in range(group_start, group_end + 1)
            if pid in values
        ]

        for pid, lumber in sorted(group):
            name = state.players.get(pid, f"P{pid}")
            lines.append(f"P{pid:<2} {name:<24} {lumber}")

        if group_start == 0:
            lines.append("")

    return "\n".join(lines).rstrip()


def render_king_upgrade_snapshot(state: LiveParseState) -> str:
    if not state.king_upgrade_counts:
        return "Waiting for king upgrades..."

    lines = []

    for group_start, group_end in ((0, 3), (4, 7)):
        for pid in range(group_start, group_end + 1):
            counts = state.king_upgrade_counts.get(pid, {})
            name = state.players.get(pid, f"P{pid}")
            values = " ".join(
                f"{label}{counts.get(upgrade, 0)}"
                for upgrade, label in UPGRADE_LABELS.items()
            )
            lines.append(f"P{pid:<2} {name:<24} {values}")

        if group_start == 0:
            lines.append("")

    return "\n".join(lines).rstrip()


def emit_snapshot(state: LiveParseState):
    print("===W3G_SNAPSHOT_BEGIN===", flush=True)
    print(render_round_snapshot(state), flush=True)
    print("===W3G_SNAPSHOT_END===", flush=True)


def emit_upgrade_snapshot(state: LiveParseState):
    print("===W3G_UPGRADES_BEGIN===", flush=True)
    print(render_king_upgrade_snapshot(state), flush=True)
    print("===W3G_UPGRADES_END===", flush=True)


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


def format_event(state: LiveParseState, e: MMDEvent, verbose: bool) -> str | None:
    name = state.players.get(e.pid, f"P{e.pid}") if e.pid is not None else None

    if e.kind == "init_pid":
        return f"[block {e.block}] P{e.pid}: {e.value}" if verbose else None

    if e.kind == "VarP" and e.var and e.var.startswith("round_lumber_"):
        res = ""
        if e.pid == 3 or e.pid == 7:
            res = "\n"
        if not verbose:
            return f"P{e.pid}: {e.var} = {e.value}{res}"
        return f"[block {e.block}] P{e.pid} {name}: {e.var} = {e.value}{res}"

    if e.kind == "FlagP":
        return f"[block {e.block}] P{e.pid} {name}: {e.value}" if verbose else None

    return None


def format_king_upgrade(
    state: LiveParseState, event: KingUpgradeEvent, verbose: bool
) -> str:
    player = player_label(state, event.mmd_pid, event.replay_player_id, verbose)

    if verbose:
        return f"[block {event.block}] {player}: king {event.upgrade} upgrade"
    return f"{player}: king {event.upgrade} upgrade"


def format_unit_build(
    state: LiveParseState,
    event: UnitBuildEvent,
    unit_names: dict[str, str],
    verbose: bool,
) -> str:
    player = player_label(state, event.mmd_pid, event.replay_player_id, verbose)
    unit_name = unit_names.get(event.rawcode)
    if verbose:
        unit = f"{unit_name} ({event.rawcode})" if unit_name else event.rawcode
        return f"[block {event.block}] {player}: built {unit}"

    unit = unit_name if unit_name else "unknown unit"
    return f"{player}: built {unit}"


def event_matches_team(
    event: KingUpgradeEvent | UnitBuildEvent, only_t1: bool, only_t2: bool
) -> bool:
    if event.mmd_pid is None:
        return not (only_t1 or only_t2)

    if only_t1:
        return 0 <= event.mmd_pid <= 3
    if only_t2:
        return 4 <= event.mmd_pid <= 7
    return True


def print_round_snapshot(state: LiveParseState):
    if not state.round_lumber:
        return

    latest_round = max(state.round_lumber)
    values = state.round_lumber[latest_round]

    print()
    print(f"Round {latest_round} snapshot")
    print("------------------------")

    # print(values)
    for pid, lumber in sorted(values.items(), key=lambda kv: kv[0], reverse=False):
        name = state.players.get(pid, f"P{pid}")
        print(f"P{pid:<2} {name:<24} {lumber}")
        if pid == 3:
            print("")

    print()


def follow(
    path: Path,
    interval: float,
    snapshot: bool,
    overlay: bool,
    only_t1: bool,
    only_t2: bool,
    verbose: bool,
):
    state = LiveParseState()
    unit_names = load_unit_names()

    if verbose:
        print(f"following: {path}")
        print("parsing blocks from offset 0x44")
        print()

    last_size = -1

    while True:
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            time.sleep(interval)
            continue

        if size != last_size:
            new_raw = try_read_complete_blocks(path, state)

            if new_raw:
                events, upgrades, builds = parse_new_live_events(state, new_raw)
                upgrades = [
                    upgrade
                    for upgrade in upgrades
                    if event_matches_team(upgrade, only_t1, only_t2)
                ]
                builds = [
                    build
                    for build in builds
                    if event_matches_team(build, only_t1, only_t2)
                ]

                printed_any = False

                for record in sorted(
                    [*events, *upgrades, *builds], key=lambda item: item.raw_offset
                ):
                    if isinstance(record, MMDEvent):
                        line = format_event(state, record, verbose)
                    elif isinstance(record, KingUpgradeEvent):
                        line = format_king_upgrade(state, record, verbose)
                    else:
                        line = format_unit_build(
                            state, record, unit_names, verbose
                        )

                    if line:
                        print(line, flush=True)
                        printed_any = True

                if overlay and printed_any:
                    emit_snapshot(state)
                    if upgrades:
                        emit_upgrade_snapshot(state)
                elif snapshot and printed_any:
                    print_round_snapshot(state)

            last_size = size

        time.sleep(interval)


def main():
    ap = argparse.ArgumentParser(
        description="Live-follow Warcraft III TempReplay MMD telemetry."
    )

    ap.add_argument("replay", type=Path)
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--snapshot", action="store_true")
    ap.add_argument(
        "--verbose",
        action="store_true",
        help="include block numbers, battletags, raw unit codes, and parser status",
    )
    team_filter = ap.add_mutually_exclusive_group()
    team_filter.add_argument(
        "--only-t1",
        action="store_true",
        help="only display king upgrades and unit builds from P0-P3",
    )
    team_filter.add_argument(
        "--only-t2",
        action="store_true",
        help="only display king upgrades and unit builds from P4-P7",
    )
    ap.add_argument(
        "--overlay-output",
        action="store_true",
        help="emit full snapshot blocks for overlay.py",
    )

    args = ap.parse_args()

    follow(
        resolve_replay_path(args.replay),
        args.interval,
        args.snapshot,
        args.overlay_output,
        args.only_t1,
        args.only_t2,
        args.verbose,
    )


if __name__ == "__main__":
    main()
