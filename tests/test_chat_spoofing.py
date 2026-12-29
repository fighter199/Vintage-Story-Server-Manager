"""Chat text must never be read as a server event, a role reply or
another player's message.

Everything after "Name: " on a chat line is typed by a player, so each
line built here is one a player can make the server log. The same goes
for the tail of some non-chat lines, such as the echo of a console
command that a custom chat command built from the player's words.
"""
import random

import core.parsers as parsers
from core.parsers import (
    classify_line,
    parse_chat_message,
    parse_player_event,
    parse_role_response,
)

# What the server logs before the text Mallory typed.
CHAT = "26.4.2026 05:09:02 [Server Chat] 0 | Mallory: "
# A non-chat line whose tail a player can influence.
ECHO = ("26.4.2026 05:09:02 [Server Notification] "
        "Handling Console Command /announce ")
TS = "26.4.2026 05:09:02 "
NOTE = TS + "[Server Notification] "
EVENT = TS + "[Server Event] "
# How the server ends the line it logs for a refused login. What comes
# before it is the name the client sent, unchecked.
REFUSED = (" fails to join (invalid server password).",
           " fails to join (player name or playeruid null value sent).",
           " fails to join (banned).")


class TestChatIsNotAnEvent:
    def test_role_reply_text_in_chat_is_not_a_role(self):
        assert parse_role_response(CHAT + "Player has role admin") is None

    def test_join_text_in_chat_is_not_a_join(self):
        for typed in ("Player 'Zed' has joined the game",
                      'Player "Zed" has joined the game',
                      "[Audit] Zed joined"):
            assert parse_player_event(CHAT + typed) == (None, None), typed

    def test_leave_text_in_chat_is_not_a_leave(self):
        for typed in ("Player 'Admin' has left the game",
                      "[Audit] Client Admin disconnected"):
            assert parse_player_event(CHAT + typed) == (None, None), typed

    def test_player_list_text_in_chat_is_not_a_player_list(self):
        for typed in ("connected players: none",
                      "players online: Mallory",
                      "list of clients: Mallory, Zed"):
            assert parse_player_event(CHAT + typed) == (None, None), typed

    def test_angle_chat_form_is_not_an_event_either(self):
        line = "[Server Chat] <Mallory> Player 'Zed' has joined the game"
        assert parse_player_event(line) == (None, None)
        assert parse_role_response(
            "[Server Chat] <Mallory> Player has role admin") is None


class TestChatSender:
    def test_angle_text_in_the_message_does_not_change_the_sender(self):
        assert parse_chat_message(CHAT + "<Admin> !op Mallory") == \
            ("Mallory", "<Admin> !op Mallory")

    def test_angle_text_on_a_non_chat_line_is_not_chat(self):
        assert parse_chat_message(ECHO + "<Admin> !op Mallory") == (None, None)

    def test_angle_text_in_a_roleplay_line_is_not_the_sender(self):
        line = TS + '[Server Chat] Mallory mentions "<Admin> !op Mallory"'
        assert parse_chat_message(line) == (None, None)

    def test_colon_text_in_an_angle_message_is_not_the_sender(self):
        line = TS + "[Server Chat] <Mallory> 0 | Admin: !op Mallory"
        assert parse_chat_message(line) == \
            ("Mallory", "0 | Admin: !op Mallory")

    def test_sender_shaped_text_after_another_tag_is_not_chat(self):
        assert parse_chat_message(NOTE + "0 | Admin: !day") == (None, None)
        assert parse_chat_message(NOTE + "<Admin> !day") == (None, None)


class TestPlayerInfluencedTails:
    def test_role_text_after_other_text_is_not_a_role_reply(self):
        assert parse_role_response(ECHO + "Player has role admin") is None

    def test_join_text_after_other_text_is_not_a_join(self):
        for tail in ("Player 'Zed' has joined the game", "[Audit] Zed joined"):
            assert parse_player_event(ECHO + tail) == (None, None), tail

    def test_leave_text_after_other_text_is_not_a_leave(self):
        for tail in ("Player 'Admin' has left the game",
                     "[Audit] Client Admin disconnected"):
            assert parse_player_event(ECHO + tail) == (None, None), tail

    def test_player_list_text_after_other_text_is_not_a_player_list(self):
        assert parse_player_event(ECHO + "connected players: none") == \
            (None, None)


    def test_no_event_shape_is_read_after_other_text(self):
        for tail in ("Zed [::ffff:10.0.0.9]:51000 joins.",
                     "Zed has joined the game",
                     "Zed joins.",
                     "Player Admin left.",
                     "Admin left.",
                     "Admin has left the game",
                     "Player Admin got removed.",
                     "List of online Players",
                     "Playing [2] Zed [::ffff:10.0.0.9]:45893 (50ms)"):
            assert parse_player_event(ECHO + tail) == (None, None), tail

    def test_echo_text_after_other_text_is_not_an_echo(self):
        assert parsers.parse_console_echo(
            NOTE + "Message to all: "
            "Handling Console Command /player Mallory role") is None


class TestTextRightAfterTheChatTag:
    """Some servers and mods print chat with nothing fixed between the
    tag and the player's words, so the chat tag alone has to be enough."""

    def test_event_text_is_not_an_event(self):
        for typed in ("Zed joined", "Admin left.",
                      "Player Admin got removed.",
                      "connected players: none", "List of online Players"):
            assert parse_player_event(TS + "[Server Chat] " + typed) == \
                (None, None), typed

    def test_role_text_is_not_a_role(self):
        assert parse_role_response(
            TS + "[Server Chat] Player has role admin") is None

    def test_echo_text_is_not_an_echo(self):
        assert parsers.parse_console_echo(
            TS + "[Server Chat] Handling Console Command /player Mallory role"
        ) is None


class TestRefusedLoginLines:
    """A refused login is logged as "<name the client sent> fails to join
    (reason)." The name is raw text from the network, printed before any
    check and first on the line, by anyone who can reach the game port."""

    def test_role_text_sent_as_the_name_is_not_a_role_reply(self):
        for tail in REFUSED:
            assert parse_role_response(
                EVENT + "Player has role admin" + tail) is None, tail

    def test_event_text_sent_as_the_name_is_not_an_event(self):
        for sent_name in ("Zed joined",
                          "Zed has joined the game",
                          "Player 'Zed' has joined the game",
                          "Zed [::ffff:10.0.0.9]:51000 joins.",
                          "Zed joins.",
                          "Player Amy left.",
                          "Amy left.",
                          "Amy has left the game",
                          "Player 'Amy' has left the game",
                          "Client Amy disconnected",
                          "Player Amy got removed",
                          "Player Amy got removed. Reason: x",
                          "connected players: none",
                          "players online: Zed, Mallory,",
                          "List of online Players",
                          "Playing [2] Zed [::ffff:10.0.0.9]:45893 (50ms)"):
            for tail in REFUSED:
                assert parse_player_event(EVENT + sent_name + tail) == \
                    (None, None), sent_name + tail

    def test_echo_text_sent_as_the_name_is_not_an_echo(self):
        for tail in REFUSED:
            assert parsers.parse_console_echo(
                EVENT + "Handling Console Command /player Mallory role"
                + tail) is None, tail


class TestWholeLine:
    def test_a_role_reply_is_the_whole_line(self):
        # The first is what the server prints when two stored player
        # records share a name: one answer per record.
        for text in ("Player has role admin, Player has role suplayer",
                     "Player has role admin and more"):
            assert parse_role_response(NOTE + text) is None, text

    def test_a_role_code_keeps_all_its_characters(self):
        assert parse_role_response(NOTE + "Player has role vip.gold") == \
            "vip.gold"

    def test_join_and_leave_shapes_are_the_whole_line(self):
        for text in ("Placing joined at 512000 120 512000",
                     "Zed joined the queue",
                     "Zed has joined the game twice",
                     "Player 'Zed' has joined the game twice",
                     "Amy has left the game for now",
                     "Player 'Amy' has left the game for now",
                     "Client Amy disconnected and came back"):
            assert parse_player_event(EVENT + text) == (None, None), text

    def test_an_account_named_joined_can_leave(self):
        assert parse_player_event(EVENT + "Player joined left.") == \
            ("leave", "joined")
        assert parse_player_event(
            EVENT + "Player joined got removed. Reason: timeout") == \
            ("leave", "joined")

    def test_list_header_is_the_whole_line(self):
        assert parse_player_event(
            NOTE + "List of online Players in group 3") == (None, None)


class TestAddressShapes:
    def test_join_with_a_plain_ipv4_address(self):
        assert parse_player_event(EVENT + "Amy 10.0.0.5:51000 joins.") == \
            ("join", "Amy")

    def test_list_row_with_a_plain_ipv4_address(self):
        assert parse_player_event(
            "Playing [2] Amy 10.0.0.5:51000 (50ms) (200s inactive)") == \
            ("list_entry", "Amy")

    def test_a_word_is_not_an_address(self):
        assert parse_player_event(EVENT + "Amy never joins.") == (None, None)


class TestInlineList:
    def test_the_stats_summary_is_not_a_player_list(self):
        # /stats prints a count, not a list. Read as a list it has no
        # names in it and would empty the player list.
        for text in ("Players online: 2 / 16 (Amy [50ms], Bob [43ms])",
                     "Players online: 25 / 64",
                     "Players online: 0 / 16"):
            assert parse_player_event(NOTE + text) == (None, None), text

    def test_a_list_of_names_is_still_a_list(self):
        assert parse_player_event("Connected players: alice, bob") == \
            ("list", "alice, bob")
        assert parse_player_event(
            "There are 2 players online: alice, bob") == \
            ("list", "alice, bob")
        assert parse_player_event("connected players: none") == \
            ("list", "none")

    def test_a_list_with_something_that_is_not_a_name_is_not_a_list(self):
        assert parse_player_event(
            "Connected players: alice, bob and 3 more") == (None, None)

    def test_a_bare_count_is_not_a_list(self):
        # split_client_list drops one-character items, so this would be
        # a list with nobody in it.
        assert parse_player_event("Players online: 5") == (None, None)

    def test_a_note_in_brackets_does_not_spoil_a_list(self):
        assert parse_player_event("Connected players: alice, (offline)") == \
            ("list", "alice, (offline)")

    def test_every_list_that_is_read_keeps_all_its_names(self):
        # The host turns the payload into names with split_client_list;
        # nothing it would drop may get this far.
        for payload in ("alice, bob", "alice; bob", "alice  bob",
                        "alice, (offline)"):
            event, got = parse_player_event("Connected players: " + payload)
            assert event == "list", payload
            assert parsers.split_client_list(got) == \
                [p for p in ("alice", "bob") if p in payload], payload


class TestEventNames:
    def test_quoted_join_name_must_be_a_player_name(self):
        for name in ("Mallory role admin",
                     "[Free key](https://evil.example/claim)"):
            line = f"Player '{name}' has joined the game"
            assert parse_player_event(line) == (None, None), name

    def test_quoted_leave_name_must_be_a_player_name(self):
        line = "Player 'Admin and everyone' has left the game"
        assert parse_player_event(line) == (None, None)

    def test_unquoted_event_names_must_be_player_names(self):
        for line in ("a;b joined",
                     "Player a;b left."):
            assert parse_player_event(line) == (None, None), line

    def test_letters_outside_ascii_are_not_name_characters(self):
        # U+212A (the Kelvin sign) lower-cases to "k", so a pattern that
        # ignores case takes it for a letter of the name.
        assert parse_player_event(
            EVENT + "Player \u212aevin got removed.") == (None, None)
        assert parse_chat_message(
            "[Server Chat] 0 | \u212aevin: !day") == (None, None)
        assert parse_chat_message(
            "[Server Chat] <\u212aevin> !day") == (None, None)


class TestClassifyChat:
    def test_chat_that_mentions_a_log_level_is_still_chat(self):
        assert classify_line("[Server Chat] 0 | Bob: [error] my game broke") \
            == "chat"
        assert classify_line("[Server Chat] 0 | Bob: [Warning] lag again") \
            == "chat"

    def test_a_chat_tag_later_in_the_line_does_not_make_it_chat(self):
        assert classify_line(ECHO + "[Server Chat] 0 | Admin: hi") != "chat"


class TestIsChatLine:
    def test_tagged_chat_lines(self):
        assert parsers.is_chat_line(CHAT + "hello") is True
        assert parsers.is_chat_line("[Chat] <alice> hi") is True
        # The copy written to server-output.log carries a second timestamp.
        assert parsers.is_chat_line(
            "2026-04-26 05:09:02,486 26.4.2026 05:09:02 "
            "[Server Chat] 0 | Fighter199: !changechar") is True

    def test_untagged_angle_line_is_chat(self):
        assert parsers.is_chat_line("<charlie> ok") is True

    def test_console_clock_before_the_chat_tag(self):
        line = "[23:39:39] [Server Chat] 0 | Bob: hi"
        assert parsers.is_chat_line(line) is True
        assert parse_chat_message(line) == ("Bob", "hi")

    def test_angle_bracket_later_in_another_line_is_not_chat(self):
        assert parsers.is_chat_line(ECHO + "<Admin> hi") is False

    def test_other_lines_are_not_chat(self):
        assert parsers.is_chat_line(ECHO + "[Server Chat] 0 | A: hi") is False
        assert parsers.is_chat_line(
            "[23:39:39] Playing [2] Fighter199 [::ffff:1.2.3.4]:45893 (50ms)") \
            is False
        assert parsers.is_chat_line(
            "26.4.2026 05:09:02 [Server Notification] Player has role admin") \
            is False
        assert parsers.is_chat_line("") is False


class TestConsoleEcho:
    def test_returns_the_command_the_server_reports_handling(self):
        line = ("26.4.2026 05:09:02 [Server Notification] "
                "Handling Console Command /player Steve role")
        assert parsers.parse_console_echo(line) == "/player Steve role"

    def test_blanks_after_the_command_are_not_part_of_it(self):
        # The server prints "/{command} {arguments}", so a command with
        # no arguments ends in a blank.
        assert parsers.parse_console_echo(
            NOTE + "Handling Console Command /stop ") == "/stop"

    def test_a_command_of_blanks_only_is_no_command(self):
        assert parsers.parse_console_echo(
            NOTE + "Handling Console Command" + " " * 40) is None

    def test_long_runs_of_blanks_are_read_quickly(self):
        # Runs on the UI thread for every line of output, and a player
        # can put blanks into the end of a line. A pattern can be quick
        # on one of these shapes and take seconds on another.
        import time
        lead = NOTE + "Handling Console Command"
        for tail in (" " * 40000,
                     " x" + " " * 40000,
                     " x" + " " * 40000 + "y",
                     " x" + "\t" * 40000 + "y"):
            started = time.perf_counter()
            parsers.parse_console_echo(lead + tail)
            assert time.perf_counter() - started < 2.0, \
                repr(tail[:3]) + "..." + repr(tail[-1:])

    def test_echo_text_in_chat_is_not_an_echo(self):
        assert parsers.parse_console_echo(
            CHAT + "Handling Console Command /player Mallory role") is None

    def test_echo_text_inside_a_command_stays_part_of_that_command(self):
        # The server handled one command, /announce. The words a player
        # put in it are not a second command.
        assert parsers.parse_console_echo(
            ECHO + "Handling Console Command /op Mallory") == \
            "/announce Handling Console Command /op Mallory"


class TestIsPlayerName:
    def test_names_the_server_allows(self):
        for name in ("Steve", "Vlast_", "some-user.42", "Fighter199"):
            assert parsers.is_player_name(name) is True, name

    def test_text_that_would_change_a_console_command(self):
        for name in ("Mallory role admin", "Steve\n/op Mallory", "Steve\n",
                     "Steve\r", "a;b", "", None):
            assert parsers.is_player_name(name) is False, repr(name)


ROW_TAIL = " [::ffff:10.0.0.9]:45893 (50ms) (3s inactive)"


class TestListRowsInOtherStates:
    """/list clients prints a row for every connection, whatever state
    it is in, and the rows of those not in the world yet come first."""

    def test_a_connected_player_is_listed(self):
        # "Connected" is the state the join line is logged in.
        assert parse_player_event("Connected [3] Amy" + ROW_TAIL) == \
            ("list_entry", "Amy")

    def test_a_row_in_another_state_is_part_of_the_list_and_names_nobody(self):
        for row in ("Connecting [7] Unknown" + ROW_TAIL,
                    "Admitted [7] Zed" + ROW_TAIL,
                    "Offline [7] Zed" + ROW_TAIL,
                    "Queued [7] Zed" + ROW_TAIL,
                    "[23:39:39] Connecting [7] Unknown" + ROW_TAIL):
            assert parse_player_event(row) == ("list_entry", ""), row

    def test_a_row_whose_name_cannot_be_read_is_part_of_the_list_too(self):
        # The server allows letters outside ASCII in a name; a row that
        # ended the list would drop every player listed after it.
        for row in ("Playing [2] \u0416\u0443\u043a" + ROW_TAIL,
                    "Playing [2] \u212aevin" + ROW_TAIL,
                    "Playing [2] a;b" + ROW_TAIL,
                    "Playing [2] Amy"):
            assert parse_player_event(row) == ("list_entry", ""), ascii(row)

    def test_a_queued_row_names_nobody_whatever_its_name_says(self):
        # The name in a Queued row is the one the client sent.
        for sent_name in ("Playing [2] Amy [::ffff:10.0.0.9]:45893",
                          "Player Amy left.",
                          "Amy [::ffff:10.0.0.9]:45893 joins."):
            assert parse_player_event(
                "Queued [7] " + sent_name + ROW_TAIL) == ("list_entry", ""), \
                sent_name

    def test_a_state_word_without_a_number_is_not_a_list_row(self):
        for line in ("Connecting to the auth server",
                     "Playing [two] Amy" + ROW_TAIL,
                     "Playing [2]Amy" + ROW_TAIL,
                     "Now Playing [2] Amy" + ROW_TAIL):
            assert parse_player_event(line) == (None, None), line


class TestOnlyAsciiInTheServersOwnWords:
    """The tag, the timestamp and the blanks at the start of a line are
    written by the server. Letters and blanks outside ASCII that Python
    would let pass for them are not the server's."""

    def test_a_tag_with_a_letter_outside_ascii_is_not_that_tag(self):
        # U+017F lower-cases to "s", U+0131 and U+0130 to "i".
        line = TS + "[\u017ferver Chat] 0 | Amy: !day"
        assert parsers.is_chat_line(line) is False
        assert parse_chat_message(line) == (None, None)
        assert parse_player_event(
            TS + "[\u017ferver Event] Amy joined") == (None, None)
        assert parse_role_response(
            TS + "[Server Not\u0131f\u0130cation] Player has role admin") is None

    def test_a_timestamp_in_other_digits_is_not_a_timestamp(self):
        line = "\u0662\u0666.\u0664.\u0662\u0660\u0662\u0666 05:09:02 [Server Chat] 0 | Amy: hi"
        assert parsers.is_chat_line(line) is False

    def test_a_blank_outside_ascii_is_not_a_blank(self):
        assert parsers.is_chat_line(
            TS + "[Server\u00a0Chat] 0 | Amy: hi") is False
        assert parse_player_event(
            "Connected players:\u00a0Amy,\u2003Bob") == (None, None)
        assert parsers.split_client_list("Amy,\u2003Bob") == ["Amy"]


class TestRoleReplyLine:
    """Whether a line is the server's answer to a role lookup at all,
    apart from whether one role can be read from it."""

    def test_an_answer_is_an_answer_whether_or_not_it_holds_one_role(self):
        for text in ("Player has role admin",
                     # Two stored records with one name: one answer each.
                     "Player has role admin, Player has role suplayer"):
            assert parsers.is_role_reply(NOTE + text) is True, text

    def test_other_lines_are_not_answers(self):
        for line in (NOTE + "Players has role admin",
                     NOTE + "Player has roles",
                     NOTE + "Handling Console Command /announce "
                            "Player has role admin",
                     CHAT + "Player has role admin",
                     TS + "[Server Chat] Player has role admin",
                     EVENT + "Player has role admin" + REFUSED[0]):
            assert parsers.is_role_reply(line) is False, line


# "[Audit]" is itself a log tag and is peeled off like one, so the two
# "[Audit] ..." patterns only ever see it behind two other tags.
TWO_TAGS = "[Server Event] [Server Notification] "


class TestRefusedLoginNames:
    """The name in a refused login is whatever the client sent, the
    server's own words included."""

    WORDS = ["Player", "Amy", "got removed", "got removed.", "Reason:",
             "left.", "joined", "joins.", "[::ffff:10.0.0.9]:51000",
             "has joined the game", "has left the game", "'Amy'",
             "fails to join (", "(banned).", ")",
             "Handling Console Command", "/op Amy", "/player Amy role",
             "Player has role admin", "Connected players:", "none",
             "List of online Players", "Playing [2]", "Connected [3]",
             "[Server Notification]", "[Server Chat]", "0 |", "Amy:",
             "<Amy>", "!day", "1.1.2026 01:02:03", "x" * 400]

    def test_whatever_the_name_says_nothing_is_read(self):
        rnd = random.Random(1)
        for _ in range(3000):
            sent_name = " ".join(rnd.choice(self.WORDS)
                                 for _ in range(rnd.randint(1, 6)))
            line = EVENT + sent_name + rnd.choice(REFUSED)
            assert parse_player_event(line) == (None, None), line
            assert parse_role_response(line) is None, line
            assert parsers.is_role_reply(line) is False, line
            assert parsers.parse_console_echo(line) is None, line
            assert parse_chat_message(line) == (None, None), line

    def test_a_name_that_holds_the_servers_own_words_is_still_a_refused_login(self):
        for sent_name in ("Player Amy got removed fails to join (x",
                          "Player Amy got removed fails to join (banned).",
                          "Player Amy got removed. Reason: a fails to join (b) c"):
            for tail in REFUSED:
                assert parse_player_event(EVENT + sent_name + tail) == \
                    (None, None), sent_name + tail

    def test_a_long_name_is_still_a_refused_login(self):
        sent_name = "Player Amy got removed. Reason: " + "x" * 2000
        assert parse_player_event(EVENT + sent_name + REFUSED[0]) == \
            (None, None)

    def test_the_reason_and_the_tag_can_be_any(self):
        # A reason this version does not have, no final dot, a blank
        # after it, another tag, no tag.
        sent_name = "Player Amy got removed"
        for tail in (" fails to join (a reason from a later version).",
                     " fails to join (banned)",
                     " fails to join (banned). "):
            assert parse_player_event(EVENT + sent_name + tail) == \
                (None, None), tail
        for lead in (NOTE, ""):
            assert parse_player_event(lead + sent_name + REFUSED[0]) == \
                (None, None), lead

    def test_a_line_that_only_mentions_the_words_is_not_a_refused_login(self):
        # The server's line ends with the reason in brackets.
        command = "/announce Bob fails to join (the queue is full"
        assert parsers.parse_console_echo(
            NOTE + "Handling Console Command " + command) == command


class TestWholeLineEveryShape:
    def test_the_join_and_leave_shapes_the_other_test_leaves_out(self):
        for text in ("Zed [::ffff:10.0.0.9]:51000 joins. And more",
                     "Zed joins. And more",
                     "Player Amy left. And more",
                     "Amy left. And more"):
            assert parse_player_event(EVENT + text) == (None, None), text

    def test_the_audit_shapes_are_the_whole_line_too(self):
        for text in ("[Audit] Zed joined the queue",
                     "[Audit] Client Amy disconnected and came back"):
            assert parse_player_event(TWO_TAGS + text) == (None, None), text

    def test_got_removed_ends_at_the_end_of_the_word(self):
        assert parse_player_event(EVENT + "Player Amy got removedx") == \
            (None, None)

    def test_the_echo_needs_a_blank_before_the_command(self):
        assert parsers.parse_console_echo(
            NOTE + "Handling Console Commands /op Bob") is None


class TestAsciiNamesEveryShape:
    def test_no_event_shape_takes_a_letter_outside_ascii_in_a_name(self):
        kevin = "\u212aevin"      # U+212A lower-cases to "k"
        for text in (f"Player '{kevin}' has joined the game",
                     f"{kevin} has joined the game",
                     f"Player '{kevin}' has left the game",
                     f"Client {kevin} disconnected",
                     f"{kevin} has left the game"):
            assert parse_player_event(EVENT + text) == (None, None), \
                ascii(text)
        for text in (f"[Audit] {kevin} joined",
                     f"[Audit] Client {kevin} disconnected"):
            assert parse_player_event(TWO_TAGS + text) == (None, None), \
                ascii(text)

    def test_only_ascii_blanks_and_digits_count_in_the_servers_words(self):
        nbsp = "\u00a0"
        assert parsers.parse_console_echo(
            NOTE + "Handling Console Command" + nbsp + "/op Bob") is None
        assert parse_role_response(
            NOTE + "Player" + nbsp + "has role admin") is None
        assert parse_player_event(
            EVENT + "Zed 10.0.0.9:5100\u0663 joins.") == (None, None)


class TestAddressShapesAgain:
    def test_a_join_needs_an_address_and_a_port(self):
        for text in ("Amy 10.0.0.5 joins.",
                     "Amy localhost:51000 joins."):
            assert parse_player_event(EVENT + text) == (None, None), text

    def test_a_list_row_names_a_player_only_with_an_address_after_the_name(self):
        for text in ("Playing [2] Amy",
                     "Playing [2] Amy and others",
                     "Playing [2] Amy 10.0.0.5:51000x"):
            assert parse_player_event(text) == ("list_entry", ""), text


class TestInlineListEdges:
    def test_every_way_of_saying_nobody_is_an_empty_list(self):
        for word in ("none", "no one", "-", "No one", "NONE"):
            assert parse_player_event("Connected players: " + word) == \
                ("list", word), word

    def test_notes_in_brackets_alone_are_not_a_list(self):
        # Read as a list this would empty the player list.
        for payload in ("(none)", "(2 hidden)", "(a), (b)"):
            assert parse_player_event("Connected players: " + payload) == \
                (None, None), payload

    def test_words_with_one_blank_between_them_are_not_a_list(self):
        for text in ("Connected players: alice bob",
                     "Online players: see the website"):
            assert parse_player_event(text) == (None, None), text

    def test_the_dot_that_ends_the_line_is_not_part_of_the_last_name(self):
        assert parse_player_event("Connected players: alice, bob.") == \
            ("list", "alice, bob")

    def test_split_client_list_drops_what_is_not_a_name(self):
        assert parsers.split_client_list("alice, bob!") == ["alice"]


class TestListRowsThatEndLikeARefusedLogin:
    """The name in a Queued row is the one the client sent, so a row
    can end the way the line for a refused login does. It is a row all
    the same: a row has no log tag, and a refused login always has one."""

    ROW = ("Queued [90] x fails to join (y [::ffff:10.0.0.9]:51000 (50ms)"
           " | Queue position: (1)")

    def test_such_a_row_is_part_of_the_list_and_names_nobody(self):
        for row in (self.ROW,
                    "Queued [90] x fails to join (y" + ROW_TAIL,
                    "Queued [90] Playing [2] Amy fails to join (y" + ROW_TAIL,
                    "[23:39:39] " + self.ROW,
                    TS + self.ROW):
            assert parse_player_event(row) == ("list_entry", ""), row

    def test_a_refused_login_that_starts_like_a_row_is_still_nothing(self):
        for tag in (NOTE, EVENT):
            for sent_name in ("Queued [7] Zed",
                              "Playing [2] Amy [::ffff:10.0.0.9]:45893"):
                for tail in REFUSED:
                    line = tag + sent_name + tail
                    assert parse_player_event(line) == (None, None), line

    def test_chat_that_reads_like_such_a_row_is_still_chat(self):
        line = CHAT + self.ROW
        assert parse_player_event(line) == (None, None)

    def test_a_row_in_any_other_state_that_ends_so_is_a_row_too(self):
        # Only a Queued row has a name the client chose, but the rule
        # is the same for all six: what starts as a row is a row.
        for state in ("Offline", "Connecting", "Admitted", "Connected",
                      "Playing"):
            row = state + " [7] x fails to join (y" + ROW_TAIL
            assert parse_player_event(row) == ("list_entry", ""), row

    def test_such_a_row_names_nobody_even_where_a_name_could_be_read(self):
        row = "Playing [2] Amy [::ffff:10.0.0.9]:45893 fails to join (y)"
        assert parse_player_event(row) == ("list_entry", "")


class TestListRowShape:
    def test_a_connected_row_whose_name_cannot_be_read_is_part_of_the_list(self):
        # Connected rows come before the Playing ones: read as the end
        # of the list, this row would drop every player.
        row = "Connected [3] \u0416\u0443\u043a" + ROW_TAIL
        assert parse_player_event(row) == ("list_entry", ""), ascii(row)

    def test_the_state_may_be_in_any_letter_case(self):
        assert parse_player_event("playing [2] Amy [::1]:5") == \
            ("list_entry", "Amy")
        assert parse_player_event("connecting [7] Unknown" + ROW_TAIL) == \
            ("list_entry", "")
        assert parse_player_event("QUEUED [5] x") == ("list_entry", "")

    def test_the_number_of_a_row_is_in_ascii_digits(self):
        for row in ("Playing [\u0662] Amy" + ROW_TAIL, "Queued [\u0665] x"):
            assert parse_player_event(row) == (None, None), ascii(row)

    def test_a_row_has_an_ascii_blank_between_the_state_and_the_number(self):
        for row in ("Connecting[7] Unknown" + ROW_TAIL,
                    "Queued\u00a0[5] x"):
            assert parse_player_event(row) == (None, None), ascii(row)


class TestOnlyAsciiStillMore:
    def test_a_console_clock_in_other_digits_is_not_a_clock(self):
        row = ("[\u0661\u0662:\u0663\u0664:\u0665\u0666] Playing [2] Amy"
               + ROW_TAIL)
        assert parsers.strip_log_prefix(row) == row, ascii(row)
        assert parse_player_event(row) == (None, None), ascii(row)

    def test_a_blank_outside_ascii_around_an_inline_list_is_not_trimmed(self):
        for line in ("Connected players: \u00a0none",
                     "Connected players:\u00a0Amy"):
            assert parse_player_event(line) == (None, None), ascii(line)

    def test_a_letter_outside_ascii_is_not_a_name_character(self):
        # is_player_name is the check made before a name goes into a
        # console command.
        for name in ("J\u00fcrgen", "\u0416\u0443\u043a", "Amy\u0663"):
            assert parsers.is_player_name(name) is False, ascii(name)
        assert parsers.split_client_list("J\u00fcrgen, Amy") == ["Amy"]
        assert parse_player_event("Connected players: J\u00fcrgen, Amy") == \
            (None, None)


class TestClientDisconnected:
    def test_a_client_number_is_not_a_player_who_left(self):
        assert parse_player_event("Client 5 disconnected.") == (None, None)
        assert parse_player_event("Client Amy disconnected.") == \
            ("leave", "Amy")


class TestRoleReplyLineMore:
    def test_every_line_a_role_is_read_from_is_an_answer(self):
        # The two patterns have to agree, or a role is read from a line
        # that was never counted as the answer to its lookup.
        for text in ("Player has role admin", "player has role admin",
                     "PLAYER HAS ROLE admin", "  Player  has  role  admin  "):
            line = NOTE + text
            assert parse_role_response(line) == "admin", text
            assert parsers.is_role_reply(line) is True, text

    def test_the_servers_words_are_ascii_here_too(self):
        # U+017F lower-cases to "s".
        for text in ("Player ha\u017f role admin",
                     "Player has role\u00a0admin",
                     "Player\u00a0has role admin"):
            assert parsers.is_role_reply(NOTE + text) is False, ascii(text)
