"""Windows: act for the logged-in user when the agent runs as SYSTEM.

The Windows installer starts the agent at boot as SYSTEM. Processes it starts then run as SYSTEM too: they see
SYSTEM's profile (C:\\Windows\\System32\\config\\systemprofile) and none of the user's saved network logins, so a
model on a network share cannot be opened. Engines that read the model file themselves (Cascade stages, native
llama-server) need the user's session. This module finds the active console user's profile and starts a process
in that session with the user's token (WTSQueryUserToken + CreateProcessAsUserW; SYSTEM holds the privilege it
needs). Everything here is a no-op on other systems and when the agent already runs as a user.
"""
import os
import time
from pathlib import Path

_CACHE = {"t": 0.0, "home": None}


def is_system() -> bool:
    """True for a Windows agent running as the SYSTEM account"""
    if os.name != "nt":
        return False
    home = str(Path.home()).lower()
    return home.endswith("systemprofile") or (os.environ.get("USERNAME") or "").endswith("$")


def _user_token():
    """a primary token of the active console session's user, or None"""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    session = k32.WTSGetActiveConsoleSessionId()
    if session == 0xFFFFFFFF:
        return None
    tok = wintypes.HANDLE()
    if not wts.WTSQueryUserToken(wintypes.ULONG(session), ctypes.byref(tok)):
        return None
    primary = wintypes.HANDLE()
    MAXIMUM_ALLOWED, SECURITY_IMPERSONATION, TOKEN_PRIMARY = 0x02000000, 2, 1
    ok = adv.DuplicateTokenEx(tok, MAXIMUM_ALLOWED, None, SECURITY_IMPERSONATION, TOKEN_PRIMARY,
                              ctypes.byref(primary))
    k32.CloseHandle(tok)
    return primary if ok else None


def console_user_home():
    """the logged-in console user's profile folder, or None (cached for a minute)"""
    if not is_system():
        return None
    now = time.time()
    if now - _CACHE["t"] < 60:
        return _CACHE["home"]
    home = None
    try:
        import ctypes
        from ctypes import wintypes
        tok = _user_token()
        if tok is not None:
            ue = ctypes.WinDLL("userenv", use_last_error=True)
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if ue.GetUserProfileDirectoryW(tok, buf, ctypes.byref(size)):
                home = buf.value
            ctypes.WinDLL("kernel32").CloseHandle(tok)
    except Exception:
        home = None
    _CACHE.update(t=now, home=home)
    return home


def user_home(config) -> Path:
    """the home ~ and %USERPROFILE% mean for this agent: --user-home / PEER_AGENT_USER_HOME, else the console user's
    profile when the agent runs as SYSTEM, else the agent's own home"""
    explicit = getattr(config, "user_home", "") or os.environ.get("PEER_AGENT_USER_HOME") or ""
    if explicit:
        return Path(explicit).expanduser()
    h = console_user_home()
    return Path(h) if h else Path.home()


def popen_as_user(cmd: list, cwd=None, log_path=None) -> int:
    """start cmd in the console user's session with the user's token and environment; stdout and stderr go to
    log_path. Returns the pid. Raises OSError when there is no logged-in user or Windows refuses."""
    import ctypes
    import msvcrt
    import subprocess
    from ctypes import wintypes
    tok = _user_token()
    if tok is None:
        raise OSError("no logged-in user to run as (WTSQueryUserToken failed)")
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    ue = ctypes.WinDLL("userenv", use_last_error=True)

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                    ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                    ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                    ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                    ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
                    ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                    ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

    env = ctypes.c_void_p()
    logf = None
    try:
        if not ue.CreateEnvironmentBlock(ctypes.byref(env), tok, False):
            env = ctypes.c_void_p()
        si = STARTUPINFOW()
        si.cb = ctypes.sizeof(si)
        si.lpDesktop = "winsta0\\default"
        if log_path:
            logf = open(log_path, "ab")
            h = msvcrt.get_osfhandle(logf.fileno())
            os.set_handle_inheritable(h, True)
            STARTF_USESTDHANDLES = 0x100
            si.dwFlags = STARTF_USESTDHANDLES
            si.hStdOutput = si.hStdError = h
        pi = PROCESS_INFORMATION()
        CREATE_UNICODE_ENVIRONMENT, CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW = 0x400, 0x200, 0x08000000
        line = subprocess.list2cmdline([str(c) for c in cmd])
        ok = adv.CreateProcessAsUserW(tok, None, ctypes.create_unicode_buffer(line), None, None, bool(log_path),
                                      CREATE_UNICODE_ENVIRONMENT | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW,
                                      env if env.value else None, str(cwd) if cwd else None, ctypes.byref(si),
                                      ctypes.byref(pi))
        if not ok:
            raise OSError(f"CreateProcessAsUserW failed: {ctypes.get_last_error()}")
        k32.CloseHandle(pi.hThread)
        k32.CloseHandle(pi.hProcess)
        return int(pi.dwProcessId)
    finally:
        if env.value:
            ue.DestroyEnvironmentBlock(env)
        k32.CloseHandle(tok)
        if logf is not None:
            logf.close()
