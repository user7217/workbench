# How Workbench Works

Workbench is a map of everything being built and learned. This page explains the few ideas the other pages build on.

## Cards and items

A **card** is a project or a learning path. A card holds **items**, and items can hold more items, to any depth:

```text
Rover                         project (card)
├── Drive base                phase
│   ├── Wheel encoders        component
│   └── Motor driver          component
└── Navigation                phase
    └── Odometry              component, needs Wheel encoders
```

| Word | Meaning |
| :--- | :--- |
| **Phase** | A top-level stage of a project, worked through in order |
| **Topic** | A top-level part of a learning path, or of a project that does not use phases |
| **Component**, **subtopic** | Anything nested below: components in projects, subtopics in learning paths |
| **Dependency** | "This needs that first" (`depends_on`), between two items of the same card |
| **Child project** | A project of its own that sits under an item of another project |
| **Inbox** | Suggested items of a project that nobody has agreed to yet. **Keep** adds one to the project; **Dismiss** drops it. Left alone, a suggestion is removed after 2 days |

## Statuses

- **Items** are `not_started`, `in_progress`, `done` or `parked` (on hold). Learning items have no `parked`.
- **Cards** are `planned`, `active`, `paused`, `done` or `archived`.

A parent item follows its parts: it becomes `done` with its last part and reopens when a part does ([exact rule](data-format.md#status-roll-up)). A card's own status only changes by hand.

## Two repositories

| Repository | Holds |
| :--- | :--- |
| `workbench` | The program: command line tool, server and web UI |
| `workbench-data` (private) | The data: one YAML file per card, plus notes, today's list and the bin |

The data is plain text in Git, so every change is a commit that can be read, searched and undone. Keeping it apart from the program means that an automated update can never change code. Source code never goes into `workbench-data`.

## How a change travels

```text
 terminal, coding agents ──┐
 dashboard in a browser ───┼──▶ check ──▶ commit ──▶ workbench-data ──▶ dashboard
 chats on claude.ai ───────┘                          (on GitHub)
```

1. A change comes from the [command line](cli.md), a [coding agent](agents.md), the dashboard or a [claude.ai chat](web-connector.md).
2. It is checked: the format must be valid, nothing may disappear by accident, and no secret, email address or local path may be in the text.
3. It is committed to `workbench-data` with a message that says where it came from, such as `update(rover/encoders): status done`.
4. The dashboard shows its own edits and chat edits at once. Changes pushed from elsewhere appear at its next sync, every 10 minutes by default, or when sync is pressed.

If a bad commit does reach `workbench-data`, the dashboard keeps showing the last good version and says what is wrong.

## How a repository finds its card

A Git repository is recognised by its first commit, so moving or renaming the folder does not break the link, and nothing is added to the repository itself. Two forks with the same first commit are told apart by their GitHub name. One project can have several repositories (`workbench link`).

## The graph

The YAML files are lists, but questions are often about connections: what does this need, what waits for it, where does this conversation belong? Workbench answers them by turning the cards into a **graph** in memory: every card and item is a point, and "part of", "needs" and "supports" are the lines between them. It is rebuilt from the YAML whenever needed and never saved, so it cannot disagree with the data. [Finding items: the graph](graph.md) shows how it is used.

Next: [Setup](setup.md).
