#!/usr/bin/env python3
import argparse
import time
from pathlib import Path

from replay_paths import resolve_replay_path
from w3g_display import (
    RollState,
    UnitInfo,
    event_matches_team,
    load_unit_catalog,
    player_label,
    render_king_upgrades_section,
    render_overall_rolls,
    render_units_section,
    update_roll_state,
)
from w3g_mmd_core import (
    KingUpgradeEvent,
    LiveParseState,
    MMDEvent,
    UnitBuildEvent,
    parse_new_live_events,
    try_read_complete_blocks,
)


def render_round_lumber_sections(events: list[MMDEvent]) -> list[tuple[str, str]]:
    grouped: dict[str, list[str]] = {}

    for event in sorted(events, key=lambda item: item.raw_offset):
        if event.kind != "VarP" or not event.var:
            continue
        if not event.var.startswith("round_lumber_"):
            continue
        grouped.setdefault(event.var, []).append(f"P{event.pid}: {event.value}")

    return [(var, "\n".join(lines)) for var, lines in grouped.items()]


def render_default_output_block(
    state: LiveParseState,
    roll_state: RollState,
    events: list[MMDEvent],
    upgrades: list[KingUpgradeEvent],
    builds: list[UnitBuildEvent],
    unit_catalog: dict[str, UnitInfo],
    only_t1: bool,
    only_t2: bool,
) -> str | None:
    update_roll_state(roll_state, builds, unit_catalog)
    round_lumber_sections = render_round_lumber_sections(events)

    if not builds and not upgrades and not round_lumber_sections:
        return None

    sections = [
        ("Overall rolls", render_overall_rolls(roll_state, only_t1, only_t2)),
        ("Units", render_units_section(state, builds, unit_catalog)),
    ]
    sections.extend(round_lumber_sections)
    sections.append(
        (
            "King upgrades",
            render_king_upgrades_section(state, only_t1, only_t2)
            if upgrades
            else None,
        )
    )

    rendered = [
        f"{title}\n{'-' * len(title)}\n{body}"
        for title, body in sections
        if body is not None
    ]
    if not rendered:
        return None

    block_numbers = [
        item.block
        for item in [*events, *upgrades, *builds]
        if item.block >= 0
    ]
    if block_numbers:
        block_range = (
            f"Block {block_numbers[0]}"
            if min(block_numbers) == max(block_numbers)
            else f"Blocks {min(block_numbers)}-{max(block_numbers)}"
        )
        rendered.insert(0, block_range)

    return "\n\n".join(rendered)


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


def follow(
    path: Path,
    interval: float,
    only_t1: bool,
    only_t2: bool,
    verbose: bool,
):
    state = LiveParseState()
    unit_catalog = load_unit_catalog()
    unit_names = {rawcode: info.name for rawcode, info in unit_catalog.items()}
    roll_state = RollState()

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

                if verbose:
                    for record in sorted(
                        [*events, *upgrades, *builds],
                        key=lambda item: item.raw_offset,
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
                else:
                    output = render_default_output_block(
                        state,
                        roll_state,
                        events,
                        upgrades,
                        builds,
                        unit_catalog,
                        only_t1,
                        only_t2,
                    )
                    if output:
                        print(output, flush=True)
                        print(flush=True)

            last_size = size

        time.sleep(interval)


def main():
    ap = argparse.ArgumentParser(
        description="Live-follow Warcraft III TempReplay MMD telemetry."
    )

    ap.add_argument("replay", type=Path)
    ap.add_argument("--interval", type=float, default=1.0)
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
    args = ap.parse_args()

    follow(
        resolve_replay_path(args.replay),
        args.interval,
        args.only_t1,
        args.only_t2,
        args.verbose,
    )


if __name__ == "__main__":
    main()
