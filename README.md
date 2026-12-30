# Workbench

**A calm, Git-backed map of everything being built and learned.**

Workbench keeps software projects, hardware projects and learning paths in one place, so a build can rest for weeks and be picked up again without digging through old notes or terminal history. Coding agents keep it up to date while the work happens.

![Workbench Home screen showing projects and learning paths](web/docs/images/default-home.png)

## Why

Most trackers are lists of tickets with deadlines, and they punish switching between projects. Notes and `TODO.md` files go stale, because updating them is a chore. Workbench does it differently:

- **A map, not a ticket queue.** Each project shows its parts and what depends on what. There are no deadlines, streaks or overdue badges.
- **It updates itself.** Hooks for Claude Code and Gemini CLI record what each message changed.
- **Plain text in Git.** The data is YAML in a private repository. Every change is a commit that can be read and undone, and is checked for secrets and personal information first.

## Try it

This needs [uv](https://docs.astral.sh/uv/) with Python 3.12+, Node.js 20+ and Git.

```bash
git clone https://github.com/user7217/workbench.git && cd workbench
uv sync
(cd web && npm install)
make demo
```

Open **http://127.0.0.1:8420**. The demo uses invented projects in a temporary folder and never touches `~/.workbench`, `~/.claude` or `~/.gemini`. Things to try: press `/` to filter, open a project, click a status mark to change it.

## Install it

1. **Create a private `workbench-data` repository** on GitHub.
2. **Connect the laptop:**
   ```bash
   uv tool install workbench-dashboard
   workbench setup
   workbench discover --local
   ```
3. **Run the dashboard** in one of these ways:

| | Get it | Reached from |
| :--- | :--- | :--- |
| **Mac app** (Apple silicon) | `brew install --cask user7217/workbench/workbench-dashboard` | That Mac |
| **Server** | Docker image `ghcr.io/user7217/workbench` | Every device on the tailnet |
| **Without Docker** | `workbench serve` | That machine |

[Setup](docs/setup.md) has every step, including the data repository's first commit. [Releases](https://github.com/user7217/workbench/releases) has the downloads.

## What it does

**See a project as a map.** Phases, parts and their dependencies side by side, with the details of the selected part below. The build so far shows what is done, blocked and ready to start.

![Project workspace with its map and details](web/docs/images/default-project-map.png)

**Change anything in place.** Click a status to change it or the pencil (✎) to edit a text; add, move and delete parts. It works on a phone too.

![Editing a text in the dashboard](web/docs/images/default-inline-editing.png)

**Let agents keep it current.** After each message, the coding agent or a background AI updates the card, and commits are linked to the parts they built. `workbench fill` fills a blank card from its repository. → [Coding agents and background AI](docs/agents.md)

**Use it from claude.ai.** A chat can find the parts a conversation is about, by words and by the links between them, and record what was decided. → [claude.ai connector](docs/web-connector.md), [Finding items: the graph](docs/graph.md)

**Pick the work for today.** One step to do now and one next step for each chosen project. → [Today's Work](docs/today.md)

**Learn the same way.** Import a study outline from Markdown and track it like a project. → [Study a learning path](docs/using.md#study-a-learning-path)

## Everyday commands

```bash
workbench summary                                      # where this project stands
workbench show --brief                                 # every part, one line each
workbench set rover encoders --status done             # update a part
workbench add rover --under drive --name "Odometry"    # add a part
workbench history rover                                # recent changes
workbench undo <sha>                                   # take one back
```

[Everyday use](docs/using.md) goes through them by task, and [Commands](docs/cli.md) lists them all.

## How it works

```text
 terminal, coding agents ──┐
 dashboard in a browser ───┼──▶ check ──▶ commit ──▶ workbench-data ──▶ dashboard
 chats on claude.ai ───────┘                          (private, on GitHub)
```

This repository holds the program; `workbench-data` holds only the data. Source code never goes into it. [How Workbench works](docs/concepts.md) explains the ideas in a few minutes.

## Documentation

| To | Read |
| :--- | :--- |
| Understand it | [How Workbench works](docs/concepts.md) |
| Install it | [Setup](docs/setup.md), [Desktop app](docs/desktop.md) |
| Use it | [Everyday use](docs/using.md), [Agents and AI](docs/agents.md), [Today's Work](docs/today.md), [claude.ai connector](docs/web-connector.md), [The graph](docs/graph.md) |
| Look something up | [Commands](docs/cli.md), [Configuration](docs/configuration.md), [Data format](docs/data-format.md), [HTTP API](docs/http-api.md) |
| Change it | [Contributing](CONTRIBUTING.md), [Architecture](docs/architecture.md), [Build a custom look](web/README.md), [Releasing](docs/releasing.md) |
| Check its safety | [Security](SECURITY.md) |
| See what is new | [Changelog](CHANGELOG.md) |

## License

[MIT](LICENSE)
