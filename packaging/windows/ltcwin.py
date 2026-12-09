"""Shared by the Windows app's four entry points (packaging/windows/entry_*.py
and supervisor.py). Nothing in ltcplay/ or flamesafe/ imports this, and this
imports neither of them at module level: flamesafe.exe is built without the
ltcplay package in it at all.
"""
import json
import os
import sys

APP = "LTC Player"
WINDOWS = sys.platform == "win32"

# Console control events (wincon.h).
CTRL_C_EVENT = 0
CTRL_BREAK_EVENT = 1
CTRL_CLOSE_EVENT = 2
CTRL_LOGOFF_EVENT = 5
CTRL_SHUTDOWN_EVENT = 6


def frozen():
    return bool(getattr(sys, "frozen", False))


def app_dir():
    """The folder holding the four .exe files (or this file, from source)."""
    if frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def internal_dir():
    """Where ltcplay.version looks for VERSION: one above the package, which
    in the built app is PyInstaller's _internal folder."""
    if frozen():
        return getattr(sys, "_MEIPASS", app_dir())
    return os.path.dirname(os.path.dirname(app_dir()))


def release():
    """The VERSION stamp written by the build (stamp_version.py), or {}."""
    try:
        with open(os.path.join(internal_dir(), "VERSION"),
                  encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def version_line(program):
    rel = release()
    name = rel.get("release") or "unreleased"
    build = rel.get("build")
    return f"{program} {name}" + (f" (build {build})" if build else "")


def prepare_stdio():
    """When the supervisor starts a program its output goes to a log file.
    Python would then pick the Windows code page and buffer by the block:
    one character outside it crashes a print, and a crash loses the last
    lines. UTF-8, line by line, whatever it is attached to."""
    for name in ("stdout", "stderr"):
        s = getattr(sys, name, None)
        if s is None:
            continue
        try:
            s.reconfigure(encoding="utf-8", errors="replace",
                          line_buffering=True)
        except (AttributeError, ValueError, OSError):
            pass


_KEEP = []


def clean_stop_on_logoff():
    """Turn Windows' logoff, shutdown and console-close events into the same
    Ctrl-Break the program already treats as a clean stop.

    Without this, a Windows Update restart or a sign-out ends the process
    with nothing run: for flamesafe that is no safe zeros, for the engine no
    blackout. Windows gives a console program about five seconds after one
    of these events; this hands the program its own stop signal and then
    waits, so the main thread has that time to finish. Ctrl-C and
    Ctrl-Break themselves are passed straight on, untouched."""
    if not WINDOWS:
        return
    import ctypes
    import signal
    import time
    from ctypes import wintypes

    HANDLER = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

    def handler(event):
        if event in (CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT):
            try:
                signal.raise_signal(signal.SIGBREAK)
            except Exception:
                return False
            time.sleep(4.5)
            return True
        return False

    h = HANDLER(handler)
    _KEEP.append(h)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(h, True)


# Window messages for a Windows shutdown or sign-out (winuser.h).
WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
END_SESSION_WAIT_S = 4.5


class EndSession:
    """What a Windows shutdown or sign-out does to this program, apart from
    the window that hears it (review of PR #38, P1-2).

    Once a console program has loaded user32.dll (winmm, which keep_time
    uses for the 1 ms timer, loads it), Windows stops calling its console
    handler for CTRL_LOGOFF_EVENT and CTRL_SHUTDOWN_EVENT
    (SetConsoleCtrlHandler's own documentation), so clean_stop_on_logoff
    alone may never run at a shutdown: for flamesafe that is no safe zeros.
    A program with a window is asked instead, with WM_QUERYENDSESSION and
    then WM_ENDSESSION. On the first of either this calls `stop` once (the
    program's own clean stop) and waits up to `wait_s` for `done` (set once
    the program has finished stopping: for flamesafe, its zeros are on the
    wire) before answering, so Windows does not end the process first.
    It never refuses the shutdown."""

    def __init__(self, stop, done, wait_s=END_SESSION_WAIT_S, log=None):
        import threading
        self.stop = stop
        self.done = done
        self.wait_s = wait_s
        self.log = log or (lambda text: None)
        self._lock = threading.Lock()
        self.stopped = False
        self.messages = []
        # Set as the window procedure hands Windows its answer, so the
        # program does not end before Windows has it (a window whose thread
        # is gone answers 0, which reads as a refusal).
        self.answered = threading.Event()

    def on_message(self, msg, wparam):
        """The window procedure's answer for `msg`, or None for a message
        this does not handle."""
        if msg == WM_QUERYENDSESSION:
            self.messages.append("query")
            self._stop_and_wait("Windows is shutting down or signing out")
            self.answered.set()
            return 1                      # TRUE: never block the shutdown
        if msg == WM_ENDSESSION:
            self.messages.append("end" if wparam else "cancelled")
            if wparam:
                self._stop_and_wait("Windows is ending the session")
            self.answered.set()
            return 0
        return None

    def let_windows_have_its_answer(self, timeout=1.0):
        """Called by the program once its stop is done: when the stop came
        from Windows, wait (briefly) until the window procedure has
        answered, so TRUE reaches Windows before the process ends."""
        import time
        if self.stopped and self.answered.wait(timeout):
            time.sleep(0.05)

    def _stop_and_wait(self, why):
        with self._lock:
            first = not self.stopped
            self.stopped = True
        if first:
            self.log(f"{why}: stopping cleanly")
            try:
                self.stop()
            except Exception as e:
                self.log(f"the clean stop could not be started: "
                         f"{type(e).__name__}: {e}")
        if not self.done.wait(self.wait_s):
            self.log(f"not stopped within {self.wait_s:g} s of {why.lower()}")


def end_session_window(handler, title="ltcplay end session"):
    """Windows only: a hidden window on a thread of its own whose window
    procedure answers WM_QUERYENDSESSION and WM_ENDSESSION through
    `handler` (an EndSession). Top level, never shown: a message-only
    window (HWND_MESSAGE) does not get these, because Windows sends them
    only to top-level windows. Returns the thread, which sets
    `thread.hwnd` once the window exists (0 when it could not be made), or
    None off Windows."""
    if not WINDOWS:
        return None
    import ctypes
    import threading
    from ctypes import wintypes

    u32 = ctypes.WinDLL("user32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                                 wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR)]
    u32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT,
                                   wintypes.WPARAM, wintypes.LPARAM)
    u32.DefWindowProcW.restype = LRESULT
    u32.CreateWindowExW.restype = wintypes.HWND
    u32.CreateWindowExW.argtypes = (
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
    u32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                wintypes.UINT, wintypes.UINT)
    k32.GetModuleHandleW.restype = wintypes.HMODULE

    def proc(hwnd, msg, wparam, lparam):
        try:
            got = handler.on_message(msg, wparam)
        except Exception:
            got = None
        if got is not None:
            return got
        return u32.DefWindowProcW(hwnd, msg, wparam, lparam)
    wndproc = WNDPROC(proc)
    _KEEP.append(wndproc)
    ready = threading.Event()

    def run():
        th.hwnd = 0
        try:
            hinst = k32.GetModuleHandleW(None)
            name = f"ltcplay.endsession.{os.getpid()}.{id(handler)}"
            wc = WNDCLASSW()
            wc.lpfnWndProc = wndproc
            wc.hInstance = hinst
            wc.lpszClassName = name
            if not u32.RegisterClassW(ctypes.byref(wc)):
                return
            # WS_EX_TOOLWINDOW: never on the taskbar; never ShowWindow'd.
            th.hwnd = u32.CreateWindowExW(0x80, name, title, 0, 0, 0, 0, 0,
                                          None, None, hinst, None) or 0
        finally:
            ready.set()
        if not th.hwnd:
            return
        msg = wintypes.MSG()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
    th = threading.Thread(target=run, daemon=True, name="ltcwin-endsession")
    th.hwnd = 0
    th.start()
    ready.wait(5.0)
    return th


def stop_cleanly_at_shutdown(program, done, log=None):
    """For a console program (flamesafe, the engine): a shutdown or sign-out
    raises the same SIGBREAK its clean stop already handles, and waits for
    `done` (set once that stop has finished). Returns the EndSession, or
    None off Windows or when the window could not be made."""
    if not WINDOWS:
        return None
    import signal

    def say(text):
        print(f"{program}: {text}", flush=True)
    handler = EndSession(lambda: signal.raise_signal(signal.SIGBREAK), done,
                         log=log or say)
    th = end_session_window(handler, f"{program} end session")
    if th is None or not th.hwnd:
        say("could not make its shutdown window: a Windows shutdown or "
            "sign-out may end it without its clean stop")
        return None
    return handler


def package_name():
    """The full name of the MSIX package this process runs inside (another
    app's container, e.g. the Claude desktop app's shell), or "" when it
    runs as itself. Inside one, AppData is redirected into that app's own
    folder, so settings, locks and journals would land where a normally
    started LTC Player never looks (show PC, 2026-10-04)."""
    if not WINDOWS:
        return ""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32")
        n = wintypes.UINT(0)
        rc = k32.GetCurrentPackageFullName(ctypes.byref(n), None)
        if rc == 15700:                # APPMODEL_ERROR_NO_PACKAGE
            return ""
        buf = ctypes.create_unicode_buffer(max(n.value, 1))
        rc = k32.GetCurrentPackageFullName(ctypes.byref(n), buf)
        return buf.value if rc == 0 else "an unnamed package"
    except Exception:
        local = os.environ.get("LOCALAPPDATA", "")
        return "a package" if "\\Packages\\" in local else ""


CONTAINER_REFUSAL = (
    "LTC Player was started from inside another app's container ({pkg}). "
    "Windows would put its settings and files in that app's own folder, "
    "where LTC Player started from the Start menu never looks. Start LTC "
    "Player from the Start menu instead. Nothing was started.")


def settings_folder_line():
    """Which folder this process's settings and journals really go to."""
    base = os.environ.get("LOCALAPPDATA") or os.path.join(
        os.path.expanduser("~"), "AppData", "Local")
    pkg = package_name()
    if not pkg:
        return f"settings and journals: {os.path.join(base, 'ltcplay')}"
    family = pkg.split("_")[0]
    return (f"settings and journals: {os.path.join(base, 'ltcplay')}, which "
            f"Windows REDIRECTS into the {pkg} container (under "
            f"{os.path.join(base, 'Packages')}\\{family}*\\LocalCache"
            f"\\Local\\ltcplay)")


def keep_time(above_normal=True):
    """Windows only: ask Windows to keep this process on time.

    The show programs run with no window, and Windows 11 treats a windowless
    process as background work: it may run it on the efficiency cores at a
    low clock and coalesce its timers ("power throttling", EcoQoS). The show
    PC's first soak saw a flame frame 71 ms late with nothing else to do
    (2026-10-04). So:
      - power throttling is turned off for this process, both the
        execution-speed part and the timer-resolution part;
      - the system timer is asked for 1 ms (timeBeginPeriod), so every wait
        in the process wakes within a millisecond, not 15.6;
      - the priority class is Above normal (above_normal=True), so a busy
        browser or Windows' own work never stands in front of a frame.
    Returns one sentence per step, saying whether it took. Never raises."""
    if not WINDOWS:
        return []
    out = []
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        # The pseudo-handle is -1, which comes back as a 64-bit unsigned int;
        # passed bare it overflows ctypes' default int (windows-latest,
        # 2026-10-04). Typed as a HANDLE it goes through whole.
        proc = wintypes.HANDLE(k32.GetCurrentProcess())
        k32.SetProcessInformation.argtypes = (wintypes.HANDLE, ctypes.c_int,
                                              wintypes.LPVOID, wintypes.DWORD)
        k32.SetProcessInformation.restype = wintypes.BOOL
        k32.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        k32.SetPriorityClass.restype = wintypes.BOOL

        class _State(ctypes.Structure):
            _fields_ = [("Version", wintypes.ULONG),
                        ("ControlMask", wintypes.ULONG),
                        ("StateMask", wintypes.ULONG)]
        # PROCESS_POWER_THROTTLING_EXECUTION_SPEED | ..._IGNORE_TIMER_RESOLUTION,
        # with StateMask 0: both turned OFF. ProcessPowerThrottling = 4.
        st = _State(1, 0x1 | 0x4, 0)
        ok = k32.SetProcessInformation(proc, 4, ctypes.byref(st),
                                       ctypes.sizeof(st))
        out.append("power throttling off" if ok else
                   f"power throttling NOT turned off (error "
                   f"{ctypes.get_last_error()})")
        rc = ctypes.WinDLL("winmm").timeBeginPeriod(1)
        out.append("timer 1 ms" if rc == 0 else
                   f"timer NOT set to 1 ms (timeBeginPeriod returned {rc})")
        if above_normal == "high":
            # Show PC, 2026-10-04: MadMapper decoding six 1080p videos on
            # the CPU starved the engine for 0.4 s at a time. High, never Realtime; third-party programs are never
            # touched.
            ok = k32.SetPriorityClass(proc, 0x80)     # HIGH
            out.append("priority High" if ok else
                       f"priority NOT raised to High (error "
                       f"{ctypes.get_last_error()})")
        elif above_normal:
            ok = k32.SetPriorityClass(proc, 0x8000)   # ABOVE_NORMAL
            out.append("priority Above normal" if ok else
                       f"priority NOT raised (error "
                       f"{ctypes.get_last_error()})")
    except Exception as e:
        out.append(f"could not ask Windows to keep time: "
                   f"{type(e).__name__}: {e}")
    return out


# What keep_memory() asks to stay in RAM, in MB: the engine's own memory
# and the show audio process's decoded audio. Never more than an eighth
# (the engine) or a sixteenth (the audio) of the PC's RAM.
ENGINE_RAM_MB = 2048
AUDIO_RAM_MB = 1024
_MEMORY_PRIORITY = {1: "Very low", 2: "Low", 3: "Medium", 4: "Below normal",
                    5: "Normal"}


def _last_error():
    import ctypes
    return getattr(ctypes, "get_last_error", lambda: 0)()


def _ram_mb(k32):
    """The PC's RAM in MB (GlobalMemoryStatusEx), or None."""
    import ctypes
    from ctypes import wintypes

    class _Mem(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD),
                    ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    try:
        m = _Mem()
        m.dwLength = ctypes.sizeof(m)
        if not k32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return None
        return int(m.ullTotalPhys) >> 20
    except Exception:
        return None


def _allow_working_set():
    """Turn on this process's own right to raise its working set
    (SeIncreaseWorkingSetPrivilege: every user has it, switched off).
    True when Windows took it. Never raises."""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)

        class _Luid(ctypes.Structure):
            _fields_ = [("LowPart", wintypes.DWORD),
                        ("HighPart", wintypes.LONG)]

        class _Priv(ctypes.Structure):
            _fields_ = [("PrivilegeCount", wintypes.DWORD),
                        ("Luid", _Luid),
                        ("Attributes", wintypes.DWORD)]
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        adv.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD,
                                         ctypes.POINTER(wintypes.HANDLE))
        adv.OpenProcessToken.restype = wintypes.BOOL
        adv.LookupPrivilegeValueW.argtypes = (wintypes.LPCWSTR,
                                              wintypes.LPCWSTR,
                                              ctypes.POINTER(_Luid))
        adv.LookupPrivilegeValueW.restype = wintypes.BOOL
        adv.AdjustTokenPrivileges.argtypes = (
            wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(_Priv),
            wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID)
        adv.AdjustTokenPrivileges.restype = wintypes.BOOL
        tok = wintypes.HANDLE()
        # TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY
        if not adv.OpenProcessToken(wintypes.HANDLE(k32.GetCurrentProcess()),
                                    0x0020 | 0x0008, ctypes.byref(tok)):
            return False
        try:
            p = _Priv()
            p.PrivilegeCount = 1
            p.Attributes = 0x2                       # SE_PRIVILEGE_ENABLED
            if not adv.LookupPrivilegeValueW(
                    None, "SeIncreaseWorkingSetPrivilege",
                    ctypes.byref(p.Luid)):
                return False
            ctypes.set_last_error(0)
            if not adv.AdjustTokenPrivileges(tok, False, ctypes.byref(p), 0,
                                             None, None):
                return False
            return ctypes.get_last_error() == 0      # 1300: not all assigned
        finally:
            k32.CloseHandle(tok)
    except Exception:
        return False


def keep_memory(min_mb=0, share=8, k32=None, allow=None):
    """Windows only: ask Windows to leave this process's memory in RAM.

    The show PC, 2026-12-07: the engine held 1.5 GB of its own memory with
    50 MB of it in RAM, the rest taken out again within two minutes of
    every use (3.5 thousand million page faults in four days). A walk
    through that memory then froze every thread while it was read back:
    11 freezes of 0.1 to 3 s in three days, one of which cut the flames
    and failed the rig check before a show. The show programs are started
    by a scheduled task, and Windows gives what a task starts a lower
    memory priority than a program a person starts. So:
      - the memory priority is set to Normal, and the sentence says what
        it was;
      - with `min_mb`, that much of the working set may never be taken
        out (a hard minimum working set), capped at one `share`th of the
        PC's RAM.
    `k32` and `allow` are for the selftest. Returns one sentence per step,
    saying whether it took. Never raises."""
    if k32 is None and not WINDOWS:
        return []
    out = []
    try:
        import ctypes
        from ctypes import wintypes
        if k32 is None:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            for fn in (k32.GetProcessInformation, k32.SetProcessInformation):
                fn.argtypes = (wintypes.HANDLE, ctypes.c_int,
                               wintypes.LPVOID, wintypes.DWORD)
                fn.restype = wintypes.BOOL
            k32.SetProcessWorkingSetSizeEx.argtypes = (
                wintypes.HANDLE, ctypes.c_size_t, ctypes.c_size_t,
                wintypes.DWORD)
            k32.SetProcessWorkingSetSizeEx.restype = wintypes.BOOL
            k32.GlobalMemoryStatusEx.argtypes = (wintypes.LPVOID,)
            k32.GlobalMemoryStatusEx.restype = wintypes.BOOL
        proc = wintypes.HANDLE(k32.GetCurrentProcess())
        # ProcessMemoryPriority = 0; MEMORY_PRIORITY_NORMAL = 5.
        pri = ctypes.c_uint32(0)
        was = None
        if k32.GetProcessInformation(proc, 0, ctypes.byref(pri),
                                     ctypes.sizeof(pri)):
            was = int(pri.value)
        said = _MEMORY_PRIORITY.get(was, "not known" if was is None
                                    else str(was))
        if was == 5:
            out.append("memory priority Normal (as it was)")
        else:
            pri = ctypes.c_uint32(5)
            ok = k32.SetProcessInformation(proc, 0, ctypes.byref(pri),
                                           ctypes.sizeof(pri))
            out.append(f"memory priority Normal (it was {said})" if ok else
                       f"memory priority NOT set to Normal (it is {said}; "
                       f"error {_last_error()})")
        try:
            want = int(min_mb or 0)
        except (TypeError, ValueError):
            want = 0
        if want > 0:
            ram = _ram_mb(k32)
            if ram:
                want = max(16, min(want, ram // max(1, int(share))))
            lo = want << 20
            # QUOTA_LIMITS_HARDWS_MIN_ENABLE | QUOTA_LIMITS_HARDWS_MAX_DISABLE
            ok = k32.SetProcessWorkingSetSizeEx(proc, lo, lo * 2, 0x1 | 0x8)
            err = 0 if ok else _last_error()
            if not ok and (allow or _allow_working_set)():
                ok = k32.SetProcessWorkingSetSizeEx(proc, lo, lo * 2,
                                                    0x1 | 0x8)
                err = 0 if ok else _last_error()
            out.append(f"{want} MB of its memory stays in RAM" if ok else
                       f"its memory is NOT kept in RAM ({want} MB asked "
                       f"for; error {err})")
    except Exception as e:
        out.append(f"could not ask Windows to keep its memory in RAM: "
                   f"{type(e).__name__}: {e}")
    return out


def say_keep_memory(program, min_mb=0, share=8, emit=None):
    """keep_memory(), and one line on stdout (the program's log) saying
    what took. Never raises."""
    got = keep_memory(min_mb, share)
    if got:
        line = f"{program}: Windows memory: {', '.join(got)}"
        if emit is not None:
            emit(line)
        else:
            print(line, flush=True)
    return got


PRIORITY_ENV = "LTCPLAY_PRIORITY"      # "high": set by the supervisor
# The ONE flamesafe config every show program uses, set by the supervisor
# from showpc.json (review of PR #38, P1-4). flamesafe and the deck get it on
# their command line too; the engine refuses to start when its own settings
# name a different one.
FLAMESAFE_ENV = "LTCPLAY_FLAMESAFE_CONFIG"
# The bench build's test hooks (safety audit of bench-build, P1): every
# LTCPLAY_BENCH_* variable and LTC_TRACEMALLOC. The supervisor passes none of
# them on; only the soak sets them, in the programs it starts itself. The
# same list as ltcplay/benchhooks.py (the supervisor carries no ltcplay code).
BENCH_PREFIX = "LTCPLAY_BENCH_"
BENCH_EXTRA = ("LTC_TRACEMALLOC",)


def without_bench_hooks(env):
    """A copy of `env` with every bench test hook removed."""
    return {k: v for k, v in env.items()
            if not (str(k).upper().startswith(BENCH_PREFIX)
                    or str(k).upper() in BENCH_EXTRA)}


def boosted():
    """True when the supervisor (or the bench soak) asked for the
    scheduling protection (showpc.json "priority_boost", on by default)."""
    return os.environ.get(PRIORITY_ENV) == "high"


def thread_priority(native_id, level, k32=None):
    """Set one thread's priority (by its native id; 2 is Highest). True
    when Windows took it."""
    if not WINDOWS:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = k32 or ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenThread.restype = wintypes.HANDLE
        k32.OpenThread.argtypes = (wintypes.DWORD, wintypes.BOOL,
                                   wintypes.DWORD)
        k32.SetThreadPriority.argtypes = (wintypes.HANDLE, ctypes.c_int)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        h = k32.OpenThread(0x0020 | 0x0040, False, native_id)  # SET/QUERY
        if not h:
            return False
        try:
            return bool(k32.SetThreadPriority(h, level))
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False


def boost_threads(names, level=2, log=print, every_s=0.5, setter=None,
                  threads=None, stop=None):
    """A daemon thread that raises every thread named in `names` (as it
    appears, and again whenever a new one with that name starts) to `level`
    (2, Highest), logging each once. Fails soft."""
    import threading as _t
    setter = setter or thread_priority
    threads = threads or _t.enumerate
    done = set()
    halt = stop or _t.Event()

    def run():
        while not halt.is_set():
            for th in threads():
                nid = getattr(th, "native_id", None)
                if th.name in names and nid and nid not in done:
                    done.add(nid)
                    ok = setter(nid, level)
                    log(f"thread {th.name} (id {nid}): priority "
                        + ("Highest" if ok else "NOT raised (Windows "
                           "refused)"))
            if halt.wait(every_s):
                return
    th = _t.Thread(target=run, daemon=True, name="ltcwin-boost")
    th.start()
    return th


def say_keep_time(program, above_normal=True):
    """keep_time(), and one line on stdout (the program's log) saying what
    took, for the soak report to read. With the scheduling protection on
    (boosted()), the engine and flamesafe go to High and the deck to Above
    normal."""
    if boosted():
        above_normal = "high" if above_normal else True
    got = keep_time(above_normal)
    if got:
        print(f"{program}: Windows timekeeping: {', '.join(got)}",
              flush=True)
    if WINDOWS:
        print(f"{program}: {settings_folder_line()}", flush=True)
    return got


def common_flags(program, argv, self_check, emit=print):
    """Handle --version and --self-check. Returns an exit code, or None when
    neither was asked for and the program should run normally. `emit` is
    print for the console programs; LTC Player.exe has no console and
    writes these lines to its log instead."""
    if argv[:1] == ["--version"]:
        emit(version_line(program))
        return 0
    if argv[:1] == ["--self-check"]:
        emit(version_line(program))
        try:
            for line in self_check():
                emit(f"  ok  {line}")
        except Exception as e:
            emit(f"SELF-CHECK FAILED: {type(e).__name__}: {e}")
            return 1
        emit("self-check passed")
        return 0
    return None


def spawn_probe():
    """The child half of the engine's self-check: proves a spawned process
    starts inside the built app (the show audio runs in one)."""
    return None
