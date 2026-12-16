"""Every direct Windows API call the app makes. None of them opens Dota's process."""
import ctypes
import threading
import time
from ctypes import wintypes as w

from . import shortcuts

FONT = "Segoe UI"
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", w.WORD), ("wScan", w.WORD), ("dwFlags", w.DWORD), ("time", w.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class MOUSEINPUT(ctypes.Structure):  # unused, but it sets the size Windows expects
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("mouseData", w.DWORD), ("dwFlags", w.DWORD), ("time", w.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _Union(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", w.DWORD), ("u", _Union)]


def _declare(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = result, args


_declare(user32, "GetForegroundWindow", w.HWND)
_declare(user32, "SetForegroundWindow", w.BOOL, w.HWND)
_declare(user32, "GetWindowTextW", ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int)
_declare(user32, "GetClassNameW", ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int)
_declare(user32, "GetAncestor", w.HWND, w.HWND, w.UINT)
_declare(user32, "GetWindowLongPtrW", ctypes.c_ssize_t, w.HWND, ctypes.c_int)
_declare(user32, "SetWindowLongPtrW", ctypes.c_ssize_t, w.HWND, ctypes.c_int, ctypes.c_ssize_t)
_declare(user32, "SetWindowPos", w.BOOL, w.HWND, w.HWND, *[ctypes.c_int] * 4, w.UINT)
_declare(user32, "RegisterHotKey", w.BOOL, w.HWND, ctypes.c_int, w.UINT, w.UINT)
_declare(user32, "UnregisterHotKey", w.BOOL, w.HWND, ctypes.c_int)
_declare(user32, "PeekMessageW", w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
_declare(user32, "GetAsyncKeyState", ctypes.c_short, ctypes.c_int)
_declare(user32, "MapVirtualKeyW", w.UINT, w.UINT, w.UINT)
_declare(user32, "SendInput", w.UINT, w.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
_declare(user32, "OpenClipboard", w.BOOL, w.HWND)
_declare(user32, "EmptyClipboard", w.BOOL)
_declare(user32, "CloseClipboard", w.BOOL)
_declare(user32, "SetClipboardData", w.HANDLE, w.UINT, w.HANDLE)
_declare(kernel32, "GlobalAlloc", w.HGLOBAL, w.UINT, ctypes.c_size_t)
_declare(kernel32, "GlobalLock", w.LPVOID, w.HGLOBAL)
_declare(kernel32, "GlobalUnlock", w.BOOL, w.HGLOBAL)
_declare(kernel32, "GlobalFree", w.HGLOBAL, w.HGLOBAL)

VK_SHIFT, VK_CONTROL, VK_MENU, VK_RETURN, VK_V = 0x10, 0x11, 0x12, 0x0D, 0x56


def dpi_aware():
    """Real pixels, so the overlay lands where it should on scaled screens."""
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
    except (OSError, AttributeError):
        user32.SetProcessDPIAware()


def foreground() -> int | None:
    return user32.GetForegroundWindow()


def activate(hwnd: int | None):
    if hwnd:
        user32.SetForegroundWindow(hwnd)


def dota_focused() -> bool:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    title, cls = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(64)
    user32.GetWindowTextW(hwnd, title, 64)
    user32.GetClassNameW(hwnd, cls, 64)
    return title.value == "Dota 2" and cls.value.startswith("SDL")


def game_area(window) -> tuple[int, int, int, int]:
    """(left, top, width, height) of what Dota covers: the main screen."""
    return 0, 0, window.winfo_screenwidth(), window.winfo_screenheight()


def make_overlay(window, transparent: str):
    """Transparent, always on top, invisible to the mouse, never focused, not in the task bar."""
    window.attributes("-topmost", True, "-transparentcolor", transparent)
    window.update_idletasks()
    hwnd = user32.GetAncestor(window.winfo_id(), 2)  # GA_ROOT
    style = user32.GetWindowLongPtrW(hwnd, -20)  # GWL_EXSTYLE
    # LAYERED | TRANSPARENT | TOOLWINDOW | NOACTIVATE
    user32.SetWindowLongPtrW(hwnd, -20, style | 0x80000 | 0x20 | 0x80 | 0x08000000)


def show_overlay(window):
    """Also back above a game that went topmost. SWP_NOSIZE | NOMOVE | NOACTIVATE."""
    window.deiconify()
    user32.SetWindowPos(user32.GetAncestor(window.winfo_id(), 2), -1, 0, 0, 0, 0, 0x13)


def hide_overlay(window):
    window.withdraw()


def no_frame(window):
    window.overrideredirect(True)


def take_focus(window):
    user32.SetForegroundWindow(user32.GetAncestor(window.winfo_id(), 2))


def copy(text: str) -> bool:
    data = text.encode("utf-16-le") + b"\0\0"
    for _ in range(10):  # another program may hold it for a moment
        if user32.OpenClipboard(None):
            break
        time.sleep(0.03)
    else:
        return False
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(0x2, len(data))  # GMEM_MOVEABLE
        if not handle:
            return False
        ctypes.memmove(kernel32.GlobalLock(handle), data, len(data))
        kernel32.GlobalUnlock(handle)
        if user32.SetClipboardData(13, handle):  # CF_UNICODETEXT; Windows owns the memory now
            return True
        kernel32.GlobalFree(handle)
        return False
    finally:
        user32.CloseClipboard()


def pressed(event) -> tuple[list[str], str | None]:
    """(modifiers, key) of a Tk key event, whose keycode is the Windows key code."""
    mods = [name for name, bit in (("Ctrl", 0x4), ("Alt", 0x20000), ("Shift", 0x1)) if event.state & bit]
    return mods, shortcuts.BY_CODE.get(event.keycode) or shortcuts.key_name(event.keysym)


def may_press_keys() -> bool:
    return True


def _press(*keys: int) -> bool:
    """Keys down in order, then up in reverse."""
    events = [(k, 0) for k in keys] + [(k, 2) for k in reversed(keys)]  # 2 = KEYEVENTF_KEYUP
    inputs = (INPUT * len(events))()
    for item, (key, flags) in zip(inputs, events):
        item.type = 1
        item.u.ki = KEYBDINPUT(key, user32.MapVirtualKeyW(key, 0), flags, 0, 0)
    return user32.SendInput(len(events), inputs, ctypes.sizeof(INPUT)) == len(events)


def press_keys(channel: str) -> bool:
    """Open Dota's chat, paste, Enter. Re-checks the focus before each step."""
    deadline = time.monotonic() + 1.5
    while not dota_focused() or any(user32.GetAsyncKeyState(k) < 0 for k in
                                    (VK_SHIFT, VK_CONTROL, VK_MENU, VK_RETURN)):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.03)
    for keys in ((VK_SHIFT, VK_RETURN) if channel == "all" else (VK_RETURN,), (VK_CONTROL, VK_V), (VK_RETURN,)):
        if not dota_focused() or not _press(*keys):
            return False
        time.sleep(0.15)
    return True


class Hotkeys(threading.Thread):
    """The shortcuts in the settings, held only while Dota is in front so other programs keep those keys."""

    def __init__(self, _root, enabled, chosen, on_press):
        """chosen() gives {action: "Ctrl+Shift+H"}; on_press(action) runs on this thread."""
        super().__init__(daemon=True)
        self.enabled, self.chosen, self.on_press = enabled, chosen, on_press
        self.failed: list[str] = []  # shortcuts another program holds

    def run(self):
        held, message = {}, w.MSG()  # id -> (action, (modifiers, key))
        while True:
            want = {}
            if self.enabled() and dota_focused():
                for number, (action, text) in enumerate(sorted(self.chosen().items()), 1):
                    keys = shortcuts.parse(text)
                    if keys:
                        want[number] = (action, keys)
            if want != held:
                for number in held:
                    user32.UnregisterHotKey(None, number)
                failed = []
                for number, (action, (modifiers, key)) in want.items():
                    if not user32.RegisterHotKey(None, number, modifiers, key):
                        failed.append(self.chosen()[action])
                if want:
                    self.failed = failed
                held = want
            while user32.PeekMessageW(ctypes.byref(message), None, 0x0312, 0x0312, 1):  # WM_HOTKEY
                if message.wParam in held:
                    self.on_press(held[message.wParam][0])
            time.sleep(0.05)


# ---- for the model run on this PC

class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", w.DWORD), ("dwMemoryLoad", w.DWORD), ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in ("ReadOperationCount", "WriteOperationCount",
                                                        "OtherOperationCount", "ReadTransferCount",
                                                        "WriteTransferCount", "OtherTransferCount")]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


_declare(kernel32, "GlobalMemoryStatusEx", w.BOOL, ctypes.POINTER(MEMORYSTATUSEX))
_declare(kernel32, "CreateJobObjectW", w.HANDLE, w.LPVOID, w.LPCWSTR)
_declare(kernel32, "SetInformationJobObject", w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD)
_declare(kernel32, "AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, JobObjectExtendedLimitInformation = 0x2000, 9
_job = None


def total_ram_mb() -> int:
    status = MEMORYSTATUSEX(dwLength=ctypes.sizeof(MEMORYSTATUSEX))
    return status.ullTotalPhys // (1 << 20) if kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else 0


def end_with_us(process_handle: int) -> bool:
    """Put a child process in a job that Windows closes, killing the child, when this process ends in any way."""
    global _job
    if _job is None:
        job = kernel32.CreateJobObjectW(None, None)
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not job or not kernel32.SetInformationJobObject(job, JobObjectExtendedLimitInformation,
                                                           ctypes.byref(info), ctypes.sizeof(info)):
            return False
        _job = job  # held until the process ends
    return bool(kernel32.AssignProcessToJobObject(_job, process_handle))
