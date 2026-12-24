# Workbench — Production & Server Deployment Guide

This guide walks through setting up Workbench in production: creating the private `workbench-data` repository on GitHub, deploying the dashboard server on an always-on server (via **Docker Compose + Tailscale** or standalone **`workbench serve`**), and connecting the laptop's CLI and coding agents.

> **Running the dashboard on the laptop instead?** On macOS, the desktop app runs the same server from login, reachable from that laptop only. It needs Step 1 of this guide, then [desktop.md](desktop.md) replaces Steps 2, 3 and the CLI install in Step 4.

> **How data flows in production:** Source code never leaves the laptop. The laptop CLI and coding agents push small, validated `.yaml` and `.md` metadata files to the private `workbench-data` repository on GitHub. The server polls `workbench-data` to serve the dashboard over Tailscale and pushes back any edits made in the web UI.

---

## Architecture & Credential Overview

Workbench uses three narrowly scoped credentials so no machine has more access than it needs:

| Machine | Credential | Scope & Purpose |
| :--- | :--- | :--- |
| **1. Laptop** | The laptop's normal Git SSH key (`~/.ssh/...`) or credential helper | Pulls and pushes metadata commits from the `workbench` CLI to `<github-user>/workbench-data`. |
| **2. Server (Git Push/Pull)** | Dedicated SSH Deploy Key (`./secrets/deploy_key`) | Registered **only** on `<github-user>/workbench-data` with **Allow write access** enabled. Allows the server to fetch updates and commit inline web UI edits. |
| **3. Server (Optional Discovery)** | Fine-grained GitHub Personal Access Token (`WORKBENCH_GITHUB_READ_TOKEN`) | **Read-only** access (`Metadata: Read-only` and `Contents: Read-only`) across the owner's repositories so the server's daily background job can discover new non-fork, non-archived GitHub repos. |

---

## Step 1: Create the Private `workbench-data` Repository

1. On GitHub, create a new **private** repository named **`workbench-data`** (leave *Add a README* and *.gitignore* unchecked).
2. On the laptop, initialize the repository with the root `workbench.yaml` marker file and push it to `main`:

```bash
mkdir -p /tmp/init-workbench-data && cd /tmp/init-workbench-data
git init -b main
cat << 'EOF' > workbench.yaml
schema_version: 1
EOF
mkdir -p projects learning
git add workbench.yaml
git commit -m "Initialize workbench-data (schema_version 1)"
git remote add origin git@github.com:<github-user>/workbench-data.git
git push -u origin main
cd ~ && rm -rf /tmp/init-workbench-data
```

---

## Step 2: Deploy the Server (Option A: Docker Compose + Tailscale — Recommended)

Running the server in Docker on a dedicated machine, NAS, Raspberry Pi, or VPS keeps the dashboard reachable across the owner's devices over [Tailscale](https://tailscale.com) without exposing any ports to the public internet.

### 2.1 Find the Server's Tailscale IP

SSH into the server, ensure Tailscale is connected, and note the server's `100.x.y.z` Tailscale IPv4 address:

```bash
tailscale ip -4
# Example output: 100.101.102.103
```

### 2.2 Clone the Workbench Application Repo on the Server

```bash
git clone https://github.com/<github-user>/workbench.git ~/workbench
cd ~/workbench
```

### 2.3 Generate and Register the Server's SSH Deploy Key

Generate a dedicated Ed25519 SSH keypair inside `./secrets/` (which is gitignored and mounted into the container by `docker-compose.yml`):

```bash
mkdir -p secrets
ssh-keygen -t ed25519 -C "workbench-server-deploy-key" -f secrets/deploy_key -N ""
chmod 600 secrets/deploy_key
cat secrets/deploy_key.pub
```

Register that public key on the **`workbench-data`** repository:
1. Open `https://github.com/<github-user>/workbench-data/settings/keys`.
2. Click **Add deploy key**.
3. Title it `workbench-server`, paste the output of `cat secrets/deploy_key.pub`, check **Allow write access**, and click **Add key**.

> **Important:** Always create `./secrets/deploy_key` *before* running `docker compose up`. If the file does not exist on the host, Docker will create an empty directory at `./secrets/deploy_key` instead of mounting a file.

### 2.4 (Optional) Create a Read-Only GitHub Token for Daily Repo Discovery

For the server to automatically discover new GitHub repositories that aren't cloned on the laptop:
1. Go to GitHub **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**.
2. Set **Resource owner** to `<github-user>` and **Repository access** to **All repositories**.
3. Under **Repository permissions**, grant:
   - **Contents:** `Read-only` (used to read the oldest commit SHA of each repo)
   - **Metadata:** `Read-only`
4. Generate the token and copy the `github_pat_...` string.

### 2.5 Create the `.env` Configuration File on the Server

Create `.env` in `~/workbench` on the server, setting `WORKBENCH_BIND` to the Tailscale IP from Step 2.1:

```bash
cat > .env << 'EOF'
WORKBENCH_DATA_REMOTE=git@github.com:<github-user>/workbench-data.git
WORKBENCH_BRANCH=main
WORKBENCH_POLL_SECONDS=600
WORKBENCH_BIND=100.101.102.103
WORKBENCH_GITHUB_OWNERS=<github-user>
WORKBENCH_GITHUB_READ_TOKEN=
EOF
chmod 600 .env
```

*(If a discovery token was created in Step 2.4, paste it after `WORKBENCH_GITHUB_READ_TOKEN=`.)*

### 2.6 Build, Start, and Verify the Container

```bash
docker compose up -d --build
docker compose logs -f workbench
```

What happens inside the container (`packaging/docker/Dockerfile` + `docker-compose.yml`):
- Stage 1 (`node:22-slim`) compiles the React/TypeScript frontend (`web/dist`).
- Stage 2 (`python:3.13-slim`) installs the Python package via `uv`, pre-populates `/etc/ssh/ssh_known_hosts` with GitHub's official SSH host keys (`packaging/docker/github_known_hosts`), mounts `./secrets/deploy_key` at `/root/.ssh/id_ed25519`, clones `workbench-data` into the persistent `workbench-data` Docker volume (`/data`), and starts `uvicorn` on port `8420`.

Verify from a browser on the laptop (connected to the same Tailscale tailnet):
- Open `http://100.101.102.103:8420/api/status` — confirm `"last_error": null` and `"last_good_commit"` is populated.
- Open `http://100.101.102.103:8420` — confirm the Workbench UI loads. With MagicDNS on, `http://<server-name>:8420` works too.
- Change one status in the dashboard and check that an `edit(<project-id>): ...` commit appears in `workbench-data` on GitHub (this proves the deploy key can push), then change it back.

**Updating:** the server can follow releases on its own; see [2.8 Automatic Updates from Releases](#28-recommended-automatic-updates-from-releases). Each [release](https://github.com/user7217/workbench/releases) publishes the image `ghcr.io/user7217/workbench` (`linux/amd64` and `linux/arm64`), which `docker-compose.yml` names. To move to a release by hand instead:

```bash
cd ~/workbench && git fetch --tags && git checkout v0.1.1
WORKBENCH_VERSION=0.1.1 docker compose pull && WORKBENCH_VERSION=0.1.1 docker compose up -d --no-build
```

Checking out the tag keeps `docker-compose.yml` in step with the image. The image is public (it takes the visibility of the public repository), so pulling needs no login; a fork's image may start private, in which case set it to public under the package's page → Package settings, or `docker login ghcr.io` on the server. To run unreleased code from `main`, build it instead: `git checkout main && git pull && docker compose up -d --build`.

The `workbench` command exists only inside the container, and the container has no laptop config, so run CLI commands (`workbench archive-empty`, `workbench set`, ...) on the laptop. The server picks up their commits on its next sync, or straight away when sync is pressed in the dashboard.

**After a reboot:** Docker can start before Tailscale has assigned the server its `100.x.y.z` address. Binding to that address then fails with `cannot assign requested address` and the container does not come up. Reboot once to check. If it happens, make Docker wait for Tailscale with `sudo systemctl edit docker` and add:

```ini
[Unit]
After=tailscaled.service
Wants=tailscaled.service
```

Or use Tailscale Serve (below), which binds the container to `127.0.0.1` and avoids the problem.

### 2.7 (Optional) HTTPS with Tailscale Serve

[Tailscale Serve](https://tailscale.com/kb/1312/serve) can give the dashboard an `https://<server-name>.<tailnet>.ts.net` address with a real certificate, still reachable only from the tailnet.

1. Enable **HTTPS Certificates** in the Tailscale admin console (DNS page).
2. **Check what Serve already publishes before adding anything:**
   ```bash
   tailscale serve status
   tailscale funnel status
   ```
   Serve offers HTTPS on ports `443`, `8443` and `10000`. Adding Workbench on a port that is already in use **replaces** that entry and takes down whatever was there, including a public Funnel entry. Pick a free port.
3. Bind the container to localhost: set `WORKBENCH_BIND=127.0.0.1` in `.env`, then run `docker compose up -d`.
4. Publish it on the free port (`443` here):
   ```bash
   sudo tailscale serve --bg --https=443 http://127.0.0.1:8420
   ```
5. Open `https://<server-name>.<tailnet>.ts.net` (add `:8443` or `:10000` if one of those was used). Remove it later with `sudo tailscale serve --https=443 off`.

Never put Workbench on **Funnel** (`tailscale funnel`): that publishes it on the internet, and the dashboard has no login of its own.

### 2.8 (Recommended) Automatic Updates from Releases

Workbench's data (`workbench-data`) already reaches the server by itself: the server fetches it every `WORKBENCH_POLL_SECONDS` (10 minutes). Workbench itself (the image) changes only when [`packaging/docker/update.sh`](../packaging/docker/update.sh) moves it to a new release. It deploys **releases only**, never commits on `main` or unfinished tags:

1. It asks GitHub for the repository's latest release (published, not a pre-release). If the container already runs that version, it stops there.
2. It pulls `ghcr.io/user7217/workbench:<version>`. If that fails (for example while the release workflow is still building), nothing changes and the next run tries again.
3. It checks out the release tag in `~/workbench`, so `docker-compose.yml` matches the image, then recreates the container with the new image and removes older release images. The `workbench-data` volume (the server's clone and snapshot) is kept.

Run it once by hand to switch the server to released images:

```bash
cd ~/workbench && git checkout main && git pull
packaging/docker/update.sh
```

Then install the hourly timer. It runs the script as the current user, who must be able to run `docker` (member of the `docker` group):

```bash
cd ~/workbench &&
  sed -e "s#@USER@#$USER#" -e "s#@DIR@#$PWD#" packaging/docker/workbench-update.service > /tmp/workbench-update.service &&
  sudo install -m 644 /tmp/workbench-update.service packaging/docker/workbench-update.timer /etc/systemd/system/ &&
  sudo systemctl daemon-reload &&
  sudo systemctl enable --now workbench-update.timer
```

Each step runs only if the one before it worked. (Writing an empty unit file, for example with `tee` from a failed `sed`, makes systemd report the unit as masked; `sudo rm` the file and `sudo systemctl daemon-reload` to clear it.)

Check it with:

```bash
systemctl list-timers workbench-update.timer   # next run
journalctl -u workbench-update -n 20           # what each run did
```

Notes:

- **Pinning:** `WORKBENCH_VERSION=0.1.1` in `.env` keeps the server on that version; the script then does nothing until the line is removed.
- **Local edits:** the clone sits on the release tag (a detached `HEAD`), so it is a deploy copy, not a working copy. A local edit to a tracked file stops updates (logged in the journal); `.env` and `secrets/` are untracked and safe.
- **Breaking changes:** a release that needs action on the server (a new `.env` setting, say) says so under **Changed** in [CHANGELOG.md](../CHANGELOG.md). The timer still deploys it, so check the changelog when a release with such a note comes out, or pin the version first.
- **Without systemd:** a cron line does the same: `0 * * * * $HOME/workbench/packaging/docker/update.sh >> $HOME/workbench-update.log 2>&1`.
- **Stopping it:** `sudo systemctl disable --now workbench-update.timer`.

### 2.9 (Optional) Opening the Dashboard on a Phone

The dashboard has a phone layout (below 720px the sidebar becomes a tab bar along the bottom, with **Settings** as its last tab). To reach the server from a phone, install the Tailscale app on the phone, sign in to the same tailnet, and open `http://100.101.102.103:8420` (the server's Tailscale IP from 2.1), or `https://<server-name>.<tailnet>.ts.net` with Tailscale Serve (2.7). Adding the page to the home screen from the browser's share menu gives it an icon like an app.

---

## Step 3: Deploy the Server (Option B: Without Docker via `workbench serve`)

To run the server directly on macOS or Linux without Docker:

1. **Build the frontend bundle and install the CLI tool:**
   ```bash
   cd /path/to/workbench
   (cd web && npm ci && npm run build)
   uv tool install --force .
   ```
2. **Start the server bound to `127.0.0.1` (local Mac) or the server's Tailscale IP:**
   ```bash
   export WORKBENCH_DATA_REMOTE="git@github.com:<github-user>/workbench-data.git"
   export WORKBENCH_GITHUB_OWNERS="<github-user>"
   export WORKBENCH_POLL_SECONDS="600"

   workbench serve --host 127.0.0.1 --port 8420
   ```
   `workbench serve` reads `data_repo_url` from `~/.workbench/config.toml` if `WORKBENCH_DATA_REMOTE` is not set, maintains its own clone in `~/.workbench/server`, and serves the built UI alongside the JSON API. Pass `--host <tailscale-ip>` to reach it from other devices; never bind it to a public address.
3. **Keep it running:** `workbench serve` stops when the terminal closes. Run it under `systemd` (Linux) or `launchd` (macOS) to keep it up across logouts and reboots.

If the dashboard page returns `404` and the server log says `Web UI not found`, the UI was not built before `uv tool install`: rebuild it (`cd web && npm run build`) and reinstall, or set `WORKBENCH_WEB_DIST` to a built `web/dist` folder.

---

## Step 4: Set Up the Laptop CLI & Agent Hooks

On the Mac or Linux machine where code is written:

1. **Install the `workbench` CLI globally,** in one of four ways:
   - From PyPI, where it is published as `workbench-dashboard` (the command is still `workbench`):
     ```bash
     uv tool install workbench-dashboard     # or: pipx install workbench-dashboard
     ```
     Later versions: `uv tool upgrade workbench-dashboard`.
   - From a clone of this repository:
     ```bash
     cd /path/to/workbench
     uv tool install --force .
     ```
   - From a release's wheel: `uv tool install <URL of workbench_dashboard-<version>-py3-none-any.whl>`, copied from the [latest release](https://github.com/user7217/workbench/releases/latest).
   - With the macOS desktop app: **Install Command Line Tool…** in its menu links `~/.local/bin/workbench` to the copy inside the app ([desktop.md §5](desktop.md#5-the-command-line-tool)).
2. **Run the interactive setup wizard:**
   ```bash
   workbench setup
   ```
   The wizard prompts for:
   - **Workbench data repository URL:** `git@github.com:<github-user>/workbench-data.git` (verified immediately with `git ls-remote`).
   - **GitHub owner username(s):** `<github-user>`
   - **Git author email(s):** The commit email(s) (`git config user.email`) so local discovery only registers repositories the user authored.
   - **Local scan roots:** Directories where the code lives (e.g., `~/Documents, ~/code, ~/projects`).
   - **LLM privacy reviewer (default: no):** whether `workbench push` should also send changed text to Claude Haiku for a privacy check. The built-in secret, path and email scan runs either way. Change it later with `privacy_review` in `~/.workbench/config.toml`.
   - **AI for background work:** `claude` (Claude Haiku through Claude Code), `command` (any program that reads a prompt on stdin and prints the answer) or `none`; whether it may record coding messages and fill new cards; and repos to keep away from it. Change any of it later with `workbench ai`.

   It then clones `workbench-data` to `~/.workbench/data`, previews the exact hook and skill files it will write to `~/.claude`, `~/.gemini`, and `~/Library/LaunchAgents/com.workbench.discover.plist`, and asks for confirmation (`yes`).
3. **Run the first local discovery scan:**
   ```bash
   workbench discover --local
   ```
   All Git repositories under the scan roots that match the configured Git email or GitHub username are registered in a single commit and appear on the dashboard with a **New** badge. The scheduled scan that `workbench setup` installs is a macOS `launchd` job; on Linux, run `workbench discover --local` manually or from `cron`.
4. **(Optional) Fill the new cards from their repos:**
   ```bash
   workbench fill
   ```
   It lists the blank cards; the chosen ones get a description and items from their README, planning files, file names, commit messages and TODO comments, which are sent to the AI chosen above. A repo rarely says what is unfinished, so check the statuses afterwards; the card's inbox has a reminder. If new cards may be filled automatically (`fill_new_cards = true`), the daily scan does this for repos that appear later.
5. **(Optional) Enable Headless Background Agent Updates:**
   To have per-message updates run in a background Haiku call (spending zero tokens in the interactive coding session), answer yes to recording messages in `workbench ai`, or add to `~/.workbench/config.toml`:
   ```toml
   update_mode = "headless"
   updater_command = 'claude -p --model haiku --tools "" --strict-mcp-config --no-session-persistence'
   ```
   - The updater runs only after a message that changed files or made a commit; pure chat triggers nothing. It sends the last message, the reply, the project's items and `git diff --stat` to `updater_command`.
   - A commit is linked to the item it built when its subject ends with the item's id, as in `fix(app): retry lost packets (radio-link)`; otherwise the background agent picks the item. The dashboard lists an item's commits and links them to GitHub when the project has one repo.
   - The coding session is never interrupted, and automatic reviews after commits stop: run `/workbench-review` manually at milestones.
   - Ideas the assistant offered but the user did not agree to land in the project's **Inbox** on the dashboard (Keep / Dismiss) instead of the tree.
   - Results go to `~/.workbench/logs/updater.log` and `workbench history --kind update`. To preview what it would record, run `workbench auto-update --transcript <session.jsonl> --dry-run` inside the project's repo.
   - After an upgrade from an older version, reinstall the CLI (`uv tool upgrade workbench-dashboard`, or `uv tool install --force .` from a clone) so the hook runs the new code. A CLI linked from the desktop app updates with the app. The installed skills, Gemini files and `launchd` job follow on the next agent message; copies edited by hand are left alone until `workbench install` is run.
   - If updates start failing (an expired agent login is the usual cause), the coding agent shows a message once a day and the dashboard on the same machine shows a banner.

---

## Step 5: Troubleshooting & Maintenance

- **Inspecting recent metadata commits:**
  ```bash
  workbench history -n 15
  workbench history --project <project-id> --kind review,edit
  ```
- **Reverting an unwanted change:**
  ```bash
  workbench undo <commit-sha>
  ```
- **Archiving empty discovered repositories that should not appear on the Home grid:**
  ```bash
  workbench archive-empty --dry-run
  workbench archive-empty --keep <project-id-to-keep>
  ```
- **Checking why a server sync failed:**
  If an invalid file is ever pushed directly to `workbench-data`, the dashboard continues serving the last valid commit and displays an amber banner at the bottom of the screen. Click **Details** in the banner (or inspect `GET /api/status`) to see the exact commit SHA, file, and validation error.
