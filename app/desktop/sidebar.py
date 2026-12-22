from __future__ import annotations

import argparse
import importlib.util
import os
import platform
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from typing import Any, Sequence

from app.desktop.win_host import launch_windows_sidebar


def _is_wsl() -> bool:
    return "microsoft" in platform.uname().release.lower()


def build_sidebar_url(host: str, port: int) -> str:
    return f"http://{host}:{port}/?mode=sidebar"


def build_full_url(host: str, port: int) -> str:
    return f"http://{host}:{port}/"


def compute_dock_rect(
    screen_w: int,
    screen_h: int,
    width: int,
    side: str = "right",
    margin: int = 0,
) -> tuple[int, int, int, int]:
    max_w = max(1, screen_w - margin * 2)
    clamped_w = max(1, min(int(width), max_w))
    clamped_h = max(1, screen_h - margin * 2)
    x = margin if side == "left" else screen_w - clamped_w - margin
    y = margin
    return (x, y, clamped_w, clamped_h)


def is_server_healthy(host: str, port: int, timeout: float = 0.8) -> bool:
    url = f"http://{host}:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False


def ensure_server(host: str, port: int, startup_timeout: float = 15.0) -> threading.Thread | None:
    if is_server_healthy(host, port):
        return None

    import uvicorn

    errors: list[BaseException] = []
    failed = threading.Event()

    def _run() -> None:
        try:
            uvicorn.run("app.server.main:app", host=host, port=port, log_level="warning")
        except BaseException as exc:
            errors.append(exc)
            failed.set()

    thread = threading.Thread(target=_run, name="slimnotebooklm-server", daemon=True)
    thread.start()

    deadline = time.monotonic() + startup_timeout
    while time.monotonic() < deadline:
        if failed.is_set():
            raise RuntimeError(f"Server failed to start: {errors[0]}") from errors[0]
        if is_server_healthy(host, port):
            return thread
        time.sleep(0.25)
    raise RuntimeError(f"Server did not become healthy at http://{host}:{port}/api/health")


def select_backend(
    requested: str,
    *,
    is_wsl: bool,
    os_name: str,
    has_pywebview: bool,
) -> str:
    if requested != "auto":
        return requested
    if is_wsl:
        return "windows"
    if has_pywebview:
        return "pywebview"
    if os_name == "nt":
        return "windows"
    raise RuntimeError(
        "No desktop backend available. Install optional dependencies with: "
        "pip install -r requirements-desktop.txt"
    )


class SidebarBridge:
    def __init__(self, window: Any, full_url: str, on_top: bool = True) -> None:
        self._window = window
        self._full_url = full_url
        self._on_top = bool(on_top)

    def get_state(self) -> dict[str, bool]:
        return {"on_top": self._on_top}

    def toggle_on_top(self) -> bool:
        self._on_top = not self._on_top
        self._window.on_top = self._on_top
        return self._on_top

    def open_full(self) -> None:
        webbrowser.open(self._full_url)


def _format_pynput_hotkey(hotkey: str) -> str:
    aliases = {
        "control": "ctrl",
        "super": "cmd",
        "meta": "cmd",
        "win": "cmd",
        "return": "enter",
        "escape": "esc",
    }
    special = {"alt", "ctrl", "shift", "cmd", "space", "enter", "tab", "esc"}
    parts: list[str] = []
    for raw in hotkey.split("+"):
        tok = raw.strip().lower()
        if not tok:
            continue
        tok = aliases.get(tok, tok)
        if tok in special or (tok.startswith("f") and tok[1:].isdigit()):
            parts.append(f"<{tok}>")
        else:
            parts.append(tok)
    return "+".join(parts)


def launch_pywebview(
    url: str,
    full_url: str,
    width: int = 420,
    side: str = "right",
    on_top: bool = True,
    hotkey: str = "alt+shift+space",
) -> int:
    import webview

    screens = getattr(webview, "screens", None) or []
    if screens:
        screen_w = int(screens[0].width)
        screen_h = int(screens[0].height)
    else:
        screen_w, screen_h = 1920, 1080
    x, y, w, h = compute_dock_rect(screen_w, screen_h, width, side=side)

    window = webview.create_window(
        "SlimNotebookLM",
        url,
        width=w,
        height=h,
        x=x,
        y=y,
        on_top=on_top,
    )
    bridge = SidebarBridge(window, full_url, on_top=on_top)
    window.expose(bridge.get_state, bridge.toggle_on_top, bridge.open_full)

    visible = [True]
    listener = None
    if importlib.util.find_spec("pynput") is not None and hotkey:
        try:
            from pynput import keyboard

            def _toggle() -> None:
                if visible[0]:
                    window.hide()
                else:
                    window.show()
                visible[0] = not visible[0]

            listener = keyboard.GlobalHotKeys({_format_pynput_hotkey(hotkey): _toggle})
            listener.start()
        except Exception:
            listener = None

    try:
        webview.start()
    finally:
        if listener is not None:
            listener.stop()
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Launch SlimNotebookLM floating sidebar")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8756)
    parser.add_argument("--width", type=int, default=420)
    parser.add_argument("--side", choices=("right", "left"), default="right")
    parser.add_argument("--no-top", action="store_true")
    parser.add_argument("--hotkey", default="alt+shift+space")
    parser.add_argument("--backend", choices=("auto", "pywebview", "windows"), default="auto")
    parser.add_argument("--no-server", action="store_true")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.no_server:
        ensure_server(args.host, args.port)

    backend = select_backend(
        args.backend,
        is_wsl=_is_wsl(),
        os_name=os.name,
        has_pywebview=importlib.util.find_spec("webview") is not None,
    )
    kwargs = {
        "url": build_sidebar_url(args.host, args.port),
        "full_url": build_full_url(args.host, args.port),
        "width": args.width,
        "side": args.side,
        "on_top": not args.no_top,
        "hotkey": args.hotkey,
    }
    launcher = launch_windows_sidebar if backend == "windows" else launch_pywebview
    return launcher(**kwargs)


if __name__ == "__main__":
    raise SystemExit(main())
