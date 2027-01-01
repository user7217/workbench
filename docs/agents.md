# Coding Agents and Background AI

Cards go stale when updating them is a chore. Workbench hooks into Claude Code and Gemini CLI so that they are updated while the work happens. `workbench setup` installs the hooks; everything on this page can be changed later.

## Choose how updates happen

After each agent message that changed files or made a commit, `update_mode` in `~/.workbench/config.toml` decides what follows:

| Mode | What happens | Choose it when |
| :--- | :--- | :--- |
| `session` (default) | The coding agent updates the card itself before it stops, and does a full review after a commit | The update should be visible in the session |
| `headless` | A separate AI updates the card in the background. The session is never interrupted | Sessions should stay short and cheap |
| `off` | Nothing | Cards are kept by hand |

A message that only talked, without changing a file, never triggers anything.

`workbench ai` asks which AI to use and switches between `session` and `headless`. To use `off`, set it in the file.

## Choose the AI

```bash
workbench ai
```

It asks four things: which AI does background work, whether it records coding messages, whether it fills new cards, and which repositories it must never see.

| Choice | Meaning |
| :--- | :--- |
| `claude` | Claude Haiku through Claude Code, with the existing login and with all tools disabled |
| `command` | Any program that reads a prompt on stdin and prints JSON. Only Claude Code has been tested |
| `none` | No background AI |

## Full reviews

Per-message updates are small on purpose. At a milestone, run `/workbench-review` in the coding agent: it compares the whole card with what was built and corrects it. In `headless` mode this is the only way a review happens.

## Background updates in detail

1. The hook starts a background job and returns at once.
2. The job finds the card of the repository. `workbench focus --set <project>/<item>` can point it at one item.
3. The AI sees every item as one line, and in full only the open ones and [the best matches](graph.md#background-updates) for the message.
4. It answers with new statuses, notes, items and suggestions. It cannot rename or remove anything.
5. Workbench checks the answer and saves it as one `update(...)` commit.

Ideas that nobody agreed to land in the project's inbox instead of the project.

### Commits are linked to items

A commit whose subject ends with an item's id belongs to that item:

```text
fix(app): retry lost packets (radio-link)
```

For other commits the background AI picks the item. The dashboard lists an item's commits and links them to GitHub when the project has exactly one repository. Phases and top-level topics cannot hold commits.

### See what it did

```bash
workbench history --kind update                                   # what was recorded
workbench auto-update --transcript <session.jsonl> --dry-run      # what it would record
```

Run the second one inside the project's repository. The log is `~/.workbench/logs/updater.log`.

### When updates fail

The usual cause is an expired login of the AI's program. The coding agent then shows a message once a day, and a dashboard on the same machine shows a banner until an update succeeds. Log in again; the log has the exact reason.

A failed update is kept in `~/.workbench/jobs/` and tried again after the next one that works, with a note to the AI not to move items back. The log marks these with `[late]`. An update is given up (`[given up]`) after 3 more failures or when it fails again after 7 days; run `/workbench-review` to catch up then.

## Fill blank cards

A card found by repository discovery starts blank. Fill it from what its repository says about itself:

```bash
workbench fill                    # lists the blank cards to choose from
workbench fill rover --dry-run    # shows the result, changes nothing
workbench fill rover
```

- **A blank card** gets a description and items with statuses.
- **A card with items** keeps all of them. It gets a description if it has none, and each new area is offered first (`--yes` accepts all).
- **Check the statuses afterwards.** A repository shows what exists, not what is still planned, so most items come out as done. Each filled card gets a reminder in its inbox.

With `fill_new_cards = true`, the daily scan on the Mac fills active blank cards by itself, at most 5 per run.

## What is sent to the AI

| Feature | Sent |
| :--- | :--- |
| Background updates | The last message, the reply and the one before it; the card's items; names of changed and new files; `git diff --stat`; new commit subjects |
| `workbench fill` | The README, up to two planning files, file names, commit subjects, and TODO comments of a local repository |
| Privacy review (off by default) | The changed text of a `workbench push` |

Source code is not read, apart from those TODO comments. Secrets, email addresses, private addresses and local paths are taken out first: background updates replace them with `[removed]`, and `fill` drops the whole line. This goes by patterns, so it cannot catch everything. Repositories in `ai_exclude` are never sent. [Security](../SECURITY.md) has the full picture.

## Installed files

`workbench install --home ~ --claude --gemini --launchd` installs the skills and hooks again, without the setup questions. After an upgrade they refresh by themselves on the next agent message. A copy that was edited by hand is left alone and reported once; `workbench install` replaces it.
