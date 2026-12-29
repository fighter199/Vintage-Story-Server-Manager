"""The look at the savegame before a server is started again by VSSM
itself: after a crash with auto-restart on, and in a restart.

A server that ends without closing its savegame (it was killed, or it
crashed hard) leaves SQLite's files beside it: default.vcdbs-wal and
default.vcdbs-shm. Nothing takes them away again but the next server
that opens the savegame, which repairs it from them. So they are no
reason to wait for ever, only for as long as something may still be
writing to them.

The window's own code runs here on the clock of RunHost (see
test_server_stop.py), and it looks at real files in a folder of the
test's own. A test moves a file's time of last change itself: nothing
depends on the real clock.

Times are in ms after the start. A server that ends by itself at 1110
is handled as a crash by the queue tick at 1200, and auto-restart
looks at the savegame for the first time 5 s later, at 6200.
"""
import builtins
import contextlib
import os
import tempfile

import host.server as server_module
from host.server import ServerMixin
from tests.test_server_launch import _Recorder, _replaced
from tests.test_server_stop import (NO_CRASH_HANDLING, START, RunHost, _Var,
                                    a_started_server)

DB = "default.vcdbs"
WAL = DB + "-wal"
SHM = DB + "-shm"


class _World:
    """A world folder with a savegame in it."""

    def __init__(self, folder):
        self.folder = folder
        self.writes = 0
        self.write(DB, b"d" * 8192)

    def path(self, name):
        return os.path.join(self.folder, name)

    def write(self, name, content=b"w" * 4096):
        """Something writes to the file. Its time of last change moves
        on, also where its size stays as it was (SQLite writes over
        the start of its -wal file again and again)."""
        self.writes += 1
        with open(self.path(name), "wb") as file:
            file.write(content)
        stamp = int(START + self.writes) * 10 ** 9
        os.utime(self.path(name), ns=(stamp, stamp))

    def is_open(self):
        """As beside a savegame that a server has open, and as a server
        that did not close it leaves it."""
        self.write(WAL)
        self.write(SHM, b"s" * 32768)

    def is_closed(self):
        """As a server that closes its savegame leaves it."""
        os.remove(self.path(WAL))
        os.remove(self.path(SHM))


class WorldHost(RunHost):
    """RunHost with a world folder of real files, which the window's
    own code looks at."""

    _savegame_lock_status = ServerMixin._savegame_lock_status

    def __init__(self, world=None, **options):
        super().__init__(**options)
        self.world_folder_var = _Var(world)


@contextlib.contextmanager
def a_started_server_with_a_world(log=None, **options):
    with tempfile.TemporaryDirectory() as folder:
        world = _World(folder)
        with a_started_server(window=WorldHost, world=folder, log=log,
                              **options) as host:
            host.world = world
            world.is_open()
            yield host


def is_killed(host):
    """The server ends at 1110 without closing its savegame."""
    host.at(1110)
    host.process_ends(1)
    host.at(1120)
    host.output_ends()


def started_again(host):
    return host.is_running and len(host.processes) == 2


def not_started_again(host):
    return not host.is_running and len(host.processes) == 1


class TestAutoRestartAfterAServerThatDidNotCloseItsSavegame:
    def test_the_server_is_started_again(self):
        with a_started_server_with_a_world(autorestart=True) as host:
            is_killed(host)
            host.at(20000)
            assert started_again(host)
            assert host.notices == []
            assert host.queue_ticks_waiting() == 1

    def test_the_console_names_the_files_that_were_left(self):
        with a_started_server_with_a_world(autorestart=True) as host:
            is_killed(host)
            host.at(20000)
            assert [text for text in host.console
                    if WAL in text and SHM in text] != []

    def test_not_before_the_files_were_left_alone_for_a_while(self):
        with a_started_server_with_a_world(autorestart=True) as host:
            is_killed(host)
            host.at(7700)           # 1.5 s after the first look
            assert not_started_again(host)

    def test_not_while_something_still_writes_to_them(self):
        # The file is as large after each write as before it.
        with a_started_server_with_a_world(autorestart=True) as host:
            is_killed(host)
            for at in range(6500, 15000, 1000):
                host.at(at)
                host.world.write(WAL)
            host.at(15000)
            assert not_started_again(host)
            host.at(25000)
            assert started_again(host)
            assert host.notices == []

    def test_nor_while_something_still_writes_to_the_savegame(self):
        # A server that is closing its savegame moves what is in the
        # -wal file into it.
        with a_started_server_with_a_world(autorestart=True) as host:
            is_killed(host)
            for at in range(6500, 15000, 1000):
                host.at(at)
                host.world.write(DB, b"d" * 8192)
            host.at(15000)
            assert not_started_again(host)
            host.at(25000)
            assert started_again(host)

    def test_files_that_are_gone_are_not_waited_for(self):
        # The program that still had the savegame open has closed it.
        with a_started_server_with_a_world(autorestart=True) as host:
            is_killed(host)
            host.at(6900)
            host.world.is_closed()
            host.at(7300)           # the next look is at 7200
            assert started_again(host)
            assert host.notices == []

    def test_a_savegame_that_is_written_to_for_a_minute_is_given_up_on(self):
        log = _Recorder()
        with a_started_server_with_a_world(log=log,
                                           autorestart=True) as host:
            is_killed(host)
            for at in range(6500, 90000, 1000):
                host.at(at)
                host.world.write(WAL)
            host.at(300000)
            assert not_started_again(host)
            assert len(host.notices) == 1
            assert [text for text in host.console
                    if "aborted" in text and WAL in text] != []
            assert host._jobs == []     # and nothing looks at it any more
        assert len(log.errors) == 1 and log.exceptions == []

    def test_a_savegame_that_cannot_be_opened_is_still_waited_for(self):
        # Another program holds it, as Windows shows that. The files
        # beside it have been left alone since the server ended.
        def held_until_15000(path, *args, **kwargs):
            if path == host.world.path(DB) and host._now_ms < 15000:
                raise PermissionError(13, "Permission denied", path)
            return builtins.open(path, *args, **kwargs)

        with a_started_server_with_a_world(autorestart=True) as host:
            with _replaced(server_module, open=held_until_15000):
                is_killed(host)
                host.at(14900)
                assert not_started_again(host)
                host.at(15600)
                assert started_again(host)
                assert host.notices == []


class TestARestart:
    def test_a_server_that_had_to_be_killed_is_started_again(self):
        # It takes no /stop and outlives terminate, so it cannot close
        # its savegame.
        with a_started_server_with_a_world(timeout="5") as host:
            host.processes[0].outlives_terminate = True
            host.at(1030)
            host._do_restart_now()
            host.at(9540)           # terminate at 6530, kill at 9530
            assert host.processes[0].told == ["terminate", "kill"]
            host.at(9550)
            host.output_ends()
            host.at(20000)
            assert started_again(host)
            assert host.crash_handling() == NO_CRASH_HANDLING
            assert host.notices == []
            assert host.queue_ticks_waiting() == 1

    def test_a_server_that_closed_its_savegame_is_started_at_once(self):
        with a_started_server_with_a_world() as host:
            host.at(1030)
            host._do_restart_now()
            host.at(1510)
            host.world.is_closed()
            host.process_ends()
            host.at(1520)
            host.output_ends()
            host.at(1540)           # the exit poll looks at 1530
            assert started_again(host)
            assert host.crash_handling() == NO_CRASH_HANDLING
