#!/opt/homebrew/Caskroom/miniforge/base/bin/python
import argparse
import json
import tkinter as tk
from dataclasses import dataclass, field
from pathlib import Path

from replay_paths import resolve_replay_path
from w3g_display import (
    RollState,
    UnitInfo,
    event_matches_team,
    load_unit_catalog,
    render_king_upgrades_section,
    team_pid_range,
    update_roll_state,
)
from w3g_mmd_core import (
    LiveParseState,
    UnitBuildEvent,
    parse_new_live_events,
    try_read_complete_blocks,
)

TRANSPARENT_COLOR = "#010203"
TEXT_COLOR = "white"
OUTLINE_COLOR = "black"
TEXT_PAD_X = 10
TEXT_PAD_Y = 8
POSITION_STATE_PATH = Path(__file__).with_name("overlay_positions.json")


@dataclass
class OverlayState:
    parser: LiveParseState = field(default_factory=LiveParseState)
    rolls: RollState = field(default_factory=RollState)
    recent_units: list[UnitBuildEvent] = field(default_factory=list)
    latest_block: int = -1


class HudWindow:
    def __init__(
        self,
        master: tk.Tk,
        key: str,
        title: str,
        geometry: str,
        font_size: int,
        transparent_mode: str,
        outline_width: int,
        on_move,
    ):
        self.key = key
        self.on_move = on_move
        self.window = tk.Toplevel(master)
        self.window.title(title)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.geometry(geometry)
        self.background_color = self._configure_transparency(transparent_mode)

        self._drag = {"x": 0, "y": 0}
        try:
            self.canvas = tk.Canvas(
                self.window,
                bg=self.background_color,
                highlightthickness=0,
                bd=0,
            )
        except tk.TclError:
            self.background_color = TRANSPARENT_COLOR
            self.window.configure(bg=self.background_color)
            self.canvas = tk.Canvas(
                self.window,
                bg=self.background_color,
                highlightthickness=0,
                bd=0,
            )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<ButtonPress-1>", self._start_drag)
        self.canvas.bind("<B1-Motion>", self._drag_window)
        self.canvas.bind("<ButtonRelease-1>", self._finish_drag)
        self.font = ("Menlo", font_size, "bold")
        self.outline_width = max(0, outline_width)
        self.set_text(title)

    def _configure_transparency(self, mode: str) -> str:
        if mode in ("auto", "mac"):
            try:
                self.window.wm_attributes("-transparent", True)
                self.window.configure(bg="systemTransparent")
                return "systemTransparent"
            except tk.TclError:
                if mode == "mac":
                    return TRANSPARENT_COLOR

        if mode in ("auto", "color-key"):
            self.window.configure(bg=TRANSPARENT_COLOR)
            try:
                self.window.wm_attributes("-transparentcolor", TRANSPARENT_COLOR)
            except tk.TclError:
                pass
            return TRANSPARENT_COLOR

        self.window.configure(bg="black")
        return "black"

    def _start_drag(self, event):
        self._drag["x"] = event.x
        self._drag["y"] = event.y

    def _drag_window(self, _event):
        x = self.window.winfo_pointerx() - self._drag["x"]
        y = self.window.winfo_pointery() - self._drag["y"]
        self.window.geometry(f"+{x}+{y}")

    def _finish_drag(self, _event):
        self.save_position()

    def save_position(self):
        self.window.update_idletasks()
        self.on_move(self.key, self.window.geometry())

    def set_text(self, text: str):
        self.canvas.delete("all")
        offsets = [
            (dx, dy)
            for dx in range(-self.outline_width, self.outline_width + 1)
            for dy in range(-self.outline_width, self.outline_width + 1)
            if dx != 0 or dy != 0
        ]
        offsets.sort(key=lambda offset: abs(offset[0]) + abs(offset[1]))
        for dx, dy in offsets:
            self.canvas.create_text(
                TEXT_PAD_X + dx,
                TEXT_PAD_Y + dy,
                text=text,
                font=self.font,
                fill=OUTLINE_COLOR,
                anchor="nw",
                justify=tk.LEFT,
            )
        self.canvas.create_text(
            TEXT_PAD_X,
            TEXT_PAD_Y,
            text=text,
            font=self.font,
            fill=TEXT_COLOR,
            anchor="nw",
            justify=tk.LEFT,
        )
        self.keep_on_top()

    def keep_on_top(self):
        self.window.attributes("-topmost", True)
        self.window.lift()


def render_roll_overlay(
    overlay_state: OverlayState, only_t1: bool, only_t2: bool
) -> str:
    lines = ["ROLLS"]

    for pid in team_pid_range(only_t1, only_t2):
        rolls = overlay_state.rolls.rolls_by_pid.get(pid)
        if not rolls:
            continue

        if len(lines) > 1:
            lines.append("")
        for roll in rolls[-2:]:
            values = ", ".join(unit if unit is not None else "??" for unit in roll)
            lines.append(f"P{pid}: [{values}]")

    return "\n".join(lines) if len(lines) > 1 else "ROLLS\nWaiting..."


def render_unit_overlay(
    overlay_state: OverlayState,
    unit_catalog: dict[str, UnitInfo],
    only_t1: bool,
    only_t2: bool,
    block_window: int,
    max_units_per_player: int,
) -> str:
    if overlay_state.latest_block < 0:
        return "UNITS\nWaiting..."

    min_block = max(0, overlay_state.latest_block - block_window)
    visible_units = [
        build
        for build in overlay_state.recent_units
        if build.block >= min_block and event_matches_team(build, only_t1, only_t2)
    ]
    if not visible_units:
        return f"UNITS  blocks {min_block}-{overlay_state.latest_block}\nWaiting..."

    grouped: dict[int, dict[str, dict[str, int]]] = {}
    for build in sorted(visible_units, key=lambda item: item.raw_offset):
        player_id = build.mmd_pid
        if player_id is None:
            continue

        unit = unit_catalog.get(build.rawcode)
        unit_name = unit.name if unit else "unknown unit"
        player_units = grouped.setdefault(player_id, {})
        data = player_units.setdefault(
            unit_name,
            {"count": 0, "first": build.raw_offset, "last": build.raw_offset},
        )
        data["count"] += 1
        data["last"] = build.raw_offset

    lines = [f"UNITS  blocks {min_block}-{overlay_state.latest_block}"]
    for pid in sorted(grouped):
        units = sorted(grouped[pid].items(), key=lambda item: item[1]["last"])
        for unit_name, data in units[-max_units_per_player:]:
            suffix = f" x{data['count']}" if data["count"] > 1 else ""
            lines.append(f"P{pid}: built {unit_name}{suffix}")
        lines.append("")

    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def render_lumber_overlay(
    parser_state: LiveParseState, only_t1: bool, only_t2: bool
) -> str:
    if not parser_state.round_lumber:
        return "LUMBER\nWaiting..."

    latest_round = max(parser_state.round_lumber)
    values = parser_state.round_lumber[latest_round]
    lines = [f"ROUND {latest_round} LUMBER"]

    for pid in team_pid_range(only_t1, only_t2):
        if pid in values:
            lines.append(f"P{pid}: {values[pid]}")

    return "\n".join(lines)


def render_king_overlay(
    parser_state: LiveParseState, only_t1: bool, only_t2: bool
) -> str:
    totals = render_king_upgrades_section(parser_state, only_t1, only_t2)
    if totals:
        return f"KING\n{totals}"

    if only_t1 or only_t2:
        spell = "NONE"
    else:
        spell = "T1 NONE | T2 NONE"

    return f"KING\nattack: 0 | regen: 0 | hp: 0\nspell: {spell}"


def update_latest_block(overlay_state: OverlayState, items):
    item_blocks = [item.block for item in items if item.block >= 0]
    if item_blocks:
        overlay_state.latest_block = max(overlay_state.latest_block, max(item_blocks))
    elif overlay_state.parser.blocks:
        overlay_state.latest_block = max(
            overlay_state.latest_block, overlay_state.parser.blocks[-1].index
        )


def trim_recent_units(overlay_state: OverlayState, block_window: int):
    if overlay_state.latest_block < 0:
        return

    min_block = max(0, overlay_state.latest_block - block_window)
    overlay_state.recent_units = [
        build for build in overlay_state.recent_units if build.block >= min_block
    ]


def refresh_windows(
    windows: dict[str, HudWindow],
    overlay_state: OverlayState,
    unit_catalog: dict[str, UnitInfo],
    only_t1: bool,
    only_t2: bool,
    block_window: int,
    max_units_per_player: int,
):
    if "rolls" in windows:
        windows["rolls"].set_text(render_roll_overlay(overlay_state, only_t1, only_t2))
    if "units" in windows:
        windows["units"].set_text(
            render_unit_overlay(
                overlay_state,
                unit_catalog,
                only_t1,
                only_t2,
                block_window,
                max_units_per_player,
            )
        )
    if "lumber" in windows:
        windows["lumber"].set_text(
            render_lumber_overlay(overlay_state.parser, only_t1, only_t2)
        )
    if "king" in windows:
        windows["king"].set_text(
            render_king_overlay(overlay_state.parser, only_t1, only_t2)
        )


def keep_windows_on_top(root: tk.Tk, windows: dict[str, HudWindow]):
    for window in windows.values():
        window.keep_on_top()
    root.after(1000, keep_windows_on_top, root, windows)


def load_window_positions() -> dict[str, str]:
    try:
        data = json.loads(POSITION_STATE_PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}

    if not isinstance(data, dict):
        return {}

    return {
        str(key): str(value)
        for key, value in data.items()
        if isinstance(value, str)
    }


def save_window_positions(positions: dict[str, str]):
    POSITION_STATE_PATH.write_text(
        json.dumps(positions, indent=2, sort_keys=True) + "\n"
    )


def poll_replay(
    root: tk.Tk,
    replay: Path,
    overlay_state: OverlayState,
    windows: dict[str, HudWindow],
    unit_catalog: dict[str, UnitInfo],
    only_t1: bool,
    only_t2: bool,
    block_window: int,
    max_units_per_player: int,
    interval_ms: int,
):
    try:
        new_raw = try_read_complete_blocks(replay, overlay_state.parser)
    except FileNotFoundError:
        new_raw = b""

    if new_raw:
        events, upgrades, builds = parse_new_live_events(overlay_state.parser, new_raw)
        upgrades = [
            upgrade
            for upgrade in upgrades
            if event_matches_team(upgrade, only_t1, only_t2)
        ]
        builds = [
            build for build in builds if event_matches_team(build, only_t1, only_t2)
        ]

        update_latest_block(overlay_state, [*events, *upgrades, *builds])
        update_roll_state(overlay_state.rolls, builds, unit_catalog)
        overlay_state.recent_units.extend(builds)
        trim_recent_units(overlay_state, block_window)

    refresh_windows(
        windows,
        overlay_state,
        unit_catalog,
        only_t1,
        only_t2,
        block_window,
        max_units_per_player,
    )
    root.after(
        interval_ms,
        poll_replay,
        root,
        replay,
        overlay_state,
        windows,
        unit_catalog,
        only_t1,
        only_t2,
        block_window,
        max_units_per_player,
        interval_ms,
    )


def make_windows(
    root: tk.Tk,
    args,
    positions: dict[str, str],
    remember_position,
) -> dict[str, HudWindow]:
    windows = {}
    if args.rolls:
        windows["rolls"] = HudWindow(
            root,
            "rolls",
            "ROLLS",
            positions.get("rolls", "760x190+40+40"),
            args.font_size,
            args.transparent_mode,
            args.outline_width,
            remember_position,
        )
    if args.units:
        windows["units"] = HudWindow(
            root,
            "units",
            "UNITS",
            positions.get("units", "380x300+40+250"),
            args.font_size,
            args.transparent_mode,
            args.outline_width,
            remember_position,
        )
    if args.lumber:
        windows["lumber"] = HudWindow(
            root,
            "lumber",
            "LUMBER",
            positions.get("lumber", "260x190+830+40"),
            args.font_size,
            args.transparent_mode,
            args.outline_width,
            remember_position,
        )
    if args.king:
        windows["king"] = HudWindow(
            root,
            "king",
            "KING",
            positions.get("king", "390x105+830+260"),
            args.font_size,
            args.transparent_mode,
            args.outline_width,
            remember_position,
        )
    return windows


def main():
    ap = argparse.ArgumentParser(description="Warcraft III live parser HUD overlay.")
    ap.add_argument("replay", nargs="?", type=Path, default=Path("TempReplay.w3g"))
    ap.add_argument("--interval", type=float, default=0.5)
    ap.add_argument("--font-size", type=int, default=12)
    ap.add_argument(
        "--transparent-mode",
        choices=("auto", "mac", "color-key", "solid"),
        default="auto",
        help="background transparency strategy; use mac for opaque text on macOS if supported",
    )
    ap.add_argument(
        "--outline-width",
        type=int,
        default=2,
        help="black text outline width in pixels",
    )
    ap.add_argument("--unit-block-window", type=int, default=20)
    ap.add_argument("--max-units-per-player", type=int, default=6)

    team_filter = ap.add_mutually_exclusive_group()
    team_filter.add_argument("--only-t1", action="store_true")
    team_filter.add_argument("--only-t2", action="store_true")

    ap.add_argument("--rolls", action="store_true")
    ap.add_argument("--units", action="store_true")
    ap.add_argument("--lumber", action="store_true")
    ap.add_argument("--king", action="store_true")
    args = ap.parse_args()

    if not any((args.rolls, args.units, args.lumber, args.king)):
        args.rolls = args.units = args.lumber = args.king = True

    replay = resolve_replay_path(args.replay)
    unit_catalog = load_unit_catalog()
    overlay_state = OverlayState()
    positions = load_window_positions()

    def remember_position(key: str, geometry: str):
        positions[key] = geometry
        save_window_positions(positions)

    root = tk.Tk()
    root.withdraw()
    windows = make_windows(root, args, positions, remember_position)

    def save_and_close():
        for key, window in windows.items():
            positions[key] = window.window.geometry()
        save_window_positions(positions)
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", save_and_close)
    root.bind_all("<Command-q>", lambda _event: save_and_close())
    root.bind_all("<Escape>", lambda _event: save_and_close())
    refresh_windows(
        windows,
        overlay_state,
        unit_catalog,
        args.only_t1,
        args.only_t2,
        args.unit_block_window,
        args.max_units_per_player,
    )
    keep_windows_on_top(root, windows)

    root.after(
        0,
        poll_replay,
        root,
        replay,
        overlay_state,
        windows,
        unit_catalog,
        args.only_t1,
        args.only_t2,
        args.unit_block_window,
        args.max_units_per_player,
        int(args.interval * 1000),
    )
    root.mainloop()


if __name__ == "__main__":
    main()
