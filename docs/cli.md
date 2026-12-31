# Commands

Every command runs on the laptop, except `workbench serve`, which runs the dashboard. `workbench <command> --help` prints the same options. [Everyday use](using.md) shows the common ones in context.

| Task | Commands |
| :--- | :--- |
| [Look](#look) | `show`, `summary`, `history` |
| [Change items](#change-items) | `set`, `add`, `begin`, `push`, `validate`, `undo` |
| [Create and connect cards](#create-and-connect-cards) | `new`, `attach`, `detach`, `link`, `learning import`, `learning export` |
| [Find and fill repositories](#find-and-fill-repositories) | `discover`, `fill`, `archive-empty` |
| [Delete and restore](#delete-and-restore) | `delete`, `restore`, `bin`, `bin empty` |
| [Agents and AI](#agents-and-ai) | `ai`, `focus`, `hook-check`, `auto-update`, `web-skill` |
| [Install and run](#install-and-run) | `setup`, `install`, `serve`, `demo init` |

Below, `<card>` is the id of a project or a learning path, and `<item>` the id of anything inside it, at any depth. `workbench --version` prints the version.

## Look

| Command | What it does |
| :--- | :--- |
| `workbench show` | Print a card's YAML. Without `--id`, the project of the current repository.<br>`--id <card>`<br>`--item <item>`: only this item and what is in it<br>`--brief`: one line per item (id, status, name) |
| `workbench summary` | The build so far of a project: counts by status, what is being worked on, blocked, ready to start and recently changed.<br>`--id <project>` |
| `workbench history [<card>]` | Recent commits in `workbench-data`.<br>`-n`, `--limit <n>`: how many (default 20)<br>`--kind <kind>[,<kind>]`: only these [commit kinds](data-format.md#commit-messages)<br>`--project <scope>`: only commits of this project, or `learning/<id>` |

## Change items

| Command | What it does |
| :--- | :--- |
| `workbench set <card> <item>` | Change one item. A text option replaces the field; an empty value clears it.<br>`--status <status>`: `not_started`, `in_progress`, `done` or `parked` (not for learning paths)<br>`--name`, `--summary`, `--notes`<br>`--depends-on <item>[,<item>]`: not for phases and top-level topics |
| `workbench add <card>` | Add an item and print its id.<br>`--name <name>` (required)<br>`--under <item>`: where it goes; without it, a new phase or topic<br>`--id <id>`: made from the name by default<br>`--status`, `--summary`, `--notes`, `--depends-on`: as for `set` |
| `workbench begin` | Open a private copy of a card and print the path of the file to edit. Without options, the project of the current repository.<br>`--id <project>`<br>`--learning <path>` |
| `workbench push <path>` | Check, commit and push such a copy.<br>`-m`, `--message <text>` (required)<br>`--allow-removals`: allow dropping items, or more than 30% of the text |
| `workbench validate [<path>]` | Check a metadata file or a whole data folder without pushing (default: the local clone) |
| `workbench undo <sha>` | Revert one commit in `workbench-data` and push the revert. Checked like any other change, so it is refused when it would leave broken data |

## Create and connect cards

| Command | What it does |
| :--- | :--- |
| `workbench new "<Name>"` | Create a project.<br>`--learning`: create a learning path instead<br>`--parent <project>` with `--under <item>`: make it a child project<br>`--status`: `planned`, `active`, `paused`, `done` or `archived` |
| `workbench attach` | Put an existing project under an item of another one. All three are required.<br>`--id <child>`, `--parent <project>`, `--under <item>` |
| `workbench detach` | Make a child project stand on its own again.<br>`--id <child>` (required) |
| `workbench link` | Add the current repository to an existing project, for a project with several repositories. An empty card that discovery made for it is removed.<br>`--id <project>` (required) |
| `workbench learning import <file>` | Create a learning path from a Markdown outline (`#` name, `##` topic, `###` and deeper: subtopics) or YAML. Importing again merges: statuses never move back and nothing is removed |
| `workbench learning export <path>` | Print a learning path as such an outline |

## Find and fill repositories

| Command | What it does |
| :--- | :--- |
| `workbench discover` | Register repositories that have no card yet.<br>`--local`: scan the folders in `scan_roots`. The server scans GitHub by itself |
| `workbench fill [<project>...]` | [Fill cards](agents.md#fill-blank-cards) from their repositories with the chosen AI. Without ids, lists the blank ones to choose from.<br>`--dry-run`: only show the result<br>`--archived`: list archived blank cards too<br>`-y`, `--yes`: add every new area to a card that has items, without asking |
| `workbench archive-empty` | Archive active discovered projects that have no items.<br>`--dry-run`: only list them<br>`--keep <project>`: leave this one (repeatable) |

## Delete and restore

| Command | What it does |
| :--- | :--- |
| `workbench delete <card>` | Move a card to [the bin](data-format.md#the-bin). An id that is both a project and a learning path is refused.<br>`-y`, `--yes`: do not ask |
| `workbench restore <card>` | Bring it back. Takes an id (its newest entry) or an entry name `<id>--<stamp>`. Refused while an active card has the id |
| `workbench bin` | List the bin with the days left |
| `workbench bin empty` | Permanently delete the entries past their date.<br>`--all`: every entry<br>`-y`, `--yes`: do not ask |

## Agents and AI

| Command | What it does |
| :--- | :--- |
| `workbench ai` | [Choose the AI](agents.md#choose-the-ai) for background work and what it may do |
| `workbench focus` | Show the item this repository is working on, a hint for the agents.<br>`--set <card>[/<item>]`<br>`--clear` |
| `workbench hook-check` | What the agent hooks run. Also refreshes installed skills and reports failing updates.<br>`--mark-seen`: record that the current changes need no update |
| `workbench auto-update` | What `headless` mode runs in the background. By hand, inside the project's repository:<br>`--transcript <file.jsonl>`: read the last message from this session<br>`--dry-run`: print the prompt and the plan, change nothing<br>`--job <file>`: used by the hook |
| `workbench web-skill` | Write the [claude.ai skill](web-connector.md#upload-the-skill) as a zip to upload.<br>`--out <file>`: default `workbench-web.zip` |

## Install and run

| Command | What it does |
| :--- | :--- |
| `workbench setup` | The [setup wizard](setup.md#run-the-wizard): writes the configuration, clones the data and installs the agent hooks.<br>`--home <dir>` |
| `workbench install` | Install or replace the agent files without the questions.<br>`--home <dir>` (required)<br>`--claude`, `--gemini`: skills and hooks for each agent<br>`--launchd`: the daily scan on macOS |
| `workbench serve` | Run the dashboard without Docker.<br>`--host <address>`: default `127.0.0.1`<br>`--port <port>`: default `8420`<br>`--exit-with-parent`: stop with the program that started it (used by the desktop app) |
| `workbench demo init <dir>` | Create a throwaway demo in a folder, with invented data (used by `make demo` and the tests) |
