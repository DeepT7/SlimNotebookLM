from __future__ import annotations

import base64
import shutil
import subprocess

_MOD_FLAGS = {
    "alt": 0x0001,
    "ctrl": 0x0002,
    "control": 0x0002,
    "shift": 0x0004,
    "win": 0x0008,
    "meta": 0x0008,
    "super": 0x0008,
}

_SPECIAL_VKS = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
}


def parse_hotkey(hotkey: str) -> tuple[int, int, str]:
    tokens = [t.strip().lower() for t in hotkey.split("+") if t.strip()]
    if not tokens:
        return (_MOD_FLAGS["alt"] | _MOD_FLAGS["shift"], 0x20, "Alt+Shift+Space")
    mods = 0
    key_token = ""
    for token in tokens:
        if token in _MOD_FLAGS:
            mods |= _MOD_FLAGS[token]
        else:
            key_token = token
    if key_token in _SPECIAL_VKS:
        vk = _SPECIAL_VKS[key_token]
    elif key_token.startswith("f") and key_token[1:].isdigit():
        num = int(key_token[1:])
        if not 1 <= num <= 24:
            raise ValueError(f"Unsupported function key: {key_token}")
        vk = 0x70 + (num - 1)
    elif len(key_token) == 1 and key_token.isalnum():
        vk = ord(key_token.upper())
    else:
        raise ValueError(f"Unsupported hotkey: {hotkey}")
    label = "+".join(t.capitalize() for t in tokens)
    return (mods, vk, label)


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def encode_ps_command(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def build_win_host_script(
    url: str,
    full_url: str,
    width: int = 420,
    side: str = "right",
    on_top: bool = True,
    hotkey: str = "alt+shift+space",
) -> str:
    mods, vk, hotkey_label = parse_hotkey(hotkey)
    dock_side = "left" if side == "left" else "right"
    top_literal = "$true" if on_top else "$false"
    clamped_w = max(300, int(width))

    return rf"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

Add-Type -ReferencedAssemblies System.Windows.Forms -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Windows.Forms;

public static class DocIntelWin32 {{
    public static readonly IntPtr HWND_TOPMOST = new IntPtr(-1);
    public static readonly IntPtr HWND_NOTOPMOST = new IntPtr(-2);
    public const uint SWP_SHOWWINDOW = 0x0040;
    public const int SW_HIDE = 0;
    public const int SW_RESTORE = 9;
    public const uint WM_CLOSE = 0x0010;
    public const int WM_HOTKEY = 0x0312;

    [DllImport("user32.dll")]
    public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);

    [DllImport("user32.dll")]
    public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern bool IsWindowVisible(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern bool IsWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern bool PostMessage(IntPtr hWnd, uint Msg, IntPtr wParam, IntPtr lParam);

    [DllImport("user32.dll")]
    public static extern bool RegisterHotKey(IntPtr hWnd, int id, uint fsModifiers, uint vk);

    [DllImport("user32.dll")]
    public static extern bool UnregisterHotKey(IntPtr hWnd, int id);
}}

public class HotkeyWindow : NativeWindow {{
    public event Action HotkeyPressed;
    protected override void WndProc(ref Message m) {{
        if (m.Msg == DocIntelWin32.WM_HOTKEY && HotkeyPressed != null) {{
            HotkeyPressed();
        }}
        base.WndProc(ref m);
    }}
}}
"@

$sidebarUrl = {_ps_quote(url)}
$fullUrl = {_ps_quote(full_url)}
$sidebarWidth = {clamped_w}
$dockSide = {_ps_quote(dock_side)}
$script:onTop = {top_literal}
$hotkeyMods = [uint32]{mods}
$hotkeyVk = [uint32]{vk}
$hotkeyLabel = {_ps_quote(hotkey_label)}
$hotkeyId = 4107

function Find-Browser {{
    $roots = @($env:ProgramFiles, ${{env:ProgramFiles(x86)}}, $env:LocalAppData)
    $relPaths = @(
        'Microsoft\Edge\Application\msedge.exe',
        'Google\Chrome\Application\chrome.exe'
    )
    foreach ($rel in $relPaths) {{
        foreach ($root in $roots) {{
            if (-not $root) {{ continue }}
            $candidate = Join-Path $root $rel
            if (Test-Path $candidate) {{ return $candidate }}
        }}
    }}
    foreach ($cmd in @('msedge.exe', 'chrome.exe')) {{
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found) {{ return $found.Source }}
    }}
    return $null
}}

function Get-DockRect {{
    $wa = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
    $w = [Math]::Min($sidebarWidth, $wa.Width)
    $h = $wa.Height
    $x = if ($dockSide -eq 'left') {{ $wa.Left }} else {{ $wa.Right - $w }}
    return @{{ X = $x; Y = $wa.Top; W = $w; H = $h }}
}}

$browser = Find-Browser
if (-not $browser) {{
    throw 'Neither Microsoft Edge nor Google Chrome was found.'
}}

$rect = Get-DockRect
$profileDir = Join-Path $env:LOCALAPPDATA 'SlimNotebookLM\sidebar-profile'
New-Item -ItemType Directory -Force -Path $profileDir | Out-Null

$existing = @(Get-Process -Name 'msedge', 'chrome' -ErrorAction SilentlyContinue | Where-Object {{ $_.MainWindowHandle -ne 0 }} | ForEach-Object {{ $_.MainWindowHandle }})
$args = @(
    "--app=$sidebarUrl",
    "--user-data-dir=$profileDir",
    "--no-first-run",
    "--no-default-browser-check",
    "--window-size=$($rect.W),$($rect.H)",
    "--window-position=$($rect.X),$($rect.Y)"
)
$proc = Start-Process -FilePath $browser -ArgumentList $args -PassThru

$script:hwnd = [IntPtr]::Zero
for ($i = 0; $i -lt 50; $i++) {{
    Start-Sleep -Milliseconds 150
    try {{
        if ($proc -and -not $proc.HasExited) {{
            $proc.Refresh()
            if ($proc.MainWindowHandle -ne 0) {{
                $script:hwnd = $proc.MainWindowHandle
                break
            }}
        }}
    }} catch {{}}
    $cand = Get-Process -Name 'msedge', 'chrome' -ErrorAction SilentlyContinue |
        Where-Object {{ $_.MainWindowHandle -ne 0 -and ($existing -notcontains $_.MainWindowHandle) -and ($_.MainWindowTitle -like '*SlimNotebookLM*' -or $_.MainWindowTitle -like '*127.0.0.1*' -or $_.MainWindowTitle -like '*localhost*') }} |
        Select-Object -First 1
    if ($cand) {{
        $script:hwnd = $cand.MainWindowHandle
        break
    }}
}}

function Apply-WindowLayout {{
    if ($script:hwnd -eq [IntPtr]::Zero -or -not [DocIntelWin32]::IsWindow($script:hwnd)) {{ return }}
    $r = Get-DockRect
    $z = if ($script:onTop) {{ [DocIntelWin32]::HWND_TOPMOST }} else {{ [DocIntelWin32]::HWND_NOTOPMOST }}
    [DocIntelWin32]::SetWindowPos($script:hwnd, $z, $r.X, $r.Y, $r.W, $r.H, [DocIntelWin32]::SWP_SHOWWINDOW) | Out-Null
}}

function Toggle-Sidebar {{
    if ($script:hwnd -eq [IntPtr]::Zero -or -not [DocIntelWin32]::IsWindow($script:hwnd)) {{ return }}
    if ([DocIntelWin32]::IsWindowVisible($script:hwnd)) {{
        [DocIntelWin32]::ShowWindow($script:hwnd, [DocIntelWin32]::SW_HIDE) | Out-Null
    }} else {{
        [DocIntelWin32]::ShowWindow($script:hwnd, [DocIntelWin32]::SW_RESTORE) | Out-Null
        Apply-WindowLayout
        [DocIntelWin32]::SetForegroundWindow($script:hwnd) | Out-Null
    }}
}}

Apply-WindowLayout

$hotkeyWin = New-Object HotkeyWindow
$hotkeyWin.CreateHandle((New-Object System.Windows.Forms.CreateParams))
$hotkeyRegistered = [DocIntelWin32]::RegisterHotKey($hotkeyWin.Handle, $hotkeyId, $hotkeyMods, $hotkeyVk)
$hotkeyWin.add_HotkeyPressed({{ Toggle-Sidebar }})

$menu = New-Object System.Windows.Forms.ContextMenuStrip
$toggleItem = $menu.Items.Add("Show / Hide ($hotkeyLabel)")
$topItem = New-Object System.Windows.Forms.ToolStripMenuItem 'Always on Top'
$topItem.CheckOnClick = $true
$topItem.Checked = $script:onTop
$menu.Items.Add($topItem) | Out-Null
$snapItem = $menu.Items.Add('Snap to Edge')
$fullItem = $menu.Items.Add('Open Full Web UI')
$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator)) | Out-Null
$exitItem = $menu.Items.Add('Exit')

$tray = New-Object System.Windows.Forms.NotifyIcon
$tray.Icon = [System.Drawing.SystemIcons]::Application
$tray.Text = 'SlimNotebookLM Sidebar'
$tray.ContextMenuStrip = $menu
$tray.Visible = $true

$appContext = New-Object System.Windows.Forms.ApplicationContext

$toggleItem.add_Click({{ Toggle-Sidebar }})
$topItem.add_Click({{
    $script:onTop = $topItem.Checked
    Apply-WindowLayout
}})
$snapItem.add_Click({{ Apply-WindowLayout }})
$fullItem.add_Click({{ Start-Process $fullUrl }})
$tray.add_DoubleClick({{ Toggle-Sidebar }})

$watcher = New-Object System.Windows.Forms.Timer
$watcher.Interval = 1500
$watcher.add_Tick({{
    if ($script:hwnd -ne [IntPtr]::Zero -and -not [DocIntelWin32]::IsWindow($script:hwnd)) {{
        $appContext.ExitThread()
    }}
}})

$exitItem.add_Click({{
    if ($script:hwnd -ne [IntPtr]::Zero -and [DocIntelWin32]::IsWindow($script:hwnd)) {{
        try {{
            [DocIntelWin32]::PostMessage($script:hwnd, [DocIntelWin32]::WM_CLOSE, [IntPtr]::Zero, [IntPtr]::Zero) | Out-Null
        }} catch {{}}
    }}
    try {{
        if ($proc -and -not $proc.HasExited) {{ $proc.CloseMainWindow() | Out-Null }}
    }} catch {{}}
    $appContext.ExitThread()
}})

$watcher.Start()
try {{
    [System.Windows.Forms.Application]::Run($appContext)
}} finally {{
    $watcher.Stop()
    if ($hotkeyRegistered) {{
        [DocIntelWin32]::UnregisterHotKey($hotkeyWin.Handle, $hotkeyId) | Out-Null
    }}
    $hotkeyWin.DestroyHandle()
    $tray.Visible = $false
    $tray.Dispose()
}}
"""


def launch_windows_sidebar(
    url: str,
    full_url: str,
    width: int = 420,
    side: str = "right",
    on_top: bool = True,
    hotkey: str = "alt+shift+space",
) -> int:
    ps = shutil.which("powershell.exe") or shutil.which("powershell")
    if not ps:
        raise RuntimeError("powershell.exe not found; cannot launch Windows floating sidebar")
    script = build_win_host_script(
        url=url,
        full_url=full_url,
        width=width,
        side=side,
        on_top=on_top,
        hotkey=hotkey,
    )
    encoded = encode_ps_command(script)
    completed = subprocess.run([ps, "-NoProfile", "-STA", "-EncodedCommand", encoded], check=False)
    return completed.returncode
