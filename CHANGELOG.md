# Changelog

Notable changes to Workbench. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Before 1.0, a minor version (0.x.0) may change the data format or the CLI; such changes are listed under **Changed** with what to do about them.

Each release on [GitHub Releases](https://github.com/user7217/workbench/releases) uses its section below as release notes. Changes waiting for the next release go under **Unreleased**; [docs/releasing.md](docs/releasing.md) describes how a release is cut.

## [Unreleased]

## [0.11.0] - 2027-01-01

### Changed

- **Inbox suggestions are removed after 2 days** unless they are kept, so they no longer pile up. The day one was added does not count. Older ones are cleared shortly after the server starts with this version.
- **Background updates no longer send private details to the AI:** secrets, email addresses, private addresses and local paths in the message, the reply and the repository's changes are replaced with `[removed]` first.

### Fixed

- **A background update that fails is no longer lost.** It is kept and tried again after the next one that works; the AI is told not to move items back.

## [0.10.0] - 2027-01-01

### Added

- **Saves on the server are immediate:** the Docker server saves to its own copy of the data and sends it to GitHub in the background, so a save takes under a second and works while GitHub is down. The page says so when changes are not backed up yet. `WORKBENCH_LOCAL_SAVES=0` turns it off; the desktop app and `workbench serve` work as before.
- **Edits made in two places at once are combined item by item.** When both changed the same field, the server's version stays and the page offers the other one.
- **Changes from a computer show up at once:** with `server_url` in `~/.workbench/config.toml`, the CLI tells the server after each push. An open page now loads new data by itself.

### Changed

- **The Docker server checks GitHub every minute** instead of every 10. A `WORKBENCH_POLL_SECONDS=600` in an existing `.env` still applies; remove the line to get the new default.
- **Only changed cards are checked again** on a save or sync, which makes saves cheaper for the server everywhere.

### Fixed

- **`workbench undo` checks the result** like any other change, and tries again when something else was pushed at the same time. Before, it could leave broken data.

## [0.9.1] - 2026-12-26

### Fixed

- **Background updates could stop until a restart:** when the connection died during a push, for example because the laptop went to sleep, that update waited forever and all later ones waited behind it, without a message. Git commands are now stopped after 3 minutes, and a push is tried again.

## [0.9.0] - 2026-12-25

### Added

- **Build so far:** a project's page has a bar with what is done and in progress, which opens to what is being worked on, blocked, ready to start and recently changed. `workbench summary` prints the same, and the claude.ai connector's `show_card` includes it. It is worked out from the data, without AI.
- **Commits on items:** headless updates link each new commit to the item it built, by the item id at the end of its subject, as in `fix(app): retry lost packets (radio-link)`, or by asking the background agent. The dashboard links them to GitHub when the project has one repo. The data format does not change.
- **`workbench fill` fills blank cards from their repos:** it reads the README, planning files, file names, commit messages and TODO comments, and an AI turns them into a description and items with statuses. Without arguments it lists the blank cards to choose from; `--dry-run` only shows the result. A card that has items keeps all of them and is asked about each new area.
- **New cards can fill themselves:** with `fill_new_cards = true`, the daily scan on the Mac fills active blank cards, including ones the server registered. It is off by default.
- **`workbench ai` chooses the AI for background work:** Claude, any other program, or none, what it may do, and which repos are kept away from it. `workbench setup` asks the same questions.

### Changed

- **Headless updates send about half as much to the background agent** on a large project: every item by id and name, but only the open items and the likely ones in full.

### Fixed

- **One refused text no longer loses a whole headless update:** an entry with, for example, a local file path in it is skipped, and the rest is saved.
- **claude.ai connector: building the image could fail with a `dns error`** on a server set up as in docs/web-connector.md, because the host firewall also cut off the build. `packaging/mcp/update.sh` now builds, starts and checks the connector; use it instead of `docker compose up -d --build`.

## [0.8.0] - 2026-12-24

### Added

- **Installed skills update themselves:** after an upgrade, the first agent message replaces outdated Workbench skills, the Workbench section of `GEMINI.md` and the Gemini commands. A copy that was edited by hand is left alone and reported once; `workbench install` replaces it. `~/.workbench/installed.json` remembers what was installed.
- **Failing background updates are reported:** when headless updates fail (for example after the agent's login expired), the coding agent shows a message once a day, and a dashboard running on the same machine (the desktop app or `workbench serve`) shows a banner until an update succeeds. `GET /api/status` has it as `updater_error`.
- **claude.ai connector: search.** `find_items` finds the items a conversation is about across all projects and learning paths, with their full notes and what they are linked to, from a graph built in memory from the YAML. The data format does not change. See docs/web-connector.md section 1.6.
- **claude.ai connector: create, delete and restore.** `create_card` makes a project or learning path, `delete_card` moves one to the bin, `delete_item` removes an item, and `restore_deleted` brings either back (an item from git history, to where it was). It cannot delete permanently or empty the bin. Set the two delete tools to ask for approval in claude.ai.
- **claude.ai connector: dependencies.** Items added or updated from a chat can say what they need first.

### Changed

- **claude.ai connector: changes are saved together.** `save_changes` replaces `set_item_status`, `update_item_notes`, `add_item` and the three learning tools, and makes one commit for up to 40 changes. It needs the version of the card that was read and refuses when the card changed since, saying how; it refuses new items that look like existing ones; and it names open items close to the ones that changed. `show_card` replaces `show_project` and `show_learning_path` and lists open items only. **What to do:** update the dashboard and the connector together, refresh the connector's tools in claude.ai, and upload the skill from `workbench web-skill` again.

### Fixed

- **Daily local scan never started:** the macOS `launchd` job called `workbench` without its full path, which `launchd` cannot find. The job now uses the full path and is loaded right away instead of at the next login. Existing jobs are repaired automatically.
- **Headless updates lost work on empty projects:** with no items to add under, the agent used the project's own id and the update was dropped. It can now add top-level areas, and a reply that uses ids that do not exist gets one second try with the list of real ids.

## [0.7.0] - 2026-12-14

### Changed

- **Projects and learning paths are ordered by last change:** the sidebar and the Building and Learning navigation list the most recently changed one first, and opening Building or Learning shows that one instead of the first in the list.
- **Details open under the selected item:** the study-item and component detail boxes appear below the selected row in the Contents panel instead of at the top.
- **Long lists fold on the map:** a phase, topic or item with more than 5 parts shows the first 3 and a "+N more" node; clicking it shows the rest, and selecting a hidden part shows it.

## [0.6.0] - 2026-12-09

### Added

- **Bin for deleted projects and learning paths:** `workbench delete <id>` (and the dashboard, `POST /api/projects/{id}/delete` / `POST /api/learning/{id}/delete`) moves a whole project or learning path folder to `bin/` in workbench-data in one commit, detaching child projects and removing `related_projects` and Today entries that name it. Entries are permanently deleted after `bin_retention_days` (`config.toml`) / `WORKBENCH_BIN_RETENTION_DAYS` (server), 30 by default, by the server's sync loop and by any CLI write, as their own `purge` commit. `workbench restore`, `workbench bin` and `workbench bin empty [--all]`, and `POST /api/bin/{kind}/{entry}/restore|purge`, restore, list and purge entries; the snapshot lists them under `bin`. Repos of a deleted project go on a permanent discovery ignore list (`bin/ignored-repos.yaml`) that `workbench restore` and `workbench link` take them off. New commit kinds `delete`, `restore` and `purge` (`workbench history --kind`). The claude.ai connector gets none of this. See docs/reference.md §8.

### Changed

- **Data format:** `bin/` is a new top-level folder of workbench-data. Older CLIs, servers and connectors reject it as a disallowed path, so update every install before deleting anything.

## [0.5.0] - 2026-12-01

### Added

- **Learning paths work like projects:** `workbench show`, `workbench set` and `workbench add` take a learning path id with the same options and output as for a project (a project id wins if both exist; `workbench new` now refuses an id the other kind already uses). Subtopics nest to any depth and may list `depends_on: [<subtopic-id>, ...]`, checked like component dependencies; a parent topic or subtopic follows its parts at every level. The dashboard shows nested subtopics in the navigation tree, cards, inspector (with Prerequisites / Used By), map and Today, and can add topics and subtopics (`POST /api/learning/{id}/items`). `workbench learning import` / `export` read and write `####` and deeper headings as nested subtopics. The claude.ai connector gains an `add_learning_item` tool. See docs/reference.md §2.

### Changed

- **Data format:** learning-path subtopics may now contain `subtopics` and `depends_on`. Older CLIs, servers and connectors reject such a file, so update every install (server, laptop CLI, connector image) to 0.5.0 before nesting subtopics or adding learning dependencies.

## [0.4.0] - 2026-11-26

### Added

- **claude.ai connector:** chats on claude.ai (web and mobile) can record progress on the dashboard through a remote MCP server: list and show projects and learning paths, set statuses and notes, add items and file suggestions to a project's inbox, committed as `web(...)`. Only one GitHub account can sign in, the connector runs in its own sandboxed container and reaches the dashboard only through a restricted socket (`WORKBENCH_AGENT_SOCKET`), and `workbench web-skill` writes the matching claude.ai skill. Optional: install with the `mcp` extra. See docs/web-connector.md.

## [0.3.0] - 2026-11-17

### Added

- **Learning topics are numbered:** a learning path's topics show their place in the study order (1, 2, 3, ...) in the navigation tree, the contents list, the header's topic strip and the map, like the phases of a phased project. There is no switch for it. See docs/reference.md §2.
- **Today's Work follows the study order:** a card's steps are taken in the project's or learning path's own order (phase or topic 1 first), not in the order items were added, so Now and Next follow it too; each step shows the number of its phase or topic (`2. Sampling › Aliasing`).
- **Today's part on the map:** hovering over a Today card, or clicking it, opens a small map of its project or learning path with the card's steps in colour, the current step highlighted and the rest greyed out (a sheet above the tab bar on a phone).
- **Reorder learning topics on the site:** each topic in a learning path's Contents panel has ↑ / ↓ buttons, as phases do, to change the study order (`POST /api/learning/{id}/items/{item_id}/move`, which also reorders subtopics within a topic).

## [0.2.3] - 2026-11-13

### Added

- **Parents follow their parts:** a phase, topic or component with parts becomes done when its last part is done, and goes back to in progress when a part is reopened or an unfinished part is added under it (a parked part keeps it open). It works from the dashboard, `workbench set` / `workbench add`, the agent updater and moving or deleting parts, walks up the whole chain, and names what followed in the commit message. Project and learning path statuses are not changed. See docs/reference.md §1.5.

## [0.2.2] - 2026-11-13

### Fixed

- **Phone and tablet workspace:** below 1080px the open panel (Navigation, Contents or Visual Map) was as tall as the whole workspace and sat under the panel tabs, so its last rows could not be scrolled into view. It now ends at the bottom of the screen.
- **Phone layout:** each workspace tab takes the whole screen. The map fills the Visual Map tab (the selected item's details are in Contents, which scrolls to it), the panels' title rows, the phase strip above Contents and the sync line at the bottom are gone (a failed sync still shows its banner), titles are a step smaller, the Contents list is less indented, and the map fits at a smaller zoom. Phone browsers no longer enlarge text on their own.

## [0.2.1] - 2026-11-12

### Fixed

- **Status changes on the dependency map:** the status mark of every phase, topic, component and subtopic on the map (a phase's numbered badge included) opens the same status menu as the lists, without changing the selection.
- **The lists follow the selection:** selecting an item on the map (or anywhere else) scrolls the Navigation and Contents panels to it, opening its phase in Contents if it was folded there. On a phone the panel tab that is opened next is scrolled to it.

## [0.2.0] - 2026-11-12

### Added

- **Today's Work:** a new **Today** tab holds what was chosen for the day. A sun button beside every phase, topic, component and subtopic (and a **Today** button on every project and learning path) adds the item with everything nested under it and the unfinished items it depends on. The tab has one card per project or learning path, like Home, with no project ranked above another. Each card shows its own step to do **Now** and the one **Next** in two colours, with **Done**, **Start** and **Do first**; finishing a step moves that card's next one into place. On a new day it asks which unfinished topics stay. See docs/today.md.
- **Settings menu:** a **Settings** button at the bottom of the sidebar (a tab of the tab bar on a phone) holds the dependency map's layout and the Today's Work switch. Turning Today's Work off removes the tab and its buttons on every device, since the switch is saved as `enabled` in `today.yaml`; the stored list is kept.
- **Phone layout:** on screens up to 720px wide the sidebar is a tab bar at the bottom, pages use the full width and controls are large enough to tap. The learning page now has the Navigation / Contents / Visual Map tabs the project page had.

### Changed

- The data repository may now contain `today.yaml`, the Today's Work list. Every Workbench install (server, desktop app, CLI) has to be on this version or newer before Today's Work is used: older versions reject the file as a disallowed path and stop syncing until they are updated.
- **Dependency map layout:** the project is a header across the top, and the phases are dealt into as many columns as the panel's width holds (1, 2, 3 across, then 4 under 1), each with its parts listed under it. Each column stacks its own phases, so a folded phase leaves no gap. The header reaches each column's phases through a rail down the left of that column, apart from the lines that join a phase to its parts, so a phase in a second row can no longer look like the child of the one above it. A phone shows one column. The older horizontal layout (the project on the left, its phases and parts in columns to the right) can still be chosen, from the Settings menu or a button beside **Fit to view**; the choice is kept per browser, and vertical is the default.
- **Look:** calmer borders and surfaces, the Inter typeface bundled with the UI (the same text on every system), thinner scrollbars, and roomier Home cards.

### Fixed

- After an update, browsers kept showing the previous UI until a hard reload; the page is now always checked with the server.
- The dependency map logged errors, and was not fitted to its panel, when that panel started hidden behind a tab on narrow screens.

## [0.1.3] - 2026-11-10

### Added

- **Homebrew:** `brew install --cask user7217/workbench/workbench-dashboard` installs the macOS app and links the `workbench` command. Each release updates the cask.
- **PyPI:** the CLI and server are published as `workbench-dashboard`: `uv tool install workbench-dashboard` or `pipx install workbench-dashboard`. The command is still `workbench`.

### Changed

- The Python package is now named `workbench-dashboard` (wheels are `workbench_dashboard-<version>-…`); the import package and the `workbench` command are unchanged. A CLI installed earlier with `uv tool install .` is registered as the tool `workbench`: run `uv tool uninstall workbench` once, then install `workbench-dashboard`. In a development checkout, run `uv sync --reinstall-package workbench-dashboard` once if `uv run workbench` stops finding the command.

## [0.1.2] - 2026-11-07

### Added

- **The macOS app updates itself:** it checks GitHub Releases at launch and every 6 hours, installs a signed new version in place, and offers **Restart to Update** in the menu. **Check for Updates…** checks on demand. Apps before this version need one manual update to get it.

### Fixed

- `packaging/docker/update.sh` no longer fails, without a message, when the server's clone holds an outdated copy of a release tag; it takes GitHub's copy and logs any fetch error.

## [0.1.1] - 2026-11-07

### Added

- **Automatic server updates:** `packaging/docker/update.sh` and an hourly systemd timer move a Docker server to each new release (releases only, never unreleased commits). To switch an existing server from building on the server to released images, see "Automatic Updates from Releases" in docs/setup.md.
- **Browser tab icon:** the dashboard shows the app's icon in the browser tab and as the iOS home-screen icon.
- **Desktop docs:** a first-run guide for setting up a new laptop from the app alone.

### Fixed

- Release pages no longer list a stray `.dockerbuild` file among the downloads.
- The error for a file the data repository does not allow now names the allowed paths correctly.
- SECURITY.md matches the code: network binding for each run mode, what the headless updater can change, release checksums, and supported versions.

## [0.1.0] - 2026-11-07

The first release. Everything below is new.

### Added

- **Data model and validation:** projects with phases or topics, components nested to any depth with dependencies, child projects, learning paths with topics and subtopics, all in a private `workbench-data` Git repository. Every change is checked against JSON Schemas, a semantic diff (no lost ids, no mass deletions, no status regressions) and a privacy scanner for secrets, local paths and private addresses, with an optional LLM privacy review (off by default).
- **CLI:** `workbench show`, `set`, `add`, `focus`, `new`, `attach`, `detach`, `archive-empty`, `push`, `history`, `revert`, learning-path import and update, local and GitHub repository discovery, `setup`, `install`, `serve`, and `workbench --version`. Repositories are identified by their root commit, so renames and moves keep their history.
- **Dashboard server:** FastAPI server that syncs `workbench-data`, validates each fetched commit in a staging worktree and serves the last good snapshot. Edits made in the dashboard are validated and committed back. Daily GitHub discovery with an optional read-only token (private repositories included).
- **Web UI:** home view of projects and learning paths, three-panel project and learning workspaces, an interactive dependency map with a divider that moves across the whole column, inline editing of text and structure, and a suggestions inbox (Keep or Dismiss). The UI is split into a fixed state layer and a replaceable look, with a minimal example look.
- **Coding-agent integration:** Claude Code and Gemini CLI hooks with `workbench-update` and `workbench-review` skills, and a headless updater that records each agent turn in the background through a tool-less model call.
- **Server mode:** Docker image and Compose file for an always-on machine reached over Tailscale, with a deploy key for the data repository. Also published as `ghcr.io/user7217/workbench`.
- **Desktop mode (macOS):** a menu-bar app that runs the server on the laptop from login, restarts it if it crashes, opens the dashboard in the browser and can put the `workbench` command on the PATH. Distributed as an unsigned `.dmg` for Apple silicon.
- **Security:** write endpoints require `X-Workbench: 1` and JSON; a server listening on localhost rejects other `Host` names, blocking DNS rebinding.
- **Releases:** one version number for the Python package, web UI and desktop app (`scripts/version.py`), this changelog, and a release workflow that builds the `.dmg`, the wheel and sdist, and the Docker image for each `v*` tag.

[Unreleased]: https://github.com/user7217/workbench/compare/v0.11.0...HEAD
[0.11.0]: https://github.com/user7217/workbench/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/user7217/workbench/compare/v0.9.1...v0.10.0
[0.9.1]: https://github.com/user7217/workbench/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/user7217/workbench/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/user7217/workbench/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/user7217/workbench/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/user7217/workbench/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/user7217/workbench/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/user7217/workbench/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/user7217/workbench/compare/v0.2.3...v0.3.0
[0.2.3]: https://github.com/user7217/workbench/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/user7217/workbench/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/user7217/workbench/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/user7217/workbench/compare/v0.1.3...v0.2.0
[0.1.3]: https://github.com/user7217/workbench/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/user7217/workbench/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/user7217/workbench/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/user7217/workbench/releases/tag/v0.1.0
