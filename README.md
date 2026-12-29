# VSSM — Vintage Story Server Manager

A desktop control panel for running a dedicated
[Vintage Story](https://www.vintagestory.at/) server. Pure Python +
Tkinter, styled as an amber CRT terminal, with zero required
dependencies — download, point it at `VintagestoryServer.exe`, press
**▶ Start**.

Current version: **3.8.2**

## Feature highlights

- **Server lifecycle** — start / stop / restart with graceful `/stop`,
  bounded shutdown timeout, force-kill fallback, and a crash-loop
  breaker for auto-restart. Restarts wait for the savegame database to
  actually release its file lock before relaunching, so a forced stop
  can't crash the next boot.
- **Live console** — colour-classified server output with filter bar,
  command history, broadcast row, right-click copy, and a scrollback
  cap so week-long sessions don't eat RAM.
- **Safe backups** — consistent live backups via the server's own
  `/genbackup`, separate filename families for manual / pre-start /
  stop backups, each with independent retention. Restores are staged
  through a temp dir so a corrupt zip can never destroy the current
  world.
- **Player tools** — live player list with roles, session + lifetime
  playtime tracking, kick / ban / op / teleport context menu, and
  player-aware restart/shutdown guards ("wait until empty").
- **Custom chat commands** — players type `!warp`-style triggers in
  chat; VSSM fires console commands with role gating, per-player
  cooldowns, argument capture, and a destructive-command safety latch.
- **Autorun rules** — fire console commands on a fixed interval while
  the server is up (hourly broadcasts, periodic saves), with
  run-on-start / run-on-save / pause-when-empty gates.
- **Chat log** — per-group chat history that persists across launches,
  including a subtab for proximity / roleplay-mod chat.
- **Discord status** — posts the server's address and live player
  count to a Discord channel through a webhook (one self-updating
  status card, or a new message per update), plus periodic world-map
  images rendered straight from the savegame.
- **Mod manager** — inspect installed mods, browse the ModDB in-app,
  and run a parallel, cached update check with a per-mod picker,
  game-version compatibility filter, and atomic downloads.
- **World map & chunk pruning** — renders the savegame as a shaded
  relief map; select areas and delete their chunks so the server
  regenerates them fresh. Built for 100+ GB savegames: sampled
  overview, full detail on zoom, and a rewrite mode that shrinks the
  file while keeping the original as a backup.
- **Scheduling** — cron-style restart schedule with advance broadcast
  warnings, plus periodic auto-backup.
- **Profiles & themes** — every server-specific setting is
  per-profile; amber / green / cyan / dark / fully-custom colour
  themes; HiDPI-aware UI scaling with hotkeys.

## Requirements

- Python 3.10+ with Tkinter (bundled on Windows/macOS; on Debian/Ubuntu
  `sudo apt install python3-tk`).
- Everything runs on the standard library. Two **optional** packages
  improve quality of life:
  - **psutil** — per-process CPU + RAM readings in the resource panel.
  - **packaging** — strictly correct SemVer ordering for mod-update
    checks (a tested fallback comparator is used without it).

```bash
python -m pip install -r requirements.txt   # optional extras
```

## Running

```bash
python VSSM.py                    # normal launch (py -3 VSSM.py on Windows)
python VSSM.py --log-level DEBUG  # override the persisted log level
python run_tests.py               # full test suite, no pytest needed
```

First launch creates `vserverman_settings.json`, a `logs/` folder, and
(per profile) `chat_log_<profile>.json` next to `VSSM.py`.

**Updates.** The far left of the header has **⌂ GitHub** (opens the
project page) and **⟳ Check for updates**, which asks GitHub for the
latest release and offers its download page when it's newer. Tick
*Check for updates on startup* to do that quietly at each launch — it's
off by default, and it only speaks up when there is a new version.
Nothing is downloaded or installed automatically.

### Branches

- **`Main`** — the current release: only the files VSSM needs to run
  (no test suite, test runner or caches). Download or clone this one.
- **Development branch** — the full source, including `tests/`,
  `run_tests.py` and `make_release.py`. New work lands here first.

GitHub Actions runs the test suite on every push to the development
branch, and publishes a GitHub Release (zip + changelog notes)
automatically whenever `Main` receives a new version.

To package a release from the development branch:

```bash
python make_release.py                 # → Release/VSSM-<version>/ and .zip
python make_release.py --publish Main  # …and commit it to Main
git push origin Main
```

## Module layout

```
VSSM5/
├── VSSM.py                 entry point + ServerManagerApp (Tk host):
│                           startup, layout, settings, fonts, tabs
├── run_tests.py            pytest-free test runner (also runs a lint pass)
├── requirements.txt        optional extras + per-platform notes
├── vs_commands_builtin.json  command reference for the COMMANDS tab
│                           (yours go in vs_commands_user.json)
├── core/
│   ├── constants.py        APP_NAME/VERSION, logging bootstrap, OPERATOR_ROLES
│   ├── parsers.py          log-line classification, player events, chat,
│   │                       JSON5-ish parser, cron parsing, version compare
│   ├── settings.py         load/save/migrate (atomic write + pre-migration
│   │                       .bak), per-profile storage helpers
│   ├── chat_log.py         ChatLogStore — per-group ring buffers + persistence
│   ├── custom_commands.py  ChatCommandDispatcher, validation, import/export
│   ├── autorun.py          AutorunScheduler — injectable clock/send, testable
│   ├── discord_status.py   Discord webhook client, status/map scheduler,
│   │                       background worker, public-IP lookup
│   ├── map_render.py       savegame → PNG (world_db renderer, no Tk)
│   ├── player_timers.py    PlayerTimers — session + lifetime playtime
│   ├── role_lookup.py      RoleLookups — asks for player roles, matches each reply
│   │                       to its player
│   ├── server_launch.py    how the server process is started on each system,
│   │                       and the code page check at each start
│   ├── profiles.py         create/rename/delete/switch profiles
│   ├── settings_transfer.py  settings export/import bundles
│   ├── crash_report.py     crash report files for unexpected exits
│   ├── processes.py        finding servers VSSM didn't start
│   ├── updates.py          GitHub release check
│   ├── utils.py            port check, backup/restore zip helpers, DPI
│   └── world_db.py         .vcdbs reader: ChunkPos packing, height maps,
│                           selection geometry, overview/detail loading,
│                           in-place delete + rewrite-and-swap pruning
├── host/                   ServerManagerApp's methods by area, as mixins:
│                           header, console, players, server (process,
│                           output, commands), backups, scheduling,
│                           discord
├── ui/                     one module per tab + theme.py + widgets.py
│                           (world_map.py = WORLD MAP tab + map window;
│                           tab_mods.py + mods_browser.py + mods_updates.py
│                           = MODS tab)
├── backup/
│   └── manager.py          BackupManager — async zip, /genbackup live path,
│                           per-family retention, completion callbacks
├── mods/
│   ├── inspector.py        LocalModInspector (modinfo from zip/dir/cs/dll)
│   ├── checks.py           missing deps / game version / duplicate checks
│   ├── moddb.py            ModDbClient (ModDB REST API, atomic downloads)
│   └── moddb_cache.py      on-disk TTL cache for mod lookups
└── tests/                  pytest-style suite for every pure-logic module
```

The engine modules (`core/`, `backup/manager.py`, `mods/`) have no Tk
dependency — time and side-effects are injected, which is what keeps
them unit-testable. UI code lives under `ui/`, `host/` and `VSSM.py`.

## Backups

### Consistent live backups (/genbackup)

Zipping the world folder while the server is running risks a corrupt
backup: Vintage Story has no "pause saving" command, so the `.vcdbs`
SQLite database can be mid-write (chunk generation, autosave) at the
moment it's copied. VSSM therefore never zips the live database
directly. When a backup fires while the server is up, VSSM:

1. sends the server's own **`/genbackup`** command, which produces a
   *consistent* copy of the live savegame in the server's `Backups`
   folder without pausing play;
2. waits for that copy to finish writing (size stable + no open write
   handle);
3. zips it into the backup destination under the live savegame's own
   filename, so restores round-trip normally;
4. deletes the intermediate copy from the server's `Backups` folder.

If the live savegame can't be identified (zero or multiple `.vcdbs`
files in the world folder) or `/genbackup` produces nothing within
45 s, VSSM falls back to a direct zip and prints a clear
*"Consistency not guaranteed"* warning. With the server stopped, the
plain folder zip is used — the files are quiescent, so that's safe.

### Backup families & retention

Backups are named by what triggered them, and each family is pruned
independently:

| Trigger                    | Filename                      | Retention                          |
|----------------------------|-------------------------------|-------------------------------------|
| Manual / periodic auto     | `backup-<timestamp>.zip`      | *Keep last N* / *Keep last N days* |
| Backup before server start | `startbackup-<timestamp>.zip` | Keep newest N (BACKUP tab)         |
| Backup on server stop      | `stopbackup-<timestamp>.zip`  | Keep newest N (BACKUP tab)         |

The start/stop caps live in the **BACKUP** tab (0 = keep all,
persisted per profile). Start/stop backups never count against the
regular `backup-*` retention, so a nightly restart schedule can't age
out your manual backups.

### Sequencing

- **Backup before start** — the snapshot is taken while the world is
  quiescent and the server launches only after the zip completes.
- **Backup on stop** — the snapshot is taken *after* the process has
  exited (it includes the final world save); restart relaunch and
  window close wait for it to finish.

### Restore

Restores (from the BACKUP tab list or *Restore (browse…)*) extract the
zip to a temp dir and validate it **before** touching the current
world, archive the current world to `pre-restore-<ts>.zip`, then move
the contents into the configured world folder — regardless of what the
folder inside the archive was called, so backups survive world-folder
renames. Bare zips with world files at the archive root are also
accepted. The server must be stopped to restore.

## The Custom Commands tab

Each rule has a **trigger** (matched case-insensitively at a word
boundary — `!warp` fires on `!warp spawn` but not `!warpzone`),
**allowed roles** (empty = anyone), a per-(rule, player) **cooldown**,
and a multi-line **response** of console commands with placeholders
expanded at dispatch time:

| Placeholder    | Expands to                                   |
|----------------|----------------------------------------------|
| `{player}`     | the speaker's name                           |
| `{role}`       | the speaker's role (lowercase)               |
| `{1}` … `{9}`  | Nth whitespace-separated argument            |
| `{target}`     | alias for `{1}`                              |
| `{args}`       | all arguments joined by a space              |

Lines referencing a missing argument are dropped rather than sent
half-expanded. If a response contains a destructive command (`/stop`,
`/ban`, `/op`, …) the rule won't fire until the *"I understand this is
destructive"* box is ticked — checked at validation **and** dispatch
time. The tab includes a live trigger tester, a recent-triggers audit
panel, and JSON import/export (imports are validated rule-by-rule and
refuse settings dumps).

Allowed roles are a convenience, not a security boundary: a client can
send text that VSSM reads as a line from the server. Do not put a
command behind a role if it would do harm in the wrong hands.

Rule schema:

```json
{
  "trigger":               "!warp",
  "response":              "/tp {player} 0 150 0",
  "roles":                 ["suplayer", "admin"],
  "enabled":               true,
  "cooldown_secs":         30,
  "confirmed_destructive": false
}
```

## The Autorun tab

Each rule fires its console commands every N seconds while the server
runs. Lines starting with `#` are comments. Gates: **Run on start**
(fire once at server start), **Run on save** (fire once when saved,
re-anchoring the cadence), **Pause when empty** (skip ticks with 0
players online — the schedule keeps advancing). **▶ Run Now** fires
the saved rule immediately and resets its interval. An audit strip
shows every fire/skip decision with the reason. Intervals are measured
from server start, so they don't drift across restarts.

```json
{
  "name":             "Hourly broadcast",
  "enabled":          true,
  "interval_secs":    3600,
  "commands":         "/announce Welcome!\n# comment\n/autosavenow",
  "run_on_start":     true,
  "run_on_save":      false,
  "pause_when_empty": true
}
```

## The CHAT LOG tab

One subtab per chat group ID (`General` = group 0, plus named groups),
each a persisted 500-line ring buffer. Right-click a subtab to rename
or clear it. A separate **Ungrouped / Proximity** subtab captures
roleplay/proximity-mod lines of the shape `Dan mentions "hello"` —
the verb is preserved in the rendered message so the RP flavour stays
visible.

## Players & playtime

Every player row shows **🕐 session** (since their latest join) and
**Σ total** (lifetime, persisted per profile), updated in place at
1 Hz with no row rebuild. Active sessions are flushed to disk every
60 s, so a crash loses at most a minute of playtime. Names are
case-preserved — VS player names are case-sensitive. The list is kept
current by parsing join/leave lines plus a configurable `/list clients`
poll (Settings, 0 disables).

Right-click a player for copy name, OP / de-OP, kick, ban and
teleports between online players: **Teleport <player> to** another
online player, or **Teleport to <player>** to bring someone to them.

Three optional Settings-tab guards gate restarts/shutdowns against the
live player list: manual restart and manual shutdown show a
*Wait until empty / Continue anyway / Cancel* dialog, while a
cron-fired restart silently defers — broadcasting a heads-up and
polling every 5 s — until the server is empty. All three default off.

## The mod manager

**MODS → INSTALLED** lists local mods (zip/dir/cs/dll are all
inspected), with enable/disable/remove and a jump-to-ModDB button.
**MODS → BROWSE** is an in-app ModDB browser with tag filters, sort
orders, and one-click installs.

**⟳ Check Updates** runs the scan in a thread pool (8 workers) against
`version_is_newer`, honours the GAME VER filter so a 1.21-only release
is never offered to a 1.20 server, and consults a 6-hour on-disk cache
(tick *Force refresh* to bypass). Results open in a picker dialog with
per-mod checkboxes (server/universal mods pre-ticked, client-only mods
off), collapsible buckets for up-to-date / no-compatible-release /
failed, live progress, and a cancel that works mid-download. Downloads
stream to `<dest>.part` and are swapped into place with `os.replace`,
so a failed download never leaves a half-written mod.

**🩺 Check mods** reads every mod's `modinfo.json` and reports, in the
console:

- **problems** — a dependency that's missing or disabled, a mod that
  needs a newer Vintage Story than the server (the version comes from
  the newest savegame), the same mod installed twice;
- **warnings** — a dependency older than required, a mod whose modinfo
  couldn't be read;
- **notes** — client-only mods (the server doesn't load them).

**▶ Start** runs the same check first and, if there are problems, lists
them and asks before starting. Restarts — manual, scheduled or
automatic — don't wait on that question.

## The WORLD MAP tab

Pick a savegame (the most recently written `.vcdbs` in the world
folder is preselected, or *Browse…* to any copy) and press
**🗺 Open Map**. The map window draws the generated terrain as shaded
relief: land coloured by height, water by depth, ungenerated area left
dark. It only reads the file, so it works while the server is running.

**Big worlds.** Nothing scans a whole table, so opening the map takes
about the same time for a 5 GB world as for a 300 GB one:

- rows are located with indexed key lookups (a fraction of a second);
- worlds up to ~150k chunk columns are read completely; bigger ones
  open as a sampled overview (one column per 2×2, 4×4, 8×8 … block,
  capped at ~150k reads), and counts are shown with "≈";
- zoom in and the visible area (up to ~30k columns) is read at full
  detail in the background — outlined in cyan.

On a synthetic 5.8 GB / 407k-column world: overview 13 s (a full read
takes 42 s), a full-detail tile 1–5 s, under 30 MB of RAM.

| Input                    | Action                                   |
|--------------------------|------------------------------------------|
| Left-drag                | current tool: pan / select / deselect    |
| Shift + left-drag        | deselect                                 |
| Right- or middle-drag    | pan                                      |
| Wheel, `+` / `-`         | zoom (around the cursor)                 |
| All / Invert / Clear     | selection shortcuts                      |
| Keep centre…             | select everything except a square around |
|                          | the map centre (in-game 0, 0)            |
| Keep near players…       | select everything except a square around |
|                          | every player (combines with Keep centre) |
| Keep claims…             | select everything except every land      |
|                          | claim plus a margin (combines as above)  |

**📷 Save image…** saves the map as a PNG — either the *visible area*
exactly as shown, or the *whole explored map* (at up to 32 px per chunk,
capped at 4096 px a side). Grid, players, claims and the selection are
included as currently toggled, with the savegame name and date in the
corner. No extra software is needed.

The status bar shows in-game coordinates (relative to the map
centre), chunk and region under the cursor, surface height, and the
selection's size with an estimate of how much of the file it is.

**Players** are shown as cyan markers with their names, at their last
*saved* position (the server saves when a player logs out and on every
autosave, so online players may have moved on). Hover a marker for its
height, use *Go to…* to jump to someone, or untick *Players* to hide
them. Deleting an area that a player logged out in shows a warning
naming them first.

**Land claims** are outlined in purple — players' claims and the ones
traders put around their camps — and named once zoomed in far enough;
hover one for its description and owner, or pick it from *Go to…*.
When a selection covers claims, the delete dialog lists them and by
default **keeps them** (plus one chunk around each). Untick that to
delete claimed land too: the claim itself stays in the savegame, but
everything built inside it is lost.

**🗑 Delete selected…** removes the selected chunk columns (their map
chunk plus every chunk above it, dimension 0 only); the server
regenerates them from the world seed when a player next goes there.
Two ways to do it:

- **Rewrite into a smaller savegame** — copies only what you keep into
  a new file (inside SQLite, never reading the deleted data), then
  swaps it in. The file actually shrinks, and the original is *moved*
  into the server's `Backups` folder as an instant backup (untick to
  delete it instead). Needs free space for the kept data. Cancelling
  or any error leaves the original untouched. 5.8 GB → 1.9 GB took
  28 s in testing.
- **Delete in place** — quicker for removing a small part of a big
  world. Works in batches of whole rows, so the journal stays small and
  a cancel never leaves a column half-deleted. The file keeps its size
  (the server reuses the space for new terrain).

Either way the dialog offers **Backup first** — zip the world folder
into the backup folder before deleting (ticked by default whenever a
backup folder is set and has room); nothing is deleted if that backup
fails.

Either way: the server must be stopped (VSSM also refuses to start it
until the job finishes), the map must be reloaded if the savegame
changed since it was loaded, and map regions (512×512 climate/ore data)
are only removed when no column inside them is left.

Anything built, stored or tamed in a deleted area is lost; players who
logged out there may log back in underground.
The server's own `/db prune` command is a complementary tool — it
removes chunks with few player edits automatically.

## The DISCORD tab

Posts a status card — server name, 🟢/🔴 status, players (`3 / 16`,
using `MaxClients` from `serverconfig.json`), uptime, the connect
address, and optionally who's online — to a Discord channel. No bot or
extra packages: create a webhook in Discord (**Channel → Edit Channel →
Integrations → Webhooks → New Webhook → Copy Webhook URL**), paste it
in, tick **Enable**, and **💾 Save**. **▶ Post Now** sends a test.

- **Address** — leave blank to auto-detect your public IP
  (via api.ipify.org, re-checked every 10 min), or enter a hostname
  such as `play.example.com`. The port from `serverconfig.json` is
  appended automatically.
- **Update mode** — *Edit one status message* (default) keeps a single
  card in the channel up to date; *Post a new message* posts each
  update fresh. **New Messages** forgets the cards being edited.
- **When** — on server start, on stop/crash (card turns red), on player
  join/leave (batched over 10 s), and every N minutes while running
  (0 = events only).
- **Map images** — every N minutes while the server runs, and on
  **🗺 Post Map Now**. The default source is the built-in renderer: the
  same shaded-relief map as the WORLD MAP tab, read from the newest
  `.vcdbs` in the world folder (safe while the server runs). Small
  worlds are rendered at full detail and enlarged; big ones are sampled
  and shrunk to fit Discord's 10 MB limit. Online players can be
  marked at their last-saved position. Alternatively, pick *Image
  exported by a map mod* and point it at the mod's image file or
  folder, with an optional export command VSSM sends to the console
  first. Unchanged maps are skipped.
- **Forum channels** — a webhook can belong to a forum channel too.
  VSSM starts one forum post (titled *Forum post title*, or "Vintage
  Story server" if blank, with the *Forum tag ids* applied if your
  forum requires tags) and keeps its status card and map images in
  that post; the tab shows which post it's using. If the post is
  deleted, the next update starts a new one; **New Messages** also
  starts a new post. To post into a post or thread that already
  exists, add `?thread_id=<its id>` to the webhook URL instead.

Settings are per-profile, so each server can post to its own channel;
a duplicated profile starts with its own cards. The webhook URL is
stored in `vserverman_settings.json` (and in settings exports) — treat
it like a password.

## Scheduling

- **Periodic auto-backup** — every N minutes while running (labelled
  "Periodic auto-backup"; uses the consistent `/genbackup` path).
- **Cron-style restarts** — `HH:MM`, `DAY HH:MM`, or comma-separated
  lists (`mon 04:00, thu 04:00`), validated live with a next-fire ETA.
  Players get 5-minute / 1-minute / 10-second broadcast warnings.
- **Auto-restart on crash** — with a breaker: more than N crashes
  (default 3) inside the crash window (default 600 s) disables
  auto-restart until you intervene. Relaunches also wait for the
  savegame lock to clear.
- **Crash reports** — every unexpected exit writes
  `logs/crash-reports/crash-<date>-<time>.txt`: exit code, uptime, who
  was online, a one-line *likely cause* (the last .NET exception in the
  output), any crash log the game wrote in its `Logs` folder, and the
  last 300 console lines. The cause is also shown in the console and a
  popup; the newest 20 reports are kept.

## Settings, profiles & themes

A **profile** is one server set-up. Everything server-specific belongs
to it: executable, mods/world/backup folders, backup limits, restart
schedule, player-check guards, custom commands, autorun rules, playtime
totals and chat log. Manage them from the row at the top of SETTINGS:

- pick a profile in the drop-down to **switch** to it;
- **+ New** starts an empty profile;
- **⧉ Duplicate** copies the current one's folders, schedules, custom
  commands and autorun rules (not its chat log or playtime);
- **✎ Rename** renames the current one (its chat log moves with it);
- **🗑 Delete** removes another profile — never the one in use. The
  server, world and backups on disk aren't touched.

Switching waits until the server is stopped and no backup, restore or
world-map edit is running, and offers to save settings you changed but
didn't save. With more than one profile, the active one is named in
the title bar and header.

**Export / import settings** (SETTINGS, under *Save Settings*) moves
VSSM to another install: one JSON file with every profile, the app
preferences (theme, text size, crash-loop limits, …) and your own
COMMANDS entries. Importing adds to what's there — profiles with a name
you already have are replaced or imported as copies, your choice — and
nothing is deleted. Window layout and chat logs aren't included.

Settings writes are atomic (tmp →
`os.replace`), the schema is versioned (currently v7) with automatic
migration and a timestamped pre-migration `.bak`. The persisted
`log_level` is applied at startup; `--log-level` overrides it for one
run.

Themes: amber (default), green, cyan, neutral dark, or a fully custom
palette via the CUSTOM THEME tab. Changing theme — or saving custom
colours — recolours the whole app at once, open world map included; no
restart. Text size: `Ctrl +` / `Ctrl -` / `Ctrl 0`, also live and
persisted.

Hotkeys: `Ctrl+L` clear console · `Ctrl+Enter` send · `↑/↓` command
history · `Ctrl+/` focus command entry · right-click console/player
rows for context menus.

## Your own commands (COMMANDS tab)

The COMMANDS tab lists console commands from two files next to
`VSSM.py`:

- `vs_commands_builtin.json` — ships with VSSM and is replaced on every
  update. Don't edit it.
- `vs_commands_user.json` — yours; updates never touch it. Press
  **✎ My commands** to create it (from a small example) and open it,
  then **↻ Reload**.

Same format in both: categories containing commands. A user command
with the same name as a built-in one replaces it, and `"/name": null`
hides a built-in one. Your commands are marked ★. Comments (`//`) and
trailing commas are allowed; if the file has a mistake, the console
says where and the built-in list still loads.

Upgrading from 3.3 or earlier, where the list was `vs_commands.json`:
commands you added or edited there are moved into
`vs_commands_user.json` automatically on first launch, and the old
file is kept as `vs_commands.json.old`.

The built-in list only contains commands that work from the server
console. Commands that act on the caller's own position, inventory,
waypoints or land claims (`/land …`, `/waypoint …`, self-teleport
`/tp` forms, `/kill`, …) were removed in 3.4.

## Data files

| File                          | Purpose                                    |
|-------------------------------|---------------------------------------------|
| `vserverman_settings.json`    | all settings, profiles, rules, playtime    |
| `chat_log_<profile>.json`     | per-profile chat history                   |
| `moddb_cache.json`            | TTL cache for mod-update lookups           |
| `vs_commands_user.json`       | your own COMMANDS-tab entries (optional)   |
| `logs/vserverman.log`         | application log (rotating)                 |
| `logs/server-output.log`      | mirror of raw server stdout (rotating)     |

Filenames keep the legacy `vserverman` prefix so upgrades never orphan
existing user data.

## Tests

The suite covers every pure-logic module — parsers, custom-commands
engine, autorun scheduler, player timers, settings migration, chat-log
store, backup manager (family pruning, reason prefixes), backup/restore
zip round-trips, profiles, savegame reading and chunk deletion, the
Discord poster (webhook client, scheduler, worker, savegame → PNG map
rendering), and utility helpers — 1121 tests at the time of writing.

```bash
python run_tests.py            # stdlib-only runner (+ optional ruff/pyflakes lint)
pytest tests/ -v               # or with real pytest
```

`tests/ui_smoke.py` boots the real UI on a virtual display and fails if
a tab's widgets are cut off at 100 % or 130 % text, the world map
can't open a small synthetic savegame and its land claim or save it as
an image, or a live
theme change leaves any of the old theme's colours behind. CI runs it on every push:

```bash
xvfb-run -a -s "-screen 0 1600x900x24" python tests/ui_smoke.py
```

## Patcher scripts

Code updates for existing installs ship as `apply_*_patch.py` scripts
rather than replacement files, so local edits survive. Every patcher
is idempotent, verifies each target snippet exactly once before
writing, backs modified files up to timestamped `.bak`s, byte-compiles
the result (rolling back on syntax error), preserves CRLF, and
supports `--dry-run`. Exit codes: `0` applied/already applied, `1` bad
path or missing prerequisite, `2` snippet mismatch (nothing written),
`3` syntax error (rolled back). Always run them from the folder
containing `VSSM.py`.

## Recent changes

### v3.8.2 (December 2026)

- **A normal stop is no longer handled as a crash** — about one stop in
  ten was: it wrote a crash report and, with auto-restart on, brought
  the server back by itself.
- **Auto-restart after a hard crash works** — a server that was killed
  or crashed without closing its savegame leaves two files beside it
  (`-wal`, `-shm`). VSSM waited a minute for them to go away, which
  they never do, and then gave up. It now starts the server again once
  nothing has written to the savegame for 3 seconds. The same applies
  to a restart where the server had to be killed.
- **Chat can't pass as server events** — a player's chat text is no
  longer read as a join, a leave, a player list or a role reply, and
  each role reply is matched to the right player.
- **Roles stay current** — OP and de-OP from the player menu now apply
  to role-gated custom commands at once, not after a rejoin.
- **Windows server start** — the server program now starts without a
  hidden console, which closes a way to fake lines in its output. If
  you start the server through a `.bat` or `.cmd` file, VSSM warns that
  this protection doesn't apply; point it at the `.exe` instead.
- Allowed roles on custom commands remain a convenience, not a security
  boundary.

### v3.8.1 (October 2026)

- **Discord forum channels** — a webhook in a forum channel now works:
  VSSM starts one forum post (*Forum post title*, optional *Forum tag
  ids*) and keeps the status card and map images in it, replacing it if
  it's deleted. `?thread_id=` in the URL still posts into an existing
  post or thread.

### v3.8 (October 2026)

- **Discord status** — a new DISCORD tab posts the server's address and
  live player count to a Discord channel through a webhook: one
  self-updating status card (or a new message per update), refreshed
  on start, stop/crash, player join/leave and a timer. The address is
  your auto-detected public IP or a hostname you set.
- **World map in Discord** — posts the world map on a timer or on
  demand, rendered straight from the live savegame with the WORLD MAP
  renderer (no mod needed), with online players marked. An image
  exported by a map mod can be used instead.
- Settings are per profile; see *The DISCORD tab*.

### v3.7 (October 2026)

- **Backup before deleting chunks** — the world map's delete dialog
  offers *Backup first* (zip the world folder) in both modes, ticked by
  default; nothing is deleted if the backup fails.
- **Export / import settings** — every profile, the app preferences and
  your own COMMANDS entries in one file; importing only adds.
- **Crash reports** — each unexpected server exit writes a report to
  `logs/crash-reports/` with the exit code, who was online, a likely
  cause, the game's crash log and the last 300 console lines.
- **Mod checks** — *🩺 Check mods* finds missing or disabled
  dependencies, mods needing a newer game, and duplicates; *▶ Start*
  asks before starting into those problems.
- **Under the hood** — `VSSM.py` and the MODS tab split into smaller
  modules (`host/`, `ui/mods_browser.py`, `ui/mods_updates.py`); no
  behaviour change.

### v3.6 (September 2026)

- **Save the world map as an image** — *📷 Save image…* in the map
  window saves a PNG of the visible area as shown, or of the whole
  explored map (up to 4096 px a side). Grid, players, claims and the
  selection are included as toggled, with the savegame name and date in
  the corner. No extra software needed.

### v3.5.2 (September 2026)

- The release no longer includes `probe_stdin.py`, a hand-run
  diagnostic VSSM never uses. It stays in the repository's development
  branch for troubleshooting. Nothing else changed.

### v3.5.1 (September 2026)

- **/tp (player to player)** is back in the COMMANDS list (Moderator /
  Admin): pick who moves and who they go to from the online players;
  sends `/tp <player> <destination>`.

### v3.5 (September 2026)

- **Teleports between players** — right-click a player in the player
  list for *Teleport <player> to* another online player or *Teleport to
  <player>* to bring someone to them. The old "Teleport to…", which
  sent a console `/tp <name>` that couldn't go anywhere, is gone.
- **GitHub and update check in the header** — *⌂ GitHub* opens the
  project page; *⟳ Check for updates* compares with the latest release
  and offers its download page. *Check for updates on startup* is off
  by default.

### v3.4 (September 2026)

- **Land claims on the world map** — claims (players' and traders')
  are outlined and listed in *Go to…*; *Keep claims…* selects
  everything else, and deleting keeps claimed land by default.
- **Your own commands survive updates** — the COMMANDS list is now a
  built-in file plus `vs_commands_user.json` for your additions and
  edits (✎ My commands). Edits made to the old `vs_commands.json` are
  moved over automatically on first start.
- **Server-only command list** — 25 commands that need an in-game
  player to run them (land claiming, waypoints, /kill, /gamemode for
  yourself, …) were removed from the COMMANDS reference.
- **Profiles** — create, duplicate, rename, delete and switch profiles
  from SETTINGS; each keeps its own server, folders, schedules, custom
  commands, autorun rules, chat log and playtime.
- **Live themes** — changing theme or saving custom colours recolours
  the app immediately; no restart.
- **Faster backups** — about 2.6× quicker, with progress by size and
  cancel mid-file.
- **Keep near players…** — world-map tool that selects everything
  except squares around players.
- **Safety** — when a server VSSM didn't start is running on the same
  world, deleting chunks and restoring a backup ask first, and backups
  warn that they may catch the savegame mid-write.
- **Fixed:** scrollbars, role checkboxes, buttons and labels cut off
  or hidden in narrow panels or at larger text sizes; notebook outlines
  drawn in near-white instead of the theme colour.

### v3.3 (September 2026)

- **Player locations on the world map** — markers and names at each
  player's last saved position, a *Go to player…* picker, and a warning
  before deleting chunks a player logged out in.

### v3.2 (September 2026)

- **WORLD MAP tab** — shaded-relief map of the savegame with chunk
  selection and deletion; built for 100+ GB worlds (sampled overview,
  full detail on zoom, rewrite mode that shrinks the file and keeps the
  original as a backup). See *The WORLD MAP tab*.
- **Readability** — larger default text (small text 7 pt → 9 pt), no
  more double scaling on high-DPI screens, sharp text on scaled Windows
  displays, live text size (SETTINGS → Text size, or Ctrl + / − / 0),
  and secondary/hint text raised to WCAG AA contrast in every preset.
- **Layout** — sidebar tabs wrap instead of being squeezed to "CO",
  "SE", "BA"; button rows and help text wrap instead of being cut off.
- **Remembered window layout** — size/position, maximized state,
  console and sidebar splits, and the open tab persist between launches.
- **Fixed:** MODS and BACKUP lists empty until refreshed; the header
  re-opening on every launch.

### July 2026

- **Consistent live backups** — running-server backups now go through
  `/genbackup` instead of zipping the live database (see Backups).
- **Backup families** — `startbackup-*` / `stopbackup-*` naming with
  independent keep-last-N retention.
- **Backup sequencing** — pre-start backups complete before launch;
  stop backups run after process exit; restart/close wait for them.
- **Safer restores** — staged through a temp dir, tolerant of renamed
  world folders and bare zips.
- **Fixed:** port-in-use check on Windows (`SO_EXCLUSIVEADDRUSE`),
  CPU meter stuck at 0 %, spurious "server exited" after a restart
  (stale reader-queue marker), unbounded console memory, player-row
  label leak, splash screen ignoring the theme preset, persisted
  `log_level` never being applied.
