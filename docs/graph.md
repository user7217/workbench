# Finding Items: the Graph

A chat says "the encoder counts drift when it gets warm". Which item is that about, and what else does it affect? Reading whole cards to find out is slow, and a chat that does not find the right item adds a duplicate beside it. Workbench answers with a graph built from the cards.

## What is in it

Every card and every item is a **node**. The **links** are what the data already says:

| Link | Comes from |
| :--- | :--- |
| part of / has part | Nesting, and a child project's place in its parent |
| needs / needed by | `depends_on` |
| supports / supported by | A learning path's `related_projects` |

Nothing has to be maintained for this: nesting items and setting dependencies is enough. Better links and notes give better results.

## How a search works

1. **Match words.** Each node is scored by the words it shares with the text, in its id, name, summary, description, notes and bullet points, and in the names of the items above it. Rare words count more than common ones, and long notes get no advantage (the ranking is BM25). The best 5 are the matches.
2. **Follow the links one step.** The items directly linked to the matches are added, up to 12, open ones first.

For the sentence above, in a small rover project:

```text
match    Wheel encoders   done          shares the words "encoder" and "counts"
linked   Drive base       in_progress   contains Wheel encoders
linked   Odometry         not_started   needs Wheel encoders
```

Odometry shares no word with the sentence. It is found because it depends on the encoders, and it is the item the drift will affect.

## Where it is used

### Chats on claude.ai

The [connector](web-connector.md)'s tools use it for four things:

- **`find_items`** runs the search above over every card, or over one with `card_id`. It returns the matches with their full notes, the linked items, and each card's version, which a save needs.
- **`show_card`** with an `item_id` shows an item's dependencies in both directions.
- **`save_changes`** answers with up to 8 open items that are linked to, or worded like, the ones just changed, so that the chat can check them too.
- **Duplicates are refused.** A new item or card whose name shares at least 60% of its words with an existing one is not saved, unless the chat says that they differ.

### Background updates

The [headless updater](agents.md#background-updates-in-detail) sends the AI every item as one line, and in full only the open items and the 12 best matches for the message. The prompt grows with the open work, not with the project's history.

### The build so far

"Blocked", "ready to start" and "being worked on" on a project's page, and in `workbench summary`, are read from the `needs` links.

## Using it directly

The search has no terminal command and no field in the dashboard. In a chat with the connector on, ask in plain words, for example "what in Workbench is this about?" or "what is waiting for the encoders?".

Programs on the server reach it through [`POST /agent/v1/find`](http-api.md#agent-api). In Python:

```python
from workbench.graph import build_graph

graph = build_graph(snapshot)  # the content of GET /api/snapshot
matches, linked = graph.find("the encoder counts drift when it gets warm")
```

## Limits

- **Words must match.** An item described in entirely different words is not found, unless it is linked to one that is.
- **One step only.** An item two links away does not appear.
- **It is never stored.** The graph is built in memory from the YAML in milliseconds and thrown away when the data changes. The YAML stays the only copy, so there is no index to rebuild or repair.
- **Dependencies stay within a card.** Between cards, only child projects and related projects are linked.

The code is [`src/workbench/graph.py`](../src/workbench/graph.py).
