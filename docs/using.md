# Everyday Use

This page is arranged by task. Each task can be done in the dashboard, in the terminal, or both. [Commands](cli.md) lists every option.

## See where a project stands

**Dashboard:** open the project. The **build so far** bar under its description shows what is done and in progress. It opens to what is being worked on, what is blocked and by what, what is ready to start, and what changed recently.

**Terminal**, inside the project's repository:

```bash
workbench summary                 # the build so far
workbench show --brief            # every item, one line each
workbench show --item encoders    # one item with everything in it
```

Outside the repository, add `--id <project>`. `show` also takes the id of a learning path; `summary` is for projects only.

## Update an item

**Dashboard:** click a status mark to change it, or the pencil (✎) beside a text to edit it.

**Terminal:**

```bash
workbench set rover encoders --status done --notes "Counts verified on the robot."
```

`--notes`, `--summary` and `--depends-on` replace what was there. An empty value (`--notes ""`) clears it.

With a coding agent set up, most updates happen without either: see [Coding agents and background AI](agents.md).

## Add something

**Dashboard:** **+ Add phase**, **+ Add component** and **+ Add part** sit where the new item will go.

**Terminal:**

```bash
workbench add rover --name "Navigation"                                    # a new phase
workbench add rover --under navigation --name "Odometry" --depends-on encoders
workbench new "Gripper"                                                    # a new project
workbench new "Gripper Firmware" --parent rover --under navigation         # a child project
workbench new "Control Theory" --learning                                  # a learning path
```

Repositories do not need to be added by hand: `workbench discover --local` registers the ones on the laptop, and does so daily once setup has installed the scan on a Mac. A new card starts blank; `workbench fill` can [fill it from its repository](agents.md#fill-blank-cards).

## Change several things at once

The dashboard moves, reorders and deletes items one at a time. For a larger rework, edit the file itself:

```bash
workbench begin --id rover                 # prints the path of a private copy of project.yaml
# edit that file
workbench push <printed path> -m "Split navigation into mapping and planning"
```

`push` runs the same checks as every other change. It refuses to drop items unless `--allow-removals` is given.

## Study a learning path

Write the outline in Markdown and import it:

```markdown
# Control Theory
## Feedback
### Stability
#### Root locus
## State space
```

```bash
workbench learning import control-theory.md
```

Importing the file again merges it: new items are added, statuses never move back, and nothing is removed. `workbench learning export <path-id>` prints a path as an outline. The prompt in [LEARNING_PROMPT.md](../src/workbench/agents/assets/chat/LEARNING_PROMPT.md) makes any chat assistant write such an outline.

`set`, `add`, `show`, `delete` and `restore` work on learning paths exactly as on projects.

## Choose the work for today

Press the sun button beside an item, or **Today** in a card's header. The **Today** tab then shows one step to do now and one next step for each chosen project. See [Today's Work](today.md).

## Find an item

- **A card by name:** press `/` on the Home page of the dashboard and type.
- **The item a conversation is about:** ask in a claude.ai chat with the [connector](web-connector.md) on. It searches the names, summaries and notes of every card and follows their links; [the graph](graph.md) explains how.

There is no terminal command that searches across cards.

## Record progress from a chat

With the [claude.ai connector](web-connector.md), ask the chat to update Workbench. For other assistants, the prompt in [PROMPT.md](../src/workbench/agents/assets/chat/PROMPT.md) carries a conversation over by hand.

## Delete, restore and undo

| To | Dashboard | Terminal |
| :--- | :--- | :--- |
| Delete a project or learning path | **Move to bin…** on its page | `workbench delete <id>` |
| See what is in the bin | **Bin** in the sidebar | `workbench bin` |
| Bring it back | Restore, on the Bin page | `workbench restore <id>` |
| Delete it for good now | Delete, on the Bin page | `workbench bin empty` (`--all` for entries that have not expired) |
| Undo any single change | not available | `workbench history`, then `workbench undo <sha>` |

The bin keeps a card for 30 days. A **deleted item** does not go to the bin: undo the commit that removed it, or ask a chat with the connector to restore it.

```bash
workbench history rover                    # recent changes of one project
workbench history --kind update,web        # only those made by agents and chats
```

## Tidy up

`workbench archive-empty --dry-run` lists discovered projects that never got any content; without `--dry-run` it archives them. `--keep <id>` leaves one out.

## When something looks wrong

| What is seen | What to do |
| :--- | :--- |
| A change is missing from the dashboard | Press sync, or wait for the next one (10 minutes) |
| An amber banner about a bad commit | Open **Details** in it for the file and the reason. The last good version stays on screen until the file is fixed |
| A banner about failing background updates | See [When updates fail](agents.md#when-updates-fail) |
| `push` was refused | The message names the field and the rule. The private copy is kept, so fix the file and push again |
