"""Interactive Windows smoke test using only a disposable edit control."""
from desktop import Panel, background, position
import ctypes
from ctypes import wintypes as w
import os
import threading
import time


def target(ready, handles):
    api = ctypes.WinDLL("user32")
    make = api.CreateWindowExW
    make.restype = w.HWND
    make.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int,
                     ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU,
                     w.HINSTANCE, w.LPVOID]
    window = make(0x08000000, "STATIC", "MCP Test", 0x00c00000, 20, 80,
                  290, 100, None, None, None, None)
    edit = make(0, "EDIT", "original", 0x50800080, 10, 10, 250, 28, window, 101, None, None)
    if not window or not edit:
        raise RuntimeError("Cannot create test window")
    api.ShowWindow(w.HWND(window), 4)
    handles.append(window)
    ready.set()
    msg = w.MSG()
    while api.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        api.TranslateMessage(ctypes.byref(msg))
        api.DispatchMessageW(ctypes.byref(msg))


def main():
    ready, handles = threading.Event(), []
    panel = Panel()
    panel.start()
    try:
        panel.pause()
        try:
            panel.check("blocked")
        except RuntimeError:
            print("pause OK")
        else:
            raise AssertionError("Pause failed")
        panel.pause()
        panel.check("Prueba local")
        panel.counts = "Windows / Edit"
        threading.Thread(target=target, args=(ready, handles), daemon=True).start()
        assert ready.wait(4)
        time.sleep(.5)
        args = dict(hwnd=handles[0], pid=os.getpid(), title="MCP Test", id="101", engine="edit")
        start = position()
        assert start[0] and start[0] != handles[0]
        result = background(dict(args, op="set", expected="original", value="MCP 123"), True, panel)
        print("set", result)
        assert result["verified"]
        read = background(dict(args, op="read"), False, panel)
        print("read", read)
        assert read["value"] == "MCP 123"
        print("focus and cursor unchanged", start == position())
        try:
            background(dict(args, op="set", expected="original", value="wrong"), True, panel)
        except ValueError:
            print("guard OK")
        else:
            raise AssertionError("Expected stale value rejection")
        panel.stop()
        try:
            panel.check("blocked")
        except RuntimeError:
            print("stop OK")
        else:
            raise AssertionError("Stop failed")
    finally:
        panel.close()
        if handles:
            ctypes.WinDLL("user32").PostMessageW(w.HWND(handles[0]), 16, 0, 0)


if __name__ == "__main__":
    main()

