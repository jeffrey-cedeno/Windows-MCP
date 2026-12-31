import subprocess
from desktop import Panel, background, position
import time

FORM = """
Add-Type -AssemblyName PresentationFramework
$f = [Windows.Window]::new()
$f.Title = 'MCP Test'
$f.Width = 300
$f.Height = 100
$f.ShowActivated = $false
$box = [Windows.Controls.TextBox]::new()
$box.Name = 'probe'
$box.Text = 'original'
$f.Content = $box
$f.Show()
[Console]::WriteLine([Windows.Interop.WindowInteropHelper]::new($f).Handle.ToInt64())
$timer = [Windows.Threading.DispatcherTimer]::new()
$timer.Interval = [timespan]::FromSeconds(30)
$timer.add_Tick({$f.Close()})
$timer.Start()
$f.add_Closed({$f.Dispatcher.InvokeShutdown()})
[Windows.Threading.Dispatcher]::Run()
"""

def main():
    proc = subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", FORM],
        creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.PIPE, text=True)
    panel = Panel()
    try:
        hwnd = int(proc.stdout.readline())
        panel.start()
        panel.pause()
        try:
            panel.check("blocked")
        except RuntimeError:
            print("pause OK")
        else:
            raise AssertionError("Pause failed")
        panel.pause()
        panel.check("Prueba local")
        time.sleep(.6)
        args = dict(hwnd=hwnd, pid=proc.pid, title="MCP Test", id="probe")
        start = position()
        assert start[0] and start[0] != hwnd
        result = background(dict(args, op="set", expected="original", value="MCP 123"), True, panel)
        print("set", result)
        assert result["verified"]
        read = background(dict(args, op="read"), False, panel)
        print("read", read)
        assert read["value"] == "MCP 123"
        print("focus and cursor unchanged", start == position())
        panel.stop()
        try:
            panel.check("blocked")
        except RuntimeError:
            print("stop OK")
        else:
            raise AssertionError("Stop failed")
    finally:
        if panel.thread.ident is not None:
            panel.close()
        proc.terminate()
        proc.wait()


if __name__ == "__main__":
    main()

