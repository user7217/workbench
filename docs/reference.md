# Workbench Schema, Configuration, CLI & API Reference

This reference documents the exact YAML schemas for `workbench-data`, the laptop configuration file (`~/.workbench/config.toml`), server environment variables, HTTP API endpoints, and every CLI command with its options.

---

## 1. Project Metadata Schema (`projects/<id>/project.yaml`)

Defined by `Project` in [`src/workbench/models.py`](../src/workbench/models.py) and exported to [`schema/project.schema.json`](../schema/project.schema.json).

### 1.1 Phased Project Example (`uses_phases: true`)

Use `uses_phases: true` when a project divides into sequential milestones or major architectural subsystems (`phases:`):

```yaml
schema_version: 1
id: weather-station
name: Weather Station
description: Solar-powered environmental telemetry node logging temperature, pressure, and wind speed over LoRa.
status: active          # planned | active | paused | done | archived
origin: agent           # manual | agent | discovered
updated: 2026-10-29
uses_phases: true
repos:
  - github: github-user/weather-station
    root_commit: 3f2a9c1e3f2a9c1e3f2a9c1e3f2a9c1e3f2a9c1e
    name: weather-station
links:
  - label: Schematics
    url: https://example.com/weather-schematics
phases:
  - id: hardware
    name: Hardware & Power
    status: done        # not_started | in_progress | done | parked
    summary: Custom 2-layer carrier PCB and LiFePO4 solar charge controller.
    components:
      - id: sensor-board
        name: Sensor carrier board
        status: done
        summary: BME280 + anemometer pulse counter interface.
        notes: Verified 18 uA deep-sleep draw on rev B board.
        depends_on: []
        links: []
        refs:
          - 3f2a9c1e3f2a
        components: []  # Optional nested sub-components (arbitrary depth)
  - id: firmware
    name: Embedded Firmware
    status: in_progress
    summary: Low-power STM32L4 firmware and LoRa packet framer.
    components:
      - id: radio-tx
        name: LoRa radio transmitter
        status: in_progress
        summary: Framed CRC-16 packet transmission with adaptive spreading factor.
        depends_on:
          - sensor-board
suggestions:
  - id: ota-bootloader
    name: Dual-bank OTA bootloader
    summary: Allow firmware updates over LoRa maintenance window.
    under: firmware
    added: 2026-10-29
```

### 1.2 Non-Phased Project Example (`uses_phases: false`)

Use `uses_phases: false` when a project is organized directly around topics (`topics:`) without phase groupings:

```yaml
schema_version: 1
id: portfolio-site
name: Personal Portfolio Site
description: Minimal static engineering notebook for hardware teardowns and architecture writeups.
status: active
origin: manual
updated: 2026-10-29
uses_phases: false
repos:
  - github: github-user/portfolio-site
    root_commit: 8b1d4e2a8b1d4e2a8b1d4e2a8b1d4e2a8b1d4e2a
    name: portfolio-site
links:
  - label: Live Site
    url: https://example.com/portfolio
phases: []
topics:
  - id: typography
    name: Typography & Layout
    status: done
    summary: Dark stylesheet, sidenote annotations, and interactive SVG schematic viewer.
    components:
      - id: schematic-pan-zoom
        name: SVG schematic viewer
        status: done
        summary: Zero-dependency pan and zoom controller for embedded KiCad plots.
```

### 1.3 Child Project Linking (`parent` & `under`)

To attach a project underneath a specific phase, topic, or component of a parent project, set both `parent` and `under`:

```yaml
parent: robot-arm
under: wrist-differential
```

### 1.4 Field Constraints & Length Limits

| Field | Type / Pattern | Constraint |
| :--- | :--- | :--- |
| `id`, `parent`, `under`, `depends_on[]` | `SlugId` | `^[a-z0-9]+(-[a-z0-9]+)*$`, 1–48 chars |
| `name` | `ShortName` | 1–80 chars |
| `description` | `DescriptionStr` | Max 500 chars |
| `summary`, `items[]` | `SummaryStr` | Max 300 chars |
| `notes` | `NotesStr` | Max 1,000 chars |
| `links[].label` | `LabelStr` | 1–40 chars |
| `links[].url` | `HttpsUrl` | Must start with `https://`, max 500 chars |
| `repos[].root_commit`, `refs[]` | `CommitSha` | `^[0-9a-f]{7,64}$`. `refs` are the commits that built a component; the headless updater adds them ([architecture.md](architecture.md), section 7) |
| `updated`, `suggestions[].added` | `DateStr` | `YYYY-MM-DD` |

### 1.5 Status Roll-up

An item with parts (a phase or topic with components, a component with nested components, a learning topic with subtopics, a subtopic with nested subtopics) follows its parts:

- When its last open part becomes `done`, the item becomes `done`.
- When a part of a `done` item is reopened, or an unfinished part is added under it, the item goes back to `in_progress`.
- Only `done` counts as finished: a `parked` part keeps its parent open.
- Otherwise the parent's status is left as it is (a `not_started` phase does not start because one part did).

The rule runs on every status change made through the dashboard, `workbench set` and `workbench add`, the headless agent updater, and on moving or deleting a part in the dashboard. It walks up from the item that changed, so a whole chain can follow at once (the last subtask finishes its component, which finishes its phase), and the commit subject names what followed: `edit(rover/encoders): status done; drive done, build done`.

Only the ancestors of the item that changed are touched: a parent whose status was set by hand elsewhere in the file is not changed by an unrelated edit, and an item's own status, as set, is never overridden. Child projects attached under an item live in their own files and do not count; the project's or learning path's own `status` is never changed. A full review (`workbench push`) and a learning import write statuses directly; the agent instructions ask a reviewing agent to keep parents consistent with this rule.

The rule lives in `src/workbench/edits.py` (`roll_up_project`, `roll_up_learning`).

---

## 2. Learning Path Schema (`learning/<id>/path.yaml`)

Defined by `LearningPath` in [`src/workbench/models.py`](../src/workbench/models.py) and exported to [`schema/learning.schema.json`](../schema/learning.schema.json).

```yaml
schema_version: 1
id: signal-processing
name: Signal Processing Basics
description: Continuous-time sampling theory, discrete Fourier analysis, and digital filter design.
status: active                  # planned | active | paused | done | archived
updated: 2026-10-29
related_projects:
  - esp32-audio-dsp
references: []
topics:
  - id: sampling
    name: Sampling & Reconstruction
    status: done                # not_started | in_progress | done
    summary: Nyquist-Shannon theorem, anti-aliasing filters, and DAC sinc roll-off.
    subtopics:
      - id: aliasing
        name: Aliasing & Folding
        status: done
        summary: Spectral folding above Fs/2 and oversampling trade-offs.
        subtopics:                # subtopics nest to any depth, like components
          - id: anti-aliasing-filters
            name: Anti-aliasing filters
            status: done
      - id: reconstruction
        name: Reconstruction
        status: in_progress
        depends_on: [aliasing]    # other subtopics (any depth, same path) to study first
```

Subtopics mirror project components: they nest to any depth, ids are unique across the whole path, and `depends_on` lists other subtopics to study first (an existing subtopic id, not the subtopic itself, no cycles). Topics have no `depends_on`, like phases; their order is the study order. Learning statuses are `not_started`, `in_progress` and `done` (no `parked`).

Topics are listed in study order. The dashboard numbers them (1, 2, 3, ...) in the navigation tree, the contents list (`TOPIC 01`), the topic strip in the header and the map, the way a phased project numbers its phases; unlike `uses_phases` for projects, there is no switch, since a learning path is always worked through in order. To change the order, use the ↑ / ↓ buttons under each topic in the Contents panel (`POST /api/learning/{id}/items/{item_id}/move`, section 5), edit the file, or re-import the path with its topics in the new order: `workbench learning import` follows the order of the imported file and keeps any topic the file leaves out, after the others.

Optional Markdown notes for any topic or subtopic live at `learning/<path-id>/topics/<topic-or-subtopic-id>.md` (maximum 20 KB per file).

---

## 3. Laptop Configuration (`~/.workbench/config.toml`)

Created by `workbench setup` (TOML only). Every key is optional; missing keys take the defaults shown:

```toml
data_repo_url = "git@github.com:<github-user>/workbench-data.git"
branch = "main"
github_owners = ["<github-user>"]
user_emails = ["<github-user>@users.noreply.github.com"]
scan_roots = ["~/Documents", "~/code", "~/projects"]
github_api_base = "https://api.github.com"

# How the per-message update runs after each agent message:
#   "session"  (default) the hook asks the coding agent to run the workbench-update skill,
#              and asks for workbench-review after a new commit
#   "headless" a background agent records the message; the session is never blocked and
#              reviews run only when /workbench-review is called
#   "off"      the hook does nothing
# An unknown value falls back to "session". If updater_command's program is not installed,
# headless mode also falls back to "session".
update_mode = "session"
updater_command = 'claude -p --model haiku --tools "" --strict-mcp-config --no-session-persistence'

# LLM privacy review of changed free text on `workbench push` (opt-in; the deterministic
# secret/path scan always runs):
#   "off"      (default) no LLM review; an unknown value also means "off"
#   "auto"     run reviewer_command when its program is installed, else skip with a warning
#   "required" refuse to push when the review fails or cannot run
privacy_review = "off"
reviewer_command = 'claude -p --model haiku --tools "" --strict-mcp-config --no-session-persistence'

# Let the daily scan fill new blank cards from their repos (off by default)
fill_new_cards = false
# Repos never sent to updater_command, as "owner/name" or a project id
ai_exclude = []

# Days a project or learning path deleted with `workbench delete` stays in the bin before it is
# permanently deleted (section 8). Only sets purge_at at delete time.
bin_retention_days = 30
```

Keys that Workbench does not know are ignored and dropped the next time it writes the file. This includes `today` from earlier development builds: the Today's Work switch is now `enabled` in `today.yaml` ([section 7](#7-todays-work-list-todayyaml)).

Both commands get their prompt on stdin, run in an empty temporary directory, and must print JSON. Any agent CLI that does that can be used; only Claude Code has been tested.

---

## 4. Server Environment Variables

Read by `create_app()` in [`src/workbench/server/app.py`](../src/workbench/server/app.py), except `WORKBENCH_BIND`, `WORKBENCH_PORT` and `WORKBENCH_VERSION`, which only the Docker files ([`packaging/docker/Dockerfile`](../packaging/docker/Dockerfile), [`docker-compose.yml`](../docker-compose.yml)) and the demo use; `workbench serve` takes `--host` and `--port` instead.

| Variable | Default | Description |
| :--- | :--- | :--- |
| `WORKBENCH_DATA_REMOTE` | none (required in Docker); `workbench serve` uses `data_repo_url` from `config.toml` | Git URL or path of the `workbench-data` repository. |
| `WORKBENCH_BRANCH` | `main` (`workbench serve`: `branch` from `config.toml`) | Branch tracked by the server in `workbench-data`. |
| `WORKBENCH_STATE_DIR` | `/tmp/workbench-server-state`; `/data` in Docker; `~/.workbench/server` with `workbench serve` | Where the server keeps its own Git clone (`repo/`) and cached `snapshot.json`. |
| `WORKBENCH_POLL_SECONDS` | `600` | Seconds between background `git fetch` + validation polls. |
| `WORKBENCH_GITHUB_OWNERS` | `""` | Comma-separated GitHub owners for daily server-side discovery (off when empty). |
| `WORKBENCH_GITHUB_READ_TOKEN` | `""` | Optional fine-grained read-only token. With it, discovery lists the token owner's private repos too; without it, public repos only. |
| `WORKBENCH_GITHUB_API_BASE` | `https://api.github.com` | GitHub API base URL (for GitHub Enterprise or tests). |
| `WORKBENCH_WEB_DIST` | see below | Folder holding the built UI (`index.html` + `assets/`). |
| `WORKBENCH_ALLOWED_HOSTS` | `""` (any); `127.0.0.1,localhost` when `workbench serve` listens on `127.0.0.1` or `localhost` | Comma-separated host names the server answers to; requests with any other `Host` header get `400`. Blocks DNS rebinding against a localhost server. |
| `WORKBENCH_BIND` | `127.0.0.1` | Host address `docker-compose.yml` publishes the port on (set it to the server's `100.x.y.z` Tailscale IP). Inside the container the server listens on `0.0.0.0`. |
| `WORKBENCH_PORT` | `8420` | Port inside the container and for `make demo`. |
| `WORKBENCH_BIN_RETENTION_DAYS` | `30` | Days a project or learning path deleted from the dashboard stays in the bin before the server purges it ([section 8](#8-the-bin-bin)). Only sets `purge_at` at delete time; a value that is not a whole number of days falls back to `30`. |
| `WORKBENCH_AGENT_SOCKET` | `""` (off) | Path, inside the server, of a Unix socket on which the server also serves the restricted agent API for the claude.ai connector ([web-connector.md](web-connector.md)): reading and searching projects and learning paths, saving changes to their items, filing suggestions, creating projects and learning paths, and deleting and restoring them or their items, committed as `web(...)`. Unset means no socket. |
| `WORKBENCH_AGENT_SOCKET_UID`, `WORKBENCH_AGENT_SOCKET_GID` | none | Owner of the agent socket, which is created with mode `0600`: the user the connector runs as (for a rootless container, the uid of the host user it runs under). |
| `WORKBENCH_AGENT_DIR` | `./agent` | Host directory `docker-compose.yml` mounts at `/agent` for the agent socket. |
| `WORKBENCH_VERSION` | `latest` | Image tag `docker-compose.yml` runs. Set in `.env`, it pins that release and stops [`packaging/docker/update.sh`](../packaging/docker/update.sh) from updating ([setup.md 2.8](setup.md#28-recommended-automatic-updates-from-releases)). |

The built UI is looked up in this order: `WORKBENCH_WEB_DIST` if set; the copy shipped inside the installed package (`workbench/web_dist`, added to the wheel when `web/dist` was built before installing); the checkout's `web/dist` (editable installs and the demo). With none of them the server logs "Web UI not found" and serves only the API.

---

## 5. Server HTTP API Reference

Every `POST` endpoint requires `Content-Type: application/json` and the custom header `X-Workbench: 1` (CSRF protection); requests without them get `415` or `403`. Bodies are JSON objects, and unknown keys are rejected with `400`. Every write except `/api/sync` validates the change, commits it to `workbench-data` (an `edit(...)` commit; the bin writes commit `delete(...)`, `restore(...)` and `purge(...)`), pushes it, and answers `{"ok": true, "snapshot": ..., "status": ...}` with the fresh snapshot. Errors use `400` (bad input), `404` (unknown project or item), `409` (push conflict after retries) or `422` (the change would fail validation).

| Method & Route | Request Body | Description |
| :--- | :--- | :--- |
| `GET /api/snapshot` | — | Return the current validated snapshot (`projects`, `learning`, `topic_markdowns`, `today` with the Today's Work list, `updated_at` with each project's and path's last change time from git, `progress` with the build so far of each project by id, `commit`, `synced_at`). `today` is always present: `{"enabled": true\|false, "day": "YYYY-MM-DD"\|null, "entries": [{"kind", "id", "item"?, "added"}]}`, and `{"enabled": true, "day": null, "entries": []}` when the repository has no `today.yaml` ([section 7](#7-todays-work-list-todayyaml)). The entries are sent even when `enabled` is `false`. `bin` lists the bin's entries, newest first: `[{"kind": "project"\|"learning", "entry": "<id>--<stamp>", "id", "name", "deleted_at", "purge_at", "days_left", "detached": [...]}]` (`days_left` is worked out on every request, rounded up, never below 0; [section 8](#8-the-bin-bin)). The deleted projects and paths are never in `projects` or `learning`. |
| `GET /api/status` | — | Return sync health (`last_good_commit`, `last_checked_at`, `last_error`) and `updater_error` (`failures`, `since`, `message`) while headless updates on the same machine are failing, else `null`. Always `null` in Docker. |
| `POST /api/sync` | `{}` | Trigger an immediate `git fetch` + validation sync against `origin/main` (commits nothing). |
| `POST /api/projects/{id}/status` | `{"status": "..."}` | Update a project's top-level status (`planned`, `active`, `paused`, `done`, `archived`). |
| `POST /api/projects/{id}/fields` | `{"name"?, "description"?}` | Update a project's name and/or description. |
| `POST /api/projects/{id}/parent` | `{"parent": "<id>\|null", "under": "<id>\|null"}` | Attach or detach a child project under a parent project's item. |
| `POST /api/projects/{id}/items` | `{"name": "...", "parent_id"?: "<id>"\|null, "id"?, "status"?, "summary"?, "position"?: <int>}` | Add a phase/topic (`parent_id` null or left out) or a component under a phase/component. The id defaults to a unique slug of the name; `position` is the index among siblings (default: last). Returns `item_id`. |
| `POST /api/projects/{id}/items/{item_id}/status` | `{"status": "..."}` | Update a phase, topic, or component status (`not_started`, `in_progress`, `done`, `parked`). |
| `POST /api/projects/{id}/items/{item_id}/fields` | `{"name"?, "summary"?, "description"?, "notes"?, "items"?}` | Edit an item's text fields or bullet list in place. |
| `POST /api/projects/{id}/items/{item_id}/move` | `{"position": <int>, "parent_id"?: "<id>"}` | Move an item to index `position` among its siblings. With `parent_id`, a component moves under another phase or component (not under itself or its own descendants); phases can only be reordered. |
| `POST /api/learning/{id}/items/{item_id}/move` | `{"position": <int>}` | Reorder a topic among the path's topics (the study order), or a subtopic among its topic's subtopics. Commits `edit(learning/<id>/<item>): move to position <n>`. |
| `POST /api/projects/{id}/items/{item_id}/delete` | `{"confirm": true}` | Delete a phase, topic, or component and everything under it. Refused while another component still lists a removed id in `depends_on`, or a child project sits under a removed item. |
| `POST /api/projects/{id}/delete` | `{"confirm": true}` | Move the project to the bin ([section 8](#8-the-bin-bin)): its child projects are detached, learning paths' `related_projects` and Today entries naming it are removed, and its repos go on the discovery ignore list, in one commit `delete(<id>): move to bin[; detached a, b]`. Answers `{"ok": true, "entry": "<id>--<stamp>", "purge_at": "...", "detached": [...], "snapshot", "status"}`. `400` without `confirm: true`, `404` for an unknown project. |
| `POST /api/learning/{id}/delete` | `{"confirm": true}` | Move the learning path to the bin (Today entries naming it are removed); same answer as for a project, commit `delete(learning/<id>): move to bin`. |
| `POST /api/bin/{kind}/{entry}/restore` | `{}` | Move a bin entry (`kind` is `project` or `learning`, `entry` its folder name) back. A restored child project keeps `parent`/`under` only if that parent and item still exist. Answers `{"ok": true, "kind", "id", "snapshot", "status"}`; `404` for an unknown entry or kind, `409` when an active project or learning path has the id. Commit `restore(<id>): from bin`. |
| `POST /api/bin/{kind}/{entry}/purge` | `{"confirm": true}` | Permanently delete a bin entry now (it stays in git history). Answers `{"ok": true, "snapshot", "status"}`; `400` without `confirm: true`, `404` for an unknown entry. Commit `purge(<id>): delete permanently`. |
| `POST /api/projects/{id}/suggestions/{sug_id}/keep` | `{}` | Move a suggestion from the inbox into the tree as a `not_started` item under its `under` (a new phase/topic when it has none). `422` if that item no longer exists. Returns `item_id`. |
| `POST /api/projects/{id}/suggestions/{sug_id}/dismiss` | `{}` | Dismiss and remove a suggestion from the inbox. |
| `POST /api/today` | `{"day": "YYYY-MM-DD", "entries": [{"kind": "project"\|"learning", "id": "<id>", "item"?: "<id>"\|null}]}` | Replace the Today's Work list in `today.yaml` (created when missing) with `entries`, in the order given. Both keys are required; `added` is not accepted. An entry already in the list keeps its `added` date and a new one gets `day`. An empty list keeps the file with `entries: []`. Entries are not looked up, so one may name a project or item that does not exist. `400` for a bad date, kind or id, a duplicate entry, or more than 60 entries. Removing entries is never refused by the semantic diff guard. While Today's Work is turned off (`enabled: false` in `today.yaml` as it is on the remote) the answer is `403` with `{"detail": "Today's Work is turned off"}` and nothing is changed. |
| `POST /api/today/enabled` | `{"enabled": true\|false}` | Turn Today's Work on or off: sets `enabled` in `today.yaml` (created when missing) and keeps `day` and `entries`. Always allowed. Commits `edit(today): turn on` or `edit(today): turn off`; setting the value already stored commits nothing. `400` when `enabled` is missing or not a boolean. |
| `POST /api/learning/{id}/status` | `{"status": "..."}` | Update a learning path's top-level status. |
| `POST /api/learning/{id}/fields` | `{"name"?, "description"?}` | Update a learning path's name and/or description. |
| `POST /api/learning/{id}/items/{item_id}/status` | `{"status": "..."}` | Update a learning topic or subtopic status (`not_started`, `in_progress`, `done`). |
| `POST /api/learning/{id}/items/{item_id}/fields` | `{"name"?, "summary"?, "description"?, "notes"?}` | Update a learning topic or subtopic's text fields. |

---

## 6. CLI Commands

Every command runs on the laptop (where `~/.workbench/config.toml` and the `~/.workbench/data` clone live), except `workbench serve`, which runs the dashboard server. Run `workbench <command> --help` for the full help text.

| Command | Arguments & options |
| :--- | :--- |
| `workbench --version` | Print the version (the same for the CLI, server, web UI and desktop app). |
| `workbench setup` | `--home <dir>`. Interactive wizard: asks for the data repository, GitHub owners, author emails, scan roots and the optional LLM privacy review; writes `config.toml`, clones `workbench-data`, installs the agent skills, hooks and the macOS discovery job after the user types `yes`. |
| `workbench install` | `--home <dir>` (required), `--claude`, `--gemini`, `--launchd`. Install or refresh the skills and hooks for each agent, and the macOS `launchd` job. Later versions refresh installed files on their own (`hook-check`); this command also replaces copies that were edited by hand. |
| `workbench show` | `--id <project-or-path>`, `--item <item-id>`, `--brief`. Without `--id`, the project registered for the current repo. A learning path id works the same way. |
| `workbench summary` | `--id <project>`. The build so far: counts by status, what is being worked on, blocked (and by what), ready to start, and recent changes. Without `--id`, the project registered for the current repo. |
| `workbench focus` | `--set <project>[/<item>]`, `--clear`. Without options, print the current repo's focus. |
| `workbench set <project-or-path> <item-id>` | `--status`, `--name`, `--summary`, `--notes`, `--depends-on <ids>`. Text options replace the field; an empty value clears it. On a learning path the item is a topic or subtopic at any depth; `--depends-on` applies to subtopics only, and `parked` is refused. |
| `workbench add <project-or-path>` | `--name` (required), `--under <item-id>`, `--id`, `--status`, `--summary`, `--notes`, `--depends-on <ids>`. Without `--under`, adds a phase (or topic). On a learning path, adds a topic, or a subtopic under any topic or subtopic. |
| `workbench begin` | `--id <project>` or `--learning <path-id>`. Prints the `project.yaml` / `path.yaml` path in a fresh worktree. |
| `workbench push <worktree>` | `-m/--message` (required), `--allow-removals`. Validates, privacy-checks, commits as `review(...)` and pushes. |
| `workbench validate [<path>]` | A metadata file or a `workbench-data` directory (default: the local clone). |
| `workbench new "<Name>"` | `--learning`, `--parent <project>`, `--under <item-id>`, `--status <status>`. |
| `workbench attach` | `--id <child>`, `--parent <project>`, `--under <item-id>` (all required). |
| `workbench detach` | `--id <child>`. |
| `workbench link` | `--id <project>`. Run inside the repo to attach it to that project. Takes the repo off the bin's discovery ignore list. |
| `workbench delete <project-or-path>` | `--yes` / `-y` (do not ask). Move a project or learning path to the bin ([section 8](#8-the-bin-bin)); an id used by both is refused. Prints `Moved <id> to the bin (permanently deleted after <date>); detached: a, b (<sha8>)`. |
| `workbench restore <id-or-entry>` | An id (its newest bin entry) or an entry name `<id>--<stamp>`. Refused while an active project or learning path has the id. Prints `Restored <id> from the bin (<sha8>)`. |
| `workbench bin` | List the bin, newest first: `<kind> <id> <name> deleted <date> purge <date> (<n> days left)`. |
| `workbench bin empty` | `--all` (every entry, not only expired ones; asks unless `--yes`), `--yes` / `-y`. Permanently delete bin entries in one `purge` commit. |
| `workbench archive-empty` | `--dry-run`, `--keep <id>` (repeatable). Only `origin: discovered` projects with no phases or topics. |
| `workbench discover` | `--local`. Scan `scan_roots` for repositories the user owns. |
| `workbench learning import <file>` | A `.md` outline or `.yaml` path; merges into an existing path without moving statuses back. |
| `workbench learning export <path-id>` | Print the path as a Markdown outline. |
| `workbench history [<id>]` | `-n/--limit` (default 20), `--kind <kind>[,<kind>]` (any commit kind, e.g. `update`, `delete`, `restore`, `purge`), `--project <id>`. With an id, the id's bin entries count too. |
| `workbench undo <commit>` | Revert one `workbench-data` commit and push the revert. |
| `workbench fill [<id>...]` | `--dry-run`, `--archived`, `-y/--yes`. Without ids, lists the blank cards to choose from. A blank card gets a description, topics and components, and an inbox reminder to check the statuses. A card with items keeps them: it gets a description if it has none, and each new area is offered first (`--yes` adds all). One commit per card. |
| `workbench ai` | Asks which AI does the background work (`updater_command`), whether it records messages (`update_mode`) and fills new cards (`fill_new_cards`), and which repos it never sees (`ai_exclude`). `workbench setup` asks the same. |
| `workbench hook-check` | `--mark-seen`. Read by the agent hooks from stdin; `--mark-seen` records the current changes as needing no update. Also refreshes outdated installed skills and reports failing headless updates. |
| `workbench auto-update` | `--job <file>` (written by the hook) or `--transcript <file.jsonl>`, plus `--dry-run`. Run by hand inside the project repo. |
| `workbench serve` | `--host` (default `127.0.0.1`), `--port` (default `8420`). Run the dashboard server without Docker. On `127.0.0.1` or `localhost` it answers only to those host names (`WORKBENCH_ALLOWED_HOSTS`). The macOS desktop app runs this command from login ([desktop.md](desktop.md)). |
| `workbench demo init <dir>` | Create a throwaway demo environment (bare remote, fake HOME and repos) in `<dir>`; used by `make demo` and the tests. |

---

## 7. Today's Work List (`today.yaml`)

Defined by `Today` in [`src/workbench/models.py`](../src/workbench/models.py) and exported to [`schema/today.schema.json`](../schema/today.schema.json). The file sits at the root of `workbench-data`, next to `workbench.yaml`, and is optional: a repository without it is valid and its snapshot reports an empty list.

It stores only the roots chosen for the day. The dashboard expands each root into its children and prerequisites and works out the order; none of that is stored.

```yaml
schema_version: 1
enabled: true                 # the Today's Work switch; optional, true when absent
day: 2026-11-10               # the local calendar day the list was last confirmed for; null or absent if never set
entries:
  - kind: project             # project | learning
    id: robot-arm             # project id, or learning path id when kind is learning
    item: kinematics          # optional: a phase, topic or component (or a learning topic or subtopic)
    added: 2026-11-09         # the day the entry was first added
  - kind: learning
    id: signal-processing     # no item: the whole learning path
    added: 2026-11-10
```

| Field | Type / Pattern | Constraint |
| :--- | :--- | :--- |
| `schema_version` | integer | Must be `1` |
| `enabled` | boolean | Whether Today's Work is turned on; optional, `true` by default |
| `day` | `DateStr` or null | `YYYY-MM-DD`; optional |
| `entries` | list | At most 60 entries; optional, empty by default |
| `entries[].kind` | `TodayKind` | `project` or `learning` |
| `entries[].id`, `entries[].item` | `SlugId` | `^[a-z0-9]+(-[a-z0-9]+)*$`, 1–48 chars; `item` is optional |
| `entries[].added` | `DateStr` | `YYYY-MM-DD` |

- No two entries may share the same `kind`, `id` and `item`. The same `id` may appear as a whole project and again with an `item`.
- Unknown keys are rejected, as in the other files.
- Entries are not checked against the projects and learning paths in the repository. An entry that names a project, path or item that no longer exists is valid and the dashboard ignores it, so removing an item from a project never makes the repository invalid.
- The semantic diff guard and the removed-file check of `workbench push` do not apply to this file: entries leaving the list, or the file being deleted, is never refused.
- The dashboard writes the file through `POST /api/today` ([section 5](#5-server-http-api-reference)); its commits are `edit(today): add <entry>`, `edit(today): remove <entry>`, `edit(today): set <n> entries for <day>` or `edit(today): clear`, where `<entry>` is `<project>[/<item>]` or `learning/<path>[/<item>]`. The switch is written through `POST /api/today/enabled` (`edit(today): turn on` / `edit(today): turn off`). There is no CLI command for either.
- A Workbench version from before this file existed rejects it as a disallowed path, so every install (server, desktop app, CLI) must be updated before the list is used.
- `enabled: false` turns Today's Work off for every device and server reading the repository: the dashboard hides the Today tab and the sun and **Today** buttons, and `POST /api/today` is refused. The file is still validated and the day and entries are kept ([today.md](today.md#5-turning-it-off)).

---

## 8. The Bin (`bin/`)

Deleting a project or learning path (`workbench delete`, or the dashboard) does not remove it at once: its whole folder moves to `bin/` in the same `workbench-data` repository, where it stays until its purge date. Items inside a project or path are not binned (deleting one removes it directly).

```
bin/
  projects/<id>--<UTCSTAMP>/      # e.g. rover--20261209T143005Z: the former projects/<id>/
    project.yaml
    deleted.yaml
  learning/<id>--<UTCSTAMP>/      # the former learning/<id>/, topic notes included
    path.yaml
    topics/<id>.md
    deleted.yaml
  ignored-repos.yaml              # permanent discovery ignore list
```

`deleted.yaml`:

```yaml
kind: project                     # project | learning
id: rover
name: Rover                       # display name at delete time
deleted_at: '2026-12-09T14:30:05Z'
purge_at: '2027-01-08T14:30:05Z'  # deleted_at + retention days
detached: [child-a, child-b]      # child projects detached by the delete (informational)
```

`ignored-repos.yaml`:

```yaml
repos:
  - github: owner/name            # optional
    root_commit: <sha>            # optional; at least one of the two; a repo matches on either
    project: rover                # the deleted project it came from
    deleted_at: '2026-12-09T14:30:05Z'
```

- **Delete.** One commit moves the folder and removes every link to it: child projects (`parent: <id>`) lose `parent`/`under`, learning paths drop the id from `related_projects`, and Today entries for the project or path (or any of its items) are removed. Nothing blocks a delete. A deleted project's repos are added to `ignored-repos.yaml`, so local and GitHub discovery never register them again, even after the purge.
- **Restore.** The folder moves back. A restored child project keeps `parent`/`under` if that parent and item still exist, and loses them otherwise; a restored learning path drops `related_projects` entries naming projects that no longer exist. Removed Today entries, `related_projects` entries and detached children's links are not put back. A restored project's repos come off the ignore list. Restore is refused while an active project or learning path has the same id (`409`).
- **Purge.** An entry is removed from the tree (it stays in git history) once `purge_at` has passed. The dashboard server does this from its background sync loop; every CLI write that goes through the push pipeline (`set`, `add`, `new`, `attach`, `detach`, `link`, `push`, `delete`, `restore`, ...) does it too, as a separate `purge: <n> bin entries past <days> days` commit pushed with the change. A purge problem never fails the command; it is reported as a warning and tried again by the next write. `workbench bin empty` purges by hand.
- **Retention.** `bin_retention_days` in `config.toml` (CLI) and `WORKBENCH_BIN_RETENTION_DAYS` (server), both `30` by default, only set `purge_at` when an entry is deleted; purging always follows the stored `purge_at`.
- **Linking.** `workbench link` takes the current repo off the ignore list.
- **Validation.** `deleted.yaml` and `ignored-repos.yaml` are checked for shape, and each entry needs its `project.yaml` or `path.yaml`. The deleted files are not part of the snapshot, the id uniqueness check or the cross-reference checks (`parent`/`under`, `related_projects`), so an id in the bin may be reused by a new project. Changed files under `bin/` skip the semantic diff guard and the removed-file check of `workbench push`: moving into and out of the bin removes files there by design.
- **Commits.** `delete(<id>): move to bin[; detached a, b]`, `delete(learning/<id>): move to bin`, `restore(<id>): from bin`, `purge(<id>): delete permanently`, `purge: <n> bin entries past <days> days`, `purge: empty the bin (<n> bin entries)`.
- The claude.ai connector (agent socket) can delete a project or learning path to the bin and restore it (`web(<id>): move to bin`, `web(<id>): restore from bin`), and cannot purge.
- **Deleted items** (a phase, topic or component) do not go to the bin. The claude.ai connector can put one back where it was (`web(<id>/<item>): restore`), reading it from the commit that removed it; `workbench undo <sha>` reverts the delete as well.
- A Workbench version from before the bin rejects `bin/` as a disallowed path, so every install (server, desktop app, CLI, connector image) must be updated before anything is deleted.
