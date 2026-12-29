"""
core/server_launch.py — How the game server process is started.

Kept apart from the window so that it can be tested, and so that the
hand-run probe_stdin.py starts a server exactly the way VSSM does.
"""
from __future__ import annotations

import logging
import subprocess
import sys
from typing import Callable, Optional, Sequence

# The application's log, by its name (APP_NAME in core/constants.py).
# Not imported from there: that import sets up VSSM's log files, and
# the probe, which imports this module, must not hold them open.
LOG = logging.getLogger("VSSM")

# Windows process creation flags, by their documented values (the
# subprocess module only has these names on Windows).
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000

_SCRIPT_ENDINGS = (".bat", ".cmd")


def starts_through_a_script(exe: str, platform: Optional[str] = None) -> bool:
    """Whether starting the file `exe` on `platform` (sys.platform when
    not given) means running a script: a .bat or .cmd file on Windows,
    which Windows runs through cmd.exe. The server is then a program
    that cmd.exe starts, not the process VSSM starts.

    Only the name can be looked at. A program that starts the server as
    a child of its own looks like any other .exe from here."""
    if not (platform or sys.platform).startswith("win"):
        return False
    # Windows leaves out blanks and dots at the end of a file name.
    return exe.rstrip(" .").lower().endswith(_SCRIPT_ENDINGS)


def popen_kwargs(exe: str, server_dir: str,
                 platform: Optional[str] = None) -> dict:
    """The keyword arguments for subprocess.Popen that start the server
    program `exe` in `server_dir`, on `platform` (sys.platform when not
    given).

    All three streams are pipes that VSSM holds: commands go in through
    stdin, and stdout and stderr come back as one stream of lines.

    On Windows the server gets no console at all (DETACHED_PROCESS).
    Do not go back to CREATE_NO_WINDOW for it. That flag gives the
    server a console without a window, and the server's runtime (.NET)
    then writes its output in that console's code page, the OEM one
    (437, 850, ...), turning characters it has no byte for into the
    nearest one it has. In those pages "\u25d9" comes out as a line
    feed and "\u266a" as a carriage return. VSSM splits the output at
    line feeds, so a player who puts "\u25d9" in chat or in a login
    name splits one server line into several, each of which VSSM
    reads as a line the server wrote. With no console the runtime
    writes in the system's ANSI code page, where no character becomes
    a line break (except in the Thai one: see page_writes_line_breaks).

    A script is the exception (see starts_through_a_script): it keeps
    the console without a window. Do not give it DETACHED_PROCESS.
    cmd.exe would then have no console, and Windows gives a console
    program started from there a new console of its own: a window on
    the desktop, which the server would write to and read from in place
    of these pipes. With the hidden console the server shares it, and
    VSSM reads and writes as it should, but the server's output is in
    the OEM code page again (see forged_lines_warning).

    CREATE_NEW_PROCESS_GROUP is kept as it was. Nothing VSSM does
    depends on it: Ctrl+C in the terminal VSSM was started from does
    not reach the server either way, because the server has no
    console or a hidden one of its own, never that terminal's."""
    kwargs = dict(
        cwd=server_dir,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
    )
    if (platform or sys.platform).startswith("win"):
        console = (CREATE_NO_WINDOW if starts_through_a_script(exe, platform)
                   else DETACHED_PROCESS)
        kwargs["creationflags"] = CREATE_NEW_PROCESS_GROUP | console
    return kwargs


# ----------------------------------------------------------------------
# The check for a start that the arguments above cannot protect
# ----------------------------------------------------------------------
_LINE_BREAKS = (0x0A, 0x0D)
_SURROGATES = range(0xD800, 0xE000)


def _wide_to_multibyte(code_page: int, units: Sequence[int]) -> bytes:
    """The bytes Windows writes for these UTF-16 code units in
    `code_page`, converted the way the server's runtime converts its
    console output: WideCharToMultiByte with no flags, which puts the
    nearest character of the page in place of one the page lacks."""
    if not sys.platform.startswith("win"):
        raise OSError("Windows code pages can only be checked on Windows")
    import array
    import ctypes
    from ctypes import wintypes
    # An instance of our own: argtypes set on ctypes.windll.kernel32
    # would be seen by everything else in the process that uses it.
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    convert = kernel32.WideCharToMultiByte
    convert.argtypes = [wintypes.UINT, wintypes.DWORD, ctypes.c_void_p,
                        ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
                        ctypes.c_void_p, ctypes.c_void_p]
    convert.restype = ctypes.c_int
    source = array.array("H", units).tobytes()
    size = convert(code_page, 0, source, len(units), None, 0, None, None)
    if size <= 0:
        raise ctypes.WinError(ctypes.get_last_error())
    target = ctypes.create_string_buffer(size)
    size = convert(code_page, 0, source, len(units), target, size, None, None)
    if size <= 0:
        raise ctypes.WinError(ctypes.get_last_error())
    return target.raw[:size]


def page_writes_line_breaks(
        code_page: int,
        convert: Callable[[int, Sequence[int]], bytes] = _wide_to_multibyte,
        ) -> bool:
    """Whether a program that writes in the Windows code page
    `code_page` writes any character other than a line feed or a
    carriage return as one of those two bytes. True for most OEM pages
    and for the Thai ANSI page (874); False for the other ANSI pages
    and for UTF-8. Raises OSError for a page Windows does not have."""
    units = [unit for unit in range(0x10000)
             if unit not in _LINE_BREAKS and unit not in _SURROGATES]
    # Half of a pair, each on its own: two in a row would be converted
    # as the one character they stand for together.
    for surrogate in _SURROGATES:
        units += (surrogate, ord("A"))
    written = convert(code_page, units)
    return any(byte in written for byte in _LINE_BREAKS)


def _registry_page(name: str) -> int:
    import winreg
    with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Nls\CodePage") as key:
        return int(winreg.QueryValueEx(key, name)[0])


def _registry_ansi_page() -> int:
    """The ANSI code page set for this system. Windows uses it from its
    next start, so it differs from the page in use between a change of
    the system locale and the restart that follows."""
    return _registry_page("ACP")


def _process_ansi_page() -> int:
    """The ANSI code page this program runs with: the system's page in
    use, unless this program was built to ask for another."""
    import ctypes
    return int(ctypes.windll.kernel32.GetACP())


def _registry_oem_page() -> int:
    """The OEM code page set for this system, as for the ANSI one."""
    return _registry_page("OEMCP")


def _process_oem_page() -> int:
    """The OEM code page this program runs with."""
    import ctypes
    return int(ctypes.windll.kernel32.GetOEMCP())


def _pages(readers: Sequence[Callable[[], int]],
           platform: Optional[str]) -> list:
    if not (platform or sys.platform).startswith("win"):
        return []
    pages = []
    for read in readers:
        try:
            pages.append(read())
        except Exception as e:
            LOG.debug("a code page number could not be read: %s", e)
    return list(dict.fromkeys(page for page in pages if page > 0))


def system_ansi_code_pages(platform: Optional[str] = None) -> list:
    """The ANSI code page of this Windows system, as a list: the one
    set for the system and the one this program runs with. A program
    with no console writes in the system's page in use. That is the
    second number, unless VSSM is ever built to ask for a page of its
    own, and then it is the first. So both are checked. Empty on other
    systems, where the server's runtime does not write this way."""
    return _pages((_registry_ansi_page, _process_ansi_page), platform)


def system_oem_code_pages(platform: Optional[str] = None) -> list:
    """The OEM code page of this Windows system, put together the same
    way. It is the code page a new console starts with."""
    return _pages((_registry_oem_page, _process_oem_page), platform)


def server_code_pages(exe: str, platform: Optional[str] = None) -> list:
    """The code pages in which a server started from the file `exe`
    with popen_kwargs is expected to write its output: the ANSI page
    for a program, which has no console, and the OEM page for a script,
    whose hidden console the server shares. A script can set another
    page for its console (chcp), which cannot be seen from here: the
    answer for a script is the page its console starts with."""
    if starts_through_a_script(exe, platform):
        return system_oem_code_pages(platform)
    return system_ansi_code_pages(platform)


def forged_lines_warning(
        exe: str,
        pages: Optional[Sequence[int]] = None,
        writes_line_breaks: Callable[[int], bool] = page_writes_line_breaks,
        platform: Optional[str] = None,
        ) -> Optional[str]:
    """A warning for the console when the server started from the file
    `exe` will write its output in a code page that turns some
    characters into line breaks, in which case the way it is started
    (see popen_kwargs) does not stop a player from forging server
    lines. None when there is nothing to warn about, which includes
    every system that is not Windows."""
    if pages is None:
        pages = server_code_pages(exe, platform)
    unsafe = []
    for page in pages:
        try:
            if writes_line_breaks(page):
                unsafe.append(page)
        except Exception as e:
            LOG.debug("code page %s could not be checked: %s", page, e)
    if not unsafe:
        return None
    forged = (" A player who sends one in chat, or any program that sends "
              "one in a login name, can make VSSM read forged server lines. "
              "Do not rely on role-gated custom commands.")
    if starts_through_a_script(exe, platform):
        numbers = " or ".join(str(page) for page in unsafe)
        return ("WARNING: The server is started through a script (.bat or "
                ".cmd), so it writes its output in code page " + numbers
                + " unless the script sets another. In code page " + numbers
                + " the server writes some characters as line breaks."
                + forged + " If you do not need the script, choose the "
                "server's own program file (VintagestoryServer.exe) as the "
                "server program.")
    numbers = " and ".join(str(page) for page in unsafe)
    return ("WARNING: This Windows system uses code page " + numbers
            + ", in which the server writes some characters as line "
            "breaks." + forged)
