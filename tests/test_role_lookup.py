"""Tests for core.role_lookup: asking the server for player roles and
matching each "Player has role X" reply to the player it is about.

The reply carries no name. A reply credited to the wrong player hands
that player someone else's rights for custom chat commands.
"""
from core.role_lookup import RoleLookups


class Timers:
    """Stands in for the window's timer: advance() runs what is due."""

    def __init__(self):
        self.now = 0.0
        self._jobs = []

    def call_later(self, secs, fn):
        self._jobs.append((self.now + secs, fn))

    def advance(self, secs):
        self.now += secs
        due = [job for job in self._jobs if job[0] <= self.now]
        self._jobs = [job for job in self._jobs if job[0] > self.now]
        for _, fn in sorted(due, key=lambda job: job[0]):
            fn()


def make(accepts_input=True):
    """Return (lookups, sent, timers). `sent` lists the console commands
    written to the server."""
    timers = Timers()
    sent = []

    def send(cmd):
        if accepts_input:
            sent.append(cmd)
        return accepts_input

    lookups = RoleLookups(send=send, call_later=timers.call_later,
                          reply_timeout=10.0, echo_window=5.0,
                          late_reply_wait=30.0)
    return lookups, sent, timers


class TestAsking:
    def test_asks_the_server_for_the_players_role(self):
        lookups, sent, _ = make()
        lookups.request("Steve")
        assert sent == ["/player Steve role"]

    def test_asks_about_one_player_at_a_time(self):
        lookups, sent, _ = make()
        lookups.request("Amy")
        lookups.request("Bob")
        assert sent == ["/player Amy role"]
        assert lookups.claim_reply() == "Amy"
        assert sent == ["/player Amy role", "/player Bob role"]

    def test_text_that_is_not_a_player_name_is_never_sent(self):
        lookups, sent, _ = make()
        for name in ("Mallory role admin", "Steve\n/op Mallory", "", None):
            lookups.request(name)
        assert sent == []

    def test_a_waiting_player_is_asked_about_once(self):
        lookups, sent, _ = make()
        lookups.request("Amy")
        lookups.request("Bob")
        lookups.request("Bob")
        assert lookups.claim_reply() == "Amy"
        assert lookups.claim_reply() == "Bob"
        assert sent == ["/player Amy role", "/player Bob role"]

    def test_waiting_lookups_go_out_in_the_order_asked(self):
        lookups, sent, _ = make()
        for name in ("Amy", "Bob", "Cat"):
            lookups.request(name)
        assert lookups.claim_reply() == "Amy"
        assert lookups.claim_reply() == "Bob"
        assert lookups.claim_reply() == "Cat"
        assert sent == ["/player Amy role", "/player Bob role",
                        "/player Cat role"]

    def test_a_lookup_the_server_did_not_take_does_not_block_the_next(self):
        timers = Timers()
        sent = []
        taking = [False]

        def send(cmd):
            if taking[0]:
                sent.append(cmd)
            return taking[0]

        lookups = RoleLookups(send=send, call_later=timers.call_later)
        lookups.request("Amy")
        taking[0] = True
        lookups.request("Bob")
        assert sent == ["/player Bob role"]
        assert lookups.claim_reply() == "Bob"


class TestMatchingByEcho:
    """The server reports each command before running it, so the report
    names the player the next role reply is about."""

    def test_reply_goes_to_the_player_named_in_the_echo(self):
        lookups, _, _ = make()
        lookups.request("Amy")
        lookups.on_console_echo("/player Amy role")
        assert lookups.claim_reply() == "Amy"

    def test_a_late_reply_still_goes_to_the_right_player(self):
        lookups, sent, timers = make()
        lookups.on_console_echo("/list clients")   # this server echoes
        lookups.request("Amy")
        lookups.request("Bob")
        timers.advance(10.0)          # the server stalls; Amy's lookup gives way
        assert sent == ["/player Amy role", "/player Bob role"]
        lookups.on_console_echo("/player Amy role")
        assert lookups.claim_reply() == "Amy"
        lookups.on_console_echo("/player Bob role")
        assert lookups.claim_reply() == "Bob"

    def test_reply_with_no_lookup_echo_before_it_is_not_matched(self):
        lookups, _, _ = make()
        lookups.on_console_echo("/list clients")   # this server echoes
        lookups.request("Amy")
        assert lookups.claim_reply() is None

    def test_another_command_after_the_echo_ends_the_match(self):
        lookups, _, _ = make()
        lookups.request("Amy")
        lookups.on_console_echo("/player Amy role")
        lookups.on_console_echo("/time set day")
        assert lookups.claim_reply() is None

    def test_the_echo_is_used_for_one_reply_only(self):
        lookups, _, _ = make()
        lookups.request("Amy")
        lookups.on_console_echo("/player Amy role")
        assert lookups.claim_reply() == "Amy"
        assert lookups.claim_reply() is None

    def test_an_old_echo_does_not_match_a_reply(self):
        lookups, _, timers = make()
        lookups.request("Amy")
        lookups.on_console_echo("/player Amy role")
        timers.advance(5.0)
        assert lookups.claim_reply() is None

    def test_a_newer_echo_is_not_cut_short_by_an_older_ones_timer(self):
        lookups, _, timers = make()
        lookups.on_console_echo("/player Amy role")
        assert lookups.claim_reply() == "Amy"
        timers.advance(4.0)
        lookups.on_console_echo("/player Bob role")
        timers.advance(1.0)           # the first echo's five seconds are up
        assert lookups.claim_reply() == "Bob"

    def test_reply_about_a_player_who_left_goes_to_nobody(self):
        lookups, sent, _ = make()
        lookups.request("Amy")
        lookups.request("Bob")
        lookups.forget("Amy")
        lookups.on_console_echo("/player Amy role")
        assert lookups.claim_reply() is None
        assert sent == ["/player Amy role", "/player Bob role"]

    def test_reply_about_someone_else_does_not_end_the_lookup_that_is_out(self):
        lookups, sent, _ = make()
        lookups.request("Amy")
        lookups.request("Bob")
        lookups.on_console_echo("/player Zed role")    # typed at the console
        assert lookups.claim_reply() == "Zed"
        assert sent == ["/player Amy role"]            # Amy's is still out

    def test_a_name_in_another_letter_case_is_another_name(self):
        # The server may or may not mean the same player; a reply is
        # only taken for the exact name it was asked about.
        lookups, _, _ = make()
        lookups.request("Amy")
        lookups.on_console_echo("/player amy role")
        assert lookups.claim_reply() == "amy"

    def test_an_unanswered_lookup_gives_way_after_the_timeout(self):
        lookups, sent, timers = make()
        lookups.on_console_echo("/list clients")   # this server echoes
        lookups.request("Amy")
        lookups.request("Bob")
        timers.advance(9.9)
        assert sent == ["/player Amy role"]
        timers.advance(0.1)
        assert sent == ["/player Amy role", "/player Bob role"]


class TestMatchingWithoutEcho:
    """A server that does not report commands: the reply belongs to the
    one lookup that is out."""

    def test_reply_goes_to_the_player_asked_about(self):
        lookups, _, _ = make()
        lookups.request("Amy")
        assert lookups.claim_reply() == "Amy"

    def test_a_second_reply_goes_to_nobody(self):
        lookups, _, _ = make()
        lookups.request("Amy")
        assert lookups.claim_reply() == "Amy"
        assert lookups.claim_reply() is None

    def test_an_answered_lookups_timer_does_not_end_the_next_lookup(self):
        lookups, sent, timers = make()
        lookups.request("Amy")
        assert lookups.claim_reply() == "Amy"      # answered at once
        timers.advance(9.0)
        lookups.request("Bob")
        lookups.request("Cat")
        timers.advance(1.0)       # Amy's ten seconds are up; Bob's are not
        assert sent == ["/player Amy role", "/player Bob role"]
        assert lookups.claim_reply() == "Bob"


class TestLateReplyWithoutEcho:
    """Without the server's report there is nothing to tell a late reply
    from the reply to the next lookup. So after a lookup has timed out,
    the next one is held back until the late reply has come or has had
    time to."""

    def test_the_late_reply_is_nobodys_and_then_the_next_lookup_goes_out(self):
        lookups, sent, timers = make()
        lookups.request("Amy")
        lookups.request("Bob")
        timers.advance(10.0)                  # Amy's lookup times out
        assert sent == ["/player Amy role"]
        assert lookups.claim_reply() is None  # Amy's answer, too late
        assert sent == ["/player Amy role", "/player Bob role"]
        assert lookups.claim_reply() == "Bob"

    def test_when_no_late_reply_comes_the_next_lookup_goes_out_after_a_wait(self):
        lookups, sent, timers = make()
        lookups.request("Amy")
        lookups.request("Bob")
        timers.advance(10.0)
        timers.advance(29.9)
        assert sent == ["/player Amy role"]
        timers.advance(0.1)
        assert sent == ["/player Amy role", "/player Bob role"]
        assert lookups.claim_reply() == "Bob"

    def test_asking_during_the_wait_sends_nothing_yet(self):
        lookups, sent, timers = make()
        lookups.request("Amy")
        timers.advance(10.0)
        lookups.request("Bob")
        assert sent == ["/player Amy role"]
        timers.advance(30.0)
        assert sent == ["/player Amy role", "/player Bob role"]

    def test_the_servers_report_ends_the_wait(self):
        # The server reports commands after all, only slowly.
        lookups, sent, timers = make()
        lookups.request("Amy")
        lookups.request("Bob")
        timers.advance(10.0)
        lookups.on_console_echo("/player Amy role")
        assert sent == ["/player Amy role", "/player Bob role"]
        assert lookups.claim_reply() == "Amy"

    def test_an_earlier_waits_timer_does_not_end_a_later_wait(self):
        lookups, sent, timers = make()
        lookups.request("Amy")
        lookups.request("Bob")
        lookups.request("Cat")
        timers.advance(10.0)                  # t=10: wait for Amy's reply
        timers.advance(1.0)
        assert lookups.claim_reply() is None  # t=11: it came; Bob goes out
        timers.advance(10.0)                  # t=21: wait for Bob's reply
        timers.advance(19.0)                  # t=40: the first wait's timer
        assert sent == ["/player Amy role", "/player Bob role"]
        timers.advance(11.0)                  # t=51: the second wait is over
        assert sent == ["/player Amy role", "/player Bob role",
                        "/player Cat role"]

    def test_a_server_that_reports_commands_is_not_made_to_wait(self):
        lookups, sent, timers = make()
        lookups.on_console_echo("/list clients")
        lookups.request("Amy")
        lookups.request("Bob")
        timers.advance(10.0)
        assert sent == ["/player Amy role", "/player Bob role"]

    def test_the_wait_ends_with_the_server_run(self):
        lookups, sent, timers = make()
        lookups.request("Amy")
        timers.advance(10.0)
        lookups.clear()
        lookups.request("Bob")
        assert sent == ["/player Amy role", "/player Bob role"]
        assert lookups.claim_reply() == "Bob"

    def test_reply_about_a_player_who_left_is_not_given_to_the_next(self):
        lookups, sent, _ = make()
        lookups.request("Amy")
        lookups.request("Bob")
        lookups.forget("Amy")
        # Amy's lookup is still out, so the next reply is about Amy.
        assert sent == ["/player Amy role"]
        assert lookups.claim_reply() is None
        assert sent == ["/player Amy role", "/player Bob role"]
        assert lookups.claim_reply() == "Bob"


class TestForget:
    def test_a_waiting_player_who_left_is_not_asked_about(self):
        lookups, sent, _ = make()
        lookups.request("Amy")
        lookups.request("Bob")
        lookups.forget("Bob")
        assert lookups.claim_reply() == "Amy"
        assert sent == ["/player Amy role"]


class TestRoleChanges:
    def test_a_reply_is_out_of_date_once_a_newer_lookup_waits(self):
        # Amy's first lookup went out before her role was changed.
        lookups, sent, _ = make()
        lookups.request("Amy")
        lookups.request("Amy")
        lookups.on_console_echo("/player Amy role")
        assert lookups.claim_reply() is None
        assert sent == ["/player Amy role", "/player Amy role"]
        lookups.on_console_echo("/player Amy role")
        assert lookups.claim_reply() == "Amy"

    def test_echo_of_a_role_change_gives_who_the_command_is_about(self):
        # As typed: the server takes a name in any letter case, a
        # selector or a uid, and ignores words after the command.
        lookups, _, _ = make()
        for command, target in (
                ("/op Bob", "Bob"),
                ("/OP Bob", "Bob"),
                ("/player Bob role suplayer", "Bob"),
                ("/player bob role suplayer", "bob"),
                ("/player o[] role suplayer", "o[]"),
                ("/player a[name=Bob] role suplayer", "a[name=Bob]"),
                ("/player AbCd1234+/xyz== role suplayer", "AbCd1234+/xyz=="),
                ("/op Bob and friends", "Bob"),
                ("/player Bob role admin extra", "Bob")):
            assert lookups.on_console_echo(command) == target, command

    def test_other_echoes_are_about_nobody(self):
        lookups, _, _ = make()
        for command in ("/player Bob role",          # a question, no change
                        "/list clients",
                        "/op",
                        "/opx Bob",
                        "/player Bob",
                        "/player Bob roles admin",
                        "/announce /op Bob",
                        "/announce /player Bob role admin"):
            assert lookups.on_console_echo(command) is None, command

    def test_a_change_is_reported_while_that_players_lookup_is_out(self):
        # Whether the lookup went out before or after the change cannot
        # be told, so the caller is always told to ask again.
        lookups, _, _ = make()
        lookups.request("Bob")
        assert lookups.on_console_echo("/op Bob") == "Bob"

    def test_echo_of_a_role_change_is_not_a_lookup(self):
        lookups, _, _ = make()
        lookups.on_console_echo("/op Bob")
        assert lookups.claim_reply() is None


class TestPending:
    def test_a_waiting_lookup_is_pending(self):
        lookups, _, _ = make()
        lookups.request("Amy")
        lookups.request("Bob")
        assert lookups.pending("Bob") is True

    def test_a_lookup_that_is_out_is_pending(self):
        lookups, _, _ = make()
        lookups.request("Amy")
        assert lookups.pending("Amy") is True

    def test_nothing_is_pending_for_a_player_never_asked_about(self):
        lookups, _, _ = make()
        lookups.request("Amy")
        assert lookups.pending("Zed") is False

    def test_an_answered_lookup_is_no_longer_pending(self):
        lookups, _, _ = make()
        lookups.request("Amy")
        lookups.claim_reply()
        assert lookups.pending("Amy") is False

    def test_a_lookup_that_timed_out_is_no_longer_pending(self):
        lookups, _, timers = make()
        lookups.request("Amy")
        timers.advance(10.0)
        assert lookups.pending("Amy") is False

    def test_a_lookup_for_a_player_who_left_is_not_pending(self):
        # Still out, but its answer will be thrown away; if the player
        # comes back they have to be asked about again.
        lookups, _, _ = make()
        lookups.request("Amy")
        lookups.forget("Amy")
        assert lookups.pending("Amy") is False


class TestServerEchoes:
    def test_not_known_to_report_commands_at_first(self):
        lookups, _, _ = make()
        assert lookups.server_echoes is False

    def test_known_to_report_commands_once_one_was_reported(self):
        lookups, _, _ = make()
        lookups.on_console_echo("/list clients")
        assert lookups.server_echoes is True

    def test_not_known_again_in_the_next_server_run(self):
        lookups, _, _ = make()
        lookups.on_console_echo("/list clients")
        lookups.clear()
        assert lookups.server_echoes is False


class TestClear:
    def test_clear_drops_every_lookup(self):
        lookups, sent, timers = make()
        lookups.request("Amy")
        lookups.request("Bob")
        lookups.clear()
        assert lookups.claim_reply() is None
        timers.advance(60.0)
        assert sent == ["/player Amy role"]

    def test_the_next_server_run_starts_without_echo_matching(self):
        lookups, _, _ = make()
        lookups.on_console_echo("/list clients")
        lookups.clear()
        lookups.request("Cat")
        assert lookups.claim_reply() == "Cat"

    def test_a_timeout_from_before_does_not_end_a_new_lookup(self):
        lookups, _, timers = make()
        lookups.request("Amy")
        lookups.clear()
        timers.advance(9.0)
        lookups.request("Bob")
        timers.advance(1.0)           # Amy's old ten seconds are up
        assert lookups.claim_reply() == "Bob"


class TestReportedLookupsAndWhoIsOnline:
    """The host says who is listed when it passes on a report. A lookup
    somebody typed for a player who is not online has nothing to do with
    anyone here, and its answer can come late (the server may have to
    ask the auth server who that is)."""

    def test_a_reported_lookup_for_somebody_who_is_not_listed_is_not_followed(self):
        lookups, _, _ = make()
        lookups.on_console_echo("/player Zed role", listed=["Amy"])
        assert lookups.claim_reply() is None

    def test_a_reported_lookup_for_a_listed_player_is_followed(self):
        lookups, _, _ = make()
        lookups.on_console_echo("/player Amy role", listed=["Amy"])
        assert lookups.claim_reply() == "Amy"

    def test_the_report_of_the_lookup_that_is_out_is_followed_after_its_player_left(self):
        # Its answer is nobody's, but it has to be counted so that the
        # next lookup can go.
        lookups, sent, _ = make()
        lookups.request("Amy")
        lookups.request("Bob")
        lookups.forget("Amy")
        lookups.on_console_echo("/player Amy role", listed=["Bob"])
        assert lookups.claim_reply() is None
        assert sent == ["/player Amy role", "/player Bob role"]

    def test_a_report_that_is_not_followed_still_ends_the_one_before(self):
        lookups, _, _ = make()
        lookups.on_console_echo("/player Amy role", listed=["Amy"])
        lookups.on_console_echo("/player Zed role", listed=["Amy"])
        assert lookups.claim_reply() is None


class TestLateReplyWithoutEchoMore:
    def test_a_late_reply_about_a_player_who_left_is_not_given_to_the_next(self):
        # The lookup that timed out was for a player who has left. Its
        # late reply is still on its way.
        lookups, sent, timers = make()
        lookups.request("Amy")
        lookups.request("Bob")
        lookups.forget("Amy")                 # Amy left; her lookup is out
        timers.advance(10.0)                  # ...and gets no reply in time
        assert sent == ["/player Amy role"]
        assert lookups.claim_reply() is None  # Amy's answer, too late
        assert sent == ["/player Amy role", "/player Bob role"]
        assert lookups.claim_reply() == "Bob"

    def test_an_answered_lookup_does_not_start_a_wait(self):
        lookups, sent, timers = make()
        lookups.request("Amy")
        assert lookups.claim_reply() == "Amy"     # answered at once
        timers.advance(10.0)                      # her lookup's old timer
        lookups.request("Bob")
        assert sent == ["/player Amy role", "/player Bob role"]
        assert lookups.claim_reply() == "Bob"

    def test_asking_again_or_a_player_leaving_does_not_end_the_wait(self):
        lookups, sent, timers = make()
        lookups.request("Amy")
        lookups.request("Bob")
        timers.advance(10.0)                      # the wait begins
        lookups.request("Cat")
        lookups.forget("Cat")
        assert sent == ["/player Amy role"]
        assert lookups.claim_reply() is None      # Amy's answer, too late
        assert lookups.claim_reply() == "Bob"

    def test_a_lookup_held_back_by_the_wait_is_pending(self):
        lookups, _, timers = make()
        lookups.request("Amy")
        lookups.request("Bob")
        timers.advance(10.0)
        assert lookups.pending("Bob") is True


class TestRoleChangesMore:
    def test_op_takes_a_selector_or_a_uid_like_player_does(self):
        lookups, _, _ = make()
        for command, target in (("/op o[]", "o[]"),
                                ("/op a[name=Bob]", "a[name=Bob]"),
                                ("/op AbCd1234+/xyz==", "AbCd1234+/xyz==")):
            assert lookups.on_console_echo(command) == target, command

    def test_echo_of_a_role_change_ends_the_match_like_any_other_command(self):
        lookups, _, _ = make()
        lookups.on_console_echo("/player Zed role")
        lookups.on_console_echo("/op Bob")
        assert lookups.claim_reply() is None

    def test_a_lookup_echo_with_a_letter_outside_ascii_names_nobody(self):
        lookups, _, _ = make()
        lookups.on_console_echo("/player \u212aevin role")
        assert lookups.claim_reply() is None

    def test_a_lookup_typed_in_capitals_is_still_a_lookup(self):
        lookups, _, _ = make()
        lookups.on_console_echo("/PLAYER Amy ROLE")
        assert lookups.claim_reply() == "Amy"
