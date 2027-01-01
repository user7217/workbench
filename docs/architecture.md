# Architecture

How the `src/workbench` Python package works inside, for people changing it. [How Workbench works](concepts.md) covers the ideas from the outside.

```text
 CLI, agent hooks, headless updater ─┐
 dashboard writes (server/writes) ───┼─▶ edits.py ─▶ validate, semantic, privacy ─▶ commit, rebase, push
 connector (agent API) ──────────────┘                                                     │
                                                                                     workbench-data
                                                                                           │
 browser ◀── snapshot ◀── progress, graph ◀── sync.py: validate, then swap ◀───────────────┘
```

Every write, wherever it starts, goes through the same edits and checks. Every read comes from a snapshot that passed them.

- **Data:** [Data model](#data-model), [Repository identity](#repository-identity), [Discovery](#discovery)
- **Writing:** [Edits and worktrees](#edits-and-worktrees), [Checks before every commit](#checks-before-every-commit)
- **Reading:** [Dashboard server](#dashboard-server), [The graph](#the-graph)
- **Automation:** [Agent hooks and the headless updater](#agent-hooks-and-the-headless-updater), [Filling cards from repos](#filling-cards-from-repos), [claude.ai connector](#claudeai-connector)
- **Finding a file:** [Module map](#module-map)

## Data model

*`models.py`*

`models.py` is the single source of truth for `schema_version: 1`. The JSON Schemas in `schema/` (projects, learning paths and today's list, and the TypeScript definitions in `web/src/types/`) are generated directly from these Pydantic models (`StrictModel` with `extra="forbid"` and `strict=True`).

### Project Hierarchy (`Project`, `Phase`, `Component`, `Suggestion`)

- **Phased vs. Non-Phased Projects (`uses_phases: bool`):**
  - When `uses_phases: true` (default), top-level divisions live in `phases: list[Phase]`.
  - When `uses_phases: false`, top-level divisions live directly in `topics: list[Phase]` (with `phases: []`), avoiding artificial phase wrappers for simpler projects.
- **Recursive Component Nesting (`Component.components`):**
  - Each `Phase` (or top-level project topic) holds child items (`components`, `topics`, or `subtopics`).
  - Each `Component` can nest further child components in `components: list[Component]` to any depth (`Component.iter_components()`).
- **Child Projects (`parent` & `under`):**
  - A `Project` can set `parent: SlugId` and `under: SlugId` (validated together) to attach itself underneath a specific phase, topic, or component of another project.
- **Suggestions Inbox (`suggestions: list[Suggestion]`):**
  - Holds candidate items (`id`, `name`, `summary`, `under`, `added`) proposed by agents or the headless updater. Accepting a suggestion moves it into the project tree as a `not_started` item; dismissing removes it.
  - The server's sync loop removes suggestions older than 2 full days in one `purge` commit (`purge_expired_suggestions`). `added` has no time, so the day it was added does not count.
- **Graph Integrity (`Project.validate_internal_graph`):**
  - Enforces that every phase, topic, and nested component ID is unique across the entire project, every `depends_on` slug references an existing component in the same project (no self-dependencies), and the dependency graph is acyclic (reporting the exact cycle path `a -> b -> c -> a` via DFS).

## Repository identity

*`identity.py`, `gitops.py`*

Workbench links local Git clones and GitHub repositories to `projects/<id>/project.yaml` without placing tracking files inside the code repositories:

1. **Canonical Root Commit (`get_root_commit`):**
   - Runs `git rev-list --max-parents=0 HEAD`.
   - If a repository has multiple root commits (e.g., after `git merge --allow-unrelated-histories`), it selects the **lexicographically smallest** SHA.
2. **Lookup & Fork Disambiguation (`find_project_for_repo`):**
   - Matches `root_commit` against `project.repos[].root_commit`.
   - If two projects share the same `root_commit` (such as forks of a template repo), it disambiguates using the normalized `owner/repo` slug parsed from `remote.origin.url` (`parse_github_slug`).

## Discovery

*`discovery/`*

Discovery registers unknown repositories into `workbench-data` as `origin: discovered` stubs so they appear on the dashboard with a **New** badge.

1. **Local Scanner (`discovery/local.py`):**
   - Walks configured `scan_roots` up to `max_depth = 4`, stopping recursion as soon as a `.git` directory is encountered and skipping build/dependency directories (`node_modules`, `.venv`, `dist`, `build`, `vendor`, symlinks, hidden folders).
   - Verifies ownership (`is_repo_owned_by_user`): a repo is included only if its `origin` remote belongs to `github_owners` **or** `git log --all --format=%ae` contains an email in `user_emails`.
2. **GitHub API Scanner (`discovery/github.py`, run by the server once a day):**
   - With `WORKBENCH_GITHUB_READ_TOKEN` set, lists `GET /user/repos?affiliation=owner,organization_member` (which includes private repos) and keeps repos owned by one of `WORKBENCH_GITHUB_OWNERS`; without a token, lists `GET /users/<owner>/repos` (public repos only). Follows `Link: rel="next"` pages and skips forks and archived repos.
   - Extracts each repository's initial commit SHA by requesting `GET /repos/<owner>/<repo>/commits?per_page=1` and following the `rel="last"` URL in the HTTP `Link` response header.
   - Handles `HTTP 409` (empty repo) and `HTTP 403`/`429` rate limits cleanly.
3. **Batch Registration (`discovery/register.py`):**
   - Checks out a temporary worktree of `workbench-data`, filters out any candidate whose `root_commit` or `github` slug is already tracked across any project, privacy-scans the description (blanking it if a pattern matches), and commits all newly discovered projects in a single `discover: ...` commit.

## Edits and worktrees

*`edits.py`, `cli/`, `server/writes/`*

Workbench supports two ways to modify metadata from the CLI or web UI:

1. **Single-Step Mutations (`edits.py`, `cli/items.py`, `server/writes/`):**
   - Used by `workbench set`, `workbench add`, and all dashboard UI write endpoints.
   - Functions in `edits.py` (`set_project_item_status`, `set_project_item_fields`, `set_project_item_dependencies`, `add_project_item`, `add_suggestion`, `keep_suggestion`, `dismiss_suggestion`, and the learning-path equivalents) mutate the `ruamel.yaml` `CommentedMap` AST in place, preserving comments and key ordering. Moving and deleting items and setting a project's parent need checks across files, so they live in `server/writes/structure.py` (`move_project_item`, `delete_project_item`, `set_project_parent`).
2. **Multi-Item Worktree Sessions (`workbench begin` → `workbench push`):**
   - `workbench begin` creates an isolated Git worktree under `~/.workbench/work/<id>-<rand>` off `origin/main` and records `.git_wb_baseline.json`.
   - `workbench push` validates the modified worktree, sets `updated` to today's date, upgrades `origin: discovered` to `origin: agent` once structure is added, commits with a standardized message (`commitmsg.py`), rebases onto `origin/main`, and pushes with up to 3 automatic retries on concurrent push races.

## Checks before every commit

*`validate.py`, `semantic.py`, `privacy.py`*

Every write to `workbench-data` must pass three checks before a commit is pushed or accepted by the server:

1. **Structural Validation (`validate.py`):**
   - Enforces the repository path whitelist (`workbench.yaml`, `today.yaml`, `projects/<id>/project.yaml`, `learning/<id>/path.yaml`, `learning/<id>/topics/<id>.md`, and the [bin](data-format.md#the-bin)'s files), Pydantic model constraints, directory-to-ID equality, and the 20 KB Markdown cap.
2. **Semantic Diff Guard (`semantic.py`):**
   - Compares the updated file against `origin/main` across all nested levels:
     - Blocks changing the top-level `id`.
     - Blocks renaming an existing item's `id` while keeping the same `name`.
     - Blocks removing any phase, topic, subtopic, or nested component ID unless `--allow-removals` is explicitly passed (or an explicit UI delete action is invoked).
     - Blocks deleting more than `30%` of total string content without `--allow-removals`.
   - Applies to project and learning files only. `today.yaml` (the Today's Work list) is validated structurally and scanned for privacy, but entries leaving it, or the file being deleted, is never blocked.
3. **Privacy & Secret Scanner (`privacy.py`):**
   - Scans every string value using deterministic regexes and `detect-secrets` for AWS keys (`AKIA...`), GitHub tokens (`ghp_...`, `github_pat_...`), OpenAI/Anthropic keys (`sk-...`), Slack tokens, private keys, JWTs, credentialed URLs, password assignments, local filesystem paths (`/Users/...`, `/home/...`, `C:\...`, `~/...`), private IPv4 addresses, `.local` hostnames, and personal emails.
   - **Never echoes secrets:** Error messages report only the YAML field path and rule name (`Privacy violation in 'phases[0].summary': detected local_path_users`), never the matched secret text.

## Dashboard server

*`server/`*

- **Sync (`sync.py`):** on startup the server loads its cached `snapshot.json`, then every `WORKBENCH_POLL_SECONDS` fetches `origin/main` into its own clone, validates the fetched commit in a staging worktree and, only if it is valid, swaps in a new snapshot (projects, learning paths, topic Markdown, the Today's Work list from `today.yaml`, each entry's last change time from `git log`, and the build so far of each project). An invalid commit keeps the last good snapshot and is reported in `/api/status`. A sync never raises, and one lock serializes all git work on the clone.
- **Local saves (`sync.py`, `combine.py`):** with `WORKBENCH_LOCAL_SAVES` on, saves go to the server's own clone first ([Local saves](#local-saves)).
- **Build so far (`workbench/progress.py`):** for each project, how many of the smallest items have each status, what is being worked on, what waits for an unfinished dependency, what can be started, and the latest content changes from the history of `workbench-data`. It is worked out from the data on every sync, never stored and without AI. The web UI, the connector's `show_card` and `workbench summary` show the same result.
- **Writes (`writes/`):** each dashboard edit opens a worktree, applies the change with `edits.py`, runs the same validation and semantic checks as the CLI, commits an `edit(...)` message, rebases and pushes with retries, then resyncs and returns the new snapshot. `POST /api/today` replaces the list in `today.yaml` through the same transaction without the semantic check; it stores only the chosen roots, which the UI expands.
- **Discovery:** with `WORKBENCH_GITHUB_OWNERS` set, the server runs GitHub discovery once a day.
- **UI (`app.py`):** the built UI is served from `WORKBENCH_WEB_DIST` if set, else the copy inside the installed package (`workbench/web_dist`, added to the wheel by `packaging/hatch_build.py` when `web/dist` is built), else the checkout's `web/dist`. The server runs in the Docker image, with `workbench serve`, or inside the desktop app.
- **Host check (`app.py`):** with `WORKBENCH_ALLOWED_HOSTS` set, requests addressed to any other host name are rejected (`400`). `workbench serve` sets it to `127.0.0.1,localhost` when listening on loopback, which blocks DNS rebinding; the Docker server leaves it unset.

## Local saves

With `WORKBENCH_LOCAL_SAVES=1` (the default in `docker-compose.yml`), the server's own clone has the current data and GitHub is the backup and the meeting point with other computers. Without it, as in the desktop app and `workbench serve`, a save counts once it is pushed.

- **Saving:** the edit is committed in a worktree, checked, and becomes the ref `refs/workbench/<branch>` in the clone. No network is involved. Files that passed validation before and did not change are not read again (`CheckCache` in `validate.py`), so a save costs about as much as the card it changes.
- **Sending:** the background loop wakes after each save and exchanges commits with GitHub. When GitHub cannot be reached it tries again after 15 seconds, then less often, up to every 5 minutes. `/api/status` tells how many saves are waiting, and the page shows it.
- **Restarting:** the server starts from its own copy without waiting for GitHub, so unsent saves survive a restart. They are lost only with the disk.
- **Combining (`combine.py`, `workbench/merge.py`):** when both sides have new commits, cards are merged item by item, by id, into a merge commit. Commits are never rewritten, so an id reported after a save stays valid for `workbench undo`.

| Changed here and on GitHub | Result |
| :--- | :--- |
| Different items, or different fields of one item | Both are kept |
| The same field, of an item or of one link or repo entry | The version here stays; the page offers the other one |
| An item deleted on one side, changed on the other | It is kept, and the page says so |
| A card deleted on one side, changed on the other | It stays in the bin, with the changes in it |
| Together they would not be valid | The card stays as it is here; the page offers the other one as a whole |

These are the clashes in `/api/status`, kept in `clashes.json` in the state folder until they are settled. If the version on GitHub is itself invalid, it is not taken over: saves go on, and are sent once GitHub is fixed.

Turning local saves off again sends what is left at the next start. If that fails, local saves stay on until the start after, so that no save disappears from the page.

## The graph

`graph.py` turns plain card data into a `WorkGraph`: one `Node` per card and item, keyed by `(kind, card, item)`, and links in both directions. [Finding items: the graph](graph.md) explains the search from the outside.

- **Building:** `build_graph(snapshot)` walks `phases`, `topics`, `subtopics` and `components`, then adds `depends_on`, `parent`/`under` and `related_projects`. A link to something that does not exist is left out.
- **Searching:** `search` ranks nodes with BM25. `linked` adds the nodes one link away, open ones first. `find` does both.
- **Keeping it current:** the agent API holds one graph and rebuilds it on the first request after a sync brought new data. `progress.py` and `choices.py` build one for a single project each time.

| Used by | For |
| :--- | :--- |
| `server/agent_api.py` | `find_items`, and the open items named after a save |
| `changes.py`, `server/writes/cards.py` | Refusing lookalike names (`looks_like`) |
| `progress.py` | What is blocked and what is ready |
| `agents/choices.py` | Which items the headless updater's agent sees in full |

It is not stored, because a second copy would have to be kept correct and would change the data format for every install.

## Agent hooks and the headless updater

*`agents/hooks.py`, `agents/updater.py`, `agents/choices.py`*

`workbench hook-check` runs at the end of every coding-agent message (`Stop` in Claude Code, `AfterAgent` in Gemini CLI). It compares the repo with what `~/.workbench/state.json` last saw for it: `HEAD`, and a fingerprint (`compute_fingerprint`: SHA-256 over `git status --porcelain=v1 -z --untracked-files=all` with `--no-optional-locks`, `git diff HEAD`, and untracked file sizes/mtimes).

The command also runs two checks that never block the agent and only add a `systemMessage`: `refresh.refresh_installed` replaces installed skills, Gemini files and the `launchd` job that are out of date (a file is replaced only when its hash is one Workbench wrote, recorded in `~/.workbench/installed.json`; an older version never overwrites a newer one's files), and `updater.failure_notice` reports failing headless updates once a day from `~/.workbench/updater-health.json`.

It lets the agent finish without doing anything when `stop_hook_active` is true, the directory is not a git repo with commits, it runs inside the headless updater's own agent (`WORKBENCH_UPDATER` is set), `update_mode = "off"`, or anything fails (fail open: an error never traps a session). Otherwise `update_mode` in `config.toml` decides:

- **`session` (default):** a new `HEAD` blocks the agent with "run the **workbench-review** skill"; a changed fingerprint blocks it with "run the **workbench-update** skill". A session is never blocked twice for the same state. `workbench set`/`add`/`push` and `workbench hook-check --mark-seen` record the state as seen.
- **`headless`:** when `HEAD` or the fingerprint changed, the hook records both as seen, writes a job file to `~/.workbench/jobs/`, starts `python -m workbench auto-update --job <file>` detached (`updater.launch_update_job`), and returns at once. The session is never blocked, a new commit is recorded like any other change, and full reviews run only when `/workbench-review` is called. If `updater_command`'s program is not installed, the hook behaves as in `session` mode.

The background job (`cli.agents._run_auto_update`, one at a time under `~/.workbench/updater.lock`):

1. Reads the message the hook fired for (`updater.exchange_from_hook`): Gemini sends `prompt`/`prompt_response`; for Claude it reads the last user turn and its reply from the transcript, using the transcript size at hook time so a queued job never picks up a later message. Long texts are cut, keeping both ends.
2. Finds the project (the repo's focus, else the project the repo is registered under) and stops with a log line if there is none.
3. Runs `updater_command` with a prompt (`choices.build_prompt`) holding the rules, every item as one line (id, status, name), the open items and the best keyword matches in full, `git diff --stat`, new files, new commits and the exchange. `privacy.redact_text` first replaces secrets, email addresses, private addresses and local paths in everything that does not come from the card. Finished items stay one line, so the prompt grows with the open work and not with the project's history. The agent has no tools and answers with JSON: changes to items it picks from the list, new items, and suggestions.
4. Applies them itself (`updater.apply_plan`): only `set` (status, notes, summary) and `add` (a new item under an existing one, or a top-level area when `under` is null or the project's own id) on existing ids, no renames or removals, texts clamped to the model limits, duplicates by name skipped, and an entry whose text the privacy scan would refuse skipped on its own instead of failing the whole update. A reply that uses ids that do not exist is sent back once with the list of real ids (`updater.unknown_ids`); after that, an operation that does not fit is skipped and logged. Suggestions go to the project's `suggestions` inbox.
5. Links the commits made since the last message to the items they built, in the item's `refs` (`code_links.py`, at most 10 new commits per message and 20 per item, merges left out). A commit whose subject ends with an item's id in parentheses belongs to that item; for the others the agent picks an item or none. Phases and top-level topics have no `refs`, so their commits are not kept.
6. Pushes one `update(<project>[/<item>]): <summary>` commit through the quick path (validation, deterministic privacy scan, semantic check) and appends a line to `~/.workbench/logs/updater.log`. A failure is counted in `~/.workbench/updater-health.json`, which the next success deletes. A failed job's file stays (`updater.finish_job`), and the next job that succeeds runs the waiting ones (`updater.waiting_jobs`) with a note in the prompt that newer messages may already be recorded, and with only their own commits as repo changes. A job whose process died counts as failed after an hour.

## Filling cards from repos

*`agents/repo_facts.py`, `agents/card_filler.py`, `cli/fill.py`*

`workbench fill`, and the daily scan when `fill_new_cards` is on, give a card its first items. For each card the facts are read with git from the repo in the scan folders, or from a temporary bare clone of its GitHub repo that downloads only the files that are read. Source code is not read, apart from TODO comments in a local repo, and lines with a secret, email address, private address or local path are dropped before anything is sent. `updater_command` answers with JSON, and Workbench adds only what the card does not have.

- The work runs on the machine with the CLI, not on the server, because the AI and its login are there. The server's discovery only registers repos; the next daily scan fills them.
- The scan takes active blank cards only, at most 5 per run. A card whose repo said too little is tried again after a week (`~/.workbench/fill-tried.json`), a failed one the next day.
- A repo shows what exists, not what is planned. In a trial on ten repos most items came out as done, so each filled card gets an inbox reminder to check its statuses.

## claude.ai connector

The connector is a separate process in its own container (`mcp/`), without access to the data repository. It calls the [agent API](http-api.md#agent-api), which the dashboard serves on a Unix socket (`server/agent_socket.py`).

- **Reads** come from the dashboard's snapshot and the graph.
- **Writes** use the dashboard's own write functions, and so the same checks, and are committed as `web(...)`.
- **Card versions** guard against blind writes: `save_changes` names the version that was read and is refused when the card changed since.
- **Deleted items** are restored from the commit that removed them, so nothing extra is stored.

Its tools, setup and layers of protection are in [claude.ai connector](web-connector.md).

## Module map

```text
src/workbench/
├── __init__.py
├── models.py          # Pydantic v2 models (Project, Phase, Component, Suggestion, LearningPath) & JSON Schema export
├── config.py          # Laptop configuration (~/.workbench/config.toml) and the default agent commands
├── gitops.py          # Git plumbing (bare repos, clones, temporary worktrees, rebases, root commit extraction)
├── yamlio.py          # Comment- and key-order-preserving YAML loader/dumper built on ruamel.yaml
├── edits.py           # Pure in-place YAML AST mutations shared by CLI commands and server write endpoints
├── changes.py         # Several edits of one card at once, for the claude.ai connector (built on edits.py)
├── graph.py           # In-memory graph of every card and item, and searching it (never stored)
├── progress.py        # The build so far of a project, worked out from its data and history
├── bin.py             # Moving cards to the bin and back, purging, the discovery ignore list
├── commitmsg.py       # Structured commit message formatter & parser (`<kind>(<scope>): <summary>`)
├── learning_md.py     # Markdown outline parser, merger, and serializer for Learning Paths
├── identity.py        # Canonical root-commit SHA matching & GitHub owner/repo fork disambiguation
├── validate.py        # Path whitelist, Pydantic validation, directory-ID matching, and 20 KB Markdown checks
├── semantic.py        # Semantic diff checks against origin/main (ID immutability, removal guards, >30% deletion cap)
├── privacy.py         # Deterministic secret/PII/path regex scanner + isolated LLM privacy review subprocess
├── cli/               # Typer CLI: one module per command area, merged into `app` by __init__.py
│   ├── __init__.py    # Creates `app` (the `workbench` entry point); module order sets the --help order
│   ├── _common.py     # Data repo clone, worktree helpers, the shared push pipeline (`_push_worktree`) and quick edits
│   ├── projects.py    # show, summary, begin, push, archive-empty, link, validate
│   ├── hierarchy.py   # new, attach, detach
│   ├── items.py       # set, add, focus
│   ├── discover.py    # discover (also fills new cards)
│   ├── fill.py        # fill, and the daily scan's part of it
│   ├── ai.py          # ai: the AI settings, also asked by setup
│   ├── history.py     # history, undo
│   ├── bin.py         # delete, restore, bin, bin empty
│   ├── web.py         # web-skill
│   ├── agents.py      # hook-check, auto-update (the headless updater job)
│   ├── server.py      # serve
│   ├── setup.py       # install, setup
│   ├── learning.py    # `learning` sub-app: import, export
│   └── demo.py        # `demo` sub-app: init
├── agents/            # Coding-agent integration
│   ├── refresh.py     # Keeps installed skills, Gemini files and the launchd job in step with the version
│   ├── hooks.py       # Working-tree fingerprint, Stop/AfterAgent hook decision, per-repo state (~/.workbench/state.json)
│   ├── updater.py     # Headless per-message updater: transcript reading, running the agent, applying its plan
│   ├── choices.py     # What the updater's agent is asked: the items to pick from, the prompt, reading the reply
│   ├── code_links.py  # Links new commits to the items they built (`refs`)
│   ├── repo_facts.py  # What a repo says about itself: README, planning files, file names, commits, TODO comments
│   ├── card_filler.py # Turns those facts into a card with the AI: prompt, reading the reply, adding what is missing
│   ├── install.py     # Installer for ~/.claude skills/hooks, ~/.gemini rules/hooks, and the macOS launchd plist
│   └── assets/        # Shipped in the wheel: claude/ skills, gemini/ rules and commands, chat/ import prompts
├── __main__.py        # `python -m workbench` (how the hook starts the background updater)
├── demo/              # Self-contained temporary demo environment generator for `make demo` and E2E tests
│   ├── environment.py # init_demo_environment: fake code repos, seeded bare workbench-data remote, fake HOME
│   ├── fake_github.py # FakeGitHubServer: fixture-backed GitHub REST stub for discovery
│   └── data/          # Demo content shipped in the wheel: repos.yaml, github_fixtures.yaml, seed/ (the data repo's files)
├── discovery/
│   ├── local.py       # Bounded local filesystem Git scanner & author/remote ownership verifier
│   ├── github.py      # Paginated GitHub REST API scanner & Link-header root-commit extractor
│   └── register.py    # Idempotent batch registration of newly discovered repositories
├── mcp/               # The claude.ai connector (its own process and container)
│   ├── server.py      # The MCP tools
│   ├── client.py      # Calls the agent API over the Unix socket
│   ├── outline.py     # Formats answers as text for the model
│   ├── auth.py        # GitHub sign-in for one account
│   └── config.py      # Its environment variables
└── server/
    ├── app.py         # FastAPI application, background polling/discovery loop, and REST routes
    ├── agent_api.py   # Restricted API for the connector, and its graph
    ├── agent_socket.py # Serves that API on a Unix socket
    ├── http_checks.py # Request checks shared by both APIs
    ├── sync.py        # Staging-worktree validation and atomic last-good snapshot swap
    └── writes/        # Thread-safe server worktree transactions for inline UI edits
        ├── __init__.py     # Public write functions and WriteError, imported by app.py
        ├── _transaction.py # `_run_transaction`: lock, worktree, commit, push retries; `_commit_edit`: one project/learning file with validation and semantic check
        ├── fields.py       # Status and text-field edits
        ├── structure.py    # Add, move, delete, parent link
        ├── suggestions.py  # File, keep or dismiss a suggestion
        ├── changes.py      # Several changes to one card in one commit (connector)
        ├── cards.py        # Create a card (connector)
        ├── bin.py          # Delete to the bin, restore, purge
        └── today.py        # Replace the Today's Work list (today.yaml)
```

The rest of the repository:

```text
web/                   # React + TypeScript UI: src/core (fixed state layer), src/ui (replaceable look), docs/images
desktop/               # macOS menu-bar app (Tauri): runs the frozen `workbench serve` at login (docs/desktop.md)
schema/                # JSON Schemas generated from models.py (the contract between Python and the UI)
packaging/
├── hatch_build.py     # Wheel build hook: ships the built web/dist inside the package as workbench/web_dist
├── pyinstaller/       # Spec that freezes the CLI + server + UI into desktop/build/workbench/ for the app
├── homebrew/          # The Homebrew cask's source
├── mcp/               # The connector's Dockerfile, compose.yml and update.sh
└── docker/            # Dockerfile, GitHub's SSH host keys, and update.sh + systemd timer that move a server to each new release
docker-compose.yml     # Server deployment (stays at the root: it reads .env and secrets/ next to it)
scripts/               # run_demo.py (the `make demo` server), screenshots.py (README screenshots), version.py (versions + changelog)
docs/                  # The documentation; README.md there is its index
.github/workflows/     # ci.yml: lint, generated files, UI build, wheel smoke test on three OSes, Docker build;
                       # release.yml: on a v* tag, the .dmg, wheel + sdist, GHCR image and the GitHub Release
CHANGELOG.md           # Release notes, one section per version (docs/releasing.md)
```
