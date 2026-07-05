#!/usr/bin/env python3
import argparse
from pathlib import Path

from replay_paths import resolve_replay_path
from w3g_display import (
    RollState,
    load_unit_catalog,
    load_send_names,
    render_king_upgrades_section,
    render_overall_rolls,
    render_sends_section,
    render_units_section,
    spell_matches_team,
    team_pid_range,
    update_roll_state,
)
from w3g_mmd_core import (
    HEADER_SIZE,
    MAGIC,
    LiveParseState,
    MMDEvent,
    ReplayAnalysis,
    decompress_blocks,
    dump_block,
    parse_mmd,
    record_king_spell,
)


def section(title: str, body: str) -> str:
    return f"{title}\n{'-' * len(title)}\n{body}"


def print_summary(analysis: ReplayAnalysis):
    print()
    print("Container")
    print("---------")
    print(f"compressed blocks: {len(analysis.blocks)}")
    print(f"MMD events:        {len(analysis.events)}")

    print()
    print("Players")
    print("-------")
    for pid in sorted(analysis.players):
        print(f"P{pid}: {analysis.players[pid]}")

    print()
    print("Round lumber progression")
    print("------------------------")

    for round_num in sorted(analysis.round_lumber):
        values = analysis.round_lumber[round_num]

        blocks = [
            e.block
            for e in analysis.events
            if e.kind == "VarP" and e.var == f"round_lumber_{round_num}"
        ]

        block = min(blocks) if blocks else -1

        print()
        print(f"Round {round_num}  [block {block}]")

        for pid, lumber in sorted(values.items(), key=lambda kv: kv[1], reverse=True):
            name = analysis.players.get(pid, f"P{pid}")
            print(f"  P{pid:<2} {name:<24} {lumber}")


def analyze(path: Path, quiet: bool = False) -> ReplayAnalysis:
    data = path.read_bytes()

    if len(data) < HEADER_SIZE:
        raise RuntimeError("file too small")

    if not quiet:
        if data.startswith(MAGIC):
            print("valid W3G header detected")
        elif data[:HEADER_SIZE] == b"\x00" * HEADER_SIZE:
            print("zeroed TempReplay-style header detected")
        else:
            print("unknown/nonstandard header; parsing blocks from 0x44 anyway")

    blocks, raw = decompress_blocks(data)
    return parse_mmd(raw, blocks)


def round_lumber_events(analysis: ReplayAnalysis) -> list[tuple[int, list[MMDEvent]]]:
    rounds: dict[int, list[MMDEvent]] = {}

    for event in analysis.events:
        if event.kind != "VarP" or not event.var:
            continue
        if not event.var.startswith("round_lumber_"):
            continue

        try:
            round_num = int(event.var.removeprefix("round_lumber_"))
        except ValueError:
            continue

        rounds.setdefault(round_num, []).append(event)

    return [(round_num, rounds[round_num]) for round_num in sorted(rounds)]


def block_range_for_items(items) -> str:
    blocks = [item.block for item in items if item.block >= 0]
    if not blocks:
        return "Blocks ?"
    if min(blocks) == max(blocks):
        return f"Block {blocks[0]}"
    return f"Blocks {min(blocks)}-{max(blocks)}"


def render_round_lumber(
    round_num: int, events: list[MMDEvent], only_t1: bool, only_t2: bool
) -> str:
    lines = []
    seen: set[tuple[int | None, str | None]] = set()
    visible_pids = set(team_pid_range(only_t1, only_t2))

    for event in sorted(
        events, key=lambda item: item.pid if item.pid is not None else 99
    ):
        if event.pid not in visible_pids:
            continue
        key = (event.pid, event.value)
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"P{event.pid}: {event.value}")

    if not lines:
        return ""

    return section(f"round_lumber_{round_num}", "\n".join(lines))


def event_in_window(event, start: int, end: int) -> bool:
    return start < event.raw_offset <= end


def player_visible(event, only_t1: bool, only_t2: bool) -> bool:
    if event.mmd_pid is None:
        return not (only_t1 or only_t2)
    if only_t1:
        return event.mmd_pid in team_pid_range(True, False)
    if only_t2:
        return event.mmd_pid in team_pid_range(False, True)
    return True


def render_report(analysis: ReplayAnalysis, only_t1: bool, only_t2: bool) -> str:
    unit_catalog = load_unit_catalog()
    send_names = load_send_names()
    state = LiveParseState(
        players=analysis.players,
        replay_players=analysis.replay_players,
    )

    visible_builds = [
        build
        for build in analysis.unit_builds
        if player_visible(build, only_t1, only_t2)
    ]
    visible_sends = [
        send
        for send in analysis.sends
        if player_visible(send, only_t1, only_t2)
    ]
    roll_state = RollState()
    update_roll_state(roll_state, visible_builds, unit_catalog)

    report_sections = []
    overall_rolls = render_overall_rolls(roll_state, only_t1, only_t2)
    if overall_rolls:
        report_sections.append(section("Overall rolls", overall_rolls))

    rounds = round_lumber_events(analysis)
    previous_offset = -1
    cumulative_upgrade_counts: dict[int, dict[str, int]] = {}
    cumulative_spell_state = LiveParseState(
        players=analysis.players,
        replay_players=analysis.replay_players,
    )

    for round_num, lumber_events in rounds:
        round_end = max(event.raw_offset for event in lumber_events)
        round_builds = [
            build
            for build in visible_builds
            if event_in_window(build, previous_offset, round_end)
        ]
        round_sends = [
            send
            for send in visible_sends
            if event_in_window(send, previous_offset, round_end)
        ]
        round_upgrades = [
            upgrade
            for upgrade in analysis.king_upgrades
            if event_in_window(upgrade, previous_offset, round_end)
            and player_visible(upgrade, only_t1, only_t2)
        ]
        round_spells = [
            event
            for event in analysis.events
            if event.kind == "spell"
            and event_in_window(event, previous_offset, round_end)
            and spell_matches_team(event, only_t1, only_t2)
        ]

        for upgrade in sorted(round_upgrades, key=lambda item: item.raw_offset):
            if upgrade.mmd_pid is None:
                continue
            counts = cumulative_upgrade_counts.setdefault(upgrade.mmd_pid, {})
            counts[upgrade.upgrade] = counts.get(upgrade.upgrade, 0) + 1

        for spell in sorted(round_spells, key=lambda item: item.raw_offset):
            record_king_spell(cumulative_spell_state, spell)

        state.king_upgrade_counts = cumulative_upgrade_counts
        state.king_spells = cumulative_spell_state.king_spells
        state.king_spell_priorities = cumulative_spell_state.king_spell_priorities
        round_parts = []
        block_items = [
            *round_builds,
            *round_sends,
            *lumber_events,
            *round_upgrades,
            *round_spells,
        ]
        heading = f"Round {round_num}  {block_range_for_items(block_items)}"

        units = render_units_section(state, round_builds, unit_catalog)
        if units:
            round_parts.append(section("Units", units))

        sends = render_sends_section(state, round_sends, send_names)
        if sends:
            round_parts.append(section("Sends", sends))

        lumber = render_round_lumber(round_num, lumber_events, only_t1, only_t2)
        if lumber:
            round_parts.append(lumber)

        king_upgrades = (
            render_king_upgrades_section(state, only_t1, only_t2)
            if round_upgrades or round_spells
            else None
        )
        if king_upgrades:
            round_parts.append(section("King upgrades", king_upgrades))

        if round_parts:
            report_sections.append(f"{heading}\n\n" + "\n\n".join(round_parts))

        previous_offset = round_end

    after_builds = [
        build for build in visible_builds if build.raw_offset > previous_offset
    ]
    after_sends = [
        send for send in visible_sends if send.raw_offset > previous_offset
    ]
    after_upgrades = [
        upgrade
        for upgrade in analysis.king_upgrades
        if upgrade.raw_offset > previous_offset
        and player_visible(upgrade, only_t1, only_t2)
    ]
    after_spells = [
        event
        for event in analysis.events
        if event.kind == "spell"
        and event.raw_offset > previous_offset
        and spell_matches_team(event, only_t1, only_t2)
    ]
    if after_builds or after_sends or after_upgrades or after_spells:
        after_parts = []
        units = render_units_section(state, after_builds, unit_catalog)
        if units:
            after_parts.append(section("Units", units))
        sends = render_sends_section(state, after_sends, send_names)
        if sends:
            after_parts.append(section("Sends", sends))
        if after_upgrades or after_spells:
            for upgrade in sorted(after_upgrades, key=lambda item: item.raw_offset):
                if upgrade.mmd_pid is None:
                    continue
                counts = cumulative_upgrade_counts.setdefault(upgrade.mmd_pid, {})
                counts[upgrade.upgrade] = counts.get(upgrade.upgrade, 0) + 1
            for spell in sorted(after_spells, key=lambda item: item.raw_offset):
                record_king_spell(cumulative_spell_state, spell)
            state.king_upgrade_counts = cumulative_upgrade_counts
            state.king_spells = cumulative_spell_state.king_spells
            state.king_spell_priorities = cumulative_spell_state.king_spell_priorities
            king_upgrades = render_king_upgrades_section(state, only_t1, only_t2)
            if king_upgrades:
                after_parts.append(section("King upgrades", king_upgrades))
        title = f"After round {rounds[-1][0]}" if rounds else "Unscored events"
        report_sections.append(
            f"{title}  {block_range_for_items([*after_builds, *after_sends, *after_upgrades, *after_spells])}"
            + "\n\n"
            + "\n\n".join(after_parts)
        )

    return "\n\n".join(report_sections)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("replay", type=Path)
    ap.add_argument(
        "--dump",
        action="store_true",
        help="print parser summary and dump printable strings from one decompressed block",
    )
    ap.add_argument(
        "--dump-block",
        type=int,
        default=31,
        help="block index used with --dump",
    )
    team_filter = ap.add_mutually_exclusive_group()
    team_filter.add_argument(
        "--only-t1",
        action="store_true",
        help="only include P0-P3 in report gameplay sections",
    )
    team_filter.add_argument(
        "--only-t2",
        action="store_true",
        help="only include P4-P7 in report gameplay sections",
    )
    args = ap.parse_args()

    replay_path = resolve_replay_path(args.replay)
    analysis = analyze(replay_path, quiet=not args.dump)

    if args.dump:
        print_summary(analysis)
        print()
        dump_block(replay_path, args.dump_block)
        return

    print(render_report(analysis, args.only_t1, args.only_t2))


if __name__ == "__main__":
    main()
