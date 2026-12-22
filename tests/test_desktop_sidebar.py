from __future__ import annotations

import base64
import sys
import unittest
import urllib.error
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.desktop.sidebar import (
    SidebarBridge,
    _format_pynput_hotkey,
    build_full_url,
    build_sidebar_url,
    compute_dock_rect,
    ensure_server,
    is_server_healthy,
    parse_args,
    select_backend,
)
from app.desktop.win_host import build_win_host_script, encode_ps_command, parse_hotkey


class TestDesktopSidebar(unittest.TestCase):
    def test_urls(self) -> None:
        self.assertEqual(build_sidebar_url("127.0.0.1", 8756), "http://127.0.0.1:8756/?mode=sidebar")
        self.assertEqual(build_full_url("localhost", 9000), "http://localhost:9000/")

    def test_compute_dock_rect(self) -> None:
        self.assertEqual(compute_dock_rect(1920, 1080, 420, side="right"), (1500, 0, 420, 1080))
        self.assertEqual(compute_dock_rect(1920, 1080, 420, side="left"), (0, 0, 420, 1080))
        self.assertEqual(compute_dock_rect(1920, 1080, 420, side="right", margin=10), (1490, 10, 420, 1060))
        self.assertEqual(compute_dock_rect(500, 800, 900, side="left", margin=10), (10, 10, 480, 780))

    def test_parse_args(self) -> None:
        defaults = parse_args([])
        self.assertEqual(defaults.host, "127.0.0.1")
        self.assertEqual(defaults.port, 8756)
        self.assertEqual(defaults.width, 420)
        self.assertEqual(defaults.side, "right")
        self.assertFalse(defaults.no_top)
        self.assertEqual(defaults.hotkey, "alt+shift+space")
        self.assertEqual(defaults.backend, "auto")
        self.assertFalse(defaults.no_server)

        custom = parse_args(["--host", "0.0.0.0", "--port", "9999", "--width", "380", "--side", "left", "--no-top", "--hotkey", "ctrl+alt+k", "--backend", "windows", "--no-server"])
        self.assertEqual(custom.host, "0.0.0.0")
        self.assertEqual(custom.port, 9999)
        self.assertEqual(custom.width, 380)
        self.assertEqual(custom.side, "left")
        self.assertTrue(custom.no_top)
        self.assertEqual(custom.hotkey, "ctrl+alt+k")
        self.assertEqual(custom.backend, "windows")
        self.assertTrue(custom.no_server)

    def test_select_backend(self) -> None:
        self.assertEqual(select_backend("pywebview", is_wsl=True, os_name="posix", has_pywebview=False), "pywebview")
        self.assertEqual(select_backend("windows", is_wsl=False, os_name="posix", has_pywebview=True), "windows")
        self.assertEqual(select_backend("auto", is_wsl=True, os_name="posix", has_pywebview=True), "windows")
        self.assertEqual(select_backend("auto", is_wsl=False, os_name="nt", has_pywebview=True), "pywebview")
        self.assertEqual(select_backend("auto", is_wsl=False, os_name="nt", has_pywebview=False), "windows")
        self.assertEqual(select_backend("auto", is_wsl=False, os_name="posix", has_pywebview=True), "pywebview")
        with self.assertRaises(RuntimeError):
            select_backend("auto", is_wsl=False, os_name="posix", has_pywebview=False)

    def test_sidebar_bridge(self) -> None:
        win = SimpleNamespace(on_top=True)
        bridge = SidebarBridge(win, "http://127.0.0.1:8756/", on_top=True)
        self.assertEqual(bridge.get_state(), {"on_top": True})
        self.assertFalse(bridge.toggle_on_top())
        self.assertFalse(win.on_top)
        self.assertEqual(bridge.get_state(), {"on_top": False})
        self.assertTrue(bridge.toggle_on_top())
        self.assertTrue(win.on_top)
        with patch("app.desktop.sidebar.webbrowser.open") as mock_open:
            bridge.open_full()
            mock_open.assert_called_once_with("http://127.0.0.1:8756/")

    def test_is_server_healthy(self) -> None:
        ok_resp = MagicMock()
        ok_resp.status = 200
        ok_resp.__enter__.return_value = ok_resp
        ok_resp.__exit__.return_value = False
        with patch("app.desktop.sidebar.urllib.request.urlopen", return_value=ok_resp):
            self.assertTrue(is_server_healthy("127.0.0.1", 8756))
        with patch("app.desktop.sidebar.urllib.request.urlopen", side_effect=urllib.error.URLError("refused")):
            self.assertFalse(is_server_healthy("127.0.0.1", 8756))

    def test_ensure_server_fails_fast(self) -> None:
        fake_uvicorn = SimpleNamespace(run=MagicMock(side_effect=OSError("port in use")))
        with (
            patch("app.desktop.sidebar.is_server_healthy", return_value=False),
            patch.dict(sys.modules, {"uvicorn": fake_uvicorn}),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                ensure_server("127.0.0.1", 8756, startup_timeout=5.0)
            self.assertIn("port in use", str(ctx.exception))

    def test_format_pynput_hotkey_aliases(self) -> None:
        self.assertEqual(_format_pynput_hotkey("ctrl+return"), "<ctrl>+<enter>")
        self.assertEqual(_format_pynput_hotkey("meta+shift+space"), "<cmd>+<shift>+<space>")
        self.assertEqual(_format_pynput_hotkey("control+f5"), "<ctrl>+<f5>")
        self.assertEqual(_format_pynput_hotkey("super+escape"), "<cmd>+<esc>")

    def test_parse_hotkey(self) -> None:
        mods, vk, label = parse_hotkey("alt+shift+space")
        self.assertEqual(mods, 0x0001 | 0x0004)
        self.assertEqual(vk, 0x20)
        self.assertEqual(label, "Alt+Shift+Space")

    def test_encode_ps_command(self) -> None:
        sample = "Write-Host 'Xin chào SlimNotebookLM'"
        encoded = encode_ps_command(sample)
        decoded = base64.b64decode(encoded).decode("utf-16-le")
        self.assertEqual(decoded, sample)

    def test_build_win_host_script(self) -> None:
        script = build_win_host_script(
            url="http://127.0.0.1:8756/?mode=sidebar",
            full_url="http://127.0.0.1:8756/",
            width=400,
            side="left",
            on_top=True,
            hotkey="alt+shift+space",
        )
        self.assertIn("http://127.0.0.1:8756/?mode=sidebar", script)
        self.assertIn("http://127.0.0.1:8756/", script)
        self.assertIn("$sidebarWidth = 400", script)
        self.assertIn("$dockSide = 'left'", script)
        self.assertIn("$script:onTop = $true", script)
        self.assertIn("RegisterHotKey", script)
        self.assertIn("HWND_TOPMOST", script)
        self.assertIn("$tray.ContextMenuStrip = $menu", script)
        self.assertIn("-ReferencedAssemblies System.Windows.Forms", script)
        self.assertIn("WM_CLOSE", script)


if __name__ == "__main__":
    unittest.main()
