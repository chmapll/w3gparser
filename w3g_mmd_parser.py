#!/usr/bin/env python3
import argparse
from pathlib import Path

from replay_paths import resolve_replay_path
from w3g_mmd_core import (
    HEADER_SIZE,
    MAGIC,
    ReplayAnalysis,
    decompress_blocks,
    dump_block,
    parse_mmd,
)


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


def print_round_events(analysis: ReplayAnalysis):
    seen = set()

    for e in analysis.events:
        if e.kind != "VarP":
            continue
        if not e.var or not e.var.startswith("round_lumber_"):
            continue

        key = (e.pid, e.var, e.value)
        if key in seen:
            continue
        seen.add(key)

        name = analysis.players.get(e.pid, f"P{e.pid}")
        print(f"[block {e.block}] P{e.pid} {name}: {e.var} = {e.value}")


def analyze(path: Path) -> ReplayAnalysis:
    data = path.read_bytes()

    if len(data) < HEADER_SIZE:
        raise RuntimeError("file too small")

    if data.startswith(MAGIC):
        print("valid W3G header detected")
    elif data[:HEADER_SIZE] == b"\x00" * HEADER_SIZE:
        print("zeroed TempReplay-style header detected")
    else:
        print("unknown/nonstandard header; parsing blocks from 0x44 anyway")

    blocks, raw = decompress_blocks(data)
    return parse_mmd(raw, blocks)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("replay", type=Path)
    ap.add_argument("--round-events", action="store_true")
    args = ap.parse_args()

    replay_path = resolve_replay_path(args.replay)
    analysis = analyze(replay_path)

    print_summary(analysis)

    dump_block(resolve_replay_path(Path("SAMPLE.w3g")), 31)

    if args.round_events:
        print()
        print("Chronological round_lumber events")
        print("---------------------------------")
        print_round_events(analysis)


if __name__ == "__main__":
    main()
