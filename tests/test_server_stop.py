"""How a run of the server ends: a stop, a restart, or the server
ending by itself.

Two timers of the window notice that the server is gone. The exit poll
that stop_server starts looks at the process every 500 ms. The queue
tick reads what the reader thread has queued every 100 ms, and the
last thing it finds there is the end of the output. Either can be
first. A stop is a stop in both orders, and a server that ended by
itself is handled as a crash once.

The window's own code for a start, a stop and a server that ended runs
here. The process, the reader thread, the timers and the clock are
stand-ins, so a test puts every event at the moment it names: nothing
is started and nothing waits.

Times are in ms after the start. The queue ticks fall at 100, 200 and
so on. Stop is pressed at 1030, so the exit poll looks at 1030 (inside
the click), 1530, 2030 and so on.
"""
import ast
import collections
import contextlib
import io
import os
import queue
import threading
import types

import host.server as server_module
from core.custom_commands import ChatCommandDispatcher
from host.server import ServerMixin
from tests.test_host_chat_roles import (OTHER_LINE, StoppableHost, _names_on,
                                        _window_source, chat, joins)
from tests.test_server_launch import (_Recorder, _nothing_else_is_started,
                                      _port_is_free, _replaced)

# What the stand-in clock shows at the start, in seconds.
START = 1_800_000_000.0


class _Var:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


class _Scheduler:
    going = False

    def start(self):
        self.going = True

    def stop(self):
        self.going = False


class _ServerLog:
    """In place of the server log. The window's line handling writes
    each line of the server to it, so a line that is here went through
    that handling and was not only shown."""

    def __init__(self):
        self.lines = []

    def info(self, line, *args, **kwargs):
        self.lines.append(line)


class _Process:
    """What Popen hands back, for a server that is there until the
    test says it ended."""
    def __init__(self):
        self.exit_code = None
        self.outlives_terminate = False
        self.told = []                  # "terminate" and "kill", in order
        self.waits = []                 # the time limit of each wait for it

    def poll(self):
        return self.exit_code

    def wait(self, timeout=None):
        # A wait holds the Tk thread, for as long as its time limit
        # lets it. Kept as well as refused: where the window tells the
        # process to end, it swallows whatever that raises
        # (a_stop_and_nothing_else).
        self.waits.append(timeout)
        assert timeout is not None, "the window waits for the process"
        return self.exit_code

    def terminate(self):
        self.told.append("terminate")
        if not self.outlives_terminate:
            self.exit_code = 1

    def kill(self):
        self.told.append("kill")
        self.exit_code = 1


class _ReaderThread:
    """In place of threading.Thread, for the reader thread of a run. It
    does not run by itself: the test puts the server's lines and the
    end of its output into the run's queue, or lets the thread's own
    code run at a moment it picks (run). To the window it has ended,
    unless the test says it is still at work (alive)."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target, self.args, self.kwargs = target, args, kwargs or {}
        self.alive = False
        self.waits = []                 # how long each wait for it could be
        self.while_waited_for = None

    def start(self):
        pass

    def run(self):
        self.target(*self.args, **self.kwargs)

    def is_alive(self):
        return self.alive

    def join(self, timeout=None):
        self.waits.append(timeout)
        if self.while_waited_for:
            self.while_waited_for()


class RunHost(StoppableHost):
    """Enough of the window for its own start, stop, restart and crash
    code to run on the clock of FakeHost. It keeps what the tests ask
    about afterwards."""

    CRASH_LIMIT = 3
    CRASH_WINDOW_SECS = 600

    def __init__(self, autorestart=False, stop_backup=False, timeout="30"):
        super().__init__()
        self.is_running = False         # FakeHost begins with a server on
        self._world_edit_in_progress = False
        self._crash_times = collections.deque()
        self._backup_manager = types.SimpleNamespace(in_progress=False)
        self._autorun_scheduler = _Scheduler()
        # Never run: Popen is a stand-in. The window only asks whether
        # the file is there.
        self.server_path_var = _Var(os.path.abspath(__file__))
        self.backup_before_start_var = _Var(False)
        self.backup_before_stop_var = _Var(stop_backup)
        self.check_players_before_shutdown_var = _Var(False)
        self.shutdown_timeout_var = _Var(timeout)
        self.autorestart_var = _Var(autorestart)
        self.savegame_locked_until = 0
        self.processes = []             # one per start
        self.outputs = []               # the queue each one's reader fills
        self.readers = []               # and that reader thread
        self.console = []
        self.server_log = _ServerLog()
        self.notices = []
        self.stop_posts = []            # why the Discord hook was called
        self.crash_reports = 0
        self.crashes_counted = 0
        self.stop_backups = []          # being taken: call one to end it
        self.done = []                  # what a stop was asked to do after
        self.buttons = self.status = None   # as the window shows them
        self.timers_on = set()          # the autosave and the cron timer
        self.totals_saved = 0

    # --- stand-ins for the window ------------------------------------
    def append_console(self, text, tag="info"):
        self.console.append(text)

    def _notify(self, message, level="info", duration_ms=2500):
        self.notices.append(message)

    def _update_buttons_running(self, running, shutting_down=False):
        self.buttons = (running, shutting_down)

    def _set_status(self, status_text, dot="off"):
        self.status = (status_text, dot)

    def cancel_autosave_job(self):
        self.timers_on.discard("autosave")

    def _cancel_cron_schedule(self):
        self.timers_on.discard("cron")

    def _persist_player_totals(self):
        self.totals_saved += 1

    def _discord_on_server_start(self):
        pass

    def _discord_on_server_stop(self, reason):
        self.stop_posts.append(reason)

    def _schedule_autosave(self):
        self.timers_on.add("autosave")

    def _apply_cron_schedule(self):
        self.timers_on.add("cron")

    def _write_crash_report(self, started, proc):
        self.crash_reports += 1

    def _record_crash(self):
        self.crashes_counted += 1
        ServerMixin._record_crash(self)

    def _savegame_lock_status(self):
        if self._now_ms < self.savegame_locked_until:
            return ["world.vcdbs"], []
        return [], []

    def _start_async_backup(self, on_done=None, **how):
        self.stop_backups.append(on_done)

    # --- stand-ins for the server ------------------------------------
    def popen(self, args, **kwargs):
        self.processes.append(_Process())
        return self.processes[-1]

    def reader_thread(self, **how):
        self.readers.append(_ReaderThread(**how))
        return self.readers[-1]

    def _launch_server_process(self):
        started = len(self.processes)
        super()._launch_server_process()
        if len(self.processes) > started:
            # The window's queue of this run. Its reader thread is
            # handed the same one.
            self.outputs.append(self.output_queue)

    def clock(self):
        return START + self._now_ms / 1000.0

    # --- driving the test --------------------------------------------
    def at(self, ms):
        """The clock runs to `ms`. Each timer runs with the clock at
        the moment it was due: stop_server reads it for its timeout."""
        assert ms >= self._now_ms, (ms, self._now_ms)
        while True:
            due = [job[0] for job in self._jobs if job[0] <= ms]
            if not due:
                break
            self.advance(max(0, min(due) - self._now_ms))
        self.advance(ms - self._now_ms)

    def process_ends(self, exit_code=0):
        self.processes[-1].exit_code = exit_code

    def server_writes(self, *lines, run=-1):
        for line in lines:
            self.outputs[run].put(line + "\n")

    def output_ends(self, run=-1):
        self.outputs[run].put(None)

    def stop(self):
        """Stop is pressed."""
        self.stop_server(on_done=lambda: self.done.append("done"))

    # --- what the tests ask ------------------------------------------
    def said(self, text):
        return self.console.count(text)

    def handled(self):
        """The server's lines that went through the window's line
        handling, in order."""
        return self.server_log.lines

    def queue_ticks_waiting(self):
        return len([job for job in self._jobs
                    if getattr(job[1], "__name__", "") == "_process_queue"])

    def crash_handling(self):
        """Everything the window does for a server that ended by
        itself, counted."""
        return {"Server process exited.": self.said("Server process exited."),
                "crash reports": self.crash_reports,
                "crashes counted": self.crashes_counted,
                "Discord told of a crash": self.stop_posts.count("crash"),
                "auto-restart announced": len(
                    [text for text in self.console
                     if text.startswith("Auto-restart")])}


NO_CRASH_HANDLING = {"Server process exited.": 0, "crash reports": 0,
                     "crashes counted": 0, "Discord told of a crash": 0,
                     "auto-restart announced": 0}
ONE_CRASH_HANDLED = {"Server process exited.": 1, "crash reports": 1,
                     "crashes counted": 1, "Discord told of a crash": 1}


def shown_as_off(host):
    """Buttons and status line as with no server, and neither the
    autosave nor the cron timer left on."""
    return ((host.buttons, host.status, host.timers_on)
            == ((False, False), ("OFFLINE", "off"), set()))


def a_stop_and_nothing_else(host, case=None):
    """The run ended as the one stop that was asked for."""
    assert host.crash_handling() == NO_CRASH_HANDLING, case
    assert shown_as_off(host), (case, host.buttons, host.status,
                                host.timers_on)
    assert not host._autorun_scheduler.going and host.totals_saved, case
    assert host.said("Server stopped.") == 1, case
    assert host.stop_posts == ["stop"], case
    assert len(host.processes) == 1, case   # nothing was started again
    assert (host.is_running, host._shutdown_in_progress,
            host.server_process) == (False, False, None), case
    assert host.queue_ticks_waiting() == 0, case
    assert host.notices == [], case
    # No wait for the process, with a time limit or without one,
    # swallowed or not: a stop looks at it (poll) and comes back later.
    assert [process.waits for process in host.processes
            if process.waits] == [], case
    return True


class _TheLogOfTheMoment:
    """In place of the application log in VSSM.py: whatever host.server
    logs to when the call is made, so that an error the window's own
    closing code swallows is seen like any other (a_started_server)."""

    def __getattr__(self, level):
        return getattr(server_module.LOG, level)


def _window_method(name):
    """A method of the window, compiled on its own. What it asks the
    user is answered with yes. It must be the one the window has: the
    only one of that name in the class, and nothing else in VSSM.py may
    bear that name but the places that read it (self.name). Anything
    else could put another function in its place: an assignment in the
    class or from outside it, a del, a string handed to setattr."""
    tree = _window_source()
    found = [item for node in ast.walk(tree)
             if isinstance(node, ast.ClassDef)
             and node.name == "ServerManagerApp"
             for item in ast.walk(node)
             if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
             and item.name == name]
    assert len(found) == 1 and isinstance(found[0], ast.FunctionDef), \
        "%s: %d definitions in ServerManagerApp" % (name, len(found))
    elsewhere = [getattr(node, "lineno", 0) for node in ast.walk(tree)
                 if name in _names_on(node) and node is not found[0]
                 and not (isinstance(node, ast.Attribute)
                          and isinstance(node.ctx, ast.Load))]
    assert elsewhere == [], "%s is also named in VSSM.py, line %s" % (
        name, elsewhere)
    scope = {"LOG": _TheLogOfTheMoment(),
             "messagebox": types.SimpleNamespace(
                 askokcancel=lambda *args, **how: True)}
    exec(compile(ast.Module(body=found, type_ignores=[]), "VSSM.py", "exec"),
         scope)
    return scope[name]


class ClosableHost(RunHost):
    """A window that can be closed with its own code. That code is
    looked up when it is called: if it cannot be found, the tests that
    close a window fail and no other."""

    def __init__(self, **options):
        super().__init__(**options)
        self.destroyed = 0
        self._chat_store = types.SimpleNamespace(flush=lambda: None)

    def on_closing(self):
        return _window_method("on_closing")(self)

    def _final_destroy(self):
        return _window_method("_final_destroy")(self)

    def _save_window_layout(self):
        pass

    def _cancel_restart_warnings(self):
        pass

    def _cancel_deferred_restart_wait(self):
        pass

    def _discord_flush_on_exit(self):
        pass

    def destroy(self):
        self.destroyed += 1
        del self._jobs[:]           # its timers go with the window


@contextlib.contextmanager
def a_started_server(window=RunHost, log=None, **options):
    """A window whose server was started at 0, handed over at 1000.
    Anything the window's code logs as an error it swallowed fails the
    test, unless the test brings the log and looks at it itself."""
    host = window(**options)
    looked_at_here = log is None
    if looked_at_here:
        log = _Recorder()
    with _nothing_else_is_started(), _replaced(
            server_module, LOG=log, SERVER_LOG=host.server_log,
            subprocess=types.SimpleNamespace(Popen=host.popen),
            threading=types.SimpleNamespace(Thread=host.reader_thread),
            time=types.SimpleNamespace(time=host.clock),
            popen_kwargs=lambda exe, server_dir: {},
            find_vs_port=lambda server_dir: 42420,
            is_port_free=_port_is_free,
            forged_lines_warning=lambda exe: None):
        host.start_server()
        assert host.is_running and len(host.processes) == 1
        assert (host.buttons, host.status) == ((True, False),
                                               ("ONLINE", "online"))
        assert host.timers_on == {"autosave", "cron"}
        assert host._autorun_scheduler.going
        host.at(1000)
        # queue_ticks_waiting knows the tick by its name only.
        assert host.queue_ticks_waiting() == 1, "the queue tick is not seen"
        yield host
    if looked_at_here:
        assert log.exceptions == [] and log.errors == [], (log.exceptions,
                                                           log.errors)


class TestAStopTheExitPollSeesFirst:
    """The exit poll finds the process gone before the queue tick has
    read the end of the output. The window used to handle that end as
    a crash: a crash report, a counted crash and, with auto-restart on,
    the server started again five seconds after Stop."""

    def test_the_end_of_the_output_left_in_the_queue_is_not_a_crash(self):
        for autorestart in (True, False):
            with a_started_server(autorestart=autorestart) as host:
                host.at(1030)
                host.stop()
                host.at(1510)
                host.process_ends()
                host.at(1520)
                host.output_ends()
                host.at(9000)       # the poll at 1530, the tick at 1600,
                #                     and the five seconds of auto-restart
                assert a_stop_and_nothing_else(host, autorestart)
                assert host.done == ["done"], autorestart

    def test_nor_is_one_that_comes_in_just_after_the_stop(self):
        with a_started_server(autorestart=True) as host:
            host.at(1030)
            host.stop()
            host.at(1510)
            host.process_ends()
            host.at(1560)           # after the poll at 1530
            host.output_ends()
            host.at(9000)
            assert a_stop_and_nothing_else(host)
            assert host.done == ["done"]

    def test_nor_when_the_server_had_ended_just_before_stop_was_pressed(self):
        with a_started_server(autorestart=True) as host:
            host.at(1010)
            host.process_ends()
            host.at(1020)
            host.output_ends()
            host.at(1030)
            host.stop()             # the poll inside the click sees it gone
            assert host.said("Server stopped.") == 1
            host.at(9000)
            assert a_stop_and_nothing_else(host)
            assert host.done == ["done"]

    def test_nor_when_the_server_had_to_be_killed(self):
        # It takes no /stop and outlives terminate. (On Windows
        # terminate and kill are the same call; elsewhere they are not.)
        with a_started_server(autorestart=True, timeout="5") as host:
            host.processes[0].outlives_terminate = True
            host.at(1030)
            host.stop()
            host.at(9540)           # terminate at 6530, kill at 9530
            assert host.processes[0].told == ["terminate", "kill"]
            assert host.said("Sent SIGTERM.") == 1
            assert host.said("Server stopped.") == 1
            host.at(9550)
            host.output_ends()
            host.at(20000)
            assert a_stop_and_nothing_else(host)
            assert host.done == ["done"]

    def test_nor_while_the_stop_backup_is_being_taken(self):
        with a_started_server(autorestart=True, stop_backup=True) as host:
            host.at(1030)
            host.stop()
            host.at(1510)
            host.process_ends()
            host.at(1520)
            host.output_ends()
            host.at(5000)           # the tick at 1600 falls in the backup
            assert len(host.stop_backups) == 1 and host.done == []
            host.stop_backups.pop()(True)
            host.at(12000)
            assert a_stop_and_nothing_else(host)
            assert host.done == ["done"]

    def test_and_that_backup_is_not_taken_again_at_the_next_stop(self):
        # when the setting has been taken back in between
        with a_started_server(stop_backup=True) as host:
            host.at(1030)
            host.stop()
            host.at(1510)
            host.process_ends()
            host.at(1520)
            host.output_ends()
            host.at(2000)
            host.stop_backups.pop()(True)
            host.backup_before_stop_var = _Var(False)
            host.at(3000)
            host.start_server()
            host.at(4030)
            host.stop()
            host.at(4510)
            host.process_ends()
            host.at(4520)
            host.output_ends()
            host.at(20000)
            assert host.stop_backups == [] and host.done == ["done", "done"]
            assert host.said("Server stopped.") == 2

    def test_two_such_stops_do_not_use_up_the_crash_limit(self):
        # Auto-restart gives up at the third crash in ten minutes. It
        # is off until the two stops are over, so that on a window that
        # takes them for crashes this fails at the count, not at a
        # server that auto-restart brought back.
        with a_started_server() as host:
            for stop_at in (1030, 21030):
                host.at(stop_at)
                host.stop()
                host.at(stop_at + 480)
                host.process_ends()
                host.at(stop_at + 490)
                host.output_ends()
                host.at(stop_at + 9970)     # 30 ms off the next stop's poll
                host.start_server()
                assert host.is_running, stop_at
            host.autorestart_var = _Var(True)
            host.at(41110)
            host.process_ends(1)    # and now it does crash
            host.at(41120)
            host.output_ends()
            host.at(60000)
            assert host.crashes_counted == 1
            assert host.is_running and len(host.processes) == 4
            assert host.said("Server process exited.") == 1

    def test_nor_when_it_had_ended_long_before_and_its_output_ends_after(self):
        # Something the server started still holds its output.
        with a_started_server(autorestart=True) as host:
            host.readers[0].alive = True
            host.at(1110)
            host.process_ends()
            host.at(3030)
            host.stop()             # the poll inside the click sees it gone
            assert host.said("Server stopped.") == 1
            host.at(3050)
            host.output_ends()      # before the tick at 3100
            host.at(12000)
            assert a_stop_and_nothing_else(host)
            assert host.done == ["done"]

    def test_nor_when_start_is_pressed_right_after(self):
        # Before and after the old run's last queue tick.
        for start_at in (1560, 1650):
            with a_started_server(autorestart=True) as host:
                host.at(1030)
                host.stop()
                host.at(1510)
                host.process_ends()
                host.at(1520)
                host.output_ends()
                host.at(start_at)
                assert host.said("Server stopped.") == 1, start_at
                host.start_server()
                host.server_writes(OTHER_LINE)
                host.at(9000)
                assert host.crash_handling() == NO_CRASH_HANDLING, start_at
                assert host.stop_posts == ["stop"], start_at
                assert host.is_running and len(host.processes) == 2, start_at
                assert host.queue_ticks_waiting() == 1, start_at
                assert host.said(OTHER_LINE) == 1, start_at


class TestAStopTheQueueTickSeesFirst:
    """The order that was always handled as a stop. The queue tick
    reads the end of the output while the stop is on; the exit poll
    then finds the process gone and finalizes the stop."""

    def test_it_is_one_stop(self):
        with a_started_server(autorestart=True) as host:
            host.at(1030)
            host.stop()
            host.at(1110)
            host.process_ends()
            host.at(1120)
            host.output_ends()
            host.at(1400)           # the tick at 1200 has read the end
            assert host.outputs[0].empty()
            assert host.said("Server stopped.") == 0 and host.done == []
            assert host._shutdown_in_progress
            host.at(9000)           # the poll at 1530
            assert a_stop_and_nothing_else(host)
            assert host.done == ["done"]

    def test_a_process_that_outlives_its_output_is_waited_for(self):
        with a_started_server(autorestart=True) as host:
            host.at(1030)
            host.stop()
            host.at(1510)
            host.output_ends()
            host.at(1560)           # the poll at 1530 saw it running
            host.process_ends()
            host.at(1700)           # the tick at 1600 has read the end
            assert host.outputs[0].empty()
            assert host.said("Server stopped.") == 0 and host.done == []
            host.at(9000)           # the poll at 2030
            assert a_stop_and_nothing_else(host)
            assert host.done == ["done"]

    def test_what_the_server_writes_while_it_stops_is_shown_as_it_comes(self):
        # Not held back until the stop is finalized: a server can take
        # the whole timeout to save and end.
        with a_started_server(timeout="30") as host:
            host.at(1030)
            host.stop()
            for written_at in (1110, 5110, 20110):
                host.at(written_at)
                host.server_writes("saving, %d" % written_at)
                host.at(written_at + 100)   # one queue tick later
                assert host.said("saving, %d" % written_at) == 1, written_at
                assert host.said("Server stopped.") == 0, written_at
            host.at(25110)
            host.process_ends()
            host.at(25120)
            host.output_ends()
            host.at(25250)                  # the tick at 25200 read the end
            assert host.outputs[0].empty()
            assert host.said("Server stopped.") == 0
            host.at(30000)                  # the poll at 25530
            assert a_stop_and_nothing_else(host)
            assert host.done == ["done"]


class TestTheLastLinesOfAStoppedServer:
    """What the server wrote last can still be in the queue when the
    exit poll finalizes the stop."""

    def test_they_are_shown_before_the_stop_and_nobody_stays_listed(self):
        for end_of_output_at in (1520, 1700):
            with a_started_server() as host:
                host.at(1030)
                host.stop()
                host.at(1505)
                host.server_writes(joins("Bob"), OTHER_LINE)
                host.at(1510)
                host.process_ends()
                host.at(end_of_output_at)
                host.output_ends()
                host.at(3000)
                assert a_stop_and_nothing_else(host, end_of_output_at)
                assert host.said(joins("Bob")) == 1, end_of_output_at
                assert host.said(OTHER_LINE) == 1, end_of_output_at
                assert (host.console.index(joins("Bob"))
                        < host.console.index(OTHER_LINE)
                        < host.console.index("Server stopped.")), \
                    end_of_output_at
                # Handled like any line of the server, not only shown.
                assert host.handled() == [joins("Bob"), OTHER_LINE], \
                    end_of_output_at
                assert host._players == [], end_of_output_at
                assert host._player_timers.active_players() == [], \
                    end_of_output_at

    def test_a_line_that_comes_in_after_the_stop_lists_nobody(self):
        with a_started_server() as host:
            host.at(1030)
            host.stop()
            host.at(1510)
            host.process_ends()
            host.at(1550)           # after the poll at 1530
            host.server_writes(joins("Bob"))
            host.at(3000)
            assert host._players == []
            assert host._player_timers.active_players() == []
            host.start_server()     # nor in the next run
            host.at(6000)
            assert host._players == []
            assert host._player_timers.active_players() == []


class TestTheReaderThread:
    """The reader thread of a run can be a few lines behind its
    process. It ends by itself once the process is gone, unless another
    process holds the server's output."""

    def test_one_that_has_ended_is_not_waited_for(self):
        with a_started_server() as host:
            host.at(1030)
            host.stop()
            host.at(1510)
            host.process_ends()
            host.at(1520)
            host.output_ends()
            host.at(3000)
            assert a_stop_and_nothing_else(host)
            assert host.readers[0].waits == []

    def test_the_lines_it_still_has_are_shown_before_the_stop(self):
        with a_started_server() as host:
            reader = host.readers[0]

            def hands_over_the_rest():
                host.server_writes(joins("Bob"), OTHER_LINE)
                host.output_ends()
                reader.alive = False

            reader.alive, reader.while_waited_for = True, hands_over_the_rest
            host.at(1030)
            host.stop()
            host.at(1510)
            host.process_ends()
            host.at(3000)
            assert a_stop_and_nothing_else(host)
            assert host.said(joins("Bob")) == 1 and host.said(OTHER_LINE) == 1
            assert (host.console.index(joins("Bob"))
                    < host.console.index(OTHER_LINE)
                    < host.console.index("Server stopped."))
            assert host._players == []
            assert host._player_timers.active_players() == []
            # One wait, of one queue tick: a shorter one would lose the
            # lines of a thread that is that far behind.
            assert reader.waits == [0.1]

    def test_one_that_never_ends_does_not_hold_the_stop_up(self):
        with a_started_server() as host:
            reader = host.readers[0]
            reader.alive = True         # something else holds the output
            host.at(1030)
            host.stop()
            host.at(1510)
            host.process_ends()
            host.at(1530)
            assert host.said("Server stopped.") == 1 and host.done == ["done"]
            # Waited for once at most, and never without a limit.
            assert len(reader.waits) <= 1
            assert all(wait is not None and 0 < wait <= 0.1
                       for wait in reader.waits)
            host.server_writes(joins("Bob"))    # what it hands over later
            host.at(3000)
            assert a_stop_and_nothing_else(host)
            assert host._players == [] and host.said(joins("Bob")) == 0

    def test_one_that_gets_going_late_still_reads_its_own_run(self):
        # However late the thread comes to run, it reads the process
        # it was started for and fills that run's queue: nothing of it
        # reaches a later run.
        with a_started_server() as host:
            host.processes[0].stdout = io.BytesIO(b"a line of the old run\n")
            host.at(1030)
            host.stop()
            host.at(1510)
            host.process_ends()
            host.at(1530)
            assert host.said("Server stopped.") == 1
            host.start_server()
            new_output = io.BytesIO(b"a line of the new run\n")
            host.processes[1].stdout = new_output
            host.readers[0].run()       # only now, in the next run
            assert new_output.tell() == 0       # left to its own reader
            assert list(host.outputs[0].queue) == ["a line of the old run\n",
                                                   None]
            host.at(3000)
            assert host.said("a line of the old run") == 0
            assert host.crash_handling() == NO_CRASH_HANDLING
            assert host.is_running and len(host.processes) == 2
            assert host.queue_ticks_waiting() == 1

    def test_what_one_that_never_ends_handed_over_before_is_still_shown(self):
        with a_started_server() as host:
            reader = host.readers[0]
            reader.alive = True         # something else holds the output
            host.at(1030)
            host.stop()
            host.at(1505)
            host.server_writes(joins("Bob"), OTHER_LINE)
            host.at(1510)
            host.process_ends()
            host.at(3000)
            assert a_stop_and_nothing_else(host)
            assert host.said(joins("Bob")) == 1 and host.said(OTHER_LINE) == 1
            assert (host.console.index(joins("Bob"))
                    < host.console.index(OTHER_LINE)
                    < host.console.index("Server stopped."))
            assert host._players == []
            assert host._player_timers.active_players() == []

    def test_what_its_own_code_reads_is_shown_in_its_run(self):
        # The thread's own code fills the queue here, not the test: the
        # queue it was started with is the one its run's tick reads.
        with a_started_server() as host:
            host.processes[0].stdout = io.BytesIO(b"a line\nand its last\n")
            host.readers[0].run()
            host.process_ends(1)
            host.at(1100)
            assert host.said("a line") == 1 and host.said("and its last") == 1
            crash = host.crash_handling()
            assert crash.pop("auto-restart announced") == 0
            assert crash == ONE_CRASH_HANDLED

    def test_the_one_waited_for_is_that_of_the_run_that_is_stopping(self):
        # Not the first run's: what the window keeps about a run is
        # put in again at every start.
        with a_started_server() as host:
            host.at(1030)
            host.stop()
            host.at(1510)
            host.process_ends()
            host.at(1520)
            host.output_ends()
            host.at(2000)
            host.start_server()
            reader = host.readers[1]

            def hands_over_the_rest():
                host.server_writes(OTHER_LINE)
                host.output_ends()
                reader.alive = False

            reader.alive, reader.while_waited_for = True, hands_over_the_rest
            host.at(3030)
            host.stop()
            host.at(3505)
            host.server_writes(joins("Bob"))
            host.at(3510)
            host.process_ends()
            host.at(9000)
            assert host.readers[0].waits == [] and reader.waits == [0.1]
            assert host.handled() == [joins("Bob"), OTHER_LINE]
            assert host.console[-2:] == [OTHER_LINE, "Server stopped."]
            assert host.said("Server stopped.") == 2
            assert host.crash_handling() == NO_CRASH_HANDLING
            assert host._players == [] and host.queue_ticks_waiting() == 0

    def test_nor_does_one_that_never_ends_when_the_server_had_to_be_killed(
            self):
        # How a reader thread comes to never end: the server is a
        # script, the kill ends the script, and the program it started
        # still holds the output.
        with a_started_server(timeout="5") as host:
            reader = host.readers[0]
            reader.alive = True
            host.processes[0].outlives_terminate = True
            host.at(1030)
            host.stop()
            host.at(9540)           # terminate at 6530, kill at 9530
            assert host.processes[0].told == ["terminate", "kill"]
            assert host.said("Server stopped.") == 1 and host.done == ["done"]
            assert reader.waits == [0.1]
            host.at(20000)
            assert a_stop_and_nothing_else(host)

    def test_a_wait_for_it_that_fails_does_not_keep_the_stop_from_ending(self):
        def fails():
            raise RuntimeError("cannot wait")

        log = _Recorder()
        with a_started_server(log=log, autorestart=True) as host:
            reader = host.readers[0]
            reader.alive, reader.while_waited_for = True, fails
            host.at(1030)
            host.stop()
            host.at(1505)
            host.server_writes(joins("Bob"), OTHER_LINE)
            host.at(1510)
            host.process_ends()
            host.at(1560)           # after the poll at 1530
            host.output_ends()
            host.at(9000)
            assert a_stop_and_nothing_else(host)
            assert host.done == ["done"]
            # What was queued by then is still read.
            assert host.handled() == [joins("Bob"), OTHER_LINE]
            assert (host.console.index(OTHER_LINE)
                    < host.console.index("Server stopped."))
        assert [message for message, _args in log.exceptions] == [
            "waiting for the stopped server's output failed"]
        assert log.errors == []

    def test_nor_does_a_failure_to_read_what_it_queued(self):
        class Host(RunHost):
            reading_fails = False

            def _handle_queued_output(self, run_queue):
                if self.reading_fails:
                    raise RuntimeError("cannot read")
                return super()._handle_queued_output(run_queue)

        log = _Recorder()
        with a_started_server(Host, log=log, autorestart=True) as host:
            host.at(1030)
            host.stop()
            host.at(1510)
            host.process_ends()
            host.at(1520)
            host.output_ends()
            host.reading_fails = True       # from the poll at 1530 on
            host.at(9000)
            assert a_stop_and_nothing_else(host)
            assert host.done == ["done"]
        assert [message for message, _args in log.exceptions] == [
            "handling the stopped server's last output failed"]
        assert log.errors == []


def a_restart(host, lines=()):
    """Restart is pressed now; the exit poll sees the end first."""
    pressed = host._now_ms
    host._do_restart_now()
    host.at(pressed + 470)
    host.server_writes(*lines)
    host.at(pressed + 480)
    host.process_ends()
    host.at(pressed + 490)
    host.output_ends()
    host.at(pressed + 500)      # the poll: the stop, and the start


class TestARestart:
    """A restart is a stop with a start right behind it. When the exit
    poll sees the end first, the start comes while the old run's queue
    tick is still waiting."""

    def test_the_old_runs_queue_tick_does_not_go_on_beside_the_new_one(self):
        with a_started_server() as host:
            for nth in range(1, 6):
                host.at(host._now_ms + 30)
                a_restart(host)
                assert host.is_running and len(host.processes) == nth + 1
                host.at(host._now_ms + 500)
                assert host.queue_ticks_waiting() == 1, "restart %d" % nth
            assert host.crash_handling() == NO_CRASH_HANDLING
            assert host.said("Server stopped.") == 5

    def test_nor_while_the_new_runs_reader_thread_is_at_work(self):
        # As it is for as long as a server runs.
        with a_started_server() as host:
            host.at(1030)
            a_restart(host)
            host.readers[1].alive = True
            host.at(3000)
            assert host.is_running and host.queue_ticks_waiting() == 1

    def test_a_line_of_the_new_run_is_handled_once(self):
        with a_started_server() as host:
            host.at(1030)
            a_restart(host)
            host.server_writes(OTHER_LINE)
            host.at(3000)
            assert host.said(OTHER_LINE) == 1
            assert host.handled() == [OTHER_LINE]

    def test_the_last_lines_of_the_old_run_are_not_lost(self):
        with a_started_server() as host:
            host.at(1030)
            a_restart(host, lines=(joins("Bob"), OTHER_LINE))
            host.at(3000)
            assert host.said(joins("Bob")) == 1
            assert host.said(OTHER_LINE) == 1
            assert (host.console.index(OTHER_LINE)
                    < host.console.index("Server stopped."))
            assert host._players == []      # Bob was in the old run
            assert host._player_timers.active_players() == []

    def test_what_a_restart_does_after_its_stop_is_not_done_after_a_later_stop(
            self):
        # The start, that is: what a stop was asked to do after it is
        # done once and then forgotten.
        with a_started_server() as host:
            host.at(1030)
            a_restart(host)
            assert host.is_running and len(host.processes) == 2
            host.at(3030)
            host.stop()
            host.at(3510)
            host.process_ends()
            host.at(3520)
            host.output_ends()
            host.at(20000)
            assert not host.is_running and len(host.processes) == 2
            assert host.done == ["done"] and host.notices == []
            assert host.said("Server stopped.") == 2

    def test_a_savegame_that_is_still_locked_does_not_make_it_a_crash(self):
        # With auto-restart off as well.
        for autorestart in (True, False):
            with a_started_server(autorestart=autorestart) as host:
                host.savegame_locked_until = 2500
                host.at(1030)
                host._do_restart_now()
                host.at(1510)
                host.process_ends()
                host.at(1520)
                host.output_ends()
                host.at(2000)       # the tick at 1600 falls in the wait
                assert not host.is_running and len(host.processes) == 1
                host.at(12000)      # started at 2530
                assert host.crash_handling() == NO_CRASH_HANDLING, autorestart
                assert host.said("Server stopped.") == 1, autorestart
                assert host.stop_posts == ["stop"], autorestart
                assert host.is_running and len(host.processes) == 2
                assert host.queue_ticks_waiting() == 1, autorestart

    def test_a_backup_before_the_start_does_not_make_it_a_crash(self):
        # (stop_backups holds every backup the window asked for, this
        # one included.)
        with a_started_server(autorestart=True) as host:
            host.backup_before_start_var = _Var(True)
            host.at(1030)
            host._do_restart_now()
            host.at(1510)
            host.process_ends()
            host.at(1520)
            host.output_ends()
            host.at(4000)           # the tick at 1600 falls in the backup
            assert not host.is_running and len(host.stop_backups) == 1
            host.stop_backups.pop()(True)       # done: now the start
            assert host.is_running and len(host.processes) == 2
            host.at(12000)
            assert host.crash_handling() == NO_CRASH_HANDLING
            assert host.said("Server stopped.") == 1
            assert host.stop_posts == ["stop"]
            assert host.is_running and len(host.processes) == 2
            assert host.stop_backups == []      # nor a second start
            assert host.queue_ticks_waiting() == 1

    def test_a_stop_backup_before_the_start_does_not_make_it_a_crash(self):
        with a_started_server(autorestart=True, stop_backup=True) as host:
            host.at(1030)
            host._do_restart_now()
            host.at(1510)
            host.process_ends()
            host.at(1520)
            host.output_ends()
            host.at(4000)           # the tick at 1600 falls in the backup
            assert not host.is_running and len(host.stop_backups) == 1
            host.stop_backups.pop()(True)       # done: now the start
            assert host.is_running and len(host.processes) == 2
            host.at(12000)
            assert host.crash_handling() == NO_CRASH_HANDLING
            assert host.said("Server stopped.") == 1
            assert host.stop_posts == ["stop"]
            assert host.is_running and len(host.processes) == 2
            assert host.queue_ticks_waiting() == 1

    def test_what_the_old_run_hands_over_after_the_start_is_not_the_new_runs(
            self):
        # Its end least of all: that would be the new run's crash.
        with a_started_server(autorestart=True) as host:
            host.at(1030)
            host._do_restart_now()
            host.at(1510)
            host.process_ends()
            host.at(1530)           # the poll: the stop, and the start
            assert host.is_running and len(host.processes) == 2
            host.at(1550)           # before the old run's tick at 1600
            host.server_writes(joins("Bob"), run=0)
            host.output_ends(run=0)
            host.at(9000)
            assert host.crash_handling() == NO_CRASH_HANDLING
            assert host.is_running and len(host.processes) == 2
            assert host.said(joins("Bob")) == 0 and host._players == []
            assert host._player_timers.active_players() == []
            assert host.said("Server stopped.") == 1
            assert host.queue_ticks_waiting() == 1


class TestAServerThatEndsByItself:
    """Nobody asked for a stop: the end of the output is a crash, and
    it is handled once."""

    def test_it_is_handled_as_a_crash_once(self):
        with a_started_server() as host:
            host.at(1110)
            host.process_ends(1)
            host.at(1120)
            host.output_ends()
            host.at(9000)
            crash = host.crash_handling()
            assert crash.pop("auto-restart announced") == 0
            assert crash == ONE_CRASH_HANDLED
            assert host.said("Server stopped.") == 0
            assert host.stop_posts == ["crash"]
            assert shown_as_off(host)
            assert (host.is_running, host.server_process) == (False, None)
            assert host.queue_ticks_waiting() == 0
            assert len(host.processes) == 1

    def test_auto_restart_starts_it_again_with_one_queue_tick(self):
        with a_started_server(autorestart=True) as host:
            host.at(1110)
            host.process_ends(1)
            host.at(1120)
            host.output_ends()
            host.at(9000)           # started again at 6200
            crash = host.crash_handling()
            assert crash.pop("auto-restart announced") == 1
            assert crash == ONE_CRASH_HANDLED
            assert host.is_running and len(host.processes) == 2
            assert host.queue_ticks_waiting() == 1

    def test_the_third_time_in_ten_minutes_it_is_not_started_again(self):
        gives_up = ("Auto-restart disabled: 3+ crashes in 600s. "
                    "Fix root cause and restart manually.")
        with a_started_server(autorestart=True) as host:
            for ends_at in (1110, 7110, 13110):
                host.at(ends_at)
                host.process_ends(1)
                host.at(ends_at + 10)
                host.output_ends()
                host.at(ends_at + 5890)     # past auto-restart's 5 s
            host.at(60000)
            assert host.crashes_counted == 3 and len(host.processes) == 3
            assert host.said(gives_up) == 1 and host.notices == [gives_up]
            assert len([text for text in host.console
                        if text.startswith("Auto-restart enabled")]) == 2
            assert (host.is_running, host.server_process) == (False, None)
            assert shown_as_off(host) and host.queue_ticks_waiting() == 0

    def test_a_crash_more_than_ten_minutes_back_no_longer_counts(self):
        with a_started_server(autorestart=True) as host:
            for ends_at in (1110, 301110, 602110):
                host.at(ends_at)
                host.process_ends(1)
                host.at(ends_at + 10)
                host.output_ends()
                host.at(ends_at + 5890)     # past auto-restart's 5 s
            # The first was handled at 1200, the third at 602200.
            assert host.crashes_counted == 3 and len(host.processes) == 4
            assert host.is_running and host.notices == []

    def test_a_failure_in_its_handling_leaves_no_queue_tick(self):
        # Here the crash report cannot be written. It is said in the
        # application log and does not reach the window's event loop.
        class Host(RunHost):
            def _write_crash_report(self, started, proc):
                raise OSError("disk full")

        log = _Recorder()
        with a_started_server(Host, log=log) as host:
            host.at(1110)
            host.process_ends(1)
            host.at(1120)
            host.output_ends()
            host.at(9000)
            assert host.said("Server process exited.") == 1
            assert not host.is_running
            assert host.queue_ticks_waiting() == 0
        assert log.exceptions and log.errors == []

    def test_a_stop_asked_of_one_run_does_not_cover_the_next(self):
        with a_started_server() as host:
            host.at(1030)
            host.stop()
            host.at(1110)
            host.process_ends()
            host.at(1120)
            host.output_ends()
            host.at(2000)
            assert a_stop_and_nothing_else(host)
            host.start_server()
            host.at(3010)
            host.process_ends(1)
            host.at(3020)
            host.output_ends()
            host.at(9000)
            crash = host.crash_handling()
            assert crash.pop("auto-restart announced") == 0
            assert crash == ONE_CRASH_HANDLED
            assert host.said("Server stopped.") == 1
            assert not host.is_running


# "!day" is for everybody.
DAY_RULE = {"trigger": "!day", "response": "/time set day", "roles": [],
            "enabled": True, "cooldown_secs": 0}


class HostThatWrites(RunHost):
    """Writes to the server with the window's own code, so that it can
    be seen which process a command went to."""
    _send_internal_command = ServerMixin._send_internal_command

    def __init__(self, **options):
        super().__init__(**options)
        self._stdin_lock = threading.Lock()
        self._cmd_dispatcher = ChatCommandDispatcher(lambda: [DAY_RULE])

    def popen(self, args, **kwargs):
        process = super().popen(args, **kwargs)
        process.stdin = io.BytesIO()
        return process

    def written_to(self, run):
        return self.processes[run].stdin.getvalue().split()


class TestCommandsOfARunThatEnded:
    """A chat command among the last lines of a run is not written to
    the server of the next run."""

    def test_a_command_of_the_run_itself_is_written_to_its_server(self):
        with a_started_server(HostThatWrites) as host:
            host.server_writes(chat("Bob", "!day"))
            host.at(1100)
            assert host.written_to(0) == [b"/time", b"set", b"day"]

    def test_one_in_the_last_lines_of_the_old_run_is_not_written_to_the_new(
            self):
        with a_started_server(HostThatWrites) as host:
            host.at(1030)
            a_restart(host, lines=(chat("Bob", "!day"),))
            assert host.is_running and len(host.processes) == 2
            host.at(9000)
            assert host.said(chat("Bob", "!day")) == 1
            assert host.written_to(0) == [b"/stop"]
            assert host.written_to(1) == []

    def test_nor_is_one_that_comes_in_after_the_stop(self):
        with a_started_server(HostThatWrites) as host:
            host.at(1030)
            a_restart(host)
            host.server_writes(chat("Bob", "!day"), run=0)
            host.at(9000)
            assert host.said(chat("Bob", "!day")) == 0
            assert host.written_to(1) == []


class TestTheWindowIsClosed:
    """Closing the window stops the server and goes on when it has
    stopped."""

    def test_the_end_of_the_output_during_the_stop_backup_is_not_a_crash(self):
        with a_started_server(ClosableHost, autorestart=True,
                              stop_backup=True) as host:
            host.at(1030)
            host.on_closing()
            host.at(1510)
            host.process_ends()
            host.at(1520)
            host.output_ends()
            host.at(5000)           # the tick at 1600 falls in the backup
            assert host.destroyed == 0 and len(host.stop_backups) == 1
            host.stop_backups.pop()(True)
            assert host.destroyed == 1
            host.at(12000)
            assert host.crash_handling() == NO_CRASH_HANDLING
            assert host.said("Server stopped.") == 1
            assert host.stop_posts == ["stop"]
            assert len(host.processes) == 1 and host.destroyed == 1

    def test_without_a_stop_backup_it_goes_at_once(self):
        with a_started_server(ClosableHost) as host:
            host.at(1030)
            host.on_closing()
            host.at(1510)
            host.process_ends()
            host.at(1520)
            host.output_ends()
            host.at(1530)           # the poll: the stop, and the window goes
            assert host.destroyed == 1
            assert host.said("Server stopped.") == 1
            assert host.stop_posts == ["stop"]


class TestTheFirstQueueTickOfARun:
    """It comes 100 ms after the start, and it is that run's like every
    later one: a run can be over before it."""

    def test_it_comes_100_ms_after_the_start(self):
        with a_started_server() as host:
            host.at(1030)
            host.stop()
            host.at(1110)
            host.process_ends()
            host.at(1120)
            host.output_ends()
            host.at(2000)
            assert a_stop_and_nothing_else(host)
            host.start_server()
            host.server_writes(OTHER_LINE)
            host.at(2099)
            assert host.said(OTHER_LINE) == 0
            host.at(2100)
            assert host.said(OTHER_LINE) == 1
            assert host.queue_ticks_waiting() == 1

    def test_it_does_not_go_on_beside_the_next_runs(self):
        with a_started_server() as host:
            host.at(1030)
            host.stop()
            host.at(1110)
            host.process_ends()
            host.at(1120)
            host.output_ends()
            host.at(2000)
            assert a_stop_and_nothing_else(host)
            host.start_server()         # its first tick is due at 2100
            host.at(2010)
            host.process_ends(1)        # it ends at once
            host.at(2020)
            host.output_ends()
            host.at(2030)
            host._do_restart_now()      # the poll inside the click sees
            #                             it gone: the stop, and the start
            assert host.is_running and len(host.processes) == 3
            host.at(2500)
            assert host.queue_ticks_waiting() == 1
            host.server_writes(OTHER_LINE)
            host.at(3000)
            assert host.said(OTHER_LINE) == 1
            assert host.queue_ticks_waiting() == 1
            assert host.crash_handling() == NO_CRASH_HANDLING


class TestWhatIsReadFromTheQueue:
    """The same for the queue tick and for a stop that is finalized
    with something left in the queue, where a test does not name the
    one it is about."""

    def test_a_line_whose_handling_fails_does_not_end_the_read(self):
        class Host(RunHost):
            def _handle_server_line(self, raw):
                if "cannot be handled" in raw:
                    raise ValueError(raw)
                super()._handle_server_line(raw)

        for stopped in (False, True):
            log = _Recorder()
            with a_started_server(Host, log=log) as host:
                host.at(1030)
                if stopped:
                    host.stop()
                host.at(1505)
                host.server_writes(joins("Bob"), "a line that cannot be "
                                   "handled", OTHER_LINE)
                if stopped:
                    host.at(1510)
                    host.process_ends()
                    host.at(1520)
                    host.output_ends()
                    host.at(1530)       # the poll: the stop
                    assert host.said("Server stopped.") == 1
                else:
                    host.at(1600)       # one tick, not two
                assert host.said(joins("Bob")) == 1, stopped
                assert host.said(OTHER_LINE) == 1, stopped
                host.at(3000)
                assert host.said(OTHER_LINE) == 1, stopped
                assert host.crash_handling() == NO_CRASH_HANDLING, stopped
            # Said once in the application log, and nothing else is.
            assert [message for message, _args in log.exceptions] == [
                "handler failed on: %r"], (stopped, log.exceptions)
            assert log.errors == [], stopped

    def test_a_read_that_fails_does_not_end_the_queue_tick(self):
        class Host(RunHost):
            reads_that_fail = 0

            def _handle_queued_output(self, run_queue):
                if self.reads_that_fail:
                    self.reads_that_fail -= 1
                    raise RuntimeError("cannot read")
                return super()._handle_queued_output(run_queue)

        log = _Recorder()
        with a_started_server(Host, log=log) as host:
            host.reads_that_fail = 1        # the tick at 1100
            host.at(1150)
            host.server_writes(OTHER_LINE)
            host.at(1200)
            assert host.said(OTHER_LINE) == 1
            assert host.is_running and host.queue_ticks_waiting() == 1
        assert [message for message, _args in log.exceptions] == [
            "_process_queue outer"]
        assert log.errors == []

    def test_a_message_of_the_windows_own_is_printed_as_it_is(self):
        # ("__system__", text, tag) is not a line of the server.
        for stopped in (False, True):
            with a_started_server() as host:
                host.at(1030)
                if stopped:
                    host.stop()
                host.at(1505)
                host.outputs[0].put(("__system__", "a message of the "
                                     "window's own", "system"))
                host.server_writes(OTHER_LINE)
                if stopped:
                    host.at(1510)
                    host.process_ends()
                    host.at(1520)
                    host.output_ends()
                host.at(3000)
                assert host.said("a message of the window's own") == 1, \
                    stopped
                assert (host.console.index("a message of the window's own")
                        < host.console.index(OTHER_LINE)), stopped
                assert host.handled() == [OTHER_LINE], stopped
                assert host.crash_handling() == NO_CRASH_HANDLING, stopped


def a_line_whose_handler_stops_the_server(host, meanwhile):
    """The handling of the line MAGIC presses Stop. The server is gone
    by then, so that stop is finalized at once: inside the handling of
    a line, which is inside the queue tick's read. `meanwhile` is what
    happens before the tick goes on."""
    real = host._handle_server_line

    def handle(raw):
        real(raw)
        if "MAGIC" in raw:
            host.stop_server()
            assert host.said("Server stopped.") == 1
            meanwhile()
    host._handle_server_line = handle
    host.at(1005)
    host.server_writes("MAGIC")
    host.at(1010)
    host.process_ends()


class TestAStopFinalizedInsideTheQueueTick:
    """Nothing in the window does this today: no line of the server
    makes it stop or start the server, or ask the user something while
    the timers go on. If a line ever does, a stop can be finalized
    while the queue tick is in the middle of its read. That tick must
    then leave the rest of the run alone, as every later one does."""

    def test_the_end_of_the_output_that_comes_in_then_is_not_a_crash(self):
        for autorestart in (True, False):
            with a_started_server(autorestart=autorestart) as host:
                a_line_whose_handler_stops_the_server(
                    host, meanwhile=lambda: host.output_ends(run=0))
                host.at(9000)
                assert a_stop_and_nothing_else(host), autorestart

    def test_nor_is_a_line_that_comes_in_then_handled(self):
        with a_started_server(autorestart=True) as host:
            def meanwhile():
                host.server_writes(joins("Bob"), run=0)
                host.output_ends(run=0)

            a_line_whose_handler_stops_the_server(host, meanwhile)
            host.at(9000)
            assert a_stop_and_nothing_else(host)
            assert host._players == []
            assert host._player_timers.active_players() == []
            assert host.said(joins("Bob")) == 0
            assert host.sent == ["/stop"]

    def test_nor_is_it_the_end_of_a_run_started_inside_that_tick(self):
        # The old run's last line and the end of its output come in
        # when the next run is on already. Neither is the new run's.
        for autorestart in (True, False):
            with a_started_server(autorestart=autorestart) as host:
                def meanwhile():
                    host.start_server()
                    host.server_writes(joins("Bob"), run=0)
                    host.output_ends(run=0)

                a_line_whose_handler_stops_the_server(host, meanwhile)
                host.at(20000)
                assert host.crash_handling() == NO_CRASH_HANDLING, autorestart
                assert host.said("Server stopped.") == 1, autorestart
                assert len(host.processes) == 2, autorestart
                assert host.is_running, autorestart
                assert host.server_process is host.processes[1], autorestart
                assert host.queue_ticks_waiting() == 1, autorestart
                assert host._players == [], autorestart
                assert host.said(joins("Bob")) == 0, autorestart


class TestAWindowThatStartedNoServer:
    """The end of a stop (_finalize_stop) is also run on a stand-in
    window that has no output queue (StoppableHost, in
    tests/test_host_chat_roles.py), and it must not need a reader
    thread to read a queue. The window itself never gets there before
    its first start: stop_server returns at once."""

    def test_with_no_output_queue_it_logs_nothing(self):
        host, log = StoppableHost(), _Recorder()
        with _replaced(server_module, LOG=log, SERVER_LOG=_ServerLog()):
            host.stop()
        assert log.exceptions == [] and log.errors == []
        assert not host.is_running

    def test_with_a_queue_and_no_reader_thread_the_queue_is_read(self):
        host, log, server_log = StoppableHost(), _Recorder(), _ServerLog()
        left = host.output_queue = queue.Queue()
        left.put(OTHER_LINE + "\n")
        left.put(None)
        with _replaced(server_module, LOG=log, SERVER_LOG=server_log):
            host.stop()
        assert log.exceptions == [] and log.errors == []
        assert server_log.lines == [OTHER_LINE]
        # The window holds a new, empty queue from then on.
        assert left.empty() and host.output_queue is not left
        assert host.output_queue.empty()
        assert not host.is_running
