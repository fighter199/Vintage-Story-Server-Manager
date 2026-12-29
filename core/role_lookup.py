"""
core/role_lookup.py — Asks the server for each player's role and works
out which player a "Player has role X" reply is about.

The reply carries no name, so it has to be matched some other way. A
reply matched to the wrong player gives that player someone else's
rights for custom chat commands.

Matching, in order of trust:

  1. By the server's own report of the command. Vintage Story logs
     "Handling Console Command /player Amy role" and runs the command
     in the same step, so the role reply that follows is about Amy.
     This holds even when replies come back late or the admin typed
     the command.
  2. If the server has not reported any command in this run, by the
     one lookup that is out. Only one lookup is out at a time. When
     one gets no reply in time, the next is held back until the late
     reply has come or has had time to, because without the report a
     late reply looks the same as the reply to the next lookup.

A reply that cannot be matched is nobody's. The player then has no
role on record until the host asks again (it does on every player list).

No UI dependency: the host passes in how to send a console command and
how to run something later.
"""
from __future__ import annotations

import re
from collections import deque
from typing import Callable

from core.parsers import PLAYER_NAME_PATTERN, is_player_name

# re.A: with re.I alone, [A-Za-z] also takes the few non-ASCII letters
# that lower-case to an ASCII one.
_RE_ROLE_QUERY = re.compile(
    rf"/player\s+({PLAYER_NAME_PATTERN})\s+role", re.I | re.A)
# A command that sets a role: "/op WHO" or "/player WHO role ROLE".
# WHO is read as typed. The server takes a name in any letter case, a
# selector ("o[]") or a uid, and ignores words after the command, so
# this looks at how the command starts, not at the whole of it.
_RE_ROLE_CHANGE = re.compile(
    r"/(?:op\s+(\S+)|player\s+(\S+)\s+role\s+\S)", re.I | re.A)


class RoleLookups:
    """One role lookup at a time, each reply matched to its player.

    Call everything from one thread (the host uses the UI thread).
    """

    def __init__(
        self,
        send: Callable[[str], bool],
        call_later: Callable[[float, Callable[[], None]], object],
        reply_timeout: float = 10.0,
        echo_window: float = 5.0,
        late_reply_wait: float = 30.0,
    ) -> None:
        """
        send:          writes one console command to the server; returns
                       False when the server is not taking input.
        call_later:    call_later(seconds, fn) runs fn after that long.
        reply_timeout: how long a lookup waits for its reply before the
                       next one is sent.
        echo_window:   how long after the server reports a lookup a
                       role reply is still taken as its answer.
        late_reply_wait: on a server that does not report commands, how
                       long the next lookup is held back after one got
                       no reply in time.
        """
        self._send = send
        self._call_later = call_later
        self._reply_timeout = reply_timeout
        self._echo_window = echo_window
        self._late_reply_wait = late_reply_wait
        self._queue: deque = deque()
        # The lookup that is out, and whether its player is still here.
        self._out: str | None = None
        self._out_wanted = False
        self._out_serial = 0
        # The player the server last reported a role lookup for.
        self._echoed: str | None = None
        self._echo_serial = 0
        self._server_echoes = False
        # Holding the next lookup back for a late reply (see module doc).
        self._waiting_for_late_reply = False

    @property
    def server_echoes(self) -> bool:
        """True once the server has reported a console command in this
        run. A server that reports one reports the rest as well (all
        but a few, such as /stop, and none of those is a role command)."""
        return self._server_echoes

    def pending(self, name: str) -> bool:
        """True while a lookup whose answer will be used is waiting or
        out for `name`."""
        return name in self._queue or (
            name == self._out and self._out_wanted)

    # ------------------------------------------------------------------
    # Asking
    # ------------------------------------------------------------------
    def request(self, name: str) -> None:
        """Ask for `name`'s role once no other lookup is out.

        A lookup sent by this call starts after the call, so its answer
        reflects any role change made before it. Asking again while an
        earlier lookup for the same player is still out is therefore
        not a duplicate; it marks the earlier answer as out of date.
        """
        if not is_player_name(name) or name in self._queue:
            return
        self._queue.append(name)
        self._send_next()

    def forget(self, name: str) -> None:
        """The player left: drop their waiting lookup. A lookup already
        out stays out until its reply or timeout, so that reply is not
        taken for the next player's."""
        try:
            self._queue.remove(name)
        except ValueError:
            pass
        if self._out == name:
            self._out_wanted = False

    def clear(self) -> None:
        """The server stopped: drop everything."""
        self._queue.clear()
        self._out = None
        self._out_wanted = False
        self._out_serial += 1
        self._echoed = None
        self._echo_serial += 1
        self._server_echoes = False
        self._waiting_for_late_reply = False

    # ------------------------------------------------------------------
    # Reading the server's output
    # ------------------------------------------------------------------
    def on_console_echo(self, command: str, listed=None) -> str | None:
        """Note a console command the server reports it is handling.

        `listed` is who is online now, when the caller knows. A lookup
        reported for anybody else (somebody typed it) is not followed:
        its answer concerns nobody here and can come late, and the
        player could have joined by then. Left out, every reported
        lookup is followed.

        Returns who the command is about, as typed, when it sets a
        role; otherwise None. The caller should then ask again about
        every player that could be meant: a role held from before the
        command is out of date, and so is the answer to a lookup that
        is still out, since it may have gone out before the command.
        """
        self._server_echoes = True
        self._echoed = None
        self._echo_serial += 1
        if self._waiting_for_late_reply:
            # The server does report commands, so replies are matched
            # by its reports from here on and nothing has to wait.
            self._waiting_for_late_reply = False
            self._send_next()
        m = _RE_ROLE_QUERY.fullmatch(command)
        if m:
            name = m.group(1)
            # The lookup that is out is followed whoever it is for: its
            # answer has to be counted for the next lookup to go.
            if listed is None or name in listed or name == self._out:
                self._echoed = name
                serial = self._echo_serial
                self._call_later(self._echo_window,
                                 lambda: self._expire_echo(serial))
            return None
        m = _RE_ROLE_CHANGE.match(command)
        if m:
            return m.group(1) or m.group(2)
        return None

    def claim_reply(self) -> str | None:
        """A role reply arrived: return the player it is about, or None
        when it cannot be tied to a player who is still wanted."""
        if self._server_echoes:
            name, self._echoed = self._echoed, None
            if name is None:
                return None
            is_out = name == self._out
            wanted = self._out_wanted if is_out else True
        else:
            if self._waiting_for_late_reply:
                # The answer to the lookup that timed out. It has come,
                # so the next lookup can go.
                self._waiting_for_late_reply = False
                self._send_next()
                return None
            name = self._out
            if name is None:
                return None
            is_out = True
            wanted = self._out_wanted
        # A newer lookup for the same player is waiting, so this answer
        # is from before whatever prompted it.
        fresh = name not in self._queue
        if is_out:
            self._out = None
            self._send_next()
        return name if (wanted and fresh) else None

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _send_next(self) -> None:
        while (self._out is None and self._queue
               and not self._waiting_for_late_reply):
            name = self._queue.popleft()
            if not self._send(f"/player {name} role"):
                continue        # server not taking input; nothing to wait for
            self._out = name
            self._out_wanted = True
            self._out_serial += 1
            serial = self._out_serial
            self._call_later(self._reply_timeout,
                             lambda: self._expire_lookup(serial))

    def _expire_lookup(self, serial: int) -> None:
        if serial != self._out_serial or self._out is None:
            return
        self._out = None
        if not self._server_echoes:
            self._waiting_for_late_reply = True
            self._call_later(self._late_reply_wait,
                             lambda: self._stop_waiting(serial))
        self._send_next()

    def _stop_waiting(self, serial: int) -> None:
        # Nothing has been sent since the wait began, so the serial is
        # still that of the lookup that timed out.
        if serial == self._out_serial and self._waiting_for_late_reply:
            self._waiting_for_late_reply = False
            self._send_next()

    def _expire_echo(self, serial: int) -> None:
        if serial == self._echo_serial:
            self._echoed = None
