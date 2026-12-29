"""Tests for how the server process is started: core/server_launch.py,
ServerMixin._launch_server_process and the hand-run probe_stdin.py."""
import ast
import importlib
import inspect
import io
import os
import queue
import subprocess
import sys
import threading
import types

import core.constants
import host.server as server_module
from core import crash_report, server_launch
from host.server import ServerMixin

WINDOWS = sys.platform.startswith("win")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Windows process creation flags, by their documented values.
DETACHED_PROCESS = 0x00000008
CREATE_NEW_CONSOLE = 0x00000010
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000

NO_CONSOLE = CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS
HIDDEN_CONSOLE = CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW

# File names for which Windows starts cmd.exe (each tried on Windows
# 11; with a dot at the end cmd.exe is started and then does not find
# the script), and names for which it does not.
SCRIPTS = ("start.bat", "start.cmd", "START.BAT", "Start.Cmd", ".bat",
           "start.bat ", "start.bat.", "start.bat . .",
           "C:\\srv\\run server.bat", "C:/srv/start.cmd")
PROGRAMS = ("VintagestoryServer.exe", "VINTAGESTORYSERVER.EXE", "server",
            "start.sh", "start.bat.txt", "start.bat.exe", "bat", "bat.", "",
            "tool.xbat", "tool.com",
            "C:\\srv.bat\\VintagestoryServer.exe", "C:/srv.cmd/server")


class _replaced:
    """Attributes of a module put in for the length of a with block.
    One that the module does not have is taken away again afterwards."""

    def __init__(self, module, **attributes):
        self.module, self.attributes = module, attributes

    def __enter__(self):
        self.real = {name: getattr(self.module, name, self)
                     for name in self.attributes}
        for name, value in self.attributes.items():
            setattr(self.module, name, value)

    def __exit__(self, *error):
        for name, value in self.real.items():
            if value is self:
                delattr(self.module, name)
            else:
                setattr(self.module, name, value)


class _imported_as:
    """A stand-in that "import name" finds, for the length of a with
    block."""

    def __init__(self, name, stand_in):
        self.name, self.stand_in = name, stand_in

    def __enter__(self):
        self.real = sys.modules.get(self.name, self)
        sys.modules[self.name] = self.stand_in

    def __exit__(self, *error):
        if self.real is self:
            del sys.modules[self.name]
        else:
            sys.modules[self.name] = self.real


def _system(platform):
    """In place of the sys module where the code under test reads
    sys.platform: what it does on one system, seen on any."""
    return types.SimpleNamespace(platform=platform)


_REAL_POPEN = subprocess.Popen


def _no_start_at_all(*args, **kwargs):
    raise AssertionError("a process was started past the tests' "
                         "stand-ins: %r" % (args,))


# The os module's ways of starting a process: their names, and the
# events Python reports just before it makes such a start (sys.audit).
_OS_STARTS = ("system", "startfile", "popen", "fork", "forkpty",
              "posix_spawn", "posix_spawnp",
              "spawnl", "spawnle", "spawnlp", "spawnlpe",
              "spawnv", "spawnve", "spawnvp", "spawnvpe",
              "execl", "execle", "execlp", "execlpe",
              "execv", "execve", "execvp", "execvpe")
_START_EVENTS = ("os.system", "os.startfile", "os.startfile/2", "os.fork",
                 "os.forkpty", "os.posix_spawn", "os.spawn", "os.exec")
_blocks_that_are_on = []
_listening = []


def _refuse_a_start_python_reports(event, args):
    """Told of every such event from the first block on (Python has no
    way to take this back). Refuses only while a block is on."""
    if _blocks_that_are_on and event in _START_EVENTS:
        raise AssertionError("a process was started past the tests' "
                             "stand-ins: %s %r" % (event, args))


def _port_is_free(port):
    """In place of the window's look at the game port before a start.
    Whether a server runs on the machine that runs the tests is not
    their business."""
    return True


def _create_process_if_it_cannot_show_a_window(create_process):
    """In place of the function of Windows that every subprocess.Popen
    ends in, whatever name the code reached Popen by. It starts the
    stand-in server of the tests below (see _python) with no console or
    a hidden one, and nothing else."""
    def create(application, command_line, process_attributes,
               thread_attributes, inherit_handles, flags, *more):
        if not (application is None
                and command_line == subprocess.list2cmdline([_python()])
                and flags & (DETACHED_PROCESS | CREATE_NO_WINDOW)
                and not flags & CREATE_NEW_CONSOLE):
            raise AssertionError("not started, it could show a window: %r %r"
                                 % (command_line, flags))
        return create_process(application, command_line, process_attributes,
                              thread_attributes, inherit_handles, flags, *more)
    return create


class _nothing_else_is_started:
    """For the length of a with block, no process is started past the
    tests' stand-ins. Those sit on the name host.server reaches
    subprocess.Popen by. Should the code ever get to a start another
    way, that fails a test and starts nothing: subprocess.Popen itself
    refuses, and so do the os module's ways of starting a process. For
    a name that was bound to one of those before the block, Python's
    report of the start is refused (os), and on Windows the function
    below subprocess.Popen refuses. Not covered: a start that goes
    past Python's own functions, such as one through ctypes."""

    def __enter__(self):
        if not _listening:
            sys.addaudithook(_refuse_a_start_python_reports)
            _listening.append(True)
        self.replaced = [
            _replaced(subprocess, Popen=_no_start_at_all),
            _replaced(os, **{name: _no_start_at_all for name in _OS_STARTS
                             if hasattr(os, name)})]
        if WINDOWS:
            import _winapi
            self.replaced.append(_replaced(
                _winapi,
                CreateProcess=_create_process_if_it_cannot_show_a_window(
                    _winapi.CreateProcess)))
        for replaced in self.replaced:
            replaced.__enter__()
        _blocks_that_are_on.append(self)

    def __exit__(self, *error):
        _blocks_that_are_on.remove(self)
        for replaced in reversed(self.replaced):
            replaced.__exit__(*error)


class _Quiet:
    """In place of the application log, which is a file beside VSSM."""

    def exception(self, *args, **kwargs):
        pass

    info = debug = warning = error = exception


class _Recorder(_Quiet):
    def __init__(self):
        self.warnings = []
        self.errors = []
        self.exceptions = []

    def warning(self, message, *args):
        self.warnings.append((message, args))

    def error(self, message, *args):
        self.errors.append((message, args))

    def exception(self, message, *args):
        self.exceptions.append((message, args))


class _Levels:
    """In place of the application log: what kind of line each one
    written to it was (debug, warning, error, ...)."""

    def __init__(self):
        self.written = []

    def __getattr__(self, level):
        return lambda *args, **kwargs: self.written.append(level)


class TestStartArguments:
    def test_all_three_streams_are_pipes_that_vssm_holds(self):
        kwargs = server_launch.popen_kwargs("server.exe", "some folder")
        assert kwargs["stdin"] == subprocess.PIPE
        assert kwargs["stdout"] == subprocess.PIPE
        assert kwargs["stderr"] == subprocess.STDOUT

    def test_vssm_reads_and_writes_the_pipes_unbuffered(self):
        kwargs = server_launch.popen_kwargs("server.exe", "some folder")
        assert kwargs["bufsize"] == 0

    def test_the_server_runs_in_its_own_folder(self):
        kwargs = server_launch.popen_kwargs("server.exe", "some folder")
        assert kwargs["cwd"] == "some folder"

    def flags(self, exe="server.exe"):
        return server_launch.popen_kwargs(
            exe, "d", platform="win32")["creationflags"]

    def test_on_windows_the_server_gets_no_console(self):
        assert self.flags() & DETACHED_PROCESS

    def test_on_windows_it_gets_no_hidden_console_either(self):
        # CREATE_NO_WINDOW is a console without a window. Its code page
        # is the OEM one, in which the server's runtime writes some
        # printable characters as line breaks.
        assert not self.flags() & (CREATE_NO_WINDOW | CREATE_NEW_CONSOLE)

    def test_on_windows_it_is_a_process_group_of_its_own(self):
        assert self.flags() & CREATE_NEW_PROCESS_GROUP

    def test_on_windows_it_asks_for_nothing_else(self):
        assert self.flags() == NO_CONSOLE

    def test_on_windows_these_are_all_the_arguments(self):
        assert server_launch.popen_kwargs(
            "server.exe", "d", platform="win32") == dict(
                cwd="d", stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, bufsize=0,
                creationflags=NO_CONSOLE)

    def test_on_other_systems_these_are_all_the_arguments(self):
        for platform in ("linux", "darwin"):
            for exe in ("VintagestoryServer", "start.sh", "start.bat"):
                assert server_launch.popen_kwargs(
                    exe, "d", platform=platform) == dict(
                        cwd="d", stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        bufsize=0)

    def test_the_system_it_runs_on_is_the_one_it_is_for(self):
        for exe in ("server.exe", "start.bat"):
            assert (server_launch.popen_kwargs(exe, "d")
                    == server_launch.popen_kwargs(
                        exe, "d", platform=sys.platform))

    def test_the_flag_values_are_those_of_windows(self):
        if not WINDOWS:
            return          # subprocess has these names on Windows only
        assert DETACHED_PROCESS == subprocess.DETACHED_PROCESS
        assert CREATE_NEW_CONSOLE == subprocess.CREATE_NEW_CONSOLE
        assert CREATE_NEW_PROCESS_GROUP == subprocess.CREATE_NEW_PROCESS_GROUP
        assert CREATE_NO_WINDOW == subprocess.CREATE_NO_WINDOW
        assert server_launch.DETACHED_PROCESS == subprocess.DETACHED_PROCESS
        assert server_launch.CREATE_NO_WINDOW == subprocess.CREATE_NO_WINDOW
        assert (server_launch.CREATE_NEW_PROCESS_GROUP
                == subprocess.CREATE_NEW_PROCESS_GROUP)


class TestAScriptAsTheServer:
    """Windows runs a .bat or .cmd file through cmd.exe, and the server
    is then a program that cmd.exe starts. If cmd.exe had no console,
    Windows would give that program a new one: a window on the desktop,
    which the server would write to and read from in place of VSSM's
    pipes. So a script keeps the hidden console, and the server shares
    it."""

    def test_windows_runs_these_names_through_cmd(self):
        for name in SCRIPTS:
            assert server_launch.starts_through_a_script(
                name, "win32") is True, name

    def test_and_not_these(self):
        for name in PROGRAMS:
            assert server_launch.starts_through_a_script(
                name, "win32") is False, name

    def test_other_systems_run_a_script_themselves(self):
        for platform in ("linux", "darwin"):
            for name in SCRIPTS:
                assert server_launch.starts_through_a_script(
                    name, platform) is False, name

    def test_the_system_it_runs_on_is_the_one_it_is_for(self):
        assert (server_launch.starts_through_a_script("start.bat")
                == server_launch.starts_through_a_script(
                    "start.bat", sys.platform))

    def test_a_script_keeps_the_hidden_console(self):
        for name in SCRIPTS:
            kwargs = server_launch.popen_kwargs(name, "d", platform="win32")
            assert kwargs["creationflags"] == HIDDEN_CONSOLE, name

    def test_a_program_gets_no_console(self):
        for name in PROGRAMS:
            kwargs = server_launch.popen_kwargs(name, "d", platform="win32")
            assert kwargs["creationflags"] == NO_CONSOLE, name

    def test_a_script_gets_the_same_pipes_and_folder_as_a_program(self):
        script = server_launch.popen_kwargs("start.bat", "d", platform="win32")
        program = server_launch.popen_kwargs(
            "server.exe", "d", platform="win32")
        del script["creationflags"], program["creationflags"]
        assert script == program


class TestTheSystemWhenNoneIsNamed:
    """VSSM names no system when it asks: the code reads sys.platform.
    With a stand-in for that, what VSSM gets on Windows can be seen on
    any system, the one the tests run on in CI included."""

    def on(self, platform, **replaced):
        return _replaced(server_launch, sys=_system(platform),
                         LOG=_Quiet(), **replaced)

    def test_on_windows_a_program_gets_no_console(self):
        with self.on("win32"):
            assert server_launch.popen_kwargs(
                "server.exe", "d")["creationflags"] == NO_CONSOLE

    def test_on_windows_a_script_is_seen_and_keeps_the_hidden_console(self):
        with self.on("win32"):
            assert server_launch.starts_through_a_script("start.bat") is True
            assert server_launch.popen_kwargs(
                "start.bat", "d")["creationflags"] == HIDDEN_CONSOLE

    def test_on_windows_the_pages_are_read(self):
        with self.on("win32",
                     _registry_ansi_page=lambda: 874,
                     _process_ansi_page=lambda: 1252,
                     _registry_oem_page=lambda: 850,
                     _process_oem_page=lambda: 437):
            assert server_launch.system_ansi_code_pages() == [874, 1252]
            assert server_launch.system_oem_code_pages() == [850, 437]
            assert server_launch.server_code_pages("server.exe") == [874, 1252]
            assert server_launch.server_code_pages("start.bat") == [850, 437]

    def test_on_windows_each_kind_of_start_gets_its_own_warning(self):
        with self.on("win32",
                     _registry_ansi_page=lambda: 874,
                     _process_ansi_page=lambda: 874,
                     _registry_oem_page=lambda: 437,
                     _process_oem_page=lambda: 437):
            program = server_launch.forged_lines_warning(
                "server.exe", writes_line_breaks=_always)
            script = server_launch.forged_lines_warning(
                "start.bat", writes_line_breaks=_always)
        assert "code page 874," in program and "script" not in program
        assert "through a script" in script and "code page 437 " in script

    def test_on_other_systems_nothing_of_this_applies(self):
        # With numbers to read, so that this does not rest on Windows'
        # registry being out of reach there.
        for platform in ("linux", "darwin"):
            with self.on(platform,
                         _registry_ansi_page=lambda: 874,
                         _process_ansi_page=lambda: 874,
                         _registry_oem_page=lambda: 437,
                         _process_oem_page=lambda: 437):
                assert server_launch.system_ansi_code_pages() == []
                assert server_launch.system_oem_code_pages() == []
                for exe in ("server", "start.sh", "start.bat"):
                    assert "creationflags" not in server_launch.popen_kwargs(
                        exe, "d"), exe
                    assert server_launch.starts_through_a_script(exe) is False
                    assert server_launch.server_code_pages(exe) == []
                    assert server_launch.forged_lines_warning(
                        exe, writes_line_breaks=_always) is None


class _Var:
    def __init__(self, value):
        self._value = value

    def get(self):
        return self._value


class _Scheduler:
    def __init__(self, set_going):
        self.set_going = set_going

    def start(self):
        self.set_going.append("the autorun scheduler")


class LaunchHost(ServerMixin):
    """Enough of the window for the real _launch_server_process,
    _send_internal_command and _read_output to run. It keeps a list of
    what a start set going beside the server."""

    def __init__(self, exe):
        self.is_running = False
        self._shutdown_in_progress = False
        self._world_edit_in_progress = False
        self.server_process = None
        self.server_path_var = _Var(exe)
        self._stdin_lock = threading.Lock()
        self.set_going = []
        self._autorun_scheduler = _Scheduler(self.set_going)
        self.console = []
        self.notices = []

    def _notify(self, message, level="info", duration_ms=2500):
        self.notices.append((level, message))

    def append_console(self, text, tag="info"):
        self.console.append((tag, text))

    def _update_buttons_running(self, running, shutting_down=False):
        pass

    def _set_status(self, status_text, dot="off"):
        pass

    def _discord_on_server_start(self):
        self.set_going.append("the Discord post")

    def _schedule_autosave(self):
        self.set_going.append("the autosave")

    def _apply_cron_schedule(self):
        self.set_going.append("the restart schedule")

    def after(self, ms, fn, *args):
        self.set_going.append("the reading of the output")

    def output_until_the_end(self, timeout=60):
        """Everything the reader thread got, once the process's output
        has ended."""
        lines = []
        while True:
            item = self.output_queue.get(timeout=timeout)
            if item is None:
                return lines
            lines.append(item)


class _EndedProcess:
    """What Popen hands back, for a process that printed nothing."""
    pid = 4
    stdin = None

    def __init__(self):
        self.stdout = io.BytesIO(b"")

    def poll(self):
        return 0


class _RunningProcess:
    """What Popen hands back, for a process that is still there. What
    is written to it can be read back from its stdin."""
    pid = 4

    def __init__(self, output=b""):
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO(output)

    def poll(self):
        return None


class TestTheWindowStartsItThatWay:
    def start(self, tmp_path, name="VintagestoryServer.exe", **replaced):
        exe = tmp_path / name
        exe.write_bytes(b"")            # never run: Popen is a stand-in
        calls = []

        def popen(args, **kwargs):
            calls.append((args, kwargs))
            return _EndedProcess()

        host = LaunchHost(str(exe))
        replaced.setdefault("is_port_free", _port_is_free)
        with _nothing_else_is_started(), _replaced(
                server_module, LOG=_Quiet(),
                subprocess=types.SimpleNamespace(Popen=popen), **replaced):
            host._launch_server_process()
        host.output_until_the_end()     # let the reader thread finish
        return host, str(exe), calls

    def test_it_starts_the_server_program_alone(self, tmp_path):
        _host, exe, calls = self.start(tmp_path)
        assert [args for args, _kwargs in calls] == [[exe]]

    def test_with_the_start_arguments_for_that_program(self, tmp_path):
        _host, exe, calls = self.start(tmp_path)
        assert ([kwargs for _args, kwargs in calls]
                == [server_launch.popen_kwargs(exe, str(tmp_path))])

    def test_which_it_asks_for_by_the_program_and_its_folder(self, tmp_path):
        # The arguments differ by system. What the window asks for, and
        # that it passes on what it gets, can be seen on any.
        asked = []

        def popen_kwargs(*args, **kwargs):
            asked.append((args, kwargs))
            return {"the arguments": "as given"}

        _host, exe, calls = self.start(tmp_path, popen_kwargs=popen_kwargs)
        assert asked == [((exe, str(tmp_path)), {})]
        assert calls == [([exe], {"the arguments": "as given"})]

    def test_flags_it_is_given_reach_the_start_unchanged(self, tmp_path):
        # Not a number the window could have put there itself.
        given = {"cwd": "x", "bufsize": 0, "creationflags": object()}
        _host, exe, calls = self.start(
            tmp_path, popen_kwargs=lambda exe, server_dir: dict(given))
        assert calls == [([exe], given)]

    def test_a_script_is_started_with_the_arguments_for_a_script(self, tmp_path):
        _host, script, calls = self.start(tmp_path, name="start.bat")
        assert calls == [
            ([script], server_launch.popen_kwargs(script, str(tmp_path)))]
        if WINDOWS:
            assert calls[0][1]["creationflags"] == HIDDEN_CONSOLE

    def test_the_window_uses_vssms_own_functions(self):
        # The tests of the window put stand-ins in their place. Were the
        # window to have functions of its own under these names, those
        # tests would say nothing about what VSSM does.
        assert server_module.popen_kwargs is server_launch.popen_kwargs
        assert (server_module.forged_lines_warning
                is server_launch.forged_lines_warning)

    def test_the_window_has_one_way_of_starting_a_process(self):
        # As far as the text shows it. The stand-ins of these tests sit
        # on the name subprocess in host.server; a start that went
        # another way would pass them by.
        used = {}
        for folder, name in (("host", "server.py"),
                             ("core", "server_launch.py")):
            with open(os.path.join(ROOT, folder, name),
                      encoding="utf-8") as f:
                tree = ast.parse(f.read())
            nodes = list(ast.walk(tree))
            assert [ast.unparse(node) for node in nodes
                    if isinstance(node, (ast.Import, ast.ImportFrom))
                    and "subprocess" in ast.unparse(node)] == [
                        "import subprocess"], name
            used[name] = sorted(
                node.attr for node in nodes
                if isinstance(node, ast.Attribute)
                and ast.unparse(node.value) == "subprocess")
            # The module is used for those attributes and nothing else
            # (not handed on, not given another name).
            assert len(used[name]) == len(
                [node for node in nodes
                 if isinstance(node, ast.Name) and node.id == "subprocess"])
            assert [ast.unparse(node) for node in nodes
                    if isinstance(node, ast.Attribute)
                    and ast.unparse(node.value) == "os"
                    and node.attr.startswith(("system", "startfile", "popen",
                                              "spawn", "exec", "posix_spawn",
                                              "fork"))] == [], name
            # Nor is anything of the os module given a name of its own.
            assert [ast.unparse(node) for node in nodes
                    if isinstance(node, ast.ImportFrom)
                    and node.module == "os"] == [], name
        assert used == {"server.py": ["Popen"],
                        "server_launch.py": ["PIPE", "PIPE", "STDOUT"]}

    def test_and_prints_what_the_real_check_says(self, tmp_path):
        # Nothing is put in place of the check here. On Windows a
        # script gets its warning on most systems, a program on few.
        for name in (EXE, "start.bat"):
            host, exe, _calls = self.start(tmp_path, name=name)
            warning = server_launch.forged_lines_warning(exe)
            assert [text for _tag, text in host.console
                    if "forged" in text] == ([warning] if warning else [])

    def test_the_server_then_counts_as_running(self, tmp_path):
        host, _exe, _calls = self.start(tmp_path)
        assert host.is_running
        assert host.notices == []

    def test_and_what_goes_with_a_running_server_is_set_going(self, tmp_path):
        host, _exe, _calls = self.start(tmp_path)
        assert sorted(host.set_going) == [
            "the Discord post", "the autorun scheduler", "the autosave",
            "the reading of the output", "the restart schedule"]

    def test_a_game_port_in_use_is_said_and_the_start_goes_on(self, tmp_path):
        host, _exe, calls = self.start(tmp_path,
                                       is_port_free=lambda port: False)
        assert len([text for tag, text in host.console
                    if tag == "warn" and "is already in use" in text]) == 1
        assert len(calls) == 1 and host.is_running


class TestAStartThatFails:
    def fail(self, tmp_path, kind=OSError, log=None, asked=None):
        exe = tmp_path / EXE
        exe.write_bytes(b"")
        asked = [] if asked is None else asked

        def popen(args, **kwargs):
            raise kind("no such program")

        host = LaunchHost(str(exe))
        with _nothing_else_is_started(), _replaced(
                server_module, LOG=log or _Quiet(),
                is_port_free=_port_is_free, forged_lines_warning=asked.append,
                subprocess=types.SimpleNamespace(Popen=popen)):
            host._launch_server_process()
        return host

    def test_it_is_said_and_nothing_counts_as_running(self, tmp_path):
        # Whatever the error is: Popen has more than one kind.
        for kind in (OSError, ValueError, RuntimeError):
            host = self.fail(tmp_path, kind)
            assert not host.is_running and host.server_process is None, kind
            assert [level for level, _text in host.notices] == ["error"], kind
            assert host.console == [
                ("error", "Start failed: no such program")], kind

    def test_there_is_no_warning_about_a_start_that_failed(self, tmp_path):
        asked = []
        self.fail(tmp_path, asked=asked)
        assert asked == []

    def test_nothing_that_goes_with_a_running_server_is_set_going(
            self, tmp_path):
        host = self.fail(tmp_path)
        assert host.set_going == []
        assert not hasattr(host, "output_queue")    # nor a reader thread

    def test_it_is_in_the_application_log(self, tmp_path):
        log = _Recorder()
        self.fail(tmp_path, log=log)
        assert [message % args for message, args in log.errors] == [
            "start_server failed: no such program"]


# The stand-in server for the tests below: the Python that runs the
# tests. Started with no arguments and a pipe as its input, Python
# reads its program from that pipe, so the program can be written the
# way VSSM writes a console command.
PROGRAM = ("import ctypes; k = ctypes.windll.kernel32; "
           "print('code pages', k.GetConsoleCP(), k.GetConsoleOutputCP()); "
           "raise SystemExit(7)")


def _python():
    # Not a virtual environment's launcher: that one starts the real
    # Python as a child of its own, which would get a console.
    python = getattr(sys, "_base_executable", None) or sys.executable
    # And not pythonw.exe, which never has a console, so that it could
    # not show which way it was started.
    folder, name = os.path.split(python)
    if name.lower().startswith("pythonw"):
        python = os.path.join(folder, "python" + name[len("pythonw"):])
    return python


_START_ARGUMENTS = {"cwd", "stdin", "stdout", "stderr", "bufsize",
                    "creationflags"}


def _start_if_it_cannot_show_a_window(args, **kwargs):
    """subprocess.Popen for the tests below. A console program gets a
    console window on the desktop unless it is started with no console
    or with a hidden one, and so does a console program that a shell
    without a console starts. A start that could end like that is
    refused here (a shell, another program, any argument that is not
    one of VSSM's own), so that a mistake in the start code fails a
    test and shows nothing."""
    flags = kwargs.get("creationflags", 0)
    # Not assert statements: Python leaves those out when it is run
    # with -O, and this must refuse then too.
    if not (set(kwargs) <= _START_ARGUMENTS
            and args == [_python()]
            and flags & (DETACHED_PROCESS | CREATE_NO_WINDOW)
            and not flags & CREATE_NEW_CONSOLE):
        raise AssertionError("not started, it could show a window: %r %r"
                             % (args, sorted(kwargs.items(), key=str)))
    return _REAL_POPEN(args, **kwargs)


def _end_with_its_children(proc):
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                   capture_output=True, creationflags=CREATE_NO_WINDOW)
    proc.wait(timeout=30)


class TestAProcessTheWindowStarted:
    """Windows only. A real child process, started, written to and read
    by the window's own code."""

    _result = None

    @classmethod
    def result(cls):
        if cls._result is None:
            try:
                cls._result = cls.run()
            except Exception as e:
                # Not started again by the next test.
                cls._result = {"error": e}
        if "error" in cls._result:
            raise AssertionError("the child process did not run to its "
                                 "end") from cls._result["error"]
        return cls._result

    @staticmethod
    def run():
        started = []

        def start(args, **kwargs):
            started.append(_start_if_it_cannot_show_a_window(args, **kwargs))
            return started[-1]

        host = LaunchHost(_python())
        try:
            with _nothing_else_is_started(), _replaced(
                    server_module, LOG=_Quiet(), is_port_free=_port_is_free,
                    subprocess=types.SimpleNamespace(Popen=start)):
                host._launch_server_process()
                proc = host.server_process
                if proc is None:
                    raise AssertionError((host.notices, host.console))
                written = host._send_internal_command(PROGRAM)
                proc.stdin.close()      # end of the program: Python runs it
                lines = host.output_until_the_end(timeout=30)
                code = proc.wait(timeout=30)
                proc.stdout.close()
        finally:
            # Whatever went wrong, and wherever: nothing is left behind,
            # whichever way the window came by its process.
            held = host.server_process
            if not any(held is process for process in started + [None]):
                started.append(held)
            for process in started:
                if process.poll() is None:
                    _end_with_its_children(process)
        return {"written": written, "lines": lines, "code": code,
                "notices": host.notices}

    def test_it_has_no_console(self):
        if not WINDOWS:
            return
        # Both are 0 for a process with no console. With a hidden
        # console they are its code pages (437, 850, ...).
        assert "code pages 0 0\r\n" in self.result()["lines"]

    def test_it_gets_what_vssm_writes(self):
        if not WINDOWS:
            return
        assert self.result()["written"] is True
        assert self.result()["lines"] != []

    def test_it_ends_with_its_own_exit_code(self):
        if not WINDOWS:
            return
        assert self.result()["code"] == 7
        assert self.result()["notices"] == []


class TestWhatVssmWritesToTheServer:
    """The server decodes its input as UTF-8 itself. Written in a
    Windows code page instead, a character the page lacks would become
    the nearest one it has, which in some pages is a line break."""

    def written(self, command, platform=None):
        host = LaunchHost("not started")
        host.server_process = _RunningProcess()
        system = {"sys": _system(platform)} if platform else {}
        with _replaced(server_module, LOG=_Quiet(), **system):
            assert host._send_internal_command(command) is True
        return host.server_process.stdin.getvalue()

    def test_on_windows_a_command_ends_in_a_carriage_return_and_a_line_feed(
            self):
        # The Windows server stops reading commands for good after one
        # that ends in a line feed alone (its code, read).
        assert self.written("/stop", "win32") == b"/stop\r\n"

    def test_on_other_systems_it_ends_in_a_line_feed(self):
        for platform in ("linux", "darwin"):
            assert self.written("/stop", platform) == b"/stop\n"

    def test_a_command_is_written_as_utf_8_and_one_line(self):
        command = "/say \u25d9\u266a caf\u00e9 \uff21my"
        ending = b"\r\n" if WINDOWS else b"\n"
        assert self.written(command) == command.encode("utf-8") + ending

    def test_no_character_in_it_becomes_a_line_break(self):
        text = "".join(chr(code) for code in range(0x20, 0x10000)
                       if not 0xD800 <= code <= 0xDFFF)
        written = self.written("/say " + text)
        assert written.count(b"\n") == 1 and written.endswith(b"\n")
        assert written.count(b"\r") == (1 if WINDOWS else 0)


class TestWhatVssmReadsFromTheServer:
    def test_output_is_split_at_line_feeds_and_read_as_utf_8(self):
        host = LaunchHost("not started")
        host.server_process = _RunningProcess(
            b"caf\xc3\xa9 \xe2\x97\x99\r\n\x81] one\rline\n")
        host.output_queue = queue.Queue()
        with _replaced(server_module, LOG=_Quiet()):
            host._read_output()
        assert host.output_until_the_end() == [
            "caf\u00e9 \u25d9\r\n", "\ufffd] one\rline\n"]


class TestTheHandRunProbe:
    """probe_stdin.py starts a real server "the way VSSM does", to see
    whether it takes commands. It is only worth running if that stays
    true."""

    def tree(self):
        return ast.parse(self.source())

    def source(self):
        with open(os.path.join(ROOT, "probe_stdin.py"), encoding="utf-8") as f:
            return f.read()

    def test_it_takes_its_start_arguments_from_vssm(self):
        imported = [alias.name for node in ast.walk(self.tree())
                    if isinstance(node, ast.ImportFrom)
                    and node.module == "core.server_launch"
                    for alias in node.names]
        assert imported == ["popen_kwargs"]
        starts = [node for node in ast.walk(self.tree())
                  if isinstance(node, ast.Call)
                  and ast.unparse(node.func) == "subprocess.Popen"]
        assert [ast.unparse(node) for node in starts] == [
            "subprocess.Popen([exe], **popen_kwargs(exe, server_dir))"]

    def test_and_puts_nothing_else_under_that_name(self):
        # As far as the text of the file shows it: a def, a class, an
        # assignment, an argument or another import of that name.
        bound = [node for node in ast.walk(self.tree())
                 if (isinstance(node, (ast.FunctionDef, ast.ClassDef))
                     and node.name == "popen_kwargs")
                 or (isinstance(node, ast.Name) and node.id == "popen_kwargs"
                     and not isinstance(node.ctx, ast.Load))
                 or (isinstance(node, ast.arg) and node.arg == "popen_kwargs")
                 or (isinstance(node, ast.alias)
                     and (node.asname or node.name) == "popen_kwargs")]
        assert [ast.unparse(node) for node in bound] == ["popen_kwargs"]

    def test_it_starts_the_file_it_is_given_in_that_files_folder(self):
        assigned = sorted(
            (ast.unparse(node.targets[0]), ast.unparse(node.value))
            for node in ast.walk(self.tree())
            if isinstance(node, ast.Assign) and len(node.targets) == 1
            and ast.unparse(node.targets[0]) in ("exe", "server_dir"))
        assert assigned == [("exe", "sys.argv[1]"),
                            ("server_dir", "os.path.dirname(exe)")]

    def test_it_has_no_flags_of_its_own(self):
        assert "creationflags" not in self.source()


class TestTheModuleStandsAlone:
    """The probe imports core.server_launch. Were that to import
    core.constants, the probe would set up VSSM's log files and hold
    them open beside a running VSSM."""

    def test_it_imports_nothing_else_of_vssm(self):
        path = os.path.join(ROOT, "core", "server_launch.py")
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        own = {"core", "host", "ui", "mods", "backup", "VSSM"}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert node.level == 0, ast.unparse(node)
                assert node.module.split(".")[0] not in own, ast.unparse(node)
            if isinstance(node, ast.Import):
                assert not [alias.name for alias in node.names
                            if alias.name.split(".")[0] in own], (
                                ast.unparse(node))

    def test_importing_it_brings_in_nothing_else_of_vssm(self):
        # The effect itself, however the import would come about, and
        # through whichever of VSSM's packages.
        def ours(name):
            return name.split(".")[0] in ("core", "host", "ui", "mods",
                                          "backup", "VSSM")

        log = server_launch.LOG
        handlers = list(log.handlers)
        saved = {name: module for name, module in sys.modules.items()
                 if ours(name)}
        for name in saved:
            del sys.modules[name]
        try:
            importlib.import_module("core.server_launch")
            loaded = sorted(name for name in sys.modules if ours(name))
            added = [h for h in log.handlers if h not in handlers]
        finally:
            for name in [name for name in sys.modules if ours(name)]:
                del sys.modules[name]
            sys.modules.update(saved)
            for handler in [h for h in log.handlers if h not in handlers]:
                log.removeHandler(handler)
                handler.close()
        assert loaded == ["core", "core.server_launch"]
        assert added == []              # nor does it set up a log file

    def test_its_log_is_still_the_applications_own(self):
        assert server_launch.LOG is core.constants.LOG


# --- the check for a code page that writes characters as line breaks ---

LF, CR = 0x0A, 0x0D
QUESTION_MARK = 0x3F


def _page(**written):
    """A stand-in code page: writes ASCII as it is, the characters
    named (by code unit, as "u25d9=LF") as the byte given, and
    everything else as a question mark."""
    table = {int(key[1:], 16): byte for key, byte in written.items()}

    def convert(code_page, units):
        return bytes(table.get(u, u if u < 0x80 else QUESTION_MARK)
                     for u in units)
    return convert


class TestAPageThatWritesLineBreaks:
    def test_a_character_written_as_a_line_feed(self):
        assert server_launch.page_writes_line_breaks(
            437, convert=_page(u25d9=LF)) is True

    def test_a_character_written_as_a_carriage_return(self):
        assert server_launch.page_writes_line_breaks(
            437, convert=_page(u266a=CR)) is True

    def test_a_page_that_writes_none_so(self):
        assert server_launch.page_writes_line_breaks(
            1252, convert=_page()) is False

    def test_the_real_line_breaks_do_not_count(self):
        # Every page writes a line feed as a line feed. The question is
        # whether anything else comes out as one.
        seen = []

        def convert(code_page, units):
            seen.extend(units)
            return _page()(code_page, units)

        server_launch.page_writes_line_breaks(1252, convert=convert)
        assert LF not in seen and CR not in seen

    def test_every_other_code_unit_is_tried(self):
        seen = set()

        def convert(code_page, units):
            seen.update(units)
            return _page()(code_page, units)

        server_launch.page_writes_line_breaks(1252, convert=convert)
        assert seen == set(range(0x10000)) - {LF, CR}

    def test_a_surrogate_is_tried_alone(self):
        # Two in a row would be read as one character from outside the
        # range, which is not what is asked here.
        seen = []

        def convert(code_page, units):
            seen.extend(units)
            return _page()(code_page, units)

        server_launch.page_writes_line_breaks(1252, convert=convert)
        assert not [(a, b) for a, b in zip(seen, seen[1:])
                    if 0xD800 <= a <= 0xDBFF and 0xDC00 <= b <= 0xDFFF]

    def test_the_page_asked_about_is_the_one_tried(self):
        asked = []

        def convert(code_page, units):
            asked.append(code_page)
            return _page()(code_page, units)

        server_launch.page_writes_line_breaks(874, convert=convert)
        assert set(asked) == {874}

    def test_a_page_that_cannot_be_tried_is_an_error_not_an_answer(self):
        def convert(code_page, units):
            raise OSError("no such page")

        try:
            server_launch.page_writes_line_breaks(99999, convert=convert)
        except OSError:
            return
        raise AssertionError("an answer for a page that could not be tried")

    def test_left_to_itself_it_asks_windows(self):
        # Seen on every system: most of the tests of what Windows
        # answers, below, only run on Windows.
        convert = inspect.signature(
            server_launch.page_writes_line_breaks).parameters["convert"]
        assert convert.default is server_launch._wide_to_multibyte


def _windows_has(code_page):
    import ctypes
    return bool(ctypes.windll.kernel32.IsValidCodePage(code_page))


def _windows_stores(name):
    import winreg
    with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Nls\CodePage") as key:
        return int(winreg.QueryValueEx(key, name)[0])


class TestWindowsOwnPages:
    """Windows only: the conversion is Windows' own, the one the
    server's runtime uses."""

    def unsafe(self, code_page):
        if not WINDOWS or not _windows_has(code_page):
            return None
        return server_launch.page_writes_line_breaks(code_page)

    def test_the_western_oem_pages_write_line_breaks(self):
        assert self.unsafe(437) in (True, None)
        assert self.unsafe(850) in (True, None)

    def test_the_thai_page_writes_line_breaks(self):
        assert self.unsafe(874) in (True, None)

    def test_the_other_ansi_pages_write_none(self):
        for code_page in (932, 936, 949, 950, 1250, 1251, 1252, 1253, 1254,
                          1255, 1256, 1257, 1258):
            assert self.unsafe(code_page) in (False, None), code_page

    def test_utf_8_writes_none(self):
        assert self.unsafe(65001) in (False, None)

    def test_a_page_windows_does_not_have_cannot_be_checked(self):
        if not WINDOWS:
            return
        assert not _windows_has(99999)
        try:
            server_launch.page_writes_line_breaks(99999)
        except OSError:
            return
        raise AssertionError("no error for a page that does not exist")

    def test_this_system_has_a_page_of_its_own(self):
        if not WINDOWS:
            return
        import ctypes
        pages = server_launch.system_ansi_code_pages()
        assert ctypes.windll.kernel32.GetACP() in pages
        assert all(type(page) is int and page > 0 for page in pages)
        assert len(pages) == len(set(pages))

    def test_and_the_one_set_for_the_system_is_among_them(self):
        # A program can be built to run with another page than the
        # system's (python.exe is not). The server is not such a
        # program, so the system's own page has to be looked at too.
        if not WINDOWS:
            return
        assert _windows_stores("ACP") in server_launch.system_ansi_code_pages()

    def test_this_system_has_a_page_for_its_consoles(self):
        if not WINDOWS:
            return
        import ctypes
        pages = server_launch.system_oem_code_pages()
        assert ctypes.windll.kernel32.GetOEMCP() in pages
        assert _windows_stores("OEMCP") in pages
        assert all(type(page) is int and page > 0 for page in pages)
        assert len(pages) == len(set(pages))


class TestTheConversion:
    """Windows only."""

    def test_it_is_what_python_gets_from_windows_for_the_same_text(self):
        if not WINDOWS:
            return
        import codecs
        units = [unit for unit in range(1, 0x10000)
                 if not 0xD800 <= unit <= 0xDFFF]
        text = "".join(map(chr, units))
        for code_page in (437, 1252):
            if not _windows_has(code_page):
                continue
            # "replace" is the one error handler with which Python asks
            # Windows for the nearest character, as the server's
            # runtime does.
            assert (server_launch._wide_to_multibyte(code_page, units)
                    == codecs.code_page_encode(code_page, text, "replace")[0])

    def test_it_sets_nothing_on_the_kernel32_everything_else_uses(self):
        if not WINDOWS:
            return
        import ctypes
        server_launch._wide_to_multibyte(1252, [0x41])
        assert ctypes.windll.kernel32.WideCharToMultiByte.argtypes is None

    def test_it_is_windows_only(self):
        if WINDOWS:
            return
        try:
            server_launch._wide_to_multibyte(1252, [0x41])
        except OSError:
            return
        raise AssertionError("no error where there is no Windows to ask")


def _cannot_be_read():
    raise OSError("not there")


def _is_no_number():
    raise ValueError("not a number")


class _Kernel32:
    """The functions of Windows that give a code page number, with a
    different number each."""
    GetACP = staticmethod(lambda: 1)
    GetOEMCP = staticmethod(lambda: 2)
    GetConsoleCP = staticmethod(lambda: 3)
    GetConsoleOutputCP = staticmethod(lambda: 4)


class _Registry:
    """In place of the winreg module: the one key VSSM reads, with a
    different number under each name, kept as text as Windows keeps
    it."""
    HKEY_LOCAL_MACHINE = "HKLM"
    values = {"ACP": "1252", "OEMCP": "437", "MACCP": "10000"}

    def __init__(self):
        self.opened = []

    def OpenKey(self, root, path):
        self.opened.append((root, path))
        return self

    def __enter__(self):
        return self

    def __exit__(self, *error):
        pass

    def QueryValueEx(self, key, name):
        return self.values[name], 1


class TestWhichPagesCount:
    """system_ansi_code_pages and system_oem_code_pages, with stand-ins
    for the two places each takes its numbers from."""

    def pages(self, stored, running):
        with _replaced(server_launch, LOG=_Quiet(),
                       _registry_ansi_page=stored,
                       _process_ansi_page=running):
            return server_launch.system_ansi_code_pages("win32")

    def console_pages(self, stored, running):
        with _replaced(server_launch, LOG=_Quiet(),
                       _registry_oem_page=stored,
                       _process_oem_page=running):
            return server_launch.system_oem_code_pages("win32")

    def test_each_running_page_is_asked_of_its_own_function(self):
        # Seen on every system, and whatever console the tests run in:
        # in a console on its usual page, the functions that ask about
        # the console give the same number as GetOEMCP.
        import ctypes
        with _replaced(ctypes,
                       windll=types.SimpleNamespace(kernel32=_Kernel32)):
            assert server_launch._process_ansi_page() == 1
            assert server_launch._process_oem_page() == 2

    def test_each_stored_page_is_read_from_its_own_value(self):
        registry = _Registry()
        with _imported_as("winreg", registry):
            ansi = server_launch._registry_ansi_page()
            oem = server_launch._registry_oem_page()
        assert (ansi, oem) == (1252, 437)       # numbers, not text
        assert registry.opened == [
            ("HKLM", "SYSTEM\\CurrentControlSet\\Control\\Nls\\CodePage")] * 2

    def test_the_same_number_twice_is_one_page(self):
        assert self.pages(lambda: 1252, lambda: 1252) == [1252]

    def test_two_numbers_are_two_pages_the_stored_one_first(self):
        assert self.pages(lambda: 874, lambda: 65001) == [874, 65001]
        assert self.pages(lambda: 1252, lambda: 874) == [1252, 874]

    def test_a_number_that_cannot_be_read_is_left_out(self):
        assert self.pages(_cannot_be_read, lambda: 1252) == [1252]
        assert self.pages(lambda: 874, _cannot_be_read) == [874]
        assert self.pages(_is_no_number, lambda: 1252) == [1252]

    def test_neither_can_be_read(self):
        assert self.pages(_cannot_be_read, _cannot_be_read) == []

    def test_that_is_a_debug_line_in_the_log_for_each_not_an_error(self):
        # It happens at every start on such a system.
        log = _Levels()
        with _replaced(server_launch, LOG=log,
                       _registry_ansi_page=_cannot_be_read,
                       _process_ansi_page=_is_no_number):
            server_launch.system_ansi_code_pages("win32")
        assert log.written == ["debug", "debug"]

    def test_zero_is_no_page(self):
        assert self.pages(lambda: 0, lambda: 1252) == [1252]

    def test_the_stored_one_is_what_windows_stores(self):
        if not WINDOWS:
            return
        assert server_launch._registry_ansi_page() == _windows_stores("ACP")

    def test_the_other_is_the_one_this_program_runs_with(self):
        if not WINDOWS:
            return
        import ctypes
        assert (server_launch._process_ansi_page()
                == ctypes.windll.kernel32.GetACP())

    def test_the_pages_for_consoles_are_put_together_the_same_way(self):
        assert self.console_pages(lambda: 437, lambda: 437) == [437]
        assert self.console_pages(lambda: 850, lambda: 437) == [850, 437]
        assert self.console_pages(_cannot_be_read, lambda: 437) == [437]
        assert self.console_pages(lambda: 866, _is_no_number) == [866]
        assert self.console_pages(lambda: 0, _cannot_be_read) == []

    def test_and_are_not_the_ansi_pages(self):
        with _replaced(server_launch,
                       _registry_ansi_page=lambda: 1252,
                       _process_ansi_page=lambda: 1251,
                       _registry_oem_page=lambda: 437,
                       _process_oem_page=lambda: 850):
            assert server_launch.system_ansi_code_pages("win32") == [1252, 1251]
            assert server_launch.system_oem_code_pages("win32") == [437, 850]

    def test_the_stored_console_page_is_what_windows_stores(self):
        if not WINDOWS:
            return
        assert server_launch._registry_oem_page() == _windows_stores("OEMCP")

    def test_the_other_console_page_is_the_running_one(self):
        if not WINDOWS:
            return
        import ctypes
        assert (server_launch._process_oem_page()
                == ctypes.windll.kernel32.GetOEMCP())


class TestOtherSystemsHaveNoSuchPage:
    def test_no_pages_to_check(self):
        for platform in ("linux", "darwin"):
            assert server_launch.system_ansi_code_pages(platform) == []
            assert server_launch.system_oem_code_pages(platform) == []
            for exe in ("VintagestoryServer", "start.sh", "start.bat"):
                assert server_launch.server_code_pages(exe, platform) == []

    def test_and_so_no_warning(self):
        for platform in ("linux", "darwin"):
            for exe in ("VintagestoryServer", "start.sh", "start.bat"):
                assert server_launch.forged_lines_warning(
                    exe, writes_line_breaks=_always,
                    platform=platform) is None


class TestWhichPagesTheServerWritesIn:
    def pages(self, exe):
        with _replaced(
                server_launch,
                system_ansi_code_pages=lambda platform=None: [1252],
                system_oem_code_pages=lambda platform=None: [437]):
            return server_launch.server_code_pages(exe, "win32")

    def test_a_program_started_with_no_console_writes_in_the_ansi_page(self):
        for name in PROGRAMS:
            assert self.pages(name) == [1252], name

    def test_a_script_shares_its_console_and_writes_in_that_ones_page(self):
        for name in SCRIPTS:
            assert self.pages(name) == [437], name

    def test_the_system_asked_about_is_the_one_passed_on(self):
        asked = []

        def pages(platform=None):
            asked.append(platform)
            return []

        with _replaced(server_launch, system_ansi_code_pages=pages,
                       system_oem_code_pages=pages):
            server_launch.server_code_pages("server.exe", "win32")
            server_launch.server_code_pages("start.bat", "win32")
        assert asked == ["win32", "win32"]


def _never(code_page):
    return False


def _always(code_page):
    return True


EXE = "VintagestoryServer.exe"


class TestTheWarning:
    def warning(self, pages, check, exe=EXE):
        with _replaced(server_launch, LOG=_Quiet()):
            return server_launch.forged_lines_warning(
                exe, pages=pages, writes_line_breaks=check, platform="win32")

    def test_none_when_no_page_writes_line_breaks(self):
        assert self.warning([1252], _never) is None

    def test_one_when_the_page_does(self):
        warning = self.warning([874], _always)
        assert warning.startswith("WARNING: ")
        assert "code page 874," in warning

    def test_it_names_only_the_page_that_does(self):
        warning = self.warning([1252, 874], lambda page: page == 874)
        assert "874" in warning and "1252" not in warning
        warning = self.warning([874, 1252], lambda page: page == 874)
        assert "874" in warning and "1252" not in warning

    def test_it_names_each_page_that_does(self):
        assert "code page 874 and 437," in self.warning([874, 437], _always)

    def test_it_says_what_not_to_rely_on(self):
        assert "role-gated custom commands" in self.warning([874], _always)

    def test_it_does_not_say_that_they_are_safe_elsewhere(self):
        # They are not: a real line break in a login name forges lines
        # on every system, however the server is started.
        for exe in (EXE, "start.bat"):
            warning = self.warning([874], _always, exe=exe)
            assert warning.count("role-gated custom commands.") == 1, exe
            # A sentence of its own, with nothing before the advice
            # that narrows it either.
            assert ("lines. Do not rely on role-gated custom commands."
                    in warning), exe

    def test_it_says_that_a_login_name_needs_no_player(self):
        for exe in (EXE, "start.bat"):
            assert ("any program that sends one in a login name"
                    in self.warning([874], _always, exe=exe)), exe

    def test_none_where_there_is_no_page_to_check(self):
        # An empty list is an answer, not a reason to ask the system.
        with _replaced(server_launch,
                       server_code_pages=lambda exe, platform=None: [874]):
            assert self.warning([], _always) is None

    def test_a_page_that_cannot_be_checked_gives_none(self):
        def cannot(code_page):
            raise OSError("no such page")

        def broken(code_page):
            raise ValueError("the check itself broke")

        assert self.warning([99999], cannot) is None
        assert self.warning([99999], broken) is None

    def test_and_a_debug_line_in_the_log_not_an_error(self):
        def cannot(code_page):
            raise OSError("no such page")

        log = _Levels()
        with _replaced(server_launch, LOG=log):
            server_launch.forged_lines_warning(
                EXE, pages=[99999, 99998], writes_line_breaks=cannot,
                platform="win32")
        assert log.written == ["debug", "debug"]

    def test_a_page_that_cannot_be_checked_does_not_hide_one_that_can(self):
        def check(code_page):
            if code_page == 99999:
                raise OSError("no such page")
            return True

        warning = self.warning([99999, 874], check)
        assert "874" in warning and "99999" not in warning

    def test_left_to_itself_it_asks_which_pages_the_server_writes_in(self):
        asked = []

        def pages(exe, platform=None):
            asked.append((exe, platform))
            return [874]

        with _replaced(server_launch, server_code_pages=pages):
            warning = server_launch.forged_lines_warning(
                "the server", writes_line_breaks=_always, platform="win32")
        assert asked == [("the server", "win32")]
        assert "874" in warning

    def test_left_to_itself_it_uses_the_real_check(self):
        # Seen on every system: the test below only runs on Windows.
        check = inspect.signature(
            server_launch.forged_lines_warning).parameters["writes_line_breaks"]
        assert check.default is server_launch.page_writes_line_breaks

    def test_left_to_itself_it_asks_windows_about_a_page(self):
        if not WINDOWS:
            return
        if _windows_has(437):
            assert "437" in server_launch.forged_lines_warning(
                EXE, pages=[437])
        if _windows_has(1252):
            assert server_launch.forged_lines_warning(
                EXE, pages=[1252]) is None

    def test_this_system_gets_the_answer_for_its_own_pages(self):
        for exe, pages in ((EXE, server_launch.system_ansi_code_pages()),
                           ("start.bat",
                            server_launch.system_oem_code_pages())):
            unsafe = [page for page in pages
                      if server_launch.page_writes_line_breaks(page)]
            warning = server_launch.forged_lines_warning(exe)
            if unsafe:
                assert all(str(page) in warning for page in unsafe), exe
            else:
                assert warning is None, exe


class TestTheWarningForAScript:
    """A server started through a script has a hidden console, and
    writes in that console's code page."""

    def warning(self, exe, pages=(437,), check=_always):
        return server_launch.forged_lines_warning(
            exe, pages=list(pages), writes_line_breaks=check,
            platform="win32")

    def test_it_says_that_the_server_is_started_through_a_script(self):
        for name in SCRIPTS:
            warning = self.warning(name)
            assert warning.startswith("WARNING: "), name
            assert "through a script" in warning, name
            assert "In code page 437 the server" in warning, name

    def test_it_says_that_the_script_can_set_another_page(self):
        # VSSM cannot see a chcp line in the script, so it can be wrong
        # about the page in both directions, and says so.
        assert ("code page 437 unless the script sets another"
                in self.warning("start.bat"))

    def test_it_names_each_page_the_console_may_start_with(self):
        warning = self.warning("start.bat", pages=[850, 437])
        assert "code page 850 or 437 unless" in warning
        assert "In code page 850 or 437 the server" in warning

    def test_but_only_a_page_that_writes_line_breaks(self):
        for pages in ([932, 437], [437, 932]):
            warning = self.warning("start.bat", pages=pages,
                                   check=lambda page: page == 437)
            assert "437" in warning and "932" not in warning, pages

    def test_it_says_what_to_choose_in_place_of_the_script(self):
        assert ("choose the server's own program file"
                in self.warning("start.bat"))

    def test_and_what_not_to_rely_on(self):
        assert "role-gated custom commands" in self.warning("start.bat")

    def test_a_program_is_not_told_about_a_script(self):
        for name in PROGRAMS:
            assert "script" not in self.warning(name), name

    def test_none_when_the_consoles_page_writes_no_line_breaks(self):
        assert self.warning("start.bat", pages=[932], check=_never) is None

    def test_left_to_itself_it_asks_about_the_consoles_page(self):
        with _replaced(
                server_launch,
                system_ansi_code_pages=lambda platform=None: [1252],
                system_oem_code_pages=lambda platform=None: [437]):
            script = server_launch.forged_lines_warning(
                "start.bat", writes_line_breaks=lambda page: page == 437,
                platform="win32")
            program = server_launch.forged_lines_warning(
                EXE, writes_line_breaks=lambda page: page == 437,
                platform="win32")
        assert "437" in script and program is None


class TestTheWordingAndTheCrashReport:
    """The crash report guesses at a cause from the console: a line
    that sounds fatal, or else the last line. Neither warning may be
    taken for one."""

    def test_neither_warning_sounds_like_the_cause_of_a_crash(self):
        for exe in (EXE, "start.bat"):
            warning = server_launch.forged_lines_warning(
                exe, pages=[874, 437], writes_line_breaks=_always,
                platform="win32")
            assert crash_report.summarize(
                [warning, "Server process exited."]
                ) == "Server process exited.", exe


class TestTheWindowSaysSo:
    def start(self, tmp_path, warning, log=None, name=EXE, host=None):
        exe = tmp_path / name
        exe.write_bytes(b"")            # never run: Popen is a stand-in
        host = host or LaunchHost(str(exe))
        started = []

        def popen(args, **kwargs):
            started.append(args)
            return _EndedProcess()

        with _nothing_else_is_started(), _replaced(
                server_module, LOG=log or _Quiet(),
                is_port_free=_port_is_free, forged_lines_warning=warning,
                subprocess=types.SimpleNamespace(Popen=popen)):
            host._launch_server_process()
        host.started = started
        return host

    def test_a_warning_goes_to_the_console_once(self, tmp_path):
        host = self.start(tmp_path, lambda exe: "WARNING: lines can be forged")
        assert host.console.count(
            ("warn", "WARNING: lines can be forged")) == 1
        assert [text for _tag, text in host.console].count(
            "WARNING: lines can be forged") == 1

    def test_it_is_asked_for_by_the_program_that_was_started(self, tmp_path):
        asked = []

        def warning(*args, **kwargs):
            asked.append((args, kwargs))

        for name in (EXE, "start.bat"):
            self.start(tmp_path, warning, name=name)
        assert asked == [((str(tmp_path / EXE),), {}),
                         ((str(tmp_path / "start.bat"),), {})]

    def test_no_warning_no_line(self, tmp_path):
        log = _Recorder()
        host = self.start(tmp_path, lambda exe: None, log=log)
        assert [text for _tag, text in host.console
                if text is None or "forged" in text] == []
        assert log.warnings == []           # nor one in the log

    def test_it_comes_after_the_line_that_says_the_server_started(self, tmp_path):
        host = self.start(tmp_path, lambda exe: "WARNING: lines can be forged")
        texts = [text for _tag, text in host.console]
        started = [i for i, text in enumerate(texts)
                   if text.startswith("Server started: ")]
        assert started and started[0] < texts.index(
            "WARNING: lines can be forged")

    def test_a_warning_goes_to_the_application_log_as_well(self, tmp_path):
        log = _Recorder()
        self.start(tmp_path, lambda exe: "WARNING: lines can be forged",
                   log=log)
        assert [message % args for message, args in log.warnings] == [
            "WARNING: lines can be forged"]

    def test_the_window_keeps_the_warning_of_its_last_start_only(
            self, tmp_path):
        def broken(exe):
            raise RuntimeError("the check itself broke")

        # Not the one before either when the check then fails.
        for second in (lambda exe: None, broken):
            host = self.start(tmp_path,
                              lambda exe: "WARNING: lines can be forged")
            assert host._start_warning == "WARNING: lines can be forged"
            host.is_running = False
            self.start(tmp_path, second, host=host)
            assert host.is_running and host.started != []
            assert host._start_warning is None

    def test_a_start_that_is_refused_leaves_the_kept_warning_alone(
            self, tmp_path):
        # It is the warning of the server that runs.
        host = self.start(tmp_path, lambda exe: "WARNING: lines can be forged")
        said = list(host.console)
        self.start(tmp_path, lambda exe: None, host=host)
        assert host.started == [] and host.console == said
        assert host._start_warning == "WARNING: lines can be forged"

    def test_a_check_that_fails_does_not_stop_the_start(self, tmp_path):
        for kind in (RuntimeError, OSError, ValueError, KeyError):
            def broken(exe, kind=kind):
                raise kind("the check itself broke")

            log = _Recorder()
            host = self.start(tmp_path, broken, log=log)
            assert host.is_running, kind
            assert host.output_until_the_end() == []    # the reader started
            assert len(log.exceptions) == 1, kind       # and it is in the log
            assert [text for _tag, text in host.console
                    if "broke" in text or "forged" in text] == [], kind


class CrashHost(LaunchHost):
    """A window that also keeps its console lines the way the real one
    does, and has what its own code for a server that ended, and the
    crash report, ask the window for."""

    scheduled_restart_id = None

    def __init__(self, exe):
        super().__init__(exe)
        self.all_output_lines = []
        self.world_folder_var = _Var("")
        self.autorestart_var = _Var(False)
        self._players = []

    def append_console(self, text, tag="info"):
        super().append_console(text, tag)
        self.all_output_lines.append(("12:00:00", text, tag))

    def cancel_autosave_job(self):
        pass

    def _cancel_cron_schedule(self):
        pass

    def _record_crash(self):
        pass

    def _reset_player_tracking(self):
        pass

    def _discord_on_server_stop(self, reason):
        pass


class TestAServerThatEndsRightAfterTheStart:
    """When the server wrote nothing, the crash report takes the last
    line of the console for its guess at the cause. VSSM's own warning
    about the start is the last line then, and it is not the cause.
    The window's own code for a server that ended runs here, with the
    warning as VSSM words it."""

    def crash(self, tmp_path, name="start.bat", warn=True, server_lines=(),
              tag="info"):
        exe = tmp_path / name
        exe.write_bytes(b"")            # never run: Popen is a stand-in
        host = CrashHost(str(exe))
        warning = server_launch.forged_lines_warning(
            str(exe), pages=[437], writes_line_breaks=_always,
            platform="win32") if warn else None
        reports = []

        def write_report(folder, text):
            reports.append(text)
            return "the report"

        with _nothing_else_is_started(), _replaced(
                server_module, LOG=_Quiet(), is_port_free=_port_is_free,
                forged_lines_warning=lambda exe: warning,
                write_report=write_report,
                find_game_crash_logs=lambda folders, since: [],
                subprocess=types.SimpleNamespace(
                    Popen=lambda args, **kwargs: _EndedProcess())):
            host._launch_server_process()
            host.output_until_the_end()
            for line in server_lines:
                host.append_console(line, tag)
            host._on_process_exit_unexpected()
        return host, reports, warning

    def said_about_the_cause(self, host):
        """The line in the console that names a cause, if there is one,
        and the notice, which there always is."""
        notices = [message for _level, message in host.notices]
        assert len(notices) == 1 and notices[0].startswith("Server crashed")
        return notices + [text for _tag, text in host.console
                          if text.startswith("Likely cause: ")]

    def test_the_warning_is_not_named_as_the_cause(self, tmp_path):
        for name in (EXE, "start.bat"):
            host, _reports, warning = self.crash(tmp_path, name)
            assert ("warn", warning) in host.console, name
            for text in self.said_about_the_cause(host):
                assert "forged" not in text, text

    def test_nor_is_the_line_that_says_the_process_exited(self, tmp_path):
        for warn in (True, False):
            host, _reports, _warning = self.crash(tmp_path, warn=warn)
            assert ("warn", "Server process exited.") in host.console
            for text in self.said_about_the_cause(host):
                assert "process exited" not in text, text

    def test_what_is_named_is_the_line_before_them(self, tmp_path):
        cause = "Server started: " + str(tmp_path / "start.bat")
        for warn in (True, False):
            host, _reports, _warning = self.crash(tmp_path, warn=warn)
            assert self.said_about_the_cause(host) == [
                "Server crashed. Likely cause: " + cause[:120],
                "Likely cause: " + cause], warn

    def test_a_line_of_the_server_still_is(self, tmp_path):
        host, _reports, _warning = self.crash(
            tmp_path, server_lines=["System.IO.IOException: Disk full"])
        said = self.said_about_the_cause(host)
        assert "Likely cause: System.IO.IOException: Disk full" in said
        assert said[0].endswith(
            "Likely cause: System.IO.IOException: Disk full")

    def test_and_so_is_a_warning_of_the_servers_own(self, tmp_path):
        # Two lines of VSSM's are left out, not every line that is
        # shown as a warning.
        line = "[Warning] Could not load mod X"
        tag = server_module.classify_line(line)
        assert tag == "warn"
        host, _reports, _warning = self.crash(
            tmp_path, server_lines=[line], tag=tag)
        assert "Likely cause: " + line in self.said_about_the_cause(host)

    def test_the_report_still_holds_the_warning(self, tmp_path):
        _host, reports, warning = self.crash(tmp_path)
        assert len(reports) == 1
        assert "] " + warning + "\n" in reports[0] + "\n"

    def test_a_start_without_a_warning_is_reported_as_before(self, tmp_path):
        host, reports, _warning = self.crash(tmp_path, warn=False)
        assert len(reports) == 1
        assert ("error", "Crash report saved: the report") in host.console
        self.said_about_the_cause(host)

    def test_the_window_then_holds_no_server(self, tmp_path):
        host, _reports, _warning = self.crash(tmp_path)
        assert not host.is_running and host.server_process is None


class TestWhatTheseTestsCannotStart:
    """The tests above run the window's own start code. Whatever a
    mistake in that code would start must not get as far as the
    desktop of whoever runs them."""

    def test_no_process_through_subprocess(self):
        with _nothing_else_is_started():
            assert subprocess.Popen is _no_start_at_all
        assert subprocess.Popen is _REAL_POPEN

    def test_nor_through_the_os_module(self):
        real = {name: getattr(os, name) for name in _OS_STARTS
                if hasattr(os, name)}
        assert "system" in real and _no_start_at_all not in real.values()
        with _nothing_else_is_started():
            for name in real:
                assert getattr(os, name) is _no_start_at_all, name
        for name, function in real.items():
            assert getattr(os, name) is function, name

    def test_those_are_all_the_ways_this_python_has(self):
        named = {name for name in dir(os) if name.startswith(
            ("system", "startfile", "popen", "spawn", "exec", "posix_spawn",
             "fork"))}
        assert named and named <= set(_OS_STARTS), named - set(_OS_STARTS)

    def test_and_python_reports_each_under_a_name_that_is_refused(self):
        for name in _OS_STARTS:
            if name == "popen":
                continue                # goes through subprocess.Popen
            kind = [kind for kind in ("spawn", "exec", "posix_spawn")
                    if name.startswith(kind)]
            assert "os." + (kind[0] if kind else name) in _START_EVENTS, name

    def test_nor_by_a_name_bound_to_one_of_those_before(self):
        # Python reports such a start before it makes it. Reported by
        # hand here: nothing is started.
        for event in _START_EVENTS:
            with _nothing_else_is_started():
                try:
                    sys.audit(event, "nothing")
                except AssertionError:
                    continue
            raise AssertionError(event + " was let through")

    def test_one_block_inside_another_leaves_the_outer_one_on(self):
        with _nothing_else_is_started():
            with _nothing_else_is_started():
                pass
            assert subprocess.Popen is _no_start_at_all
            assert os.system is _no_start_at_all
            try:
                sys.audit("os.system", "nothing")
            except AssertionError:
                return
        raise AssertionError("the outer block was off")

    def test_outside_a_block_nothing_is_refused(self):
        with _nothing_else_is_started():
            pass
        for event in _START_EVENTS:
            sys.audit(event, "nothing")

    def test_an_error_inside_a_block_ends_it_all_the_same(self):
        try:
            with _nothing_else_is_started():
                raise KeyError("some mistake")
        except KeyError:
            pass
        assert subprocess.Popen is _REAL_POPEN
        assert os.system is not _no_start_at_all
        sys.audit("os.system", "nothing")
