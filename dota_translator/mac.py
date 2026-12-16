"""Every direct macOS call the app makes, the counterpart of win32.py. None of them opens Dota's process."""
import ctypes
import os
import subprocess
import time
from contextlib import contextmanager
from ctypes import POINTER, byref, c_bool, c_double, c_int32, c_long, c_uint16, c_uint32, c_uint64, c_void_p

from . import shortcuts

FONT = "Helvetica Neue"
DOTA = "com.valvesoftware.dota2"

objc = ctypes.CDLL("/usr/lib/libobjc.dylib")
services = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
foundation = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")


class CGRect(ctypes.Structure):
    _fields_ = [("x", c_double), ("y", c_double), ("width", c_double), ("height", c_double)]


class EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", c_uint32), ("id", c_uint32)]


class EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", c_uint32), ("eventKind", c_uint32)]


EventHandler = ctypes.CFUNCTYPE(c_int32, c_void_p, c_void_p, c_void_p)


def _declare(library, name, result, *args):
    fn = getattr(library, name)
    fn.restype, fn.argtypes = result, args


_declare(objc, "objc_getClass", c_void_p, ctypes.c_char_p)
_declare(objc, "sel_registerName", c_void_p, ctypes.c_char_p)
_declare(objc, "objc_autoreleasePoolPush", c_void_p)
_declare(objc, "objc_autoreleasePoolPop", None, c_void_p)
_declare(foundation, "CFRelease", None, c_void_p)
_declare(services, "CGWindowListCopyWindowInfo", c_void_p, c_uint32, c_uint32)
_declare(services, "CGRectMakeWithDictionaryRepresentation", c_bool, c_void_p, POINTER(CGRect))
_declare(services, "CGPreflightPostEventAccess", c_bool)
_declare(services, "CGRequestPostEventAccess", c_bool)
_declare(services, "CGEventSourceKeyState", c_bool, c_int32, c_uint16)
_declare(services, "CGEventCreateKeyboardEvent", c_void_p, c_void_p, c_uint16, c_bool)
_declare(services, "CGEventSetFlags", None, c_void_p, c_uint64)
_declare(services, "CGEventPost", None, c_uint32, c_void_p)
_declare(carbon, "GetApplicationEventTarget", c_void_p)
_declare(carbon, "InstallEventHandler", c_int32, c_void_p, EventHandler, c_long, POINTER(EventTypeSpec), c_void_p,
         c_void_p)
_declare(carbon, "GetEventParameter", c_int32, c_void_p, c_uint32, c_uint32, c_void_p, c_long, c_void_p, c_void_p)
_declare(carbon, "RegisterEventHotKey", c_int32, c_uint32, c_uint32, EventHotKeyID, c_void_p, c_uint32,
         POINTER(c_void_p))
_declare(carbon, "UnregisterEventHotKey", c_int32, c_void_p)


def _send(target, selector: str, *args, types=(), result=c_void_p):
    """[target selector:args]. A message to nil gives nil, as in Objective-C."""
    message = ctypes.CFUNCTYPE(result, c_void_p, c_void_p, *types)(("objc_msgSend", objc))
    return message(target, objc.sel_registerName(selector.encode()), *args)


def _class(name: str):
    return objc.objc_getClass(name.encode())


def _text(string) -> str:
    raw = _send(string, "UTF8String", result=ctypes.c_char_p) if string else None
    return raw.decode() if raw else ""


def _string(text: str):
    return _send(_class("NSString"), "stringWithUTF8String:", text.encode(), types=(ctypes.c_char_p,))


@contextmanager
def _pool():
    """Frees what the calls inside return. Needed on our own threads, where nobody else does."""
    pool = objc.objc_autoreleasePoolPush()
    try:
        yield
    finally:
        objc.objc_autoreleasePoolPop(pool)


# ---- windows

def dpi_aware():
    """Nothing to do: Tk works in points here, and macOS scales them."""


def set_up(root, reopen, quit):
    """No Dock icon: only such an app may draw over another one's full screen. It also has no menu to quit from, so
    opening it again from Finder brings back the settings."""
    _send(_send(_class("NSApplication"), "sharedApplication"), "setActivationPolicy:", 1, types=(c_long,),
          result=c_bool)  # NSApplicationActivationPolicyAccessory
    root.createcommand("::tk::mac::ReopenApplication", reopen)
    root.createcommand("::tk::mac::Quit", quit)


def _front_app():
    return _send(_send(_class("NSWorkspace"), "sharedWorkspace"), "frontmostApplication")


def foreground() -> int | None:
    with _pool():
        return _send(_front_app(), "processIdentifier", result=c_int32) or None


def activate(pid: int | None):
    if pid and pid != os.getpid():
        with _pool():
            app = _send(_class("NSRunningApplication"), "runningApplicationWithProcessIdentifier:", pid,
                        types=(c_int32,))
            _send(app, "activateWithOptions:", 2, types=(c_uint64,), result=c_bool)  # IgnoringOtherApps


def dota_focused() -> bool:
    with _pool():
        return _text(_send(_front_app(), "bundleIdentifier")) == DOTA


def game_area(window) -> tuple[int, int, int, int]:
    """(left, top, width, height) of Dota's window, else of the main screen. It may be on another screen, below the
    camera notch, or have the shape of its resolution instead of the screen's."""
    with _pool():
        apps = _send(_class("NSRunningApplication"), "runningApplicationsWithBundleIdentifier:", _string(DOTA),
                     types=(c_void_p,))
        pid = _send(_send(apps, "firstObject"), "processIdentifier", result=c_int32)
        best = CGRect()
        if pid:
            windows = services.CGWindowListCopyWindowInfo(1, 0)  # OnScreenOnly; places need no permission
            for i in range(_send(windows, "count", result=c_uint64)):
                info = _send(windows, "objectAtIndex:", i, types=(c_uint64,))

                def field(name):
                    return _send(info, "objectForKey:", _string(name), types=(c_void_p,))
                rect = CGRect()
                if (_send(field("kCGWindowOwnerPID"), "intValue", result=c_int32) == pid and
                        services.CGRectMakeWithDictionaryRepresentation(field("kCGWindowBounds"), byref(rect)) and
                        rect.width * rect.height > best.width * best.height):
                    best = rect
            if windows:
                foundation.CFRelease(windows)
    if best.width >= 640 and best.height >= 360:  # smaller is a launcher or a splash screen
        return round(best.x), round(best.y), round(best.width), round(best.height)
    return 0, 0, window.winfo_screenwidth(), window.winfo_screenheight()


def _ns_window(window):
    """Tk does not give out the NSWindow, so it is found by its title. For our borderless windows: nobody sees it."""
    title = f"dota-translator{window}"
    window.title(title)
    windows = _send(_send(_class("NSApplication"), "sharedApplication"), "windows")
    for i in range(_send(windows, "count", result=c_uint64)):
        found = _send(windows, "objectAtIndex:", i, types=(c_uint64,))
        if _text(_send(found, "title")) == title:
            return found
    return None


def make_overlay(window, _transparent: str):
    window.attributes("-topmost", True, "-transparent", True)
    window.configure(bg="systemTransparent")
    for child in window.winfo_children():
        child.configure(bg="systemTransparent")
    # Tk takes the focus whenever it shows a window, so it does that only now. After this the window stays shown as far
    # as Tk knows, and the functions below bring it in and out behind its back.
    front = foreground()
    window.update_idletasks()  # not update(): while macOS starts the app, its events may never run dry
    hide_overlay(window)
    activate(front)


def show_overlay(window, clicks: bool = False):
    """Above a full-screen game and on its space, without taking the focus. The mouse goes through, unless clicks."""
    window.update_idletasks()
    with _pool():
        found = _ns_window(window)
        _send(found, "setIgnoresMouseEvents:", not clicks, types=(c_bool,), result=None)
        _send(found, "setLevel:", 1000, types=(c_long,), result=None)  # NSScreenSaverWindowLevel
        # CanJoinAllSpaces | Stationary | IgnoresCycle | FullScreenAuxiliary
        _send(found, "setCollectionBehavior:", 0x1 | 0x10 | 0x40 | 0x100, types=(c_uint64,), result=None)
        _send(found, "orderFrontRegardless", result=None)


def hide_overlay(window):
    with _pool():
        _send(_ns_window(window), "orderOut:", None, types=(c_void_p,), result=None)


def no_frame(window):
    """Tk's usual overrideredirect() would bar the window from the keyboard. Call it before the window is shown."""
    window.tk.call("::tk::unsupported::MacWindowStyle", "style", window, "plain", "none")


def take_focus(window):
    show_overlay(window, clicks=True)
    with _pool():
        _send(_send(_class("NSApplication"), "sharedApplication"), "activateIgnoringOtherApps:", True, types=(c_bool,),
              result=None)
        _send(_ns_window(window), "makeKeyAndOrderFront:", None, types=(c_void_p,), result=None)


# ---- clipboard and keys

def copy(text: str) -> bool:
    try:
        # An app started from Finder has no locale, and without one pbcopy spoils Cyrillic
        subprocess.run(["/usr/bin/pbcopy"], input=text.encode(), timeout=3, check=True,
                       env={**os.environ, "LC_ALL": "en_US.UTF-8"})
        return True
    except (subprocess.SubprocessError, OSError):
        return False


# Where the keys are on the keyboard (kVK_...), not what they type.
# ponytail: the US layout's names, so on AZERTY the shortcut box calls the A key Q. UCKeyTranslate would name it right.
CODES = dict(zip("ASDFHGZXCV", range(10))) | dict(zip("BQWERYT", range(11, 18))) | {
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29, "O": 31, "U": 32,
    "I": 34, "P": 35, "L": 37, "J": 38, "K": 40, "N": 45, "M": 46, "Enter": 36, "Tab": 48, "Space": 49,
    "Backspace": 51, "Insert": 114, "Home": 115, "PgUp": 116, "Delete": 117, "End": 119, "PgDn": 121, "Left": 123,
    "Right": 124, "Down": 125, "Up": 126, "F1": 122, "F2": 120, "F3": 99, "F4": 118, "F5": 96, "F6": 97, "F7": 98,
    "F8": 100, "F9": 101, "F10": 109, "F11": 103, "F12": 111, "F13": 105, "F14": 107, "F15": 113, "F16": 106,
    "F17": 64, "F18": 79, "F19": 80, "F20": 90}
BY_CODE = {code: name for name, code in CODES.items()}
CARBON_MODIFIERS = {"Cmd": 0x100, "Win": 0x100, "Shift": 0x200, "Alt": 0x800, "Ctrl": 0x1000}
SHIFT, CONTROL = 0x20000, 0x40000  # kCGEventFlagMask...


def pressed(event) -> tuple[list[str], str | None]:
    """(modifiers, key) of a Tk key event. Tk puts the key's place in the top byte of the keycode."""
    mods = [name for name, bit in (("Ctrl", 0x4), ("Alt", 0x10), ("Shift", 0x1), ("Cmd", 0x8)) if event.state & bit]
    if event.keysym.partition("_")[0] in ("Control", "Shift", "Alt", "Option", "Meta", "Super", "Caps"):
        return mods, None
    return mods, BY_CODE.get(event.keycode >> 24 & 0xFF) or shortcuts.key_name(event.keysym)


def may_press_keys() -> bool:
    """macOS allows it only with the user's consent. Asks for it the first time."""
    return services.CGPreflightPostEventAccess() or services.CGRequestPostEventAccess()


def _press(key: str, flags: int = 0):
    for down in (True, False):
        event = services.CGEventCreateKeyboardEvent(None, CODES[key], down)
        services.CGEventSetFlags(event, flags)
        services.CGEventPost(0, event)  # kCGHIDEventTap
        foundation.CFRelease(event)
        time.sleep(0.02)


def press_keys(channel: str) -> bool:
    """Open Dota's chat, paste, Enter. Re-checks the focus before each step."""
    deadline = time.monotonic() + 1.5
    # Return, and both Command, Shift, Option and Control keys: still down from the reply box
    while not dota_focused() or any(services.CGEventSourceKeyState(1, k) for k in (36, 54, 55, 56, 58, 59, 60, 61, 62)):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.03)
    for key, flags in (("Enter", SHIFT if channel == "all" else 0), ("V", CONTROL), ("Enter", 0)):
        if not dota_focused():
            return False
        _press(key, flags)
        time.sleep(0.15)
    return True


def _code(text: str) -> int:
    return int.from_bytes(text.encode(), "big")


class Hotkeys:
    """The shortcuts in the settings, held only while Dota is in front so other programs keep those keys.
    Carbon's are the only ones that need no permission. They belong to the main thread, so Tk's timer runs this."""

    def __init__(self, root, enabled, chosen, on_press):
        """chosen() gives {action: "Ctrl+Shift+H"}."""
        self.root, self.enabled, self.chosen, self.on_press = root, enabled, chosen, on_press
        self.failed: list[str] = []  # shortcuts another program holds
        self._held, self._refs = {}, []  # id -> (action, keys)
        self._handler = EventHandler(self._pressed)  # kept: Carbon calls it as long as the app runs

    def start(self):
        pressed_event = EventTypeSpec(_code("keyb"), 5)  # kEventHotKeyPressed
        carbon.InstallEventHandler(carbon.GetApplicationEventTarget(), self._handler, 1, byref(pressed_event), None,
                                   None)
        self._watch()

    def _pressed(self, _call, event, _data) -> int:
        key = EventHotKeyID()
        carbon.GetEventParameter(event, _code("----"), _code("hkid"), None, ctypes.sizeof(key), None, byref(key))
        if key.id in self._held:
            self.on_press(self._held[key.id][0])
        return 0

    def _watch(self):
        want = dict(enumerate(sorted(self.chosen().items()), 1)) if self.enabled() and dota_focused() else {}
        if want != self._held:
            for ref in self._refs:
                carbon.UnregisterEventHotKey(ref)
            self._refs, failed = [], []
            for number, (_action, text) in want.items():
                *mods, key = text.split("+")
                ref = c_void_p()
                if key not in CODES or carbon.RegisterEventHotKey(
                        CODES[key], sum(CARBON_MODIFIERS[m] for m in mods), EventHotKeyID(_code("dota"), number),
                        carbon.GetApplicationEventTarget(), 0, byref(ref)):
                    failed.append(text)
                else:
                    self._refs.append(ref)
            if want:
                self.failed = failed
            self._held = want
        self.root.after(100, self._watch)
