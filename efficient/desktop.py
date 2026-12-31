"""Local controls. No global hooks, synthetic input or clipboard access."""
import ctypes
from ctypes import wintypes
import json
import subprocess
import threading


class Panel:
    def __init__(self):
        self.state = "ready"
        self.activity = "Windows MCP"
        self.counts = ""
        self.close_event = threading.Event()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self.show, daemon=True)

    def start(self):
        self.thread.start()
        if not self.ready.wait(8) or self.state == "stop":
            self.close()
            raise RuntimeError("Panel failed to start")

    def close(self):
        self.close_event.set()
        self.thread.join(3)

    def pause(self):
        if self.state != "stop":
            self.state = "ready" if self.state == "pause" else "pause"

    def stop(self):
        self.state = "stop"

    def check(self, action):
        if self.state != "ready":
            raise RuntimeError("Panel: " + self.state + ". Inspect state before retry.")
        self.activity = action

    def show(self):
        try:
            import tkinter as tk
            root = tk.Tk()
            root.title("Windows MCP")
            root.geometry("340x146-24+64")
            root.resizable(False, False)
            root.attributes("-topmost", True)
            root.configure(bg="#142136")
            def label(size, color):
                widget = tk.Label(root, font=("Segoe UI", size), bg="#142136", fg=color)
                widget.pack(anchor="w", padx=14, pady=2)
                return widget
            status = label(10, "#70e4bb")
            activity = label(12, "white")
            metrics = label(9, "#c4d5ec")
            bar = tk.Frame(root, bg="#142136")
            bar.pack(fill="x", padx=14, pady=6)
            pause = tk.Button(bar, command=self.pause, width=13)
            pause.pack(side="left")
            tk.Button(bar, text="Detener", command=self.stop, bg="#ffb3a7",
                      width=13).pack(side="right")
            root.protocol("WM_DELETE_WINDOW", self.stop)
            self.ready.set()
            while not self.close_event.is_set() and self.state != "stop":
                status.configure(text="MCP   /   " + ("Pausado" if self.state == "pause" else "Activo"))
                pause.configure(text="Reanudar" if self.state == "pause" else "Pausar")
                activity.configure(text=self.activity[:35])
                metrics.configure(text=self.counts)
                root.update()
                self.close_event.wait(.08)
            root.destroy()
        finally:
            self.stop()
            self.ready.set()


# User data travels only through stdin. Resolve the element afresh each time.
UIA = r"""
$ErrorActionPreference='Stop'
[Console]::InputEncoding=[Text.Encoding]::UTF8
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$r = [Console]::ReadLine() | ConvertFrom-Json
$root = [Windows.Automation.AutomationElement]::FromHandle([IntPtr]([long]$r.hwnd))
if ($root.Current.ProcessId -ne $r.pid -or [Diagnostics.Process]::GetProcessById($r.pid).MainWindowTitle -cne $r.title -or [Diagnostics.Process]::GetProcessById($r.pid).MainWindowHandle.ToInt64() -ne $r.hwnd) {throw 'target'}
$prop = [Windows.Automation.AutomationElement]::AutomationIdProperty
if ($r.name) {$prop = [Windows.Automation.AutomationElement]::NameProperty}
$key = if ($r.name) {$r.name} else {$r.id}
$cond = [Windows.Automation.PropertyCondition]::new($prop,[string]$key)
$hits = $root.FindAll([Windows.Automation.TreeScope]::Descendants,$cond)
if ($hits.Count -ne 1) {throw 'ambiguous'}
$el = $hits[0]
if ($el.Current.IsPassword -or !$el.Current.IsEnabled -or $el.Current.ProcessId -ne $r.pid) {throw 'blocked'}
$pattern = $el.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern)
$before = $pattern.Current.Value
if ($r.op -eq 'set') {
    if ($pattern.Current.IsReadOnly -or $before -cne $r.expected) {throw 'guard'}
    $pattern.SetValue([string]$r.value)
    if ($pattern.Current.Value -cne $r.value) {throw 'verify'}
    @{verified=$true} | ConvertTo-Json -Compress
} else {
    @{value=$before} | ConvertTo-Json -Compress
}
"""


def position():
    api = ctypes.WinDLL("user32")
    api.GetForegroundWindow.restype = wintypes.HWND
    point = wintypes.POINT()
    if not api.GetCursorPos(ctypes.byref(point)):
        raise RuntimeError("No interactive desktop")
    return api.GetForegroundWindow(), (point.x, point.y)


def native_edit(args):
    """Exact child ID only. Never post keys or click."""
    api = ctypes.WinDLL("user32")
    H = wintypes.HWND
    parent = H(args["hwnd"])
    pid = wintypes.DWORD()
    buf = ctypes.create_unicode_buffer(8193)
    api.GetWindowThreadProcessId(parent, ctypes.byref(pid))
    api.GetWindowTextW(parent, buf, len(buf))
    if pid.value != args["pid"] or buf.value != args["title"]:
        raise ValueError("Window mismatch")
    api.GetDlgItem.restype = H
    target = H(api.GetDlgItem(parent, int(args["id"])))
    api.GetWindowThreadProcessId(target, ctypes.byref(pid))
    api.GetClassNameW(target, buf, len(buf))
    style = api.GetWindowLongW(target, -16)
    if (not target or pid.value != args["pid"] or buf.value.lower() != "edit"
            or style & 0x20 or not api.IsWindowEnabled(target)):
        raise ValueError("Not an enabled, non-password Edit")
    def message(code, size=0, data=None):
        result = ctypes.c_size_t()
        if not api.SendMessageTimeoutW(target, code, size, data, 2, 1200, ctypes.byref(result)):
            raise RuntimeError("Edit timeout or failure. Verify before retry.")
        return result.value
    def read():
        if message(0x000E) >= len(buf)-1 or message(0x000D, len(buf), buf) >= len(buf)-1:
            raise ValueError("Field too large")
        return buf.value
    if message(0x00D2):
        raise ValueError("Masked edit")
    old = read()
    if args["op"] == "read":
        return {"value": old}
    if style & 0x800 or old != args["expected"]:
        raise ValueError("Read only or unexpected value")
    if not message(0x000C, 0, ctypes.c_wchar_p(args["value"])) or read() != args["value"]:
        raise RuntimeError("Unverified edit")
    return {"verified": True}


def background(args, actions=False, panel=None):
    if args.get("op") not in ("read", "set"):
        raise ValueError("Unsupported operation")
    if args.get("engine") == "edit" and not str(args.get("id", "")).isdecimal():
        raise ValueError("Edit requires a numeric child id")
    if bool(args.get("id")) == bool(args.get("name")):
        raise ValueError("Specify a unique id or name")
    if args["op"] == "set" and (not actions or not {"expected", "value"} <= args.keys()):
        raise ValueError("Set requires --actions, expected and value")
    if panel:
        panel.check(args.get("engine","uia").upper() + " / " + args["op"])
    before = position()
    if not before[0] or before[0] == args["hwnd"]:
        raise ValueError("Target is in foreground")
    if args.get("engine") == "edit":
        data = native_edit(args)
    else:
        data = automation(args)
    after = position()
    data.update(focus_same=before[0] == after[0], cursor_same=before[1] == after[1])
    return data


def automation(args):
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", UIA],
            input=json.dumps(args)+"\n", encoding="utf-8", capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)
        if result.returncode:
            raise RuntimeError("UIA target, pattern or verification failed. Inspect before retry.")
        data = json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        raise RuntimeError("UIA timeout. Inspect before retry.") from None
    return data

