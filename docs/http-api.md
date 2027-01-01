# HTTP API

The server has two APIs: the dashboard's own, and a [restricted one](#agent-api) for the claude.ai connector.

## Dashboard API

Every `POST` endpoint requires `Content-Type: application/json` and the custom header `X-Workbench: 1` (CSRF protection); requests without them get `415` or `403`. Bodies are JSON objects, and unknown keys are rejected with `400`. Every write except `/api/sync`, and `/api/clashes/{id}` with `here`, validates the change, commits it to `workbench-data` (an `edit(...)` commit; the bin writes commit `delete(...)`, `restore(...)` and `purge(...)`), pushes it (with [local saves](architecture.md#local-saves), afterwards in the background), and answers `{"ok": true, "snapshot": ..., "status": ...}` with the fresh snapshot. Errors use `400` (bad input), `404` (unknown project or item), `409` (push conflict after retries, or the target is gone) or `422` (the change would fail validation).

### Reading and syncing

| Method & route | Body | What it does |
| :--- | :--- | :--- |
| `GET /api/snapshot` | — | Return the current validated snapshot (`projects`, `learning`, `topic_markdowns`, `today` with the Today's Work list, `updated_at` with each project's and path's last change time from git, `progress` with the build so far of each project by id, `commit`, `synced_at`). `today` is always present: `{"enabled": true\|false, "day": "YYYY-MM-DD"\|null, "entries": [{"kind", "id", "item"?, "added"}]}`, and `{"enabled": true, "day": null, "entries": []}` when the repository has no `today.yaml` ([Today's list](data-format.md#todays-list)). The entries are sent even when `enabled` is `false`. `bin` lists the bin's entries, newest first: `[{"kind": "project"\|"learning", "entry": "<id>--<stamp>", "id", "name", "deleted_at", "purge_at", "days_left", "detached": [...]}]` (`days_left` is worked out on every request, rounded up, never below 0; [the bin](data-format.md#the-bin)). The deleted projects and paths are never in `projects` or `learning`. |
| `GET /api/status` | — | Return sync health (`last_good_commit`, `last_checked_at`, `last_error`) and `updater_error` (`failures`, `since`, `message`) while headless updates on the same machine are failing, else `null`. Always `null` in Docker. `backup` (`pending`, `since`, `error`) tells how many saves GitHub does not have yet, and is `null` without local saves. `clashes` lists edits made in two places that could not both be kept: `[{"id", "kind": "value"\|"kept", "path", "item", "field", "here", "there", "card_name", "item_name", "at"}]`. |
| `POST /api/sync` | `{}` | Trigger an immediate `git fetch` + validation sync against `origin/main`. With local saves it also sends what GitHub does not have yet. The CLI calls it after each push when `server_url` is set. |
| `POST /api/clashes/{id}` | `{"use": "here"\|"there"}` | Settle a clash: `here` keeps the version in the data, `there` saves the other one as an `edit(...)` commit. `404` when it was settled already, `409` when the item is gone, `400` for `there` on a clash of kind `kept`. |

### Projects

| Method & route | Body | What it does |
| :--- | :--- | :--- |
| `POST /api/projects/{id}/status` | `{"status": "..."}` | Update a project's top-level status (`planned`, `active`, `paused`, `done`, `archived`). |
| `POST /api/projects/{id}/fields` | `{"name"?, "description"?}` | Update a project's name and/or description. |
| `POST /api/projects/{id}/parent` | `{"parent": "<id>\|null", "under": "<id>\|null"}` | Attach or detach a child project under a parent project's item. |
| `POST /api/projects/{id}/items` | `{"name": "...", "parent_id"?: "<id>"\|null, "id"?, "status"?, "summary"?, "position"?: <int>}` | Add a phase/topic (`parent_id` null or left out) or a component under a phase/component. The id defaults to a unique slug of the name; `position` is the index among siblings (default: last). Returns `item_id`. |
| `POST /api/projects/{id}/items/{item_id}/status` | `{"status": "..."}` | Update a phase, topic, or component status (`not_started`, `in_progress`, `done`, `parked`). |
| `POST /api/projects/{id}/items/{item_id}/fields` | `{"name"?, "summary"?, "description"?, "notes"?, "items"?}` | Edit an item's text fields or bullet list in place. |
| `POST /api/projects/{id}/items/{item_id}/move` | `{"position": <int>, "parent_id"?: "<id>"}` | Move an item to index `position` among its siblings. With `parent_id`, a component moves under another phase or component (not under itself or its own descendants); phases can only be reordered. |
| `POST /api/projects/{id}/items/{item_id}/delete` | `{"confirm": true}` | Delete a phase, topic, or component and everything under it. Refused while another component still lists a removed id in `depends_on`, or a child project sits under a removed item. |
| `POST /api/projects/{id}/suggestions/{sug_id}/keep` | `{}` | Move a suggestion from the inbox into the tree as a `not_started` item under its `under` (a new phase/topic when it has none). `422` if that item no longer exists. Returns `item_id`. |
| `POST /api/projects/{id}/suggestions/{sug_id}/dismiss` | `{}` | Dismiss and remove a suggestion from the inbox. |

### Learning paths

| Method & route | Body | What it does |
| :--- | :--- | :--- |
| `POST /api/learning/{id}/status` | `{"status": "..."}` | Update a learning path's top-level status. |
| `POST /api/learning/{id}/fields` | `{"name"?, "description"?}` | Update a learning path's name and/or description. |
| `POST /api/learning/{id}/items` | same as for a project | Add a topic (`parent_id` null or left out) or a subtopic under a topic or subtopic. Returns `item_id`. |
| `POST /api/learning/{id}/items/{item_id}/status` | `{"status": "..."}` | Update a learning topic or subtopic status (`not_started`, `in_progress`, `done`). |
| `POST /api/learning/{id}/items/{item_id}/fields` | `{"name"?, "summary"?, "description"?, "notes"?}` | Update a learning topic or subtopic's text fields. |
| `POST /api/learning/{id}/items/{item_id}/move` | `{"position": <int>}` | Reorder a topic among the path's topics (the study order), or a subtopic among its topic's subtopics. Commits `edit(learning/<id>/<item>): move to position <n>`. |

### Deleting and the bin

| Method & route | Body | What it does |
| :--- | :--- | :--- |
| `POST /api/projects/{id}/delete` | `{"confirm": true}` | Move the project to the bin ([the bin](data-format.md#the-bin)): its child projects are detached, learning paths' `related_projects` and Today entries naming it are removed, and its repos go on the discovery ignore list, in one commit `delete(<id>): move to bin[; detached a, b]`. Answers `{"ok": true, "entry": "<id>--<stamp>", "purge_at": "...", "detached": [...], "snapshot", "status"}`. `400` without `confirm: true`, `404` for an unknown project. |
| `POST /api/learning/{id}/delete` | `{"confirm": true}` | Move the learning path to the bin (Today entries naming it are removed); same answer as for a project, commit `delete(learning/<id>): move to bin`. |
| `POST /api/bin/{kind}/{entry}/restore` | `{}` | Move a bin entry (`kind` is `project` or `learning`, `entry` its folder name) back. A restored child project keeps `parent`/`under` only if that parent and item still exist. Answers `{"ok": true, "kind", "id", "snapshot", "status"}`; `404` for an unknown entry or kind, `409` when an active project or learning path has the id. Commit `restore(<id>): from bin`. |
| `POST /api/bin/{kind}/{entry}/purge` | `{"confirm": true}` | Permanently delete a bin entry now (it stays in git history). Answers `{"ok": true, "snapshot", "status"}`; `400` without `confirm: true`, `404` for an unknown entry. Commit `purge(<id>): delete permanently`. |

### Today's Work

| Method & route | Body | What it does |
| :--- | :--- | :--- |
| `POST /api/today` | `{"day": "YYYY-MM-DD", "entries": [{"kind": "project"\|"learning", "id": "<id>", "item"?: "<id>"\|null}]}` | Replace the Today's Work list in `today.yaml` (created when missing) with `entries`, in the order given. Both keys are required; `added` is not accepted. An entry already in the list keeps its `added` date and a new one gets `day`. An empty list keeps the file with `entries: []`. Entries are not looked up, so one may name a project or item that does not exist. `400` for a bad date, kind or id, a duplicate entry, or more than 60 entries. Removing entries is never refused by the semantic diff guard. While Today's Work is turned off (`enabled: false` in `today.yaml` as it is on the remote) the answer is `403` with `{"detail": "Today's Work is turned off"}` and nothing is changed. |
| `POST /api/today/enabled` | `{"enabled": true\|false}` | Turn Today's Work on or off: sets `enabled` in `today.yaml` (created when missing) and keeps `day` and `entries`. Always allowed. Commits `edit(today): turn on` or `edit(today): turn off`; setting the value already stored commits nothing. `400` when `enabled` is missing or not a boolean. |

## Agent API

Served only on the Unix socket named by `WORKBENCH_AGENT_SOCKET` (off by default), for the [claude.ai connector](web-connector.md). Every request needs `X-Workbench: 1`, and every `POST` also `Content-Type: application/json`. A write answers `{"ok": true, "commit": <sha or null>, ...}` and is committed as `web(...)`. Errors use the same codes as above. A **card** is a project or a learning path. Any other route is `404`: there is no rename, move, purge or Today's Work here.

| Method & route | Body | What it does |
| :--- | :--- | :--- |
| `GET /agent/v1/index` | — | Every card (id, name, status, parent, last change) and what is in the bin |
| `GET /agent/v1/cards/{id}` | — | One card in full, with its `version` and, for a project, `progress` (the build so far) |
| `POST /agent/v1/find` | `{"text", "card_id"?}` | Search [the graph](graph.md). Answers `cards` (with versions), up to 5 `matches` with their notes, and up to 12 `linked` items, each with its `relation` to a match (`of`). Only the first 2,000 characters of `text` are used |
| `POST /agent/v1/cards/{id}/changes` | `{"version", "changes": [...]}` | Up to 40 changes and new items in one commit. `409` when the card changed after `version`, or when a new item looks like an existing one. Answers the new `version`, `applied`, `parents` whose status followed, and `still_open` items to check |
| `POST /agent/v1/projects/{id}/suggestions` | `{"name", "summary"?, "under"?}` | File a suggestion in the project's inbox |
| `POST /agent/v1/cards` | `{"kind", "name", "description"?, "parent"?, "under"?, "different_from"?}` | Create an empty project or learning path |
| `POST /agent/v1/cards/{id}/delete` | `{"name"}` | Move a card to the bin; `name` must match |
| `POST /agent/v1/cards/{id}/restore` | `{}` | Bring a card back from the bin |
| `POST /agent/v1/cards/{id}/items/{item}/delete` | `{"name"}` | Delete an item and everything in it; `name` must match |
| `POST /agent/v1/cards/{id}/items/{item}/restore` | `{}` | Bring a deleted item back from git history |
