"""
core/parsers.py — Pure parsing functions (all unit-testable, no UI deps).

Covers:
  - Server log-line classification (error / warn / chat / player / etc.)
  - Player join / leave / list event extraction
  - Role response and console-command echo parsing
  - JSON5-ish parser (comment + trailing-comma stripping)
  - Cron-style schedule parsing
  - Chat command detection (NEW — for the Custom Commands feature)
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

# -----------------------------------------------------------------------
# Log-line classification regexes
# -----------------------------------------------------------------------
_RE_LEVEL_ERROR = re.compile(r"\[(?:ERROR|FATAL|EXCEPTION)\]", re.I)
_RE_LEVEL_WARN  = re.compile(r"\[WARN(?:ING)?\]", re.I)
# A line is chat when its own log tag says so, which means the tag is the
# first thing after the timestamps. Chat text can hold anything a player
# types, "[Server Chat]" and "[Audit]" included, so a tag found further
# along a line says nothing about what kind of line it is.
#
# re.A on this and on the timestamp and tag patterns below: the start of
# a line is the server's own, and without it re.I and \s and \d also
# take letters, blanks and digits outside ASCII ("[\u017ferver Chat]").
_RE_CHAT_TAG    = re.compile(r"\s*\[(?:Server\s+)?Chat\]\s*", re.I | re.A)
# The characters a player name can have. Every pattern here and in
# core/role_lookup.py that reads a name is built from these two, and so
# is the check made before a name is put into a console command.
_PLAYER_NAME_CHAR = r"[A-Za-z0-9_\-\.]"
PLAYER_NAME_PATTERN = _PLAYER_NAME_CHAR + "+"
_RE_PLAYER_NAME = re.compile(PLAYER_NAME_PATTERN)
# The longest name the server lets a player have. Not enforced when a
# name is read; used to tell a name from a player uid, which is longer
# and can be made of the same characters.
MAX_PLAYER_NAME_LEN = 16
# Matches:
#   "26.4.2026 05:09:02"      — VS server's own timestamp (D.M.YYYY HH:MM:SS)
#   "12/04/2026 11:23:45"     — slash variant
#   "2026-04-26 05:09:02"     — ISO-style date (YYYY-MM-DD HH:MM:SS)
#   "2026-04-26 05:09:02,486" — Python logging variant with milliseconds
# A trailing ",NNN" ms suffix is consumed when present.
_RE_TIMESTAMP   = re.compile(
    r"^\s*"
    r"(?:\[\d{1,2}:\d{2}:\d{2}\]\s+)?"          # optional [HH:MM:SS] console prefix
    r"\d{1,4}[./-]\d{1,2}[./-]\d{1,4}\s+\d{1,2}:\d{2}:\d{2}(?:[,.]\d{1,6})?\s*",
    re.A)
# Console-only timestamp prefix, used on lines that don't have a full
# wall-clock date (e.g. the per-player rows of /list clients output).
_RE_CONSOLE_TIME = re.compile(r"^\s*\[\d{1,2}:\d{2}:\d{2}\]\s+", re.A)
_RE_LOG_PREFIX  = re.compile(
    r"^\s*\[(?:Server\s+)?(?:Notification|Event|Warning|Info|Error|Chat|"
    r"Server Event|Debug|Audit)\]\s*",
    re.I | re.A)

# Chat line patterns. Vintage Story has two shapes, version-dependent:
#
#   1. Minecraft-style:        [Server Chat] <Alice> hello world
#   2. Group-prefixed colon:   [Server Chat] 0 | Alice: hello world
#
# Format (2) is what current VS servers (1.20+) actually emit — the `0`
# is the chat group ID. The original single-pattern parser only matched
# format (1) (angle-bracket style), which silently broke chat-triggered
# custom commands on real-world servers: the regex never matched, so
# `parse_chat_message` returned (None, None) and the dispatcher was
# never invoked. Confirmed against a captured server-output.log on
# 2026-04-26 where `[Server Chat] 0 | Fighter199: !changechar` produced
# zero `custom_cmd` entries in vserverman.log despite a matching rule
# being enabled.
#
# We use two separate patterns so the colon form REQUIRES the leading
# `<digits> |` group prefix. Without that requirement, lines like
# `[Server Notification] Game Version: v1.22.0` would parse as player
# "Version" saying "v1.22.0", because `strip_log_prefix` removes the
# tag before the regex runs.
#
# Both patterns are anchored to the start of what follows the chat tag.
# That part is written by the server; everything after the name is the
# player's own text and must never be read as a second sender.
#
# Neither ignores case. With re.I a class like [A-Za-z] also takes the
# few non-ASCII letters that lower-case to an ASCII one (U+212A, the
# Kelvin sign, is "k"), and a name read here goes into console commands.
_RE_CHAT_ANGLE = re.compile(
    rf"^\s*<({PLAYER_NAME_PATTERN})>\s*(.*)$",
    re.A,
)
_RE_CHAT_COLON = re.compile(
    r"^\s*\d+\s*\|\s*"                         # required "<digits> | " prefix
    rf"({PLAYER_NAME_PATTERN})\s*:\s*(.*)$",   # name : message
    re.A,
)

def strip_log_prefix(line: str) -> str:
    """Peel timestamps + log tags off the start of a line.

    Handles every shape we've seen in Vintage Story logs, including:
      "12.04.2026 11:23:45 [Server Notification] hello"
      "[23:39:39] 29.4.2026 23:39:39 [Server Notification] List of online Players"
      "[23:39:39] Playing [2] Fighter199 [::ffff:...]:45893 (50ms) (200s inactive)"
      "2026-04-26 05:09:02,486 26.4.2026 05:09:02 [Server Chat] hi"
    """
    s = line
    # Up to TWO timestamps + log tags can stack at the start (Python
    # logger's wallclock + VS's own gametime). Peel them in order.
    s = _RE_TIMESTAMP.sub("", s, count=1)
    s = _RE_CONSOLE_TIME.sub("", s, count=1)
    s = _RE_LOG_PREFIX.sub("", s, count=1)
    s = _RE_TIMESTAMP.sub("", s, count=1)
    s = _RE_CONSOLE_TIME.sub("", s, count=1)
    s = _RE_LOG_PREFIX.sub("", s, count=1)
    return s


def _strip_timestamps(line: str) -> str:
    """Peel the timestamps (up to two can stack) off the start of a line,
    leaving its log tag in place."""
    s = line
    for _ in range(2):
        s = _RE_TIMESTAMP.sub("", s, count=1)
        s = _RE_CONSOLE_TIME.sub("", s, count=1)
    return s


def _chat_body(line: str):
    """Return what follows the chat tag of a chat line, or None when the
    line is not chat.

    Only the line's own leading tag counts. An untagged line that opens
    with "<" is the older "<name> text" shape and is chat too.
    """
    if not line:
        return None
    s = _strip_timestamps(line)
    m = _RE_CHAT_TAG.match(s)
    if m:
        return s[m.end():]
    if s.lstrip().startswith("<"):
        return s
    return None


def is_chat_line(line: str) -> bool:
    """True when the line is a chat message.

    Everything on a chat line after the sender's name is typed by a
    player, so a chat line is never a join, a leave, a player list, a
    role reply or a command echo, whatever its text says.
    """
    return _chat_body(line) is not None


def is_player_name(name) -> bool:
    """True when `name` is made only of player-name characters. Checked
    before a name read from the log is put into a console command."""
    return isinstance(name, str) and bool(_RE_PLAYER_NAME.fullmatch(name))


def classify_line(line: str) -> str:
    # Chat first: a player who types "[ERROR]" has not caused an error.
    if is_chat_line(line):
        return "chat"
    if _RE_LEVEL_ERROR.search(line):
        return "error"
    if _RE_LEVEL_WARN.search(line):
        return "warn"
    low = line.lower()
    if ("exception" in low and ":" in low) or " error:" in low \
            or low.startswith("fatal"):
        return "error"
    if ("[server event]" in low or "[audit]" in low) \
            or "joined" in low or " joins" in low \
            or "left the game" in low \
            or re.search(r"player\s+\S+\s+left", low) \
            or re.search(r"player\s+\S+\s+got\s+removed", low):
        if ("joined" in low or "joins" in low or "left" in low
                or "got removed" in low):
            return "player"
    if "server ready" in low or " started" in low or "saved" in low:
        return "success"
    return "info"


# -----------------------------------------------------------------------
# Chat command detection
# -----------------------------------------------------------------------
def parse_chat_message(line: str):
    """Extract (player_name, message_text) from a chat line, or (None, None).

    Vintage Story chat lines appear in two shapes (both supported):

        Angle-bracket form (older / Minecraft-style):
            [Server Chat] <alice> !warp spawn
            [Chat] <Bob> hello
            <charlie> some text

        Colon form (current VS 1.20+):
            [Server Chat] 0 | Alice: !warp spawn

    Returns (player_name: str, message: str) or (None, None).

    Only chat lines are read (see `is_chat_line`), so a notification
    like `[Server Notification] Game Version: v1.22.0` is never taken
    for player "Version" saying "v1.22.0".

    The sender is read from the start of the line only. A message can
    hold text shaped like another sender ("<Admin> !op me"); it stays
    part of the message.
    """
    body = _chat_body(line)
    if body is None:
        return None, None
    m = _RE_CHAT_COLON.match(body) or _RE_CHAT_ANGLE.match(body)
    if m:
        return m.group(1), (m.group(2) or "").strip()
    return None, None


# -----------------------------------------------------------------------
# Player event parsing
# -----------------------------------------------------------------------
# Every pattern from here to parse_console_echo covers a WHOLE line
# (after its timestamps and tag) and reads a name made only of
# player-name characters. Two things can put a player's own text on a
# line that is not chat:
#
#   - the end of a line, for instance through a custom chat command
#     that puts their words into /announce, which the server echoes;
#   - the start of a line: a refused login is logged as
#     "<name the client sent> fails to join (reason)." before the name
#     is checked (see _is_refused_login).
#
# So a pattern that only looked at how a line starts, or only at how it
# ends, could be met by text the server did not write. Four patterns
# do not run to the end of their line:
#
#   - "got removed", which is followed by a free-text reason;
#   - a /list clients row, which is followed by ping and idle time (a
#     refused login that starts like a row is told from one by its log
#     tag, which a row does not have: see parse_player_event);
#   - the inline player list, whose names are checked one by one
#     afterwards (_inline_list_names);
#   - the start of a role reply (_RE_ROLE_REPLY_START), which is only
#     ever tried on a line the server wrote whole (_server_text).
#
# re.A keeps the patterns that ignore case to ASCII letters; without it
# [A-Za-z] under re.I also takes U+212A (the Kelvin sign) and U+017F.
_NAME_RE = rf"({PLAYER_NAME_PATTERN})"
# Where a client connects from: "[::ffff:10.0.0.5]:51000" or, on a
# server bound to IPv4 only, "10.0.0.5:51000".
_ENDPOINT_RE = r"(?:\[[^\]]+\]|\d{1,3}(?:\.\d{1,3}){3}):\d+"
_RE_JOIN_PATTERNS = [
    re.compile(rf"^\s*{_NAME_RE}\s+{_ENDPOINT_RE}\s+joins\.?\s*$", re.A),
    re.compile(rf"""^\s*Player\s+['"]{_NAME_RE}['"]\s+has joined the game\.?\s*$""",
               re.I | re.A),
    re.compile(rf"^\s*\[Audit\]\s+{_NAME_RE}\s+joined\.?\s*$", re.I | re.A),
    re.compile(rf"^\s*{_NAME_RE}\s+joined\.?\s*$", re.A),
    re.compile(rf"^\s*{_NAME_RE}\s+has joined the game\.?\s*$", re.I | re.A),
    re.compile(rf"^\s*{_NAME_RE}\s+joins\.?\s*$", re.A),
]
_RE_LEAVE_PATTERNS = [
    re.compile(rf"^\s*Player\s+{_NAME_RE}\s+left\.?\s*$", re.A),
    re.compile(rf"""^\s*Player\s+['"]{_NAME_RE}['"]\s+has left the game\.?\s*$""",
               re.I | re.A),
    re.compile(rf"^\s*\[Audit\]\s+Client\s+{_NAME_RE}\s+disconnected\.?\s*$",
               re.I | re.A),
    re.compile(rf"^\s*Client\s+([A-Za-z]{_PLAYER_NAME_CHAR}*)\s+disconnected\.?\s*$",
               re.I | re.A),
    re.compile(rf"^\s*{_NAME_RE}\s+left\.?\s*$", re.A),
    re.compile(rf"^\s*{_NAME_RE}\s+has left the game\.?\s*$", re.I | re.A),
    # "Player Steve got removed. Reason: <free text>". The reason is
    # not checked, so this pattern stops early.
    re.compile(rf"^\s*Player\s+{_NAME_RE}\s+got\s+removed\b", re.I | re.A),
]
# Multi-line /list clients output, used by current VS builds:
#     [23:39:39] [Server Notification] List of online Players
#     [23:39:39] Playing [2] Fighter199 [::ffff:1.2.3.4]:45893 (50ms) (200s inactive)
#     [23:39:39] Playing [4] Vlast_ [::ffff:5.6.7.8]:59259 (95ms) (177s inactive)
# The header opens an accumulation window (handled host-side); each
# row of a player contributes one name; the next line that is not a row
# closes the window and flushes via _sync_players_from_list.
#
# There is a row for every connection, whatever state it is in, and
# the rows of those not in the world yet come first:
#     [23:39:39] Connecting [7] Unknown [::ffff:9.9.9.9]:51000 (0ms) (2s inactive)
# A player is somebody who is Playing or Connected ("Connected" is the
# state the join line is logged in). Every other row is still part of
# the list. Read as the end of it, a row like the one above would cut
# the list off before the first player.
_RE_LIST_HEADER = re.compile(r"^\s*List of online Players\s*$", re.I | re.A)
_RE_LIST_ENTRY  = re.compile(
    rf"^\s*(?:Playing|Connected)\s+\[\d+\]\s+{_NAME_RE}\s+{_ENDPOINT_RE}(?:\s|$)",
    re.I | re.A)
# Any row. Only the state and the number are looked at: the name in a
# Queued row is the one the client sent, and a name the server allows
# can have letters this program does not read (see PLAYER_NAME_PATTERN).
_RE_LIST_ROW    = re.compile(
    r"^\s*(?:Offline|Connecting|Admitted|Connected|Playing|Queued)\s+\[\d+\]\s",
    re.I | re.A)
# Older inline format ("Connected players: a, b, c") — kept for
# backward compatibility with VS builds that emit this shape.
_RE_LIST_CLIENTS = re.compile(
    r"^\s*(?:there\s+are\s+)?(?:\d+\s+)?"
    r"(?:connected players|players online|online players|list of clients)"
    r"[^:]*:\s*(.+)",
    re.I | re.A)
LIST_EMPTY_WORDS = ("none", "no one", "-")
_RE_LIST_SPLIT = re.compile(r"[,;]\s*|\s{2,}", re.A)
_RE_LIST_NAME = re.compile(_PLAYER_NAME_CHAR + "{2,}")
# The whole reply, role code included: when two stored player records
# share a name the server prints one answer per record on one line
# ("Player has role admin, Player has role suplayer"), and which of
# them is the player who is online cannot be told from here.
_RE_PLAYER_ROLE = re.compile(r"^\s*Player\s+has\s+role\s+(\S+)\s*$", re.I | re.A)
# How every answer to a role lookup starts, the one-per-record answer
# above included.
_RE_ROLE_REPLY_START = re.compile(r"^\s*Player\s+has\s+role\s", re.I | re.A)
# The server reports a console command before it runs it (all but a
# few: /stop and /stats are not reported):
#     [Server Notification] Handling Console Command /list clients
_RE_CONSOLE_ECHO = re.compile(
    r"^\s*Handling Console Command\s+(\S(?:.*\S)?)\s*$", re.I | re.A)

_REFUSED_LOGIN_MARK = " fails to join ("


def _is_refused_login(text: str) -> bool:
    """True for the line the server logs when it turns a login away:

        <name> fails to join (invalid server password).

    The name is whatever the connecting program sent. It is printed
    before it is checked, and no account is needed to send it, so the
    start of this line is not the server's own words. The server's part
    is the end, and that is what is looked at here.
    """
    s = text.rstrip()
    if s.endswith("."):
        s = s[:-1]
    return s.endswith(")") and _REFUSED_LOGIN_MARK in s


def _server_text(line: str):
    """Return a line's text after its timestamps and tag when the server
    wrote the whole of it, or None for a chat line or a refused login,
    whose text comes from a player or from the network."""
    if is_chat_line(line):
        return None
    text = strip_log_prefix(line)
    if _is_refused_login(text):
        return None
    return text


def _inline_list_names(payload: str):
    """Return the names in an inline player list, or None when the text
    after the colon is not a list of names.

    "Players online: 2 / 16 (Amy [50ms], Bob [43ms])" is what /stats
    prints. It has the same lead-in as a list, and read as one it holds
    no names, which would empty the player list.
    """
    if payload.lower() in LIST_EMPTY_WORDS:
        return []
    names = _list_items(payload)
    if not names or not all(_RE_LIST_NAME.fullmatch(n) for n in names):
        return None
    return names


def _list_items(payload: str):
    """The items of an inline player list, without notes in brackets
    ("alice, (offline)")."""
    items = (p.strip(" \t") for p in _RE_LIST_SPLIT.split(payload))
    return [p for p in items if p and not p.startswith("(")]


def parse_player_event(line: str):
    """Return (event, name) — event is one of:
        'join'        — a player connected
        'leave'       — a player disconnected
        'list'        — older inline "Connected players: …" format
        'list_header' — start of a multi-line /list clients block
                        (VS 1.20+); host accumulates list_entry
                        events until the next non-list line and
                        then flushes via _sync_players_from_list
        'list_entry'  — one row of a multi-line /list clients block;
                        the name is "" for a row that is not a player
                        (a connection still on its way in)
        None          — line was none of the above

    A chat line is never an event (see `is_chat_line`), and neither is
    the line for a refused login (see `_is_refused_login`), which
    always has a log tag. A line with no tag that ends the same way is
    an event only when it is a /list clients row.
    """
    stripped = _server_text(line)
    if stripped is None:
        # The name in a Queued row is the one the client sent, so a row
        # can end like a refused login. It is still a row, and names
        # nobody. The tag is left on for this test: a row has none, and
        # a refused login, which always has one, cannot pass for a row.
        if _RE_LIST_ROW.match(_strip_timestamps(line)):
            return ("list_entry", "")
        return (None, None)
    for pat in _RE_JOIN_PATTERNS:
        m = pat.match(stripped)
        if m:
            return ("join", m.group(1))
    for pat in _RE_LEAVE_PATTERNS:
        m = pat.match(stripped)
        if m:
            return ("leave", m.group(1))
    # Try the multi-line format first — it's the current VS shape.
    if _RE_LIST_HEADER.match(stripped):
        return ("list_header", "")
    m = _RE_LIST_ENTRY.match(stripped)
    if m:
        return ("list_entry", m.group(1))
    if _RE_LIST_ROW.match(stripped):
        return ("list_entry", "")
    # Fallback to the older inline "Connected players: …" format.
    m = _RE_LIST_CLIENTS.match(stripped)
    if m:
        payload = m.group(1).strip(" \t").rstrip(".")
        if _inline_list_names(payload) is not None:
            return ("list", payload)
    return (None, None)


def split_client_list(payload: str):
    if not payload or payload.lower() in LIST_EMPTY_WORDS:
        return []
    return [n for n in _list_items(payload) if _RE_LIST_NAME.fullmatch(n)]


def parse_role_response(line: str):
    """Parse 'Player has role X' → role string (lowercase), or None.

    The reply does not say which player it is about; the caller has to
    know that (see core/role_lookup.py). The reply is the whole line;
    a chat line or a refused login is never one.
    """
    text = _server_text(line)
    if text is None:
        return None
    m = _RE_PLAYER_ROLE.match(text)
    if m:
        return m.group(1).lower()
    return None


def is_role_reply(line: str) -> bool:
    """True when the line is the server's answer to a role lookup,
    whether or not one role can be read from it.

    An answer nothing can be read from (see _RE_PLAYER_ROLE) is still
    the answer to its lookup, and the caller has to count it as one:
    left uncounted, the next role reply would be taken for it.
    """
    text = _server_text(line)
    return text is not None and bool(_RE_ROLE_REPLY_START.match(text))


def parse_console_echo(line: str):
    """Return the console command the server says it is handling
    ("/list clients"), or None when the line is not that report.

    The command comes back whole. Words inside it that look like
    another report or another command stay part of it.
    """
    text = _server_text(line)
    if text is None:
        return None
    m = _RE_CONSOLE_ECHO.match(text)
    return m.group(1) if m else None


# -----------------------------------------------------------------------
# JSON5-ish parser (strips comments + trailing commas, single-quoted strings)
# -----------------------------------------------------------------------
def parse_json5_ish(text: str):
    # Strip a leading UTF-8 BOM if present. Python's json.loads
    # rejects BOM-prefixed input outright, but several mod authors
    # publish modinfo.json files that start with one (the Vintage
    # Story game itself tolerates them), so we'd silently fail to
    # read otherwise-valid modinfo.json from those mods. This also
    # helps anything else read through this parser — serverconfig.json,
    # vs_commands.json, exported rule files — for the same reason.
    if text and text[:1] == "\ufeff":
        text = text[1:]
    out = []
    i = 0
    n = len(text)
    in_str = False
    str_quote = ''
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == '\\' and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == str_quote:
                in_str = False
            i += 1
            continue
        if c in ('"', "'"):
            in_str = True
            str_quote = c
            out.append(c)
            i += 1
            continue
        if c == '/' and i + 1 < n:
            nxt = text[i + 1]
            if nxt == '/':
                j = text.find('\n', i + 2)
                i = n if j < 0 else j
                continue
            if nxt == '*':
                j = text.find('*/', i + 2)
                i = n if j < 0 else j + 2
                continue
        out.append(c)
        i += 1
    stripped = ''.join(out)
    stripped = re.sub(r",(\s*[}\]])", r"\1", stripped)
    stripped = _convert_single_quoted_strings(stripped)
    return json.loads(stripped)


def _convert_single_quoted_strings(text: str) -> str:
    out = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == '"':
            out.append(c)
            i += 1
            while i < n:
                cc = text[i]
                out.append(cc)
                if cc == '\\' and i + 1 < n:
                    out.append(text[i + 1])
                    i += 2
                    continue
                i += 1
                if cc == '"':
                    break
            continue
        if c == "'":
            out.append('"')
            i += 1
            while i < n:
                cc = text[i]
                if cc == '\\' and i + 1 < n:
                    out.append(cc)
                    out.append(text[i + 1])
                    i += 2
                    continue
                if cc == "'":
                    out.append('"')
                    i += 1
                    break
                if cc == '"':
                    out.append('\\"')
                    i += 1
                    continue
                out.append(cc)
                i += 1
            continue
        out.append(c)
        i += 1
    return ''.join(out)


# -----------------------------------------------------------------------
# Cron-style schedule parsing
# -----------------------------------------------------------------------
_WEEKDAY_MAP = {
    "sun": 6, "mon": 0, "tue": 1, "wed": 2,
    "thu": 3, "fri": 4, "sat": 5,
}


def parse_cron_expr(expr: str):
    """Parse 'HH:MM', 'DAY HH:MM', or comma/semicolon-separated list.
    Returns list of (weekday_or_None, hour, minute)."""
    entries = []
    for part in re.split(r"[,;]", expr):
        part = part.strip()
        if not part:
            continue
        tokens = part.split()
        weekday = None
        if len(tokens) == 2:
            day_tok = tokens[0].lower()
            if day_tok not in _WEEKDAY_MAP:
                raise ValueError(f"Unknown weekday: {tokens[0]!r}")
            weekday = _WEEKDAY_MAP[day_tok]
            time_tok = tokens[1]
        elif len(tokens) == 1:
            time_tok = tokens[0]
        else:
            raise ValueError(f"Cannot parse schedule entry: {part!r}")
        m = re.match(r"^(\d{1,2}):(\d{2})$", time_tok)
        if not m:
            raise ValueError(f"Cannot parse time: {time_tok!r}")
        h, mn = int(m.group(1)), int(m.group(2))
        if not (0 <= h <= 23 and 0 <= mn <= 59):
            raise ValueError(f"Out of range time: {time_tok!r}")
        entries.append((weekday, h, mn))
    if not entries:
        raise ValueError("no valid schedule entries")
    return entries


def seconds_until_next(entries, now=None) -> int:
    if now is None:
        now = datetime.now()
    best = None
    for (weekday, h, mn) in entries:
        for day_offset in range(0, 8):
            candidate = (now + timedelta(days=day_offset)).replace(
                hour=h, minute=mn, second=0, microsecond=0)
            if candidate <= now:
                continue
            if weekday is not None and candidate.weekday() != weekday:
                continue
            if best is None or candidate < best:
                best = candidate
            break
    if best is None:
        return 3600
    return max(1, int((best - now).total_seconds()))


# -----------------------------------------------------------------------
# Version comparison
# -----------------------------------------------------------------------
try:
    from packaging.version import Version as _PkgVersion   # type: ignore
    _HAVE_PKG_VERSION = True
except ImportError:
    _HAVE_PKG_VERSION = False


def _parse_version_fallback(s: str) -> tuple:
    """Parse a version string into a comparable tuple without `packaging`."""
    s = s.lstrip("vV")
    m = re.match(r"^([0-9]+(?:\.[0-9]+)*)(.*)$", s)
    if not m:
        return ((), 0, (s,))
    head, tail = m.group(1), m.group(2)
    release = tuple(int(x) for x in head.split("."))
    if not tail:
        return (release, 1, ())
    tail_clean = tail.lstrip("-+.")
    pre_parts: list = []
    for part in re.split(r"[\.\-+]", tail_clean):
        if not part:
            continue
        if part.isdigit():
            pre_parts.append((1, int(part)))
        else:
            pre_parts.append((0, part.lower()))
    return (release, 0, tuple(pre_parts))


def version_key(s: str) -> tuple:
    """Return a tuple suitable for sorted(..., key=version_key, reverse=True)."""
    if not s:
        return (0, ())
    if _HAVE_PKG_VERSION:
        try:
            return (2, _PkgVersion(s))
        except Exception:
            pass
    try:
        return (1, _parse_version_fallback(s))
    except Exception:
        return (0, ())


def version_is_newer(remote: str, local: str) -> bool:
    if not remote:
        return False
    if not local:
        return True
    if _HAVE_PKG_VERSION:
        try:
            return _PkgVersion(remote) > _PkgVersion(local)
        except Exception:
            pass
    try:
        return _parse_version_fallback(remote) > _parse_version_fallback(local)
    except Exception:
        return remote != local
