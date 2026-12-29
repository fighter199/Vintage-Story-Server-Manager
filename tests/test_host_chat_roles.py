"""The real server-line handler and player tracking, fed log lines.

Covers what a player can and cannot do through chat, how role replies
reach the right player, and how VSSM's idea of a role follows OP and
de-OP. The window, the server process and the clock are stand-ins;
everything that reads a line or decides something is the real code.
"""
import ast
import os
import tkinter

import host.players as players_module
import host.server as server_module
from core.custom_commands import ChatCommandDispatcher
from core.player_timers import PlayerTimers
from host.players import PlayersMixin
from host.server import ServerMixin

TS = "26.4.2026 05:09:02 "

# "!day" is for admins only.
ADMIN_ONLY_RULE = {
    "trigger": "!day",
    "response": "/time set day",
    "roles": ["admin"],
    "enabled": True,
    "cooldown_secs": 0,
}


def joins(name):
    return f"{TS}[Server Event] {name} [::ffff:10.0.0.5]:51000 joins."


def leaves(name):
    return f"{TS}[Server Event] Player {name} left."


def chat(name, text):
    return f"{TS}[Server Chat] 0 | {name}: {text}"


def echo(command):
    return f"{TS}[Server Notification] Handling Console Command {command}"


def role_reply(role):
    return f"{TS}[Server Notification] Player has role {role}"


def refused_login(sent_name):
    """What the server logs when it turns a login away. `sent_name` is
    whatever the connecting program sent as its player name."""
    return (f"{TS}[Server Event] {sent_name} "
            "fails to join (invalid server password).")


def playing(name):
    return f"Playing [2] {name} [::ffff:10.0.0.7]:45893 (50ms)"


LIST_HEADER = f"{TS}[Server Notification] List of online Players"
OTHER_LINE = f"{TS}[Server Notification] Autosave complete"
# A connection that has not said who it is yet. /list clients has a row
# for it, and such rows come before those of the players.
CONNECTING = "Connecting [9] Unknown [::ffff:10.0.0.9]:51000 (0ms) (2s inactive)"
# What the server answers when two stored records carry the name asked
# about: one answer per record, on one line.
ANSWER_FOR_TWO_RECORDS = (f"{TS}[Server Notification] "
                          "Player has role admin, Player has role suplayer")


def list_of(*names):
    """The lines of one answer to /list clients, as the server prints
    them: its report of the command, the header, a row per player, and
    then whatever it logs next."""
    return ([echo("/list clients"), LIST_HEADER]
            + [playing(name) for name in names] + [OTHER_LINE])


class _FailOnHandlerError:
    """The line handler logs and swallows errors in each of its steps.
    In a test a swallowed error would look like "nothing happened", so
    this stands in for its logger and raises instead."""

    def exception(self, msg, *args):
        # ascii(): a line under test may hold letters that the console
        # the tests run in cannot print.
        raise AssertionError("line handler error: " + ascii(msg % args))

    def info(self, *args, **kwargs):
        pass

    debug = warning = error = info


class _Discard:
    def info(self, *args, **kwargs):
        pass


class FakeHost(ServerMixin, PlayersMixin):
    def __init__(self, rules=()):
        self.sent = []          # console commands written to the server
        self._now_ms = 0
        self._jobs = []
        self.is_running = True
        self._init_player_tracking()    # as the window does
        self._totals = {}
        self._player_timers = PlayerTimers(
            totals_provider=lambda: self._totals)
        self._cmd_dispatcher = ChatCommandDispatcher(lambda: list(rules))
        self._chat_log_tab = None

    # --- stand-ins for the window ------------------------------------
    def after(self, ms, fn, *args):
        # Tk takes a whole number here and nothing else: after(10000.0)
        # raises TclError.
        assert type(ms) is int, ms
        job = (self._now_ms + ms, fn, args)
        self._jobs.append(job)
        return job

    def after_cancel(self, job):
        if job in self._jobs:
            self._jobs.remove(job)

    def after_idle(self, fn, *args):
        pass

    def append_console(self, text, tag="info"):
        pass

    def _rerender_players(self):
        pass

    def _persist_player_totals(self):
        pass

    # --- stand-in for the server process -----------------------------
    def _send_internal_command(self, cmd):
        self.sent.append(cmd)
        return True

    # --- driving the test --------------------------------------------
    def advance(self, ms):
        self._now_ms += ms
        ran = 0
        while True:
            due = [job for job in self._jobs if job[0] <= self._now_ms]
            if not due:
                break
            # One at a time, the earliest first: a job that an earlier
            # one cancels does not run, as in Tk.
            job = min(due, key=lambda job: job[0])
            self._jobs.remove(job)
            ran += 1
            assert ran <= 1000, "a timer job keeps putting itself back"
            job[1](*job[2])

    def feed(self, *lines):
        real = server_module.LOG, server_module.SERVER_LOG
        server_module.LOG = _FailOnHandlerError()
        server_module.SERVER_LOG = _Discard()
        try:
            for line in lines:
                self._handle_server_line(line + "\n")
        finally:
            server_module.LOG, server_module.SERVER_LOG = real

    def join_with_role(self, name, role):
        """A player joins and the server answers the role lookup."""
        self.feed(joins(name))
        self.advance(2000)
        self.feed(echo(f"/player {name} role"), role_reply(role))


class HostWithPipe(FakeHost):
    """The server process can stop taking input."""
    pipe_open = True

    def _send_internal_command(self, cmd):
        if not self.pipe_open:
            return False
        return super()._send_internal_command(cmd)


class TestChatCannotForgeEvents:
    def test_join_text_in_chat_adds_nobody(self):
        host = FakeHost()
        host.feed(joins("Mallory"))
        host.feed(chat("Mallory", "Player 'Zed' has joined the game"),
                  chat("Mallory", "[Audit] Zed joined"))
        host.advance(3000)
        assert host._players == ["Mallory"]
        assert host.sent == ["/player Mallory role"]

    def test_leave_text_in_chat_removes_nobody(self):
        host = FakeHost()
        host.feed(joins("Amy"), joins("Mallory"))
        host.feed(chat("Mallory", "[Audit] Client Amy disconnected"),
                  chat("Mallory", "Player 'Amy' has left the game"))
        assert host._players == ["Amy", "Mallory"]

    def test_player_list_text_in_chat_does_not_empty_the_list(self):
        host = FakeHost()
        host.feed(joins("Amy"), joins("Mallory"))
        host.feed(chat("Mallory", "connected players: none"))
        assert host._players == ["Amy", "Mallory"]

    def test_role_text_in_chat_gives_nobody_a_role(self):
        host = FakeHost()
        host.feed(joins("Mallory"))
        host.advance(2000)                 # Mallory's lookup is now out
        host.feed(chat("Mallory", "Player has role admin"))
        assert host._player_roles == {}
        assert host._operators == set()
        host.feed(echo("/player Mallory role"), role_reply("suplayer"))
        assert host._player_roles == {"Mallory": "suplayer"}

    def test_join_text_echoed_in_a_command_adds_nobody(self):
        # A custom chat command put a player's words into /announce.
        host = FakeHost()
        host.feed(joins("Mallory"))
        host.feed(echo("/announce Player 'Zed' has joined the game"),
                  echo("/announce connected players: none"))
        assert host._players == ["Mallory"]

    def test_role_text_at_the_end_of_another_line_gives_nobody_a_role(self):
        host = FakeHost()
        host.feed(joins("Mallory"))
        host.advance(2000)                      # Mallory's lookup is out
        host.feed(f"{TS}[Server Notification] Message to all: "
                  "Player has role admin")
        assert host._player_roles == {}
        assert host._operators == set()

    def test_echo_text_from_a_player_does_not_redirect_a_role_reply(self):
        host = FakeHost()
        host.join_with_role("Mallory", "suplayer")
        host.feed(joins("Amy"))
        host.advance(2000)                      # Amy's lookup is out
        host.feed(echo("/player Amy role"),
                  chat("Mallory",
                       "Handling Console Command /player Mallory role"),
                  f"{TS}[Server Notification] Message to all: "
                  "Handling Console Command /player Mallory role",
                  role_reply("admin"))
        assert host._player_roles == {"Mallory": "suplayer", "Amy": "admin"}
        assert host._operators == {"Amy"}


class TestRefusedLogins:
    """The server logs a refused login with the name the client sent in
    front, unchecked. No account is needed to send one."""

    def test_role_text_sent_as_a_name_gives_nobody_a_role(self):
        # No command has been reported yet in this run, so the reply to
        # Mallory's lookup would be matched by order alone.
        host = FakeHost(rules=[ADMIN_ONLY_RULE])
        host.feed(joins("Mallory"))
        host.advance(2000)                      # Mallory's lookup is out
        host.feed(refused_login("Player has role admin"))
        assert host._player_roles == {}
        host.feed(chat("Mallory", "!day"))
        assert host.sent == ["/player Mallory role"]

    def test_join_text_sent_as_a_name_adds_nobody(self):
        host = FakeHost()
        host.feed(joins("Amy"))
        host.feed(refused_login("Zed joined"),
                  refused_login("Zed [::ffff:10.0.0.9]:51000 joins."),
                  refused_login("Player 'Zed' has joined the game"))
        host.advance(3000)
        assert host._players == ["Amy"]
        assert host.sent == ["/player Amy role"]

    def test_leave_and_list_text_sent_as_a_name_removes_nobody(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.feed(refused_login("Player Amy left."),
                  refused_login("Player Amy got removed"),
                  refused_login("connected players: none"),
                  refused_login("List of online Players"))
        host.advance(1000)
        assert host._players == ["Amy"]
        assert host._player_roles == {"Amy": "admin"}

    def test_echo_text_sent_as_a_name_does_not_redirect_a_role_reply(self):
        host = FakeHost()
        host.join_with_role("Mallory", "suplayer")
        host.feed(joins("Amy"))
        host.advance(2000)                      # Amy's lookup is out
        host.feed(echo("/player Amy role"),
                  refused_login(
                      "Handling Console Command /player Mallory role"),
                  role_reply("admin"))
        assert host._player_roles == {"Mallory": "suplayer", "Amy": "admin"}


class TestChatSender:
    def test_a_command_runs_with_the_senders_own_role(self):
        host = FakeHost(rules=[ADMIN_ONLY_RULE])
        host.join_with_role("Amy", "admin")
        host.join_with_role("Mallory", "suplayer")
        host.sent.clear()
        host.feed(chat("Mallory", "<Amy> !day"),
                  chat("Mallory", "!day"))
        assert host.sent == []
        host.feed(chat("Amy", "!day"))
        assert host.sent == ["/time set day"]

    def test_chat_cannot_name_another_sender_in_any_chat_shape(self):
        host = FakeHost(rules=[ADMIN_ONLY_RULE])
        host.join_with_role("Amy", "admin")
        host.join_with_role("Mallory", "suplayer")
        host.sent.clear()
        host.feed(f'{TS}[Server Chat] Mallory mentions "<Amy> !day now"',
                  f"{TS}[Server Chat] <Mallory> 0 | Amy: !day")
        assert host.sent == []

    def test_a_player_whose_role_is_not_known_yet_is_not_an_admin(self):
        host = FakeHost(rules=[ADMIN_ONLY_RULE])
        host.feed(joins("Mallory"))              # no role reply yet
        host.feed(chat("Mallory", "!day"))
        assert host.sent == []


class TestRoleReplies:
    def test_reply_is_recorded_for_the_player_asked_about(self):
        host = FakeHost()
        host.feed(joins("Amy"))
        host.advance(2000)
        assert host.sent == ["/player Amy role"]
        host.feed(echo("/player Amy role"), role_reply("admin"))
        assert host._player_roles == {"Amy": "admin"}
        assert host._operators == {"Amy"}

    def test_a_lookup_that_gets_no_answer_does_not_shift_later_ones(self):
        # Zed is gone before his lookup would go out. Under first-in
        # first-out matching his unanswered lookup took Amy's reply,
        # Amy took Mallory's, and so on for the rest of the run.
        host = FakeHost()
        host.feed(joins("Zed"), leaves("Zed"))
        host.advance(2000)
        host.join_with_role("Amy", "admin")
        host.join_with_role("Mallory", "suplayer")
        assert host._player_roles == {"Amy": "admin", "Mallory": "suplayer"}
        assert host._operators == {"Amy"}

    def test_reply_about_a_player_who_left_goes_to_nobody(self):
        host = FakeHost()
        host.feed(joins("Amy"))
        host.advance(2000)                 # Amy's lookup is out
        host.feed(leaves("Amy"), joins("Mallory"))
        host.advance(2000)
        host.feed(echo("/player Amy role"), role_reply("admin"))
        assert host._player_roles == {}
        host.feed(echo("/player Mallory role"), role_reply("suplayer"))
        assert host._player_roles == {"Mallory": "suplayer"}
        assert host._operators == set()

    def test_lines_between_the_echo_and_the_reply_do_not_use_the_echo_up(self):
        host = FakeHost()
        host.feed(joins("Amy"))
        host.advance(2000)
        host.feed(echo("/player Amy role"),
                  chat("Mallory", "hello"),
                  role_reply("admin"))
        assert host._player_roles == {"Amy": "admin"}

    def test_reply_about_someone_who_is_not_online_is_not_recorded(self):
        # The admin typed "/player Zed role" at the console; Zed is offline.
        host = FakeHost()
        host.feed(joins("Amy"))
        host.feed(echo("/player Zed role"), role_reply("admin"))
        assert host._player_roles == {}
        assert host._operators == set()

    def test_a_waiting_lookup_is_dropped_when_its_player_leaves(self):
        host = FakeHost()
        host.feed(joins("Amy"), joins("Bob"))
        host.advance(2000)              # Amy's lookup is out, Bob's waits
        host.feed(leaves("Bob"))
        host.feed(echo("/player Amy role"), role_reply("suplayer"))
        assert host.sent == ["/player Amy role"]

    def test_an_operator_who_leaves_is_no_longer_listed_as_one(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.feed(leaves("Amy"))
        assert host._operators == set()
        assert host._player_roles == {}

    def test_reply_that_ends_a_player_list_is_not_given_to_a_player_found_in_it(self):
        # No command has been reported in this run. The reply line ends
        # the list, the list brings a lookup for Mallory, and the reply
        # must not then be read as the answer to that lookup.
        host = FakeHost()
        host.feed(LIST_HEADER, playing("Mallory"), role_reply("admin"))
        assert host._players == ["Mallory"]
        assert host.sent == ["/player Mallory role"]
        assert host._player_roles == {}

    def test_text_that_is_not_a_name_never_reaches_a_command(self):
        host = FakeHost()
        host._add_player("Mallory role admin")
        host.feed(f"{TS}[Server Event] Player 'x role admin' "
                  "has joined the game")
        host.advance(3000)
        assert host._players == []
        assert host.sent == []


class TestServerThatDoesNotEcho:
    """A server that never reports the commands it handles."""

    def test_reply_goes_to_the_one_lookup_that_is_out(self):
        host = FakeHost()
        host.feed(joins("Amy"))
        host.advance(2000)
        host.feed(chat("Amy", "hello"), OTHER_LINE, role_reply("admin"))
        assert host._player_roles == {"Amy": "admin"}
        assert host._operators == {"Amy"}

    def test_menu_op_asks_the_server_again(self):
        host = FakeHost()
        host.feed(joins("Bob"))
        host.advance(2000)
        host.feed(role_reply("suplayer"))
        host.sent.clear()
        host._op_player("Bob")
        assert host.sent == ["/op Bob", "/player Bob role"]
        # The server did not make Bob an operator after all.
        host.feed(role_reply("suplayer"))
        assert host._player_roles == {"Bob": "suplayer"}
        assert host._operators == set()

    def test_a_reply_that_comes_too_late_is_not_given_to_the_next_player(self):
        # The server stalls. Amy is the admin, Mallory is not; Amy's
        # answer arrives after her lookup has timed out.
        host = FakeHost(rules=[ADMIN_ONLY_RULE])
        host.feed(joins("Amy"), joins("Mallory"))
        host.advance(2000)
        host.advance(10000)
        host.feed(role_reply("admin"), role_reply("suplayer"))
        assert host._player_roles == {"Mallory": "suplayer"}
        assert host._operators == set()


class TestPlayerListSync:
    def test_a_player_found_by_the_list_gets_a_role_lookup(self):
        host = FakeHost()
        host.feed(f"{TS}[Server Notification] List of online Players",
                  "Playing [2] Fighter199 [::ffff:10.0.0.7]:45893 (50ms)",
                  f"{TS}[Server Notification] Autosave complete")
        assert host._players == ["Fighter199"]
        assert host.sent == ["/player Fighter199 role"]

    def test_a_player_already_known_is_not_asked_about_again(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.sent.clear()
        host.feed(LIST_HEADER, playing("Amy"), playing("Bob"), OTHER_LINE)
        assert host._players == ["Amy", "Bob"]
        assert host.sent == ["/player Bob role"]

    def test_a_waiting_lookup_is_dropped_when_the_list_drops_its_player(self):
        host = FakeHost()
        host.feed(joins("Amy"), joins("Bob"))
        host.advance(2000)              # Amy's lookup is out, Bob's waits
        host.feed(LIST_HEADER, playing("Amy"),
                  echo("/player Amy role"), role_reply("suplayer"))
        assert host._players == ["Amy"]
        assert host.sent == ["/player Amy role"]

    def test_a_listed_player_whose_lookup_got_no_answer_is_asked_about_again(self):
        host = FakeHost()
        host.feed(joins("Amy"))
        host.advance(2000)
        host.feed(echo("/player Amy role"))     # ...and the reply is lost
        host.advance(10000)                     # the lookup times out
        host.sent.clear()
        host.feed(LIST_HEADER, playing("Amy"), OTHER_LINE)   # same list
        assert host.sent == ["/player Amy role"]
        host.feed(echo("/player Amy role"), role_reply("admin"))
        assert host._player_roles == {"Amy": "admin"}

    def test_a_player_is_not_asked_about_twice_at_once(self):
        host = FakeHost()
        host.feed(joins("Amy"), joins("Bob"))
        host.advance(2000)              # Amy's lookup is out, Bob's waits
        host.feed(LIST_HEADER, playing("Amy"), playing("Bob"), OTHER_LINE)
        host.feed(echo("/player Amy role"), role_reply("admin"),
                  echo("/player Bob role"), role_reply("suplayer"))
        assert host.sent == ["/player Amy role", "/player Bob role"]
        assert host._player_roles == {"Amy": "admin", "Bob": "suplayer"}

    def test_a_player_who_just_joined_is_asked_about_after_the_usual_delay(self):
        host = FakeHost()
        host.feed(joins("Amy"))
        host.feed(LIST_HEADER, playing("Amy"), OTHER_LINE)
        assert host.sent == []
        host.advance(2000)
        assert host.sent == ["/player Amy role"]

    def test_a_list_still_open_when_the_server_stops_adds_nobody(self):
        host = FakeHost()
        host.feed(LIST_HEADER, playing("Amy"))
        host.is_running = False         # the process ended mid-list
        host.advance(1000)              # the list's one-second timer
        assert host._players == []
        assert host.sent == []

    def test_the_stats_summary_does_not_empty_the_player_list(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.feed(f"{TS}[Server Notification] "
                  "Players online: 1 / 16 (Amy [50ms])")
        assert host._players == ["Amy"]
        assert host._player_roles == {"Amy": "admin"}


class TestJoinAgain:
    def test_a_join_line_for_someone_still_listed_starts_their_role_over(self):
        # Amy's leave line was not read (it is translated on a server
        # that is not set to English), or she joined a second time and
        # the server dropped her first connection.
        host = FakeHost(rules=[ADMIN_ONLY_RULE])
        host.join_with_role("Amy", "admin")
        host.sent.clear()
        host.feed(joins("Amy"))
        assert host._players == ["Amy"]
        assert host._player_roles == {}
        assert host._operators == set()
        host.feed(chat("Amy", "!day"))
        assert host.sent == []
        host.advance(2000)
        assert host.sent == ["/player Amy role"]

    def test_a_player_dropped_by_the_list_loses_their_role(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.feed(f"{TS}[Server Notification] List of online Players",
                  "Playing [3] Bob [::ffff:10.0.0.8]:45894 (50ms)",
                  f"{TS}[Server Notification] Autosave complete")
        assert host._players == ["Bob"]
        assert "Amy" not in host._player_roles
        assert "Amy" not in host._operators


class TestMenuRoleChanges:
    def test_deop_stops_admin_only_commands_at_once(self):
        host = FakeHost(rules=[ADMIN_ONLY_RULE])
        host.join_with_role("Amy", "admin")
        host._deop_player("Amy")
        host.sent.clear()
        host.feed(chat("Amy", "!day"))
        assert host.sent == []
        assert "Amy" not in host._operators

    def test_op_allows_admin_only_commands(self):
        host = FakeHost(rules=[ADMIN_ONLY_RULE])
        host.join_with_role("Bob", "suplayer")
        host._op_player("Bob")
        host.sent.clear()
        host.feed(chat("Bob", "!day"))
        assert host.sent == ["/time set day"]

    def test_op_for_a_player_who_just_left_records_no_role(self):
        # The menu was open when Amy left; the command still goes out,
        # but nobody offline is given a role here.
        host = FakeHost()
        host.join_with_role("Amy", "suplayer")
        host.feed(leaves("Amy"))
        host.sent.clear()
        host._op_player("Amy")
        assert host.sent == ["/op Amy"]
        assert host._player_roles == {}
        assert host._operators == set()

    def test_the_servers_answer_replaces_the_menus_guess(self):
        host = FakeHost()
        host.join_with_role("Bob", "suplayer")
        host._op_player("Bob")
        # The server did not make Bob an operator after all.
        host.feed(echo("/op Bob"),
                  echo("/player Bob role"), role_reply("suplayer"))
        assert host._player_roles == {"Bob": "suplayer"}
        assert host._operators == set()
        assert host.sent.count("/player Bob role") == 2   # join, then OP

    def test_menu_op_writes_one_command_and_asks_when_the_server_reports_it(self):
        # Two commands written back to back can reach the server as one.
        host = FakeHost()
        host.join_with_role("Bob", "suplayer")
        host.sent.clear()
        host._op_player("Bob")
        assert host.sent == ["/op Bob"]
        host.feed(echo("/op Bob"))
        assert host.sent == ["/op Bob", "/player Bob role"]
        host.feed(echo("/player Bob role"), role_reply("admin"))
        assert host._player_roles == {"Bob": "admin"}
        assert host._operators == {"Bob"}

    def test_op_that_could_not_be_sent_records_no_role(self):
        host = HostWithPipe()
        host.join_with_role("Bob", "suplayer")
        host.pipe_open = False
        host._op_player("Bob")
        assert host._player_roles == {"Bob": "suplayer"}
        assert host._operators == set()

    def test_deop_that_could_not_be_sent_keeps_the_role(self):
        host = HostWithPipe()
        host.join_with_role("Amy", "admin")
        host.pipe_open = False
        host._deop_player("Amy")
        assert host._player_roles == {"Amy": "admin"}
        assert host._operators == {"Amy"}

    def test_a_role_command_typed_at_the_console_is_followed_up(self):
        host = FakeHost(rules=[ADMIN_ONLY_RULE])
        host.join_with_role("Amy", "admin")
        host.sent.clear()
        host.feed(echo("/player Amy role suplayer"))
        assert host.sent == ["/player Amy role"]
        host.feed(echo("/player Amy role"), role_reply("suplayer"))
        host.sent.clear()
        host.feed(chat("Amy", "!day"))
        assert host.sent == []
        assert host._operators == set()


class TestConsoleRoleChanges:
    """A role command typed at the console (or sent by a schedule or a
    custom command). The server reports it; VSSM then asks again."""

    def test_the_old_role_stops_counting_as_soon_as_the_change_is_reported(self):
        host = FakeHost(rules=[ADMIN_ONLY_RULE])
        host.join_with_role("Amy", "admin")
        host.sent.clear()
        host.feed(echo("/player Amy role suplayer"),
                  chat("Amy", "!day"))          # before the new answer
        assert host.sent == ["/player Amy role"]
        assert host._operators == set()

    def test_the_name_may_be_typed_in_another_letter_case(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.sent.clear()
        host.feed(echo("/player amy role suplayer"))
        assert host.sent == ["/player Amy role"]
        assert host._player_roles == {}

    def test_words_after_the_command_do_not_hide_it(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.sent.clear()
        host.feed(echo("/player Amy role suplayer now"))
        assert host.sent == ["/player Amy role"]

    def test_a_selector_can_mean_anyone_so_everyone_is_asked_about(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.join_with_role("Bob", "suplayer")
        host.sent.clear()
        host.feed(echo("/player o[] role suplayer"))
        assert host._player_roles == {}
        assert host._operators == set()
        host.feed(echo("/player Amy role"), role_reply("suplayer"),
                  echo("/player Bob role"), role_reply("suplayer"))
        assert host.sent == ["/player Amy role", "/player Bob role"]
        assert host._player_roles == {"Amy": "suplayer", "Bob": "suplayer"}

    def test_a_uid_can_mean_anyone_so_everyone_is_asked_about(self):
        # A uid can be made of name characters only, but it is longer
        # than a player name can be.
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.sent.clear()
        host.feed(echo("/player AbCdEfGhIjKlMnOpQrStUvWx role suplayer"))
        assert host.sent == ["/player Amy role"]
        assert host._player_roles == {}

    def test_a_change_for_someone_who_is_not_online_concerns_nobody_here(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.sent.clear()
        host.feed(echo("/op Zed"))
        assert host.sent == []
        assert host._player_roles == {"Amy": "admin"}

    def test_role_command_text_inside_another_command_changes_nothing(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.sent.clear()
        host.feed(echo("/announce /op Amy"),
                  echo("/announce /player Amy role suplayer"))
        assert host.sent == []
        assert host._player_roles == {"Amy": "admin"}


class TestListWithConnectionsNotInTheWorldYet:
    def test_a_connection_on_its_way_in_does_not_empty_the_list(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.join_with_role("Bob", "suplayer")
        host.feed(LIST_HEADER, CONNECTING, playing("Amy"), playing("Bob"),
                  OTHER_LINE)
        assert host._players == ["Amy", "Bob"]
        assert host._player_roles == {"Amy": "admin", "Bob": "suplayer"}

    def test_a_player_who_has_joined_and_is_still_loading_stays_listed(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.join_with_role("Bob", "suplayer")
        host.feed(LIST_HEADER,
                  "Connected [3] Bob [::ffff:10.0.0.7]:45893 (50ms)",
                  playing("Amy"), OTHER_LINE)
        assert sorted(host._players) == ["Amy", "Bob"]
        assert host._player_roles == {"Amy": "admin", "Bob": "suplayer"}

    def test_a_list_of_connections_only_means_nobody_is_playing(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.feed(LIST_HEADER, CONNECTING, OTHER_LINE)
        assert host._players == []


class TestAnswersThatCannotBeRead:
    def test_such_an_answer_gives_nobody_a_role_and_uses_up_its_lookup(self):
        host = FakeHost()
        host.feed(joins("Mallory"))
        host.advance(2000)
        host.feed(echo("/player Mallory role"), ANSWER_FOR_TWO_RECORDS)
        assert host._player_roles == {}
        # A late answer to something an admin typed earlier.
        host.feed(role_reply("admin"))
        assert host._player_roles == {}
        assert host._operators == set()

    def test_such_an_answer_lets_the_next_lookup_go(self):
        host = FakeHost()
        host.feed(joins("Mallory"), joins("Amy"))
        host.advance(2000)
        host.feed(echo("/player Mallory role"), ANSWER_FOR_TWO_RECORDS)
        assert host.sent == ["/player Mallory role", "/player Amy role"]

    def test_without_reports_such_an_answer_is_still_the_answer(self):
        host = FakeHost()
        host.feed(joins("Mallory"), joins("Amy"))
        host.advance(2000)
        host.feed(ANSWER_FOR_TWO_RECORDS)
        assert host.sent == ["/player Mallory role", "/player Amy role"]
        host.feed(role_reply("admin"))
        assert host._player_roles == {"Amy": "admin"}


class TestLookupsTypedForSomebodyWhoIsNotOnline:
    def test_the_answer_is_not_given_to_them_when_they_join_meanwhile(self):
        # The answer to a lookup typed earlier can come late, and the
        # last lookup the server reported was for Mallory, who was not
        # online then.
        host = FakeHost()
        host.feed(echo("/player amy role"),
                  echo("/player Mallory role"),
                  joins("Mallory"),
                  role_reply("admin"))
        assert host._player_roles == {}
        assert host._operators == set()

    def test_a_lookup_typed_for_a_listed_player_is_used(self):
        host = FakeHost()
        host.join_with_role("Amy", "suplayer")
        host.feed(echo("/player Amy role"), role_reply("admin"))
        assert host._player_roles == {"Amy": "admin"}


class TestAskingAgainAfterNoAnswer:
    """A listed player with no role on record is asked about again at
    the next player list, but not at every one for ever."""

    def test_a_player_whose_lookups_get_no_answer_is_asked_less_and_less_often(self):
        host = FakeHost()
        asked_at = []
        for poll in range(1, 50):
            before = len(host.sent)
            host.feed(*list_of("Amy"))
            if len(host.sent) > before:
                asked_at.append(poll)
            host.advance(30000)         # no answer comes
        assert asked_at == [1, 2, 4, 8, 16, 32, 48]

    def test_an_answer_ends_the_asking(self):
        host = FakeHost()
        host.feed(*list_of("Amy"))
        host.advance(30000)
        host.feed(*list_of("Amy"))
        host.feed(echo("/player Amy role"), role_reply("admin"))
        host.sent.clear()
        for _ in range(5):
            host.advance(30000)
            host.feed(*list_of("Amy"))
        assert host.sent == []
        assert host._player_roles == {"Amy": "admin"}

    def test_a_player_who_comes_back_is_asked_about_from_the_start(self):
        host = FakeHost()
        for _ in range(3):
            host.feed(*list_of("Amy"))
            host.advance(30000)
        host.feed(*list_of())           # she is gone
        host.sent.clear()
        host.feed(*list_of("Amy"))      # and back
        host.advance(30000)
        host.feed(*list_of("Amy"))
        assert host.sent == ["/player Amy role", "/player Amy role"]

    def test_a_reported_role_change_is_followed_up_at_once_all_the_same(self):
        host = FakeHost()
        for _ in range(3):
            host.feed(*list_of("Amy"))
            host.advance(30000)
        host.sent.clear()
        host.feed(echo("/op Amy"))
        assert host.sent == ["/player Amy role"]


class TestMenuRoleIsChecked:
    def test_a_menu_role_the_server_has_not_answered_for_is_asked_about_at_the_next_list(self):
        # The menu's command, or the server's report of it, can get
        # lost. The role set by the menu is then only what was hoped for.
        host = FakeHost()
        host.join_with_role("Bob", "suplayer")
        host.sent.clear()
        host._op_player("Bob")
        assert host.sent == ["/op Bob"]
        host.feed(*list_of("Bob"))
        assert host.sent == ["/op Bob", "/player Bob role"]
        host.feed(echo("/player Bob role"), role_reply("suplayer"))
        assert host._player_roles == {"Bob": "suplayer"}
        assert host._operators == set()

    def test_without_reports_the_answer_to_the_menus_own_lookup_settles_it(self):
        host = FakeHost()
        host.feed(joins("Bob"))
        host.advance(2000)
        host.feed(role_reply("suplayer"))
        host._op_player("Bob")          # writes /op Bob and the lookup
        host.feed(role_reply("admin"))
        host.sent.clear()
        host.feed(LIST_HEADER, playing("Bob"), OTHER_LINE)
        assert host.sent == []
        assert host._player_roles == {"Bob": "admin"}

    def test_a_role_the_server_has_answered_for_is_not_asked_about_again(self):
        host = FakeHost()
        host.join_with_role("Bob", "suplayer")
        host._op_player("Bob")
        host.feed(echo("/op Bob"),
                  echo("/player Bob role"), role_reply("admin"))
        host.sent.clear()
        host.feed(*list_of("Bob"))
        assert host.sent == []
        assert host._player_roles == {"Bob": "admin"}


class _Label:
    def __init__(self, role):
        self.text = f"[{role}]" if role else ""

    def configure(self, text):
        self.text = text


class HostWithRows(FakeHost):
    """Keeps a stand-in for the role label on each player's row, as the
    window does when it draws the rows, and counts how often all the
    rows were drawn again."""

    def __init__(self, rules=()):
        self.redraws = 0
        super().__init__(rules)

    def _rerender_players(self):
        self.redraws += 1
        self._player_role_labels = {
            name: _Label(self._player_roles.get(name))
            for name in self._players}

    def shown(self):
        return {name: label.text
                for name, label in self._player_role_labels.items()}


class TestPlayerRows:
    def test_a_role_goes_onto_the_players_row(self):
        host = HostWithRows()
        host.join_with_role("Amy", "admin")
        assert host.shown() == {"Amy": "[admin]"}

    def test_a_dropped_role_comes_off_the_row(self):
        host = HostWithRows()
        host.join_with_role("Amy", "admin")
        host.feed(echo("/player Amy role suplayer"))
        assert host.shown() == {"Amy": ""}

    def test_a_role_changes_its_own_row_and_the_others_are_not_drawn_again(self):
        host = HostWithRows()
        host.feed(joins("Amy"), joins("Bob"))
        host.advance(2000)
        drawn = host.redraws
        host.feed(echo("/player Amy role"), role_reply("admin"),
                  echo("/player Bob role"), role_reply("suplayer"))
        assert host.shown() == {"Amy": "[admin]", "Bob": "[suplayer]"}
        assert host.redraws == drawn

    def test_a_command_that_can_mean_anyone_does_not_draw_all_rows_per_player(self):
        # Drawing every row once for each of thirty players inside one
        # line of output holds the window up for seconds.
        host = HostWithRows()
        names = [f"Player{n}" for n in range(30)]
        for name in names:
            host.join_with_role(name, "admin")
        drawn = host.redraws
        host.feed(echo("/player o[] role suplayer"))
        assert host.shown() == dict.fromkeys(names, "")
        assert host.redraws == drawn

    def test_with_no_row_to_change_all_rows_are_drawn(self):
        host = HostWithRows()
        host.feed(joins("Amy"))
        host.advance(2000)
        host._player_role_labels.clear()
        drawn = host.redraws
        host.feed(echo("/player Amy role"), role_reply("admin"))
        assert host.redraws == drawn + 1
        assert host.shown() == {"Amy": "[admin]"}


class TestTimings:
    def test_the_first_lookup_goes_out_two_seconds_after_the_join(self):
        host = FakeHost()
        host.feed(joins("Amy"))
        host.advance(1999)
        assert host.sent == []
        host.advance(1)
        assert host.sent == ["/player Amy role"]

    def test_a_player_who_left_and_came_back_is_asked_about_two_seconds_after_coming_back(self):
        host = FakeHost()
        host.feed(joins("Amy"))
        host.advance(1600)
        host.feed(leaves("Amy"), joins("Amy"))
        host.advance(1999)
        assert host.sent == []
        host.advance(1)
        assert host.sent == ["/player Amy role"]

    def test_a_second_join_line_starts_the_two_seconds_over(self):
        # No leave line was read in between (it is translated on a
        # server that is not set to English).
        host = FakeHost()
        host.feed(joins("Amy"))
        host.advance(1600)
        host.feed(joins("Amy"))
        host.advance(1999)
        assert host.sent == []
        host.advance(1)
        assert host.sent == ["/player Amy role"]

    def test_a_player_who_left_before_the_lookup_went_out_is_asked_about_when_back(self):
        host = FakeHost()
        host.feed(joins("Amy"), leaves("Amy"))
        host.advance(2000)              # the lookup that was due; she is gone
        assert host.sent == []
        host.feed(joins("Amy"))
        host.advance(2000)
        assert host.sent == ["/player Amy role"]

    def test_two_join_lines_in_a_row_bring_one_lookup(self):
        host = FakeHost()
        host.feed(joins("Amy"), joins("Amy"))
        host.advance(2000)
        host.feed(echo("/player Amy role"), role_reply("admin"))
        assert host.sent == ["/player Amy role"]
        assert host._player_roles == {"Amy": "admin"}

    def test_without_reports_the_next_lookup_is_held_back_forty_seconds(self):
        # Ten seconds for the reply, thirty for a late one.
        host = FakeHost()
        host.feed(joins("Amy"), joins("Mallory"))
        host.advance(2000)                  # Amy's lookup goes out
        host.advance(9999)
        host.advance(1)                     # ten seconds, no reply
        host.advance(29999)
        assert host.sent == ["/player Amy role"]
        host.advance(1)                     # thirty more
        assert host.sent == ["/player Amy role", "/player Mallory role"]

    def test_a_reply_five_seconds_after_the_report_is_nobodys(self):
        host = FakeHost()
        host.feed(joins("Amy"))
        host.advance(2000)
        host.feed(echo("/player Amy role"))
        host.advance(5000)
        host.feed(role_reply("admin"))
        assert host._player_roles == {}


class TestConsoleRoleChangesMore:
    def test_a_change_for_one_player_leaves_the_others_alone(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.join_with_role("Bob", "admin")
        host.sent.clear()
        host.feed(echo("/player Amy role suplayer"))
        assert host.sent == ["/player Amy role"]
        assert host._player_roles == {"Bob": "admin"}

    def test_two_listed_names_that_differ_only_in_case_are_both_asked_about(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.join_with_role("amy", "admin")
        host.sent.clear()
        host.feed(echo("/player AMY role suplayer"))
        assert host._player_roles == {}
        assert host._operators == set()
        host.feed(echo("/player Amy role"), role_reply("suplayer"),
                  echo("/player amy role"), role_reply("suplayer"))
        assert host.sent == ["/player Amy role", "/player amy role"]

    def test_sixteen_characters_is_a_name_and_one_more_is_not(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.sent.clear()
        host.feed(echo("/op " + "x" * 16))      # a name; nobody here
        assert host.sent == []
        assert host._player_roles == {"Amy": "admin"}
        host.feed(echo("/op " + "x" * 17))      # too long for a name
        assert host.sent == ["/player Amy role"]
        assert host._player_roles == {}

    def test_op_with_a_selector_can_mean_anyone(self):
        host = FakeHost()
        host.join_with_role("Amy", "suplayer")
        host.sent.clear()
        host.feed(echo("/op o[]"))
        assert host.sent == ["/player Amy role"]
        assert host._player_roles == {}

    def test_the_first_command_the_server_reports_is_followed_up_too(self):
        # No command had been reported before this one.
        host = FakeHost(rules=[ADMIN_ONLY_RULE])
        host.feed(joins("Amy"))
        host.advance(2000)
        host.feed(role_reply("admin"))          # matched without a report
        assert host._player_roles == {"Amy": "admin"}
        host.sent.clear()
        host.feed(echo("/player Amy role suplayer"))
        assert host._player_roles == {}
        assert host.sent == ["/player Amy role"]

    def test_a_reported_change_drops_the_role_even_while_a_lookup_is_pending(self):
        # The pending lookup may have gone out before the change. (A
        # role on record with a lookup pending: menu OP on a server
        # that has not reported a command yet.)
        host = FakeHost()
        host.feed(joins("Bob"))
        host.advance(2000)
        host.feed(role_reply("suplayer"))
        host._op_player("Bob")                  # "admin" set, lookup sent
        assert host._player_roles == {"Bob": "admin"}
        host.feed(echo("/op Bob"))
        assert host._player_roles == {}
        assert host._operators == set()

    def test_a_join_line_drops_the_role_even_while_a_lookup_is_pending(self):
        host = FakeHost()
        host.feed(joins("Bob"))
        host.advance(2000)
        host.feed(role_reply("suplayer"))
        host._op_player("Bob")                  # "admin" set, lookup sent
        host.feed(joins("Bob"))
        assert host._player_roles == {}
        assert host._operators == set()


class TestPlayerListSyncMore:
    def test_every_listed_player_with_no_role_is_asked_about(self):
        host = FakeHost()
        host.feed(LIST_HEADER, playing("Amy"), playing("Bob"),
                  playing("Cat"), OTHER_LINE)
        host.feed(echo("/player Amy role"), role_reply("admin"),
                  echo("/player Bob role"), role_reply("suplayer"),
                  echo("/player Cat role"), role_reply("suplayer"))
        assert host.sent == ["/player Amy role", "/player Bob role",
                             "/player Cat role"]

    def test_a_name_listed_twice_is_one_player(self):
        host = FakeHost()
        host.feed(f"{TS}[Server Notification] "
                  "Connected players: alice, bob, alice")
        assert host._players == ["alice", "bob"]

    def test_a_list_left_open_by_a_stopped_server_is_gone_in_the_next_run(self):
        host = FakeHost()
        host.feed(LIST_HEADER, playing("Amy"))
        host.is_running = False         # the process ended mid-list
        host.advance(1000)              # the list's one-second timer
        host.is_running = True          # the server is started again
        host.feed(OTHER_LINE)
        assert host._players == []
        assert host.sent == []

    def test_an_empty_list_still_open_when_the_server_stops_removes_nobody(self):
        # (FakeHost keeps its players over a stop; the window clears
        # them itself.)
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.feed(LIST_HEADER)
        host.is_running = False
        host.advance(1000)
        assert host._players == ["Amy"]


class _Nothing:
    def stop(self):
        pass

    def get(self):
        return False


class StoppableHost(FakeHost):
    """Enough of the window for the real stop and crash code to run."""

    def __init__(self, rules=()):
        super().__init__(rules)
        self._shutdown_in_progress = False
        self.start_time = None
        self.server_process = None
        self._psutil_proc = None
        self.scheduled_restart_id = None
        self._shutdown_callbacks = []
        self._pending_stop_backup = False
        self._autorun_scheduler = _Nothing()
        self.autorestart_var = _Nothing()

    def _update_buttons_running(self, running):
        pass

    def _set_status(self, text, dot=None):
        pass

    def cancel_autosave_job(self):
        pass

    def _cancel_cron_schedule(self):
        pass

    def _discord_on_server_stop(self, why):
        pass

    def _write_crash_report(self, started, proc):
        pass

    def _record_crash(self):
        pass

    def stop(self):
        self._finalize_stop()

    def crash(self):
        self._on_process_exit_unexpected()


class TestServerStop:
    """Nothing read from a run that ended may reach the next one. Both
    ways a run ends are checked: a stop and a crash."""

    ENDINGS = (StoppableHost.stop, StoppableHost.crash)

    def test_nobody_keeps_a_role(self):
        for end in self.ENDINGS:
            host = StoppableHost()
            host.join_with_role("Amy", "admin")
            end(host)
            assert host._players == [], end.__name__
            assert host._player_roles == {}, end.__name__
            assert host._operators == set(), end.__name__

    def test_the_wait_for_a_late_reply_ends(self):
        for end in self.ENDINGS:
            host = StoppableHost()
            host.feed(joins("Amy"))
            host.advance(2000)              # Amy's lookup goes out
            host.advance(10000)             # no reply: the next is held back
            end(host)
            host.is_running = True          # started again
            host.feed(joins("Bob"))
            host.advance(2000)
            assert host.sent == ["/player Amy role", "/player Bob role"], \
                end.__name__
            host.feed(role_reply("suplayer"))
            assert host._player_roles == {"Bob": "suplayer"}, end.__name__

    def test_a_player_list_still_open_does_not_reach_the_next_run(self):
        for end in self.ENDINGS:
            host = StoppableHost()
            host.feed(LIST_HEADER, playing("Amy"), playing("Bob"))
            end(host)
            host.is_running = True          # started again at once
            host.advance(1000)              # the old list's timer
            assert host._players == [], end.__name__
            host.feed(OTHER_LINE)           # the new run's first line
            assert host._players == [], end.__name__
            assert host.sent == [], end.__name__

    def test_a_lookup_due_from_the_run_that_ended_is_not_sent_in_the_next(self):
        for end in self.ENDINGS:
            host = StoppableHost()
            host.feed(joins("Amy"))
            host.advance(1500)
            end(host)
            host.is_running = True
            host.feed(joins("Amy"))         # she joins the new run at once
            host.advance(500)               # when the old lookup was due
            assert host.sent == [], end.__name__
            host.advance(1500)
            assert host.sent == ["/player Amy role"], end.__name__


def _window_source():
    """VSSM.py as a syntax tree. It is read, not run: running it opens
    the window."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        os.pardir, "VSSM.py")
    with open(path, encoding="utf-8") as fh:
        return ast.parse(fh.read())


def _window_init():
    """ServerManagerApp.__init__ as a syntax tree."""
    for node in ast.walk(_window_source()):
        if isinstance(node, ast.ClassDef) and node.name == "ServerManagerApp":
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == "__init__":
                    return item
    raise AssertionError("ServerManagerApp.__init__ not found in VSSM.py")


def _app_sources():
    """Every source file of the app as (path, syntax tree): VSSM.py and
    the packages it is made of. The tests are not part of it."""
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
    paths = ["VSSM.py"]
    for package in ("backup", "core", "host", "mods", "ui"):
        for folder, _, files in os.walk(os.path.join(root, package)):
            for name in files:
                if name.endswith(".py"):
                    full = os.path.join(folder, name)
                    paths.append(
                        os.path.relpath(full, root).replace(os.sep, "/"))
    for path in sorted(paths):
        with open(os.path.join(root, path), encoding="utf-8-sig") as fh:
            yield path, ast.parse(fh.read())


def _names_on(node):
    """The names a syntax node carries, whatever kind of node it is: an
    attribute, a plain name, an import, an argument, a string."""
    return [getattr(node, field, None)
            for field in ("attr", "id", "name", "asname", "arg", "value")]


def _attributes_set_in(tree):
    """Every NAME that `tree` binds or deletes as self.NAME: with "="
    in any of its forms, as the target of a "for" or a "with", with
    "del", and with setattr or delattr where the name is written out."""
    names = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute)
                and not isinstance(node.ctx, ast.Load)
                and isinstance(node.value, ast.Name)
                and node.value.id == "self"):
            names.add(node.attr)
        elif (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("setattr", "delattr")
                and len(node.args) >= 2
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == "self"
                and isinstance(node.args[1], ast.Constant)):
            names.add(node.args[1].value)
    return names


class TestWindowSetUp:
    """The stand-in host above and the window set player tracking up
    with one method, so the tests in this file run on the state the
    window starts with. With a set-up of its own the stand-in would not
    notice the window's being different, and a line handler that meets
    a missing or wrong attribute logs the error and carries on, which
    in the app looks like players without roles, not like a crash."""

    @staticmethod
    def _what_the_set_up_makes():
        class Bare(PlayersMixin):
            _send_internal_command = after = None
        bare = Bare()
        bare._init_player_tracking()
        return set(vars(bare))

    def test_the_window_calls_the_set_up_once_whatever_else_happens(self):
        # At the top level of __init__: not under an "if", not in a loop.
        init = _window_init()
        calls = [stmt for stmt in init.body
                 if isinstance(stmt, ast.Expr)
                 and ast.unparse(stmt.value) == "self._init_player_tracking()"]
        assert len(calls) == 1
        # And it is named nowhere else in __init__, in whatever form.
        named = [node for node in ast.walk(init)
                 if isinstance(node, ast.Attribute)
                 and node.attr == "_init_player_tracking"]
        assert len(named) == 1

    def test_the_set_up_comes_before_the_window_is_built(self):
        # First the state, then the widgets that show it.
        steps = [ast.unparse(stmt.value) for stmt in _window_init().body
                 if isinstance(stmt, ast.Expr)]
        assert (steps.index("self._init_player_tracking()")
                < steps.index("self._build_ui()"))

    def test_the_window_sets_none_of_it_up_again(self):
        # Anywhere in VSSM.py, not only in __init__.
        made = self._what_the_set_up_makes()
        again = made & _attributes_set_in(_window_source())
        assert made and not again, sorted(again)

    def test_the_set_up_is_the_players_mixins_and_nobody_elses(self):
        # In the whole app the name stands in two places: where
        # PlayersMixin defines it and where the window calls it. A
        # mixin that comes before PlayersMixin in the window's bases
        # could put one of its own in front, and so could a function
        # that is attached to the window class by name.
        defined, named = [], []
        for path, tree in _app_sources():
            for node in ast.walk(tree):
                if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and node.name == "_init_player_tracking"):
                    defined.append(path)
                elif "_init_player_tracking" in _names_on(node):
                    named.append(path)
        assert defined == ["host/players.py"]
        assert named == ["VSSM.py"]

    def test_no_stand_in_host_has_a_set_up_of_its_own(self):
        stand_ins = [value for value in globals().values()
                     if isinstance(value, type) and issubclass(value, FakeHost)]
        assert FakeHost in stand_ins and len(stand_ins) > 1
        for cls in stand_ins:
            assert (cls._init_player_tracking
                    is PlayersMixin._init_player_tracking), cls.__name__

    def test_the_stand_in_host_starts_with_what_the_set_up_made(self):
        made = {}

        class Watched(FakeHost):
            def _init_player_tracking(self):
                super()._init_player_tracking()
                made.update(vars(self))

        host = Watched()
        names = self._what_the_set_up_makes()
        assert names and names <= set(made)
        for name in sorted(names):
            assert vars(host)[name] is made[name], name

    def test_role_lookups_get_the_hosts_send_and_a_timer_in_seconds(self):
        host = FakeHost()
        host._role_lookups.request("Amy")
        assert host.sent == ["/player Amy role"]
        waits = sorted(job[0] for job in host._jobs)
        assert waits == [10000]         # the wait for a reply, in ms


# A login waiting in the queue of a full server, as /list clients shows
# it. The name is the one the client sent, here one that makes the row
# end the way the line for a refused login does.
QUEUED_LIKE_A_REFUSED_LOGIN = (
    "Queued [90] x fails to join (y [::ffff:10.0.0.9]:51000 (50ms)"
    " | Queue position: (1)")


class TestListRowThatEndsLikeARefusedLogin:
    def test_it_does_not_cut_the_list_off(self):
        # Wherever the row stands: the players after it are still read.
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.join_with_role("Bob", "suplayer")
        host.feed(LIST_HEADER, QUEUED_LIKE_A_REFUSED_LOGIN,
                  playing("Amy"), playing("Bob"), OTHER_LINE)
        assert host._players == ["Amy", "Bob"]
        assert host._player_roles == {"Amy": "admin", "Bob": "suplayer"}

    def test_it_names_nobody(self):
        host = FakeHost()
        host.feed(LIST_HEADER, QUEUED_LIKE_A_REFUSED_LOGIN, OTHER_LINE)
        assert host._players == []
        assert host.sent == []


class TestNamesThatDifferOnlyInCase:
    def test_a_change_for_one_of_them_leaves_everybody_else_alone(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.join_with_role("mal", "suplayer")
        host.join_with_role("MAL", "suplayer")
        host.sent.clear()
        host.feed(echo("/player mal role crplayer"))
        assert host._player_roles == {"Amy": "admin"}
        assert host._operators == {"Amy"}
        host.feed(echo("/player mal role"), role_reply("crplayer"),
                  echo("/player MAL role"), role_reply("suplayer"))
        assert host.sent == ["/player mal role", "/player MAL role"]
        assert host._player_roles == {"Amy": "admin", "mal": "crplayer",
                                      "MAL": "suplayer"}

    def test_the_one_with_no_role_yet_is_asked_about_as_well(self):
        host = FakeHost()
        host.join_with_role("mal", "suplayer")
        host.feed(joins("MAL"))             # her own lookup is not out yet
        host.sent.clear()
        host.feed(echo("/player MAL role admin"))
        host.feed(echo("/player mal role"), role_reply("suplayer"))
        assert host.sent == ["/player mal role", "/player MAL role"]


class TestListOrder:
    """A player list with the same players in another order changes
    nothing. The server lists a player who is still loading before the
    ones in the world, whatever order they joined in."""

    STILL_LOADING = "Connected [5] Dee [::ffff:10.0.0.7]:45893 (50ms)"

    def test_the_same_players_in_another_order_are_not_drawn_again(self):
        host = HostWithRows()
        for name in ("Amy", "Bob", "Cy"):
            host.join_with_role(name, "suplayer")
        host.feed(joins("Dee"))
        drawn = host.redraws
        host.feed(LIST_HEADER, self.STILL_LOADING, playing("Amy"),
                  playing("Bob"), playing("Cy"), OTHER_LINE)
        assert host._players == ["Amy", "Bob", "Cy", "Dee"]
        assert host.redraws == drawn

    def test_a_player_first_seen_in_a_list_goes_below_those_shown(self):
        host = FakeHost()
        host.feed(joins("Amy"), joins("Bob"))
        host.feed(LIST_HEADER, playing("Zed"), playing("Bob"),
                  playing("Amy"), OTHER_LINE)
        assert host._players == ["Amy", "Bob", "Zed"]

    def test_a_player_who_is_gone_leaves_the_others_where_they_were(self):
        host = HostWithRows()
        host.feed(joins("Amy"), joins("Bob"), joins("Cy"))
        drawn = host.redraws
        host.feed(LIST_HEADER, playing("Cy"), playing("Amy"), OTHER_LINE)
        assert host._players == ["Amy", "Cy"]
        assert host.redraws == drawn + 1

    def test_the_places_do_not_follow_the_names(self):
        # Zed joined before Amy; Mia comes before Bob in the list.
        host = FakeHost()
        host.feed(joins("Zed"), joins("Amy"))
        host.feed(LIST_HEADER, playing("Amy"), playing("Mia"),
                  playing("Zed"), playing("Bob"), OTHER_LINE)
        assert host._players == ["Zed", "Amy", "Mia", "Bob"]

    def test_a_name_in_another_letter_case_is_another_player(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.feed(*list_of("amy"))
        assert host._players == ["amy"]
        assert host._player_roles == {}


class TestListTimer:
    """A list block ends one second after its last row when nothing
    else is logged."""

    def test_every_row_starts_the_second_over(self):
        host = FakeHost()
        host.feed(joins("Amy"), joins("Bob"))
        host.feed(LIST_HEADER, playing("Amy"))
        host.advance(900)
        host.feed(CONNECTING)               # a row that names nobody
        host.advance(900)
        assert host._list_buffer_active is True
        host.feed(playing("Bob"))
        host.advance(999)
        assert host._list_buffer_active is True
        assert host._players == ["Amy", "Bob"]
        host.advance(1)
        assert host._list_buffer_active is False
        assert host._players == ["Amy", "Bob"]

    def test_a_row_that_names_a_player_starts_it_over_too(self):
        host = FakeHost()
        host.feed(joins("Amy"), joins("Bob"))
        host.feed(LIST_HEADER)
        host.advance(900)
        host.feed(playing("Amy"))
        host.advance(900)
        assert host._list_buffer_active is True
        host.feed(playing("Bob"), OTHER_LINE)
        assert host._players == ["Amy", "Bob"]

    def test_a_row_with_no_list_open_adds_nobody(self):
        host = FakeHost()
        host.feed(joins("Amy"))
        host.feed(playing("Zed"), OTHER_LINE)
        host.advance(3000)
        assert host._players == ["Amy"]
        assert host.sent == ["/player Amy role"]


class TestListWithARowThatCannotBeRead:
    def test_a_connected_row_with_such_a_name_does_not_cut_the_list_off(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.feed(echo("/list clients"), LIST_HEADER,
                  "Connected [3] \u0416\u0443\u043a"
                  " [::ffff:10.0.0.9]:45893 (50ms) (3s inactive)",
                  playing("Amy"), OTHER_LINE)
        assert host._players == ["Amy"]
        assert host._player_roles == {"Amy": "admin"}


class TestLookupsTypedForSomebodyWhoIsOnline:
    def test_a_lookup_typed_for_a_listed_player_with_no_role_yet_is_used(self):
        # Who is online decides, not who has a role already.
        host = FakeHost()
        host.feed(joins("Amy"))             # her own lookup is not out yet
        host.feed(echo("/player Amy role"), role_reply("admin"))
        assert host._player_roles == {"Amy": "admin"}


class TestAskingAgainStartsOver:
    """The count of lookups without an answer starts over when a role
    is recorded or dropped, and when the server stops."""

    @staticmethod
    def _four_lists_without_an_answer(host):
        for _ in range(4):                  # asked at the 1st, 2nd and 4th
            host.feed(*list_of("Amy"))
            host.advance(30000)
        host.sent.clear()

    def test_a_menu_role_is_asked_about_at_the_next_list_all_the_same(self):
        host = FakeHost()
        self._four_lists_without_an_answer(host)
        host._op_player("Amy")
        host.feed(*list_of("Amy"))
        assert host.sent == ["/op Amy", "/player Amy role"]

    def test_a_dropped_role_starts_the_count_over(self):
        host = FakeHost()
        self._four_lists_without_an_answer(host)
        host.feed(echo("/op Amy"))          # asked at once
        host.advance(30000)                 # no answer
        host.sent.clear()
        host.feed(*list_of("Amy"))
        assert host.sent == ["/player Amy role"]

    def test_the_count_does_not_reach_the_next_run(self):
        for end in (StoppableHost.stop, StoppableHost.crash):
            host = StoppableHost()
            self._four_lists_without_an_answer(host)
            end(host)
            host.is_running = True
            host.feed(*list_of("Amy"))
            assert host.sent == ["/player Amy role"], end.__name__

    def test_a_list_read_while_the_first_lookup_is_on_its_way_is_not_counted(self):
        host = FakeHost()
        host.feed(joins("Amy"))
        host.feed(*list_of("Amy"))          # her lookup is due in 2 s
        host.advance(2000)
        host.advance(30000)                 # no answer
        asked = []
        for _ in range(3):
            before = len(host.sent)
            host.feed(*list_of("Amy"))
            asked.append(len(host.sent) > before)
            host.advance(30000)
        assert asked == [True, True, False]


class TestFoundByAListAfterLeaving:
    def test_a_player_who_left_and_is_listed_again_is_asked_about_at_once(self):
        # The lookup that was due for the earlier join must not stand
        # in the way.
        host = FakeHost()
        host.feed(joins("Amy"))
        host.advance(1000)
        host.feed(leaves("Amy"))
        host.feed(*list_of("Amy"))
        assert host.sent == ["/player Amy role"]
        host.advance(1000)                  # when the old lookup was due
        assert host.sent == ["/player Amy role"]

    def test_a_player_listed_in_the_next_run_is_asked_about_at_once(self):
        for end in (StoppableHost.stop, StoppableHost.crash):
            host = StoppableHost()
            host.feed(joins("Amy"))
            host.advance(1500)
            end(host)
            host.is_running = True
            host.feed(*list_of("Amy"))
            assert host.sent == ["/player Amy role"], end.__name__


class StoppableHostWithRows(StoppableHost, HostWithRows):
    pass


class TestRowsAfterAStop:
    def test_no_row_is_left_on_screen(self):
        for end in (StoppableHost.stop, StoppableHost.crash):
            host = StoppableHostWithRows()
            host.join_with_role("Amy", "admin")
            end(host)
            assert host.shown() == {}, end.__name__


class _Widget:
    """Stands in for a tkinter Frame or Label."""

    def __init__(self, parent=None, **options):
        self.parent = parent
        self.options = dict(options)
        self.children = []
        if parent is not None:
            parent.children.append(self)

    def pack(self, **options):
        pass

    def bind(self, event, handler):
        pass

    def configure(self, **options):
        self.options.update(options)

    def destroy(self):
        self.parent.children.remove(self)

    def winfo_children(self):
        return list(self.children)


class _Tk:
    """What host/players.py uses of tkinter when it draws the rows."""
    Frame = Label = _Widget

    def __getattr__(self, name):
        if name.isupper():
            # LEFT, RIGHT, X and the like, from tkinter itself: one it
            # does not have fails here as it would in the window.
            return getattr(tkinter, name)
        raise AttributeError(name)


_TK = _Tk()


class _Var:
    def set(self, value):
        self.value = value


class HostWithRealRows(FakeHost):
    """Draws the player rows with the real code, on stand-in widgets."""
    F_NORMAL = F_SMALL = None

    def __init__(self, rules=()):
        super().__init__(rules)
        self.player_list_frame = _Widget()
        self.player_count_var = _Var()
        self._player_timer_labels = {}

    def _discord_players_changed(self):
        pass

    def _rerender_players(self):
        # Every row is drawn from here, whatever asked for it: a line,
        # a timer, a stop, the player menu.
        real = players_module.tk
        players_module.tk = _TK
        try:
            PlayersMixin._rerender_players(self)
        finally:
            players_module.tk = real


class StoppableHostWithRealRows(StoppableHost, HostWithRealRows):
    pass


class TestRealPlayerRows:
    def test_every_listed_player_has_a_role_label_and_nobody_else_has(self):
        host = HostWithRealRows()
        host.feed(joins("Amy"), joins("Bob"))
        assert sorted(host._player_role_labels) == ["Amy", "Bob"]
        host.feed(leaves("Amy"))
        assert sorted(host._player_role_labels) == ["Bob"]
        assert len(host.player_list_frame.winfo_children()) == 1

    def test_a_role_goes_onto_the_row_that_is_there(self):
        host = HostWithRealRows()
        host.feed(joins("Amy"))
        host.advance(2000)
        rows = host.player_list_frame.winfo_children()
        assert host._player_role_labels["Amy"].options["text"] == ""
        host.feed(echo("/player Amy role"), role_reply("admin"))
        assert host.player_list_frame.winfo_children() == rows
        assert host._player_role_labels["Amy"].options["text"] == "[admin]"

    def test_a_list_closed_by_its_timer_draws_its_rows(self):
        host = HostWithRealRows()
        host.feed(joins("Amy"))
        host.feed(LIST_HEADER, playing("Amy"), playing("Bob"))
        host.advance(1000)
        assert sorted(host._player_role_labels) == ["Amy", "Bob"]
        assert len(host.player_list_frame.winfo_children()) == 2

    def test_a_stop_leaves_no_row(self):
        for end in (StoppableHost.stop, StoppableHost.crash):
            host = StoppableHostWithRealRows()
            host.join_with_role("Amy", "admin")
            end(host)
            assert host._player_role_labels == {}, end.__name__
            left = host.player_list_frame.winfo_children()
            assert [widget.options["text"] for widget in left] == \
                ["\u2014 No players connected \u2014"], end.__name__

    def test_the_real_tkinter_is_back_after_a_draw_that_fails(self):
        class DrawFailed(Exception):
            pass

        class BrokenFrame:
            def winfo_children(self):
                raise DrawFailed

        host = HostWithRealRows()
        host.player_list_frame = BrokenFrame()
        failed = False
        try:
            host._rerender_players()
        except DrawFailed:
            failed = True
        assert failed and players_module.tk is tkinter


class TestANameThatOnlyStartsLikeAListedOne:
    def test_a_role_change_for_it_is_for_somebody_else(self):
        host = FakeHost()
        host.join_with_role("Amy", "admin")
        host.sent.clear()
        host.feed(echo("/player Am role suplayer"), echo("/op A"))
        assert host.sent == []
        assert host._player_roles == {"Amy": "admin"}


class TestARowBeforeAnyList:
    def test_a_row_as_the_very_first_line_adds_nobody(self):
        host = FakeHost()
        host.feed(playing("Zed"), OTHER_LINE)
        host.advance(3000)
        assert host._players == []
        assert host.sent == []


class HostWithConsole(FakeHost):
    """Keeps what is written to the console pane."""

    def __init__(self, rules=()):
        self.console = []
        super().__init__(rules)

    def append_console(self, text, tag="info"):
        self.console.append((text, tag))


class TestHowLookupsAreWritten:
    def test_a_lookup_is_not_shown_in_the_console(self):
        # It is VSSM's own question, not something the admin typed.
        host = HostWithConsole()
        host.feed(joins("Amy"))
        shown = len(host.console)
        host.advance(2000)
        assert host.sent == ["/player Amy role"]
        assert host.console[shown:] == []

    def test_a_lookup_that_could_not_be_written_is_not_waited_for(self):
        host = HostWithPipe()
        host.feed(joins("Amy"))
        host.pipe_open = False
        host.advance(2000)              # her lookup cannot be written
        host.pipe_open = True
        host.feed(*list_of("Amy"))
        assert host.sent == ["/player Amy role"]


class TestDroppedByAListWhileTheFirstLookupIsDue:
    def test_a_player_dropped_at_that_moment_is_not_asked_about(self):
        # The list's timer and her first lookup come due in one wait.
        host = FakeHost()
        host.feed(joins("Amy"), LIST_HEADER)
        host.advance(2000)
        assert host._players == []
        assert host.sent == []


class TestTheStandInTimers:
    """FakeHost.advance is not the code under test, but the tests above
    lean on its doing this the way Tk's timers do."""

    def test_a_job_cancelled_by_an_earlier_one_does_not_run(self):
        host = FakeHost()
        ran = []
        later = host.after(2000, ran.append, "later")
        host.after(1000, host.after_cancel, later)
        host.advance(2000)
        assert ran == []
