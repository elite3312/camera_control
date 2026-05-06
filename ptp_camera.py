#!/usr/bin/env python3
"""
Simple PTP camera utility using python-gphoto2.

Features:
- Auto-detects connected camera
- Shows camera summary/about/manual
- Lists files on camera storage
- Captures an image and downloads it to a local directory
- Starts and stops video recording (camera support varies)

Requires:
- gphoto2 and libgphoto2 installed on Linux
- python-gphoto2 package (`pip install gphoto2`)
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterable

import gphoto2 as gp


def format_gphoto_error(exc: gp.GPhoto2Error) -> str:
    """Return actionable error text for common libgphoto2 failures."""
    code = getattr(exc, "code", None)
    base = f"gPhoto2 error: {exc}"

    if code == -53 or "Could not claim the USB device" in str(exc):
        return (
            base
            + "\n"
            + "USB claim failed: another process is using the camera.\n"
            + "Try:\n"
            + "  1) Unmount camera in file manager and close photo import apps\n"
            + "  2) Run: gio mount -l | grep -i gphoto || true\n"
            + "  3) Run: gio mount -u 'gphoto2://.../' for each listed gphoto2 mount\n"
            + "  4) Run: pkill -f gvfsd-gphoto2 || true\n"
            + "  5) Replug camera and retry this command"
        )

    if code == -6 or "Unsupported operation" in str(exc):
        return (
            base
            + "\n"
            + "This command is not supported by the current camera/driver mode.\n"
            + "Try: summary, list-files, find-config movie"
        )

    return base


def init_camera() -> tuple[gp.Camera, gp.Context]:
    """Initialize and return an opened camera and context."""
    context = gp.Context()
    camera = gp.Camera()

    # Autodetect gives clearer early failures when no PTP camera is present.
    camera_list = gp.Camera.autodetect(context)
    if not camera_list:
        raise RuntimeError(
            "No camera detected. Check USB cable, camera mode, permissions, and that no "
            "other app is using the device."
        )

    camera.init(context)
    return camera, context


def get_camera_text(camera: gp.Camera, context: gp.Context, cfg_name: str) -> str:
    """Read text from summary/about/manual camera methods."""
    method_map = {
        "summary": "get_summary",
        "about": "get_about",
        "manual": "get_manual",
    }
    method_name = method_map.get(cfg_name, cfg_name)
    text_obj = getattr(camera, method_name)(context)
    return text_obj.text if hasattr(text_obj, "text") else str(text_obj)


def list_files_recursive(
    camera: gp.Camera,
    context: gp.Context,
    folder: str = "/",
) -> list[tuple[str, str]]:
    """Return a list of (folder, filename) from camera storage recursively."""
    files: list[tuple[str, str]] = []

    for name, _value in camera.folder_list_files(folder, context):
        files.append((folder, name))

    for subfolder, _value in camera.folder_list_folders(folder, context):
        subpath = os.path.join(folder, subfolder)
        files.extend(list_files_recursive(camera, context, subpath))

    return files


def capture_image(
    camera: gp.Camera,
    context: gp.Context,
    destination: Path,
) -> Path:
    """Capture an image and download it to destination directory."""
    destination.mkdir(parents=True, exist_ok=True)

    file_path = camera.capture(gp.GP_CAPTURE_IMAGE, context)
    camera_file = camera.file_get(
        file_path.folder,
        file_path.name,
        gp.GP_FILE_TYPE_NORMAL,
        context,
    )

    output_path = destination / file_path.name
    camera_file.save(str(output_path))
    return output_path


def _walk_widgets(widget: gp.CameraWidget) -> Iterable[gp.CameraWidget]:
    """Yield a widget and all descendants."""
    yield widget
    for idx in range(widget.count_children()):
        child = widget.get_child(idx)
        yield from _walk_widgets(child)


def _normalize_token(text: object) -> str:
    return str(text).strip().lower().replace("_", "").replace("-", "").replace(" ", "")


def _widget_choices(widget: gp.CameraWidget) -> list[str]:
    choices: list[str] = []
    try:
        for idx in range(widget.count_choices()):
            choices.append(str(widget.get_choice(idx)))
    except Exception:
        pass
    return choices


def _candidate_widgets(root: gp.CameraWidget, keys: list[str]) -> list[gp.CameraWidget]:
    wanted = {_normalize_token(k) for k in keys}
    candidates: list[gp.CameraWidget] = []

    for widget in _walk_widgets(root):
        name = _normalize_token(widget.get_name())
        label = _normalize_token(widget.get_label())
        if name in wanted or label in wanted:
            candidates.append(widget)
            continue

        if any(k in name or k in label for k in wanted):
            candidates.append(widget)

    return candidates


def _value_candidates_for_widget(widget: gp.CameraWidget, enabled: bool) -> list[object]:
    # Cameras differ wildly: some accept ints/bools, others strings like On/Off.
    generic = [1, True, "1", "on", "On", "ON", "true", "True", "start", "Start"]
    generic_off = [0, False, "0", "off", "Off", "OFF", "false", "False", "stop", "Stop"]
    defaults = generic if enabled else generic_off

    choices = _widget_choices(widget)
    if not choices:
        return defaults

    on_tokens = {"1", "on", "true", "start", "record", "rec", "movie", "capture"}
    off_tokens = {"0", "off", "false", "stop", "idle", "none"}
    wanted_tokens = on_tokens if enabled else off_tokens

    preferred: list[object] = []
    for choice in choices:
        token = _normalize_token(choice)
        if token in wanted_tokens:
            preferred.append(choice)

    # Keep de-duplicated order: preferred first, then generic fallbacks.
    ordered = preferred + defaults
    seen: set[str] = set()
    deduped: list[object] = []
    for value in ordered:
        token = _normalize_token(value)
        if token in seen:
            continue
        seen.add(token)
        deduped.append(value)

    return deduped


def _recording_mode_hint(camera: gp.Camera, context: gp.Context) -> str | None:
    """Return actionable guidance when camera is in browse-only PTP mode."""
    try:
        summary = get_camera_text(camera, context, "summary").lower()
    except Exception:
        return None

    has_no_capture = "no image capture" in summary and "no vendor specific capture" in summary
    storage_read_only = "access capability: read-only" in summary

    if not (has_no_capture or storage_read_only):
        return None

    return (
        "Camera is connected in browse-only PTP mode, so recording controls are not exposed.\n"
        "For Sony RX100M7, on-camera settings usually need to be:\n"
        "  1) Camera mode dial: Movie\n"
        "  2) Network/USB settings: USB Connection = PC Remote (not MTP/Mass Storage)\n"
        "  3) Disable smartphone/USB streaming modes that lock remote control\n"
        "  4) Replug USB, then run: python ptp_camera.py summary\n"
        "When remote mode is correct, summary should no longer show 'No Image Capture'."
    )


def _camera_summary_lower(camera: gp.Camera, context: gp.Context) -> str:
    try:
        return get_camera_text(camera, context, "summary").lower()
    except Exception:
        return ""


def _is_sony_camera(camera: gp.Camera, context: gp.Context) -> bool:
    summary = _camera_summary_lower(camera, context)
    return "manufacturer: sony" in summary or "model: dsc-rx" in summary


def _run_gphoto2_command(args: list[str]) -> tuple[bool, str]:
    if shutil.which("gphoto2") is None:
        return False, "gphoto2 binary not found in PATH"

    proc = subprocess.run(
        ["gphoto2", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    return proc.returncode == 0, out.strip()


def _unique_keep_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def _sony_known_record_paths() -> list[str]:
    # Known variants seen across Sony/libgphoto2 builds.
    return [
        "/main/other/d2c8",
        "/main/actions/movie",
        "/main/other/d21d",
        "/actions/movie",
        "/actions/movierec",
        "/actions/movierecbutton",
        "/actions/movierecbuttonhold",
        "/actions/record",
        "/actions/recording",
        "/actions/video",
        "/actions/d2c8",
        "/settings/d2c8",
        "/status/d2c8",
        "/main/actions/movie",
        "/main/actions/movierec",
        "/main/actions/movierecbutton",
        "/main/actions/movierecbuttonhold",
        "/main/actions/record",
        "/main/actions/recording",
        "/main/actions/video",
        "/main/actions/d2c8",
        "/main/settings/d2c8",
        "/main/status/d2c8",
        "/main/settings/movie",
        "/main/status/movie",
        "d2c8",
        "d21d",
        "movierecbutton",
        "movierecbuttonhold",
        "movie",
        "record",
    ]


def _sony_cli_record_toggle(camera: gp.Camera, context: gp.Context, enabled: bool) -> str:
    """Try Sony record trigger via gphoto2 CLI config paths."""
    before_state = get_movie_recording_state(camera, context)
    ok, listing = _run_gphoto2_command(["--list-config"])

    paths: list[str] = []
    if ok:
        for line in listing.splitlines():
            path = line.strip()
            if not path.startswith("/"):
                continue
            low = path.lower()
            if (
                "movie" in low
                or "record" in low
                or "d2c8" in low
                or "d21d" in low
                or "sony" in low
            ):
                paths.append(path)

    # Probe known Sony paths even if --list-config omits them.
    paths.extend(_sony_known_record_paths())
    paths = _unique_keep_order(paths)

    # Prefer explicit movie-rec button action path names first.
    paths.sort(
        key=lambda p: (
            p != "/main/other/d2c8",
            p != "/main/actions/movie",
            "d2c8" not in p.lower(),
            "movierecbutton" not in p.lower(),
            len(p),
        )
    )

    if not paths:
        raise RuntimeError(
            "Sony fallback found no record-related gphoto2 config paths. "
            "Try 'gphoto2 --list-config | grep -Ei movie|record|d2c8'."
        )

    last_error = ""
    for path in paths:
        low = path.lower()

        # Sony button-style control: press (1), then release (2).
        if "movierecbutton" in low or low.endswith("/d2c8"):
            ok_press, out_press = _run_gphoto2_command(["--set-config", f"{path}=1"])
            if not ok_press:
                ok_idx, out_idx = _run_gphoto2_command(["--set-config-index", f"{path}=0"])
                if not ok_idx:
                    last_error = out_idx or out_press
                    continue

            # Release is best-effort; state validation below decides success.
            _run_gphoto2_command(["--set-config", f"{path}=2"])
            time.sleep(0.5)
            after_state = get_movie_recording_state(camera, context)
            if after_state is not None and (after_state != 0) == bool(enabled):
                return f"{path} (button trigger via gphoto2)"
            last_error = (
                f"state did not change as requested (before={before_state}, after={after_state})"
            )
            continue

        values = ["1", "on", "On", "true", "True"] if enabled else ["0", "off", "Off", "false", "False"]
        for val in values:
            ok_set, out_set = _run_gphoto2_command(["--set-config", f"{path}={val}"])
            if not ok_set:
                last_error = out_set
                continue

            time.sleep(0.5)
            after_state = get_movie_recording_state(camera, context)
            if after_state is not None and (after_state != 0) == bool(enabled):
                return f"{path}={val} (via gphoto2)"

            # Some enum/int widgets only accept index writes.
            ok_idx, out_idx = _run_gphoto2_command(["--set-config-index", f"{path}={0 if enabled else 1}"])
            if ok_idx:
                time.sleep(0.5)
                after_state = get_movie_recording_state(camera, context)
                if after_state is not None and (after_state != 0) == bool(enabled):
                    return f"{path}[index] (via gphoto2)"
            last_error = out_idx or out_set

    raise RuntimeError(
        "Sony fallback could not toggle recording through gphoto2 CLI paths. "
        + (f"Last error: {last_error}" if last_error else "")
    )


def set_camera_config_value(
    camera: gp.Camera,
    context: gp.Context,
    keys: list[str],
    value: int,
) -> str:
    """Try to set one of the config keys to a value and return the key used."""
    root = camera.get_config(context)
    candidates = _candidate_widgets(root, keys)
    is_sony = _is_sony_camera(camera, context)
    sony_before_state = get_movie_recording_state(camera, context) if is_sony else None

    if is_sony:
        try:
            # Sony cameras often expose true movie trigger only via vendor paths.
            return _sony_cli_record_toggle(camera, context, enabled=bool(value))
        except RuntimeError:
            # Fall back to widget attempts if CLI path probing fails.
            pass

    if not candidates:
        if is_sony:
            try:
                return _sony_cli_record_toggle(camera, context, enabled=bool(value))
            except RuntimeError:
                # Continue to detailed diagnostic below if Sony fallback fails.
                pass

        recordish = []
        for widget in _walk_widgets(root):
            name = str(widget.get_name())
            label = str(widget.get_label())
            both = f"{name} {label}".lower()
            if "record" in both or "movie" in both or "video" in both:
                recordish.append(f"{name} ({label})")

        msg = (
            "Could not find a recording control on this camera. Tried config keys: "
            + ", ".join(keys)
            + "."
        )
        if recordish:
            msg += " Nearby widgets: " + "; ".join(recordish[:10])
        hint = _recording_mode_hint(camera, context)
        if hint:
            msg += "\n" + hint
        raise RuntimeError(msg)

    for widget in candidates:
        values_to_try = _value_candidates_for_widget(widget, enabled=bool(value))

        for candidate_value in values_to_try:
            try:
                widget.set_value(candidate_value)
                camera.set_config(root, context)
            except (gp.GPhoto2Error, TypeError, ValueError):
                continue

            if not is_sony:
                return widget.get_name()

            # For Sony, ensure this change actually starts/stops capture state.
            time.sleep(0.5)
            sony_after_state = get_movie_recording_state(camera, context)
            if sony_after_state is None:
                continue

            target_is_recording = bool(value)
            state_is_recording = sony_after_state != 0
            if state_is_recording == target_is_recording:
                return widget.get_name()

    if is_sony:
        try:
            return _sony_cli_record_toggle(camera, context, enabled=bool(value))
        except RuntimeError:
            pass

    raise RuntimeError(
        "Could not set recording control on this camera. Tried config keys: "
        + ", ".join(keys)
        + (
            f". Sony state before command: {sony_before_state}"
            if sony_before_state is not None
            else ""
        )
        + "."
    )


def find_config_widgets(camera: gp.Camera, context: gp.Context, term: str) -> list[str]:
    """Return matching config widget names and labels for quick discovery."""
    root = camera.get_config(context)
    term_l = term.lower()
    matches: list[str] = []

    for widget in _walk_widgets(root):
        name = widget.get_name()
        label = widget.get_label()
        text = f"{name} {label}".lower()
        if term_l in text:
            matches.append(f"name={name} label={label}")

    return matches


def get_movie_recording_state(camera: gp.Camera, context: gp.Context) -> int | None:
    """Read Sony 'Movie Recording State' value from summary when available."""
    # First try config tree read (often more stable than summary parsing).
    try:
        root = camera.get_config(context)
        for widget in _walk_widgets(root):
            name = _normalize_token(widget.get_name())
            label = _normalize_token(widget.get_label())
            if name in {"d21d", "movierecordingstate", "movierecordstate"} or "movierecordingstate" in label:
                raw = str(widget.get_value()).strip()
                digits = "".join(ch for ch in raw if ch.isdigit())
                if digits:
                    return int(digits)
    except Exception:
        pass

    text = _camera_summary_lower(camera, context)
    if not text:
        return None

    match = re.search(r"movie recording state.*value:\s*([0-9]+)", text)
    if not match:
        return None

    try:
        return int(match.group(1))
    except ValueError:
        return None


def record_for_duration(
    camera: gp.Camera,
    context: gp.Context,
    seconds: float,
    settle_seconds: float = 1.0,
) -> tuple[str, str, int | None, int | None, int | None]:
    """Start recording, wait, stop, and report state transitions."""
    before = get_movie_recording_state(camera, context)
    start_key = start_recording(camera, context)

    if settle_seconds > 0:
        time.sleep(settle_seconds)

    during = get_movie_recording_state(camera, context)

    if seconds > 0:
        time.sleep(seconds)

    stop_key = stop_recording(camera, context)

    if settle_seconds > 0:
        time.sleep(settle_seconds)

    after = get_movie_recording_state(camera, context)
    return start_key, stop_key, before, during, after


def start_recording(camera: gp.Camera, context: gp.Context) -> str:
    """Start recording by toggling a known recording config key."""
    return set_camera_config_value(
        camera,
        context,
        ["movie", "moviecapture", "recording", "video", "record"],
        1,
    )


def stop_recording(camera: gp.Camera, context: gp.Context) -> str:
    """Stop recording by toggling a known recording config key."""
    return set_camera_config_value(
        camera,
        context,
        ["movie", "moviecapture", "recording", "video", "record"],
        0,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="PTP camera helper built on python-gphoto2",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("summary", help="Show camera summary")
    subparsers.add_parser("about", help="Show camera about text")
    subparsers.add_parser("manual", help="Show camera manual/help text")

    parser_list = subparsers.add_parser("list-files", help="List files on camera")
    parser_list.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Limit number of displayed files (0 = all)",
    )

    parser_capture = subparsers.add_parser("capture", help="Capture and download image")
    parser_capture.add_argument(
        "--out",
        default="captures",
        help="Output directory for downloaded image",
    )

    subparsers.add_parser("start-recording", help="Start video recording")
    subparsers.add_parser("stop-recording", help="Stop video recording")

    parser_record = subparsers.add_parser(
        "record",
        help="Record video for a duration and stop automatically",
    )
    parser_record.add_argument(
        "--seconds",
        type=float,
        default=8.0,
        help="Recording length in seconds",
    )

    parser_find_cfg = subparsers.add_parser(
        "find-config",
        help="Find camera config widgets by text (example: record)",
    )
    parser_find_cfg.add_argument(
        "term",
        nargs="?",
        default="record",
        help="Search term for widget name/label",
    )

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    camera = None
    context = None
    try:
        camera, context = init_camera()

        if args.command in {"summary", "about", "manual"}:
            try:
                print(get_camera_text(camera, context, args.command))
            except gp.GPhoto2Error as exc:
                if getattr(exc, "code", None) == -6:
                    print(
                        f"{args.command} is not supported by this camera in current mode.",
                        file=sys.stderr,
                    )
                    return 3
                raise

        elif args.command == "list-files":
            all_files = list_files_recursive(camera, context)
            total = len(all_files)
            show = all_files if args.limit <= 0 else all_files[: args.limit]

            for folder, name in show:
                print(f"{folder}/{name}")

            print(f"\nDisplayed {len(show)} of {total} files")

        elif args.command == "capture":
            out_dir = Path(args.out).expanduser().resolve()
            saved_path = capture_image(camera, context, out_dir)
            print(f"Saved: {saved_path}")

        elif args.command == "start-recording":
            key_used = start_recording(camera, context)
            print(f"Recording started (control: {key_used})")
            state = get_movie_recording_state(camera, context)
            if state is not None:
                print(f"Movie Recording State: {state}")
                if state == 0:
                    print(
                        "Warning: state remains 0 right after start. "
                        "Try the timed command: python ptp_camera.py record --seconds 8",
                        file=sys.stderr,
                    )

        elif args.command == "stop-recording":
            key_used = stop_recording(camera, context)
            print(f"Recording stopped (control: {key_used})")
            state = get_movie_recording_state(camera, context)
            if state is not None:
                print(f"Movie Recording State: {state}")

        elif args.command == "record":
            if args.seconds <= 0:
                raise ValueError("--seconds must be > 0")

            start_key, stop_key, before, during, after = record_for_duration(
                camera,
                context,
                seconds=args.seconds,
            )
            print(
                "Recording sequence complete "
                f"(start={start_key}, stop={stop_key}, seconds={args.seconds:g})"
            )
            print(
                "Movie Recording State transitions: "
                f"before={before} during={during} after={after}"
            )
            if before is not None and during is not None and before == during:
                print(
                    "Warning: recording state did not change during capture. "
                    "The camera may only be toggling movie mode, not recording.",
                    file=sys.stderr,
                )

        elif args.command == "find-config":
            matches = find_config_widgets(camera, context, args.term)
            if not matches:
                print(f"No config widgets found matching: {args.term}")
            else:
                for line in matches:
                    print(line)
                print(f"\nFound {len(matches)} matching widgets")

        return 0

    except gp.GPhoto2Error as exc:
        print(format_gphoto_error(exc), file=sys.stderr)
        return 2
    except Exception as exc:  # broad by design for CLI friendliness
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if camera is not None and context is not None:
            try:
                camera.exit(context)
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
