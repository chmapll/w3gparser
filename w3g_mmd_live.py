#!/usr/bin/env python3
import argparse
import time
from pathlib import Path

from replay_paths import resolve_replay_path
from w3g_mmd_core import (
    LiveParseState,
    MMDEvent,
    parse_new_mmd_events,
    try_read_complete_blocks,
)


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


def emit_snapshot(state: LiveParseState):
    print("===W3G_SNAPSHOT_BEGIN===", flush=True)
    print(render_round_snapshot(state), flush=True)
    print("===W3G_SNAPSHOT_END===", flush=True)


def format_event(state: LiveParseState, e: MMDEvent) -> str | None:
    name = state.players.get(e.pid, f"P{e.pid}") if e.pid is not None else None

    if e.kind == "init_pid":
        return f"[block {e.block}] P{e.pid}: {e.value}"

    if e.kind == "VarP" and e.var and e.var.startswith("round_lumber_"):
        res = ""
        if e.pid == 3 or e.pid == 7:
            res = "\n"
        return f"[block {e.block}] P{e.pid} {name}: {e.var} = {e.value}{res}"

    if e.kind == "FlagP":
        return f"[block {e.block}] P{e.pid} {name}: {e.value}"

    return None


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


def follow(path: Path, interval: float, snapshot: bool, overlay: bool):
    state = LiveParseState()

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
                events = parse_new_mmd_events(state, new_raw)

                printed_any = False

                for e in events:
                    line = format_event(state, e)
                    if line:
                        print(line, flush=True)
                        printed_any = True

                if overlay and printed_any:
                    emit_snapshot(state)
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
    )


if __name__ == "__main__":
    main()
