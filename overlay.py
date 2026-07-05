#!/opt/homebrew/Caskroom/miniforge/base/bin/python
import argparse
import json
import re
import tkinter as tk
from dataclasses import dataclass, field
from pathlib import Path

from replay_paths import resolve_replay_path
from w3g_display import (
    RollState,
    SendInfo,
    UnitInfo,
    UPGRADE_CAPS,
    event_matches_team,
    load_send_catalog,
    load_unit_catalog,
    team_pid_range,
    update_roll_state,
)
from w3g_mmd_core import (
    LiveParseState,
    SendEvent,
    UnitBuildEvent,
    UnitSellEvent,
    parse_new_live_events,
    try_read_complete_blocks,
)

TRANSPARENT_COLOR = "#010203"
TEXT_COLOR = "white"
OUTLINE_COLOR = "black"
TEXT_PAD_X = 10
TEXT_PAD_Y = 8
APP_ICON_PATH = Path(__file__).with_name("assets").joinpath("app_icon.png")
POSITION_STATE_PATH = Path(__file__).with_name("overlay_positions.json")
GEOMETRY_RE = re.compile(r"^(?:(\d+)x(\d+))?([+-]\d+)([+-]\d+)$")
TIER_COLORS = {
    0: "#ff8ccf",
    1: "#55aaff",
    2: "#66dd66",
    3: "#ffe45c",
    4: "#ffad42",
    5: "#ff4d4d",
}
PLAYER_COLORS = {
    0: "#ff4d4d",
    1: "#55aaff",
    2: "#40e0d0",
    3: "#b36bff",
    4: "#ffe45c",
    5: "#ffad42",
    6: "#66dd66",
    7: "#ff8ccf",
}
KING_UPGRADE_COLORS = {
    "hp": "#ff4d4d",
    "attack": "#ffe45c",
    "regen": "#66dd66",
}
LUMBER_VALUE_COLOR = "#66dd66"
SEND_COLOR = "#ff4d4d"
SEND_DIM_COLOR = "#8a3333"
DIM_TEXT_COLOR = "#888888"


@dataclass
class OverlayState:
    parser: LiveParseState = field(default_factory=LiveParseState)
    rolls: RollState = field(default_factory=RollState)
    recent_units: list[UnitBuildEvent] = field(default_factory=list)
    recent_sends: list[SendEvent] = field(default_factory=list)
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
        icon_image: tk.PhotoImage | None = None,
    ):
        self.key = key
        self.on_move = on_move
        self.window = tk.Toplevel(master)
        self.window.title(title)
        if icon_image is not None:
            try:
                self.window.iconphoto(False, icon_image)
            except tk.TclError:
                pass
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

    def _current_position(self) -> tuple[int, int]:
        geometry = self.window.geometry()
        match = GEOMETRY_RE.match(geometry)
        if match:
            return int(match.group(3)), int(match.group(4))

        self.window.update_idletasks()
        return self.window.winfo_x(), self.window.winfo_y()

    def _resize_to_text(self):
        self.window.update_idletasks()
        bbox = self.canvas.bbox("all")
        if bbox is None:
            return

        x, y = self._current_position()
        width = max(1, bbox[2] + TEXT_PAD_X)
        height = max(1, bbox[3] + TEXT_PAD_Y)
        self.window.geometry(f"{width}x{height}+{x}+{y}")

    def _draw_segment(self, x: int, y: int, text: str, fill: str):
        offsets = [
            (dx, dy)
            for dx in range(-self.outline_width, self.outline_width + 1)
            for dy in range(-self.outline_width, self.outline_width + 1)
            if dx != 0 or dy != 0
        ]
        offsets.sort(key=lambda offset: abs(offset[0]) + abs(offset[1]))
        for dx, dy in offsets:
            self.canvas.create_text(
                x + dx,
                y + dy,
                text=text,
                font=self.font,
                fill=OUTLINE_COLOR,
                anchor="nw",
                justify=tk.LEFT,
            )
        item = self.canvas.create_text(
            x,
            y,
            text=text,
            font=self.font,
            fill=fill,
            anchor="nw",
            justify=tk.LEFT,
        )
        self.window.update_idletasks()
        bbox = self.canvas.bbox(item)
        if bbox is None:
            return x
        return bbox[2]

    def set_segments(self, lines: list[list[tuple[str, str]]]):
        self.canvas.delete("all")
        y = TEXT_PAD_Y
        line_height = None
        for line in lines:
            x = TEXT_PAD_X
            if line:
                for text, fill in line:
                    x = self._draw_segment(x, y, text, fill)
                if line_height is None:
                    bbox = self.canvas.bbox("all")
                    line_height = 18 if bbox is None else max(18, bbox[3] - y)
            y += line_height or 18
        self._resize_to_text()
        self.keep_on_top()

    def set_text(self, text: str):
        lines = [[(line, TEXT_COLOR)] for line in text.splitlines()]
        self.set_segments(lines)

    def keep_on_top(self):
        self.window.attributes("-topmost", True)
        self.window.lift()


def render_roll_overlay(
    overlay_state: OverlayState,
    only_t1: bool,
    only_t2: bool,
) -> list[list[tuple[str, str]]]:
    lines: list[list[tuple[str, str]]] = [[("ROLLS", TEXT_COLOR)]]

    for pid in team_pid_range(only_t1, only_t2):
        rolls = overlay_state.rolls.rolls_by_pid.get(pid)
        if not rolls:
            continue

        if len(lines) > 1:
            lines.append([])
        for roll in rolls[-2:]:
            segments = [(f"P{pid}: [", TEXT_COLOR)]
            for i, unit in enumerate(roll):
                if i:
                    segments.append((", ", TEXT_COLOR))
                value = unit if unit is not None else "??"
                segments.append((value, PLAYER_COLORS.get(pid, TEXT_COLOR)))
            segments.append(("]", TEXT_COLOR))
            lines.append(segments)

    if len(lines) == 1:
        lines.append([("Waiting...", TEXT_COLOR)])
    return lines


def render_unit_overlay(
    overlay_state: OverlayState,
    unit_catalog: dict[str, UnitInfo],
    only_t1: bool,
    only_t2: bool,
    block_window: int,
    max_units_per_player: int,
) -> list[list[tuple[str, str]]]:
    if overlay_state.latest_block < 0:
        return [[("UNITS", TEXT_COLOR)], [("Waiting...", TEXT_COLOR)]]

    min_block = max(0, overlay_state.latest_block - block_window)
    visible_units = [
        build
        for build in overlay_state.recent_units
        if build.block >= min_block and event_matches_team(build, only_t1, only_t2)
    ]
    if not visible_units:
        return [
            [(f"UNITS  blocks {min_block}-{overlay_state.latest_block}", TEXT_COLOR)],
            [("Waiting...", TEXT_COLOR)],
        ]

    grouped: dict[int, dict[str, dict[str, int | str]]] = {}
    for build in sorted(visible_units, key=lambda item: item.raw_offset):
        player_id = build.mmd_pid
        if player_id is None:
            continue

        unit = unit_catalog.get(build.rawcode)
        unit_name = unit.name if unit else "unknown unit"
        unit_color = PLAYER_COLORS.get(player_id, TEXT_COLOR)
        player_units = grouped.setdefault(player_id, {})
        data = player_units.setdefault(
            build.rawcode,
            {
                "count": 0,
                "first": build.raw_offset,
                "last": build.raw_offset,
                "name": unit_name,
                "color": unit_color,
            },
        )
        data["count"] = int(data["count"]) + 1
        data["last"] = build.raw_offset

    lines: list[list[tuple[str, str]]] = [
        [(f"UNITS  blocks {min_block}-{overlay_state.latest_block}", TEXT_COLOR)]
    ]
    for pid in sorted(grouped):
        units = sorted(grouped[pid].items(), key=lambda item: item[1]["last"])
        for _rawcode, data in units[-max_units_per_player:]:
            suffix = f" x{data['count']}" if data["count"] > 1 else ""
            lines.append(
                [
                    (f"P{pid}: ", TEXT_COLOR),
                    (str(data["name"]), str(data["color"])),
                    (suffix, TEXT_COLOR),
                ]
            )
        lines.append([])

    while lines and lines[-1] == []:
        lines.pop()
    return lines


def render_send_overlay(
    overlay_state: OverlayState,
    send_catalog: dict[str, SendInfo],
    only_t1: bool,
    only_t2: bool,
    block_window: int,
    max_sends_per_player: int,
) -> list[list[tuple[str, str]]]:
    if overlay_state.latest_block < 0:
        return [[("SENDS", TEXT_COLOR)], [("Waiting...", TEXT_COLOR)]]

    min_block = max(0, overlay_state.latest_block - block_window)
    visible_sends = [
        send
        for send in overlay_state.recent_sends
        if send.block >= min_block and event_matches_team(send, only_t1, only_t2)
    ]
    if not visible_sends:
        return [
            [(f"SENDS  blocks {min_block}-{overlay_state.latest_block}", TEXT_COLOR)],
            [("Waiting...", TEXT_COLOR)],
        ]

    dim_after_blocks = max(1, block_window // 2)
    grouped: dict[int, dict[str, dict[str, int]]] = {}
    for send in sorted(visible_sends, key=lambda item: item.raw_offset):
        player_id = send.mmd_pid
        if player_id is None:
            continue

        player_sends = grouped.setdefault(player_id, {})
        data = player_sends.setdefault(
            send.rawcode,
            {"count": 0, "last": send.raw_offset, "last_block": send.block},
        )
        data["count"] += 1
        data["last"] = send.raw_offset
        data["last_block"] = send.block

    lines: list[list[tuple[str, str]]] = [
        [(f"SENDS  blocks {min_block}-{overlay_state.latest_block}", TEXT_COLOR)]
    ]
    panel_total_value = 0
    panel_has_unknown_value = False

    for player_sends in grouped.values():
        for rawcode, data in player_sends.items():
            send_info = send_catalog.get(rawcode)
            if send_info is not None and send_info.value is not None:
                panel_total_value += send_info.value * data["count"]
            else:
                panel_has_unknown_value = True

    total_text = f"TOTAL: {panel_total_value}"
    if panel_has_unknown_value:
        total_text += "+?"
    lines.append([(total_text, LUMBER_VALUE_COLOR)])

    for pid in sorted(grouped):
        sends = sorted(grouped[pid].items(), key=lambda item: item[1]["last"])
        segments: list[tuple[str, str]] = [(f"P{pid}: ", TEXT_COLOR)]

        for i, (rawcode, data) in enumerate(sends[-max_sends_per_player:]):
            if i:
                segments.append((", ", TEXT_COLOR))

            age = overlay_state.latest_block - data["last_block"]
            send_color = SEND_DIM_COLOR if age > dim_after_blocks else SEND_COLOR
            count_color = DIM_TEXT_COLOR if age > dim_after_blocks else TEXT_COLOR
            suffix = f" x{data['count']}" if data["count"] > 1 else ""
            send_info = send_catalog.get(rawcode)
            send_name = send_info.name if send_info else rawcode

            segments.append((send_name, send_color))
            if suffix:
                segments.append((suffix, count_color))

        lines.append(segments)

    while lines and lines[-1] == []:
        lines.pop()
    return lines


def render_lumber_overlay(
    parser_state: LiveParseState
) -> list[list[tuple[str, str]]]:
    if not parser_state.round_lumber:
        return [[("LUMBER", TEXT_COLOR)], [("Waiting...", TEXT_COLOR)]]

    latest_round = max(parser_state.round_lumber)
    values = parser_state.round_lumber[latest_round]
    lines: list[list[tuple[str, str]]] = [
        [(f"ROUND {latest_round} LUMBER", TEXT_COLOR)]
    ]

    left_values = {
        pid: str(values[pid]) if pid in values else "??"
        for pid in range(0, 4)
    }
    left_width = max(len(f"P{pid}: {value}") for pid, value in left_values.items())

    for left_pid, right_pid in zip(range(0, 4), range(4, 8)):
        left_value = left_values[left_pid]
        right_value = str(values[right_pid]) if right_pid in values else "??"
        left_text_width = len(f"P{left_pid}: {left_value}")
        column_gap = " " * max(4, left_width - left_text_width + 4)
        lines.append(
            [
                (f"P{left_pid}: ", TEXT_COLOR),
                (left_value, LUMBER_VALUE_COLOR),
                (column_gap, TEXT_COLOR),
                (f"P{right_pid}: ", TEXT_COLOR),
                (right_value, LUMBER_VALUE_COLOR),
            ]
        )

    return lines


def render_king_overlay(
    parser_state: LiveParseState, only_t1: bool, only_t2: bool
) -> list[list[tuple[str, str]]]:
    totals = {"hp": 0, "attack": 0, "regen": 0}
    for pid in team_pid_range(only_t1, only_t2):
        counts = parser_state.king_upgrade_counts.get(pid, {})
        for upgrade in totals:
            totals[upgrade] += counts.get(upgrade, 0)
    totals = {
        upgrade: min(total, UPGRADE_CAPS[upgrade])
        for upgrade, total in totals.items()
    }

    upgrade_segments: list[tuple[str, str]] = []
    for i, upgrade in enumerate(("hp", "attack", "regen")):
        if i:
            upgrade_segments.append((" / ", TEXT_COLOR))
        upgrade_segments.append((str(totals[upgrade]), KING_UPGRADE_COLORS[upgrade]))

    if only_t1 or only_t2:
        spell = "NONE"
    else:
        spell = "T1 NONE | T2 NONE"

    if parser_state.king_spells:
        if only_t1 or only_t2:
            team = 0 if only_t1 else 1
            spell = parser_state.king_spells.get(team, "NONE")
        else:
            spell = (
                f"T1 {parser_state.king_spells.get(0, 'NONE')} | "
                f"T2 {parser_state.king_spells.get(1, 'NONE')}"
            )

    return [[("KING", TEXT_COLOR)], upgrade_segments, [(spell, TEXT_COLOR)]]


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


def trim_recent_sends(overlay_state: OverlayState, block_window: int):
    if overlay_state.latest_block < 0:
        return

    min_block = max(0, overlay_state.latest_block - block_window)
    overlay_state.recent_sends = [
        send for send in overlay_state.recent_sends if send.block >= min_block
    ]


def remove_sold_units(overlay_state: OverlayState, sells: list[UnitSellEvent]):
    for sell in sorted(sells, key=lambda event: event.raw_offset):
        for i in range(len(overlay_state.recent_units) - 1, -1, -1):
            build = overlay_state.recent_units[i]
            if build.raw_offset >= sell.raw_offset:
                continue
            if build.replay_player_id != sell.replay_player_id:
                continue
            if build.rawcode != sell.rawcode:
                continue

            del overlay_state.recent_units[i]
            break


def refresh_windows(
    windows: dict[str, HudWindow],
    overlay_state: OverlayState,
    unit_catalog: dict[str, UnitInfo],
    send_catalog: dict[str, SendInfo],
    only_t1: bool,
    only_t2: bool,
    block_window: int,
    max_units_per_player: int,
    send_block_window: int,
    max_sends_per_player: int,
):
    if "rolls" in windows:
        windows["rolls"].set_segments(
            render_roll_overlay(overlay_state, only_t1, only_t2)
        )
    if "units" in windows:
        windows["units"].set_segments(
            render_unit_overlay(
                overlay_state,
                unit_catalog,
                only_t1,
                only_t2,
                block_window,
                max_units_per_player,
            )
        )
    if "sends" in windows:
        windows["sends"].set_segments(
            render_send_overlay(
                overlay_state,
                send_catalog,
                only_t1,
                only_t2,
                send_block_window,
                max_sends_per_player,
            )
        )
    if "lumber" in windows:
        windows["lumber"].set_segments(
            render_lumber_overlay(overlay_state.parser)
        )
    if "king" in windows:
        windows["king"].set_segments(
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


def load_app_icon(root: tk.Tk) -> tk.PhotoImage | None:
    try:
        icon = tk.PhotoImage(master=root, file=APP_ICON_PATH)
        root.iconphoto(True, icon)
        return icon
    except tk.TclError:
        return None


def poll_replay(
    root: tk.Tk,
    replay: Path,
    overlay_state: OverlayState,
    windows: dict[str, HudWindow],
    unit_catalog: dict[str, UnitInfo],
    send_catalog: dict[str, SendInfo],
    only_t1: bool,
    only_t2: bool,
    block_window: int,
    max_units_per_player: int,
    send_block_window: int,
    max_sends_per_player: int,
    interval_ms: int,
):
    try:
        new_raw = try_read_complete_blocks(replay, overlay_state.parser)
    except FileNotFoundError:
        new_raw = b""

    if new_raw:
        events, upgrades, builds, sends, sells = parse_new_live_events(
            overlay_state.parser, new_raw
        )
        upgrades = [
            upgrade
            for upgrade in upgrades
            if event_matches_team(upgrade, only_t1, only_t2)
        ]
        builds = [
            build for build in builds if event_matches_team(build, only_t1, only_t2)
        ]
        sends = [
            send for send in sends if event_matches_team(send, only_t1, only_t2)
        ]
        sells = [
            sell for sell in sells if event_matches_team(sell, only_t1, only_t2)
        ]

        update_latest_block(
            overlay_state, [*events, *upgrades, *builds, *sends, *sells]
        )
        update_roll_state(overlay_state.rolls, builds, unit_catalog)
        overlay_state.recent_units.extend(builds)
        overlay_state.recent_sends.extend(sends)
        remove_sold_units(overlay_state, sells)
        trim_recent_units(overlay_state, block_window)
        trim_recent_sends(overlay_state, send_block_window)

    refresh_windows(
        windows,
        overlay_state,
        unit_catalog,
        send_catalog,
        only_t1,
        only_t2,
        block_window,
        max_units_per_player,
        send_block_window,
        max_sends_per_player,
    )
    root.after(
        interval_ms,
        poll_replay,
        root,
        replay,
        overlay_state,
        windows,
        unit_catalog,
        send_catalog,
        only_t1,
        only_t2,
        block_window,
        max_units_per_player,
        send_block_window,
        max_sends_per_player,
        interval_ms,
    )


def make_windows(
    root: tk.Tk,
    args,
    positions: dict[str, str],
    remember_position,
    icon_image: tk.PhotoImage | None,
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
            icon_image,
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
            icon_image,
        )
    if args.sends:
        windows["sends"] = HudWindow(
            root,
            "sends",
            "SENDS",
            positions.get("sends", "380x220+430+250"),
            args.font_size,
            args.transparent_mode,
            args.outline_width,
            remember_position,
            icon_image,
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
            icon_image,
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
            icon_image,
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
    ap.add_argument("--send-block-window", type=int, default=40)
    ap.add_argument("--max-sends-per-player", type=int, default=6)

    team_filter = ap.add_mutually_exclusive_group()
    team_filter.add_argument("--only-t1", action="store_true")
    team_filter.add_argument("--only-t2", action="store_true")

    ap.add_argument("--rolls", action="store_true")
    ap.add_argument("--units", action="store_true")
    ap.add_argument("--sends", action="store_true")
    ap.add_argument("--lumber", action="store_true")
    ap.add_argument("--king", action="store_true")
    args = ap.parse_args()

    if not any((args.rolls, args.units, args.sends, args.lumber, args.king)):
        args.rolls = args.units = args.sends = args.lumber = args.king = True

    replay = resolve_replay_path(args.replay)
    unit_catalog = load_unit_catalog()
    send_catalog = load_send_catalog()
    overlay_state = OverlayState()
    positions = load_window_positions()

    def remember_position(key: str, geometry: str):
        positions[key] = geometry
        save_window_positions(positions)

    root = tk.Tk()
    icon_image = load_app_icon(root)
    root.withdraw()
    windows = make_windows(root, args, positions, remember_position, icon_image)
    root._app_icon_image = icon_image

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
        send_catalog,
        args.only_t1,
        args.only_t2,
        args.unit_block_window,
        args.max_units_per_player,
        args.send_block_window,
        args.max_sends_per_player,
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
        send_catalog,
        args.only_t1,
        args.only_t2,
        args.unit_block_window,
        args.max_units_per_player,
        args.send_block_window,
        args.max_sends_per_player,
        int(args.interval * 1000),
    )
    root.mainloop()


if __name__ == "__main__":
    main()
