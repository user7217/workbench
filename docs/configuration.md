# Configuration

The laptop reads a file; the server reads environment variables.

## Laptop: `~/.workbench/config.toml`

Created by `workbench setup`; `workbench ai` changes the AI settings in it. Every key is optional; missing keys take the defaults shown:

```toml
data_repo_url = "git@github.com:<github-user>/workbench-data.git"
branch = "main"
server_url = ""                     # The server, told after each push, e.g. "http://<server-name>:8420"
github_owners = ["<github-user>"]
user_emails = ["<github-user>@users.noreply.github.com"]
scan_roots = ["~/Documents", "~/code", "~/projects"]
github_api_base = "https://api.github.com"

# How the per-message update runs after each agent message:
#   "session"  (default) the hook asks the coding agent to run the workbench-update skill,
#              and asks for workbench-review after a new commit
#   "headless" a background agent records the message; the session is never blocked and
#              reviews run only when /workbench-review is called
#   "off"      the hook does nothing
# An unknown value falls back to "session". If updater_command's program is not installed,
# headless mode also falls back to "session".
update_mode = "session"
# The AI for background updates and `workbench fill`; empty means none
updater_command = 'claude -p --model haiku --tools "" --strict-mcp-config --no-session-persistence'

# LLM privacy review of changed free text on `workbench push` (opt-in; the deterministic
# secret/path scan always runs):
#   "off"      (default) no LLM review; an unknown value also means "off"
#   "auto"     run reviewer_command when its program is installed, else skip with a warning
#   "required" refuse to push when the review fails or cannot run
privacy_review = "off"
reviewer_command = 'claude -p --model haiku --tools "" --strict-mcp-config --no-session-persistence'

# Let the daily scan fill new blank cards from their repos (off by default)
fill_new_cards = false
# Repos never sent to updater_command, as "owner/name" or a project id
ai_exclude = []

# Days a project or learning path deleted with `workbench delete` stays in the bin before it is
# permanently deleted (docs/data-format.md). Only sets purge_at at delete time.
bin_retention_days = 30
```

Keys that Workbench does not know are ignored and dropped the next time it writes the file. This includes `today` from earlier development builds: the Today's Work switch is now `enabled` in `today.yaml` ([Today's list](data-format.md#todays-list)).

`updater_command` and `reviewer_command` get their prompt on stdin, run in an empty temporary directory, and must print JSON. Any agent CLI that does that can be used; only Claude Code has been tested.

## Server: environment variables

Read by `create_app()` in [`src/workbench/server/app.py`](../src/workbench/server/app.py), except `WORKBENCH_BIND`, `WORKBENCH_PORT`, `WORKBENCH_VERSION`, `WORKBENCH_AGENT_DIR` and `WORKBENCH_SSH_KEY_PATH`, which only the Docker files ([`packaging/docker/Dockerfile`](../packaging/docker/Dockerfile), [`docker-compose.yml`](../docker-compose.yml)) and the demo use; `workbench serve` takes `--host` and `--port` instead.

| Variable | Default | Description |
| :--- | :--- | :--- |
| `WORKBENCH_DATA_REMOTE` | none (required in Docker); `workbench serve` uses `data_repo_url` from `config.toml` | Git URL or path of the `workbench-data` repository. |
| `WORKBENCH_BRANCH` | `main` (`workbench serve`: `branch` from `config.toml`) | Branch tracked by the server in `workbench-data`. |
| `WORKBENCH_STATE_DIR` | `/tmp/workbench-server-state`; `/data` in Docker; `~/.workbench/server` with `workbench serve` | Where the server keeps its own Git clone (`repo/`), the cached `snapshot.json` and, with local saves, `clashes.json`. With local saves this folder holds changes that GitHub may not have yet, so it has to survive a restart. |
| `WORKBENCH_LOCAL_SAVES` | off; `1` in `docker-compose.yml` | Save to the server's own clone first and exchange commits with GitHub in the background ([Local saves](architecture.md#local-saves)). Off, every save is pushed to GitHub before it counts. |
| `WORKBENCH_POLL_SECONDS` | `60` with local saves, else `600` | Seconds between background checks of GitHub. `0` turns them off. |
| `WORKBENCH_GITHUB_OWNERS` | `""` | Comma-separated GitHub owners for daily server-side discovery (off when empty). |
| `WORKBENCH_GITHUB_READ_TOKEN` | `""` | Optional fine-grained read-only token. With it, discovery lists the token owner's private repos too; without it, public repos only. |
| `WORKBENCH_GITHUB_API_BASE` | `https://api.github.com` | GitHub API base URL (for GitHub Enterprise or tests). |
| `WORKBENCH_WEB_DIST` | see below | Folder holding the built UI (`index.html` + `assets/`). |
| `WORKBENCH_ALLOWED_HOSTS` | `""` (any); `127.0.0.1,localhost` when `workbench serve` listens on `127.0.0.1` or `localhost` | Comma-separated host names the server answers to; requests with any other `Host` header get `400`. Blocks DNS rebinding against a localhost server. |
| `WORKBENCH_BIND` | `127.0.0.1` | Host address `docker-compose.yml` publishes the port on (set it to the server's `100.x.y.z` Tailscale IP). Inside the container the server listens on `0.0.0.0`. |
| `WORKBENCH_PORT` | `8420` | Port inside the container and for `make demo`. |
| `WORKBENCH_BIN_RETENTION_DAYS` | `30` | Days a project or learning path deleted from the dashboard stays in the bin before the server purges it ([The bin](data-format.md#the-bin)). Only sets `purge_at` at delete time; a value that is not a whole number of days falls back to `30`. |
| `WORKBENCH_SSH_KEY_PATH` | `./secrets/deploy_key` | Host path of the deploy key that `docker-compose.yml` mounts into the container. |
| `WORKBENCH_AGENT_SOCKET` | `""` (off) | Path, inside the server, of a Unix socket on which the server also serves the restricted agent API for the claude.ai connector ([web-connector.md](web-connector.md)): reading and searching projects and learning paths, saving changes to their items, filing suggestions, creating projects and learning paths, and deleting and restoring them or their items, committed as `web(...)`. Unset means no socket. |
| `WORKBENCH_AGENT_SOCKET_UID`, `WORKBENCH_AGENT_SOCKET_GID` | none | Owner of the agent socket, which is created with mode `0600`: the user the connector runs as (for a rootless container, the uid of the host user it runs under). |
| `WORKBENCH_AGENT_DIR` | `./agent` | Host directory `docker-compose.yml` mounts at `/agent` for the agent socket. |
| `WORKBENCH_VERSION` | `latest` | Image tag `docker-compose.yml` runs. Set in `.env`, it pins that release and stops [`packaging/docker/update.sh`](../packaging/docker/update.sh) from updating ([Automatic updates](setup.md#automatic-updates)). |

The built UI is looked up in this order: `WORKBENCH_WEB_DIST` if set; the copy shipped inside the installed package (`workbench/web_dist`, added to the wheel when `web/dist` was built before installing); the checkout's `web/dist` (editable installs and the demo). With none of them the server logs "Web UI not found" and serves only the API.

The connector has its own variables (`WORKBENCH_MCP_...`): see [its `.env`](web-connector.md#the-connectors-env).
