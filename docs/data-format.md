# Data Format

Everything Workbench knows is in the private `workbench-data` repository, as YAML and Markdown:

```text
workbench-data/
├── workbench.yaml                    marks the repository (schema_version: 1)
├── today.yaml                        today's list (optional)
├── projects/<id>/project.yaml        one project
├── learning/<id>/path.yaml           one learning path
├── learning/<id>/topics/<item>.md    longer notes of one topic or subtopic (optional)
└── bin/                              deleted cards, until their purge date
```

No other file is allowed, and unknown keys are rejected. The formats are defined in [`models.py`](../src/workbench/models.py) and exported as JSON Schemas to [`schema/`](../schema/). An older Workbench version rejects a file it does not know, so update every install (server, desktop app, command line, connector) before using a new feature.

- [Projects](#projects) and [learning paths](#learning-paths)
- [Field limits](#field-limits) and [status roll-up](#status-roll-up)
- [Today's list](#todays-list)
- [The bin](#the-bin)
- [Commit messages](#commit-messages)

## Projects

A project lists its parts under `phases` (`uses_phases: true`), for work with stages in order:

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

or under `topics` (`uses_phases: false`), when there are no stages:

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

A child project names the project and the item it sits under. Both keys are needed:

```yaml
parent: robot-arm
under: wrist-differential
```

## Learning paths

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

Topics are listed in study order. The dashboard numbers them (1, 2, 3, ...) in the navigation tree, the contents list (`TOPIC 01`), the topic strip in the header and the map, the way a phased project numbers its phases; unlike `uses_phases` for projects, there is no switch, since a learning path is always worked through in order. To change the order, use the ↑ / ↓ buttons under each topic in the Contents panel, edit the file, or re-import the path with its topics in the new order: `workbench learning import` follows the order of the imported file and keeps any topic the file leaves out, after the others.

Optional Markdown notes for any topic or subtopic live at `learning/<path-id>/topics/<topic-or-subtopic-id>.md` (maximum 20 KB per file).

## Field limits

| Field | Type / Pattern | Constraint |
| :--- | :--- | :--- |
| `id`, `parent`, `under`, `depends_on[]` | `SlugId` | `^[a-z0-9]+(-[a-z0-9]+)*$`, 1–48 chars |
| `name` | `ShortName` | 1–80 chars |
| `description` | `DescriptionStr` | Max 500 chars |
| `summary`, `items[]` | `SummaryStr` | Max 300 chars |
| `notes` | `NotesStr` | Max 1,000 chars |
| `links[].label` | `LabelStr` | 1–40 chars |
| `links[].url` | `HttpsUrl` | Must start with `https://`, max 500 chars |
| `repos[].root_commit`, `refs[]` | `CommitSha` | `^[0-9a-f]{7,64}$`. `refs` are the commits that built a component; background updates add them ([how](agents.md#commits-are-linked-to-items)) |
| `updated`, `suggestions[].added` | `DateStr` | `YYYY-MM-DD` |

Every id is unique within its card. `depends_on` names items of the same card and may not form a circle.

## Status roll-up

An item with parts (a phase or topic with components, a component with nested components, a learning topic with subtopics, a subtopic with nested subtopics) follows its parts:

- When its last open part becomes `done`, the item becomes `done`.
- When a part of a `done` item is reopened, or an unfinished part is added under it, the item goes back to `in_progress`.
- Only `done` counts as finished: a `parked` part keeps its parent open.
- Otherwise the parent's status is left as it is (a `not_started` phase does not start because one part did).

The rule runs on every status change made through the dashboard, `workbench set` and `workbench add`, the headless agent updater, and on moving or deleting a part in the dashboard. It walks up from the item that changed, so a whole chain can follow at once (the last subtask finishes its component, which finishes its phase), and the commit subject names what followed: `edit(rover/encoders): status done; drive done, build done`.

Only the ancestors of the item that changed are touched: a parent whose status was set by hand elsewhere in the file is not changed by an unrelated edit, and an item's own status, as set, is never overridden. Child projects attached under an item live in their own files and do not count; the project's or learning path's own `status` is never changed. A full review (`workbench push`) and a learning import write statuses directly; the agent instructions ask a reviewing agent to keep parents consistent with this rule.

The rule lives in `src/workbench/edits.py` (`roll_up_project`, `roll_up_learning`).

## Today's list

`today.yaml` is optional; without it the list is empty. It stores only the roots chosen for the day. The dashboard expands each root into its children and prerequisites and works out the order; none of that is stored.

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
- The dashboard writes the file through `POST /api/today` ([HTTP API](http-api.md#todays-work)); its commits are `edit(today): add <entry>`, `edit(today): remove <entry>`, `edit(today): set <n> entries for <day>` or `edit(today): clear`, where `<entry>` is `<project>[/<item>]` or `learning/<path>[/<item>]`. The switch is written through `POST /api/today/enabled` (`edit(today): turn on` / `edit(today): turn off`). There is no CLI command for either.
- A Workbench version from before this file existed rejects it as a disallowed path, so every install (server, desktop app, CLI) must be updated before the list is used.
- `enabled: false` turns Today's Work off for every device and server reading the repository: the dashboard hides the Today tab and the sun and **Today** buttons, and `POST /api/today` is refused. The file is still validated and the day and entries are kept ([today.md](today.md#5-turning-it-off)).

## The bin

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

## Commit messages

Every write to `workbench-data` is a commit named `<kind>(<scope>): <summary>`. The scope is a project (`rover`), an item (`rover/encoders`), a learning path (`learning/<id>`, `learning/<id>/<item>`) or `today`. The format is enforced by [`commitmsg.py`](../src/workbench/commitmsg.py), and `workbench history --kind` filters by kind.

| Kind | Written by | Example |
| :--- | :--- | :--- |
| `create` | `workbench new` | `create(robot-arm): new project Robot Arm` |
| `update` | `workbench set` and `add`, background updates | `update(robot-arm/gripper): status in_progress, notes` |
| `review` | `workbench push` | `review(robot-arm): gripper working, wrist calibration left to do` |
| `edit` | The dashboard | `edit(robot-arm/wrist): name, summary` |
| `web` | The claude.ai connector | `web(robot-arm/wrist): status done` |
| `import` | `workbench learning import` | `import(learning/control-theory): merge into existing learning path` |
| `attach`, `detach` | `workbench attach`, `detach` | `attach(gripper-firmware): under robot-arm/gripper` |
| `link` | `workbench link` | `link(robot-arm): add repo robot-arm-firmware` |
| `archive` | `workbench archive-empty` | `archive: 3 empty discovered project(s)` |
| `discover` | Repository discovery | `discover: register 2 repo(s) via local discovery: new-tool, scratch` |
| `delete` | `workbench delete`, the dashboard | `delete(robot-arm): move to bin` |
| `restore` | `workbench restore`, the dashboard | `restore(robot-arm): from bin` |
| `purge` | `workbench bin empty`, the dashboard, and expired bin entries | `purge(robot-arm): delete permanently` |
| `undo` | `workbench undo` | `undo(robot-arm/gripper): revert 1a2b3c4d` |
