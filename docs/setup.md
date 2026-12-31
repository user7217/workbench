# Setup

Three steps: create a private repository for the data, connect the laptop, and run the dashboard. To look around first, `make demo` needs none of this ([README](../README.md#try-it)).

What is needed: a GitHub account, Git with push access to it on the laptop, and for step 3 one of these:

| Dashboard on | Reached from | Good for |
| :--- | :--- | :--- |
| [A server with Docker](#option-a-a-server-with-docker) | Every device, through [Tailscale](https://tailscale.com) | An always-on machine: home server, NAS, Raspberry Pi, VPS |
| [The Mac app](#option-b-the-mac-app) | That Mac only | One laptop and no server |
| [`workbench serve`](#option-c-without-docker) | That machine, or its Tailscale address | Linux without Docker, or trying a build |

In the commands, `<github-user>` is the GitHub account that owns the data.

## 1. Create the data repository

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

## 2. Set up the laptop

On the Mac or Linux machine where the code is written.

### Install the command

```bash
uv tool install workbench-dashboard     # or: pipx install workbench-dashboard
```

The package is called `workbench-dashboard`; the command is `workbench`. Later versions: `uv tool upgrade workbench-dashboard`.

Other ways to get the same command:

- **With the Mac app:** Homebrew links it automatically; otherwise use **Install Command Line Tool…** in the app's menu ([desktop app](desktop.md#5-the-command-line-tool)).
- **From a clone of this repository:** `uv tool install --force .`
- **From a release's wheel:** `uv tool install <URL of the .whl>`, copied from the [latest release](https://github.com/user7217/workbench/releases/latest).

### Run the wizard

```bash
workbench setup
```

It asks for:

- **Workbench data repository URL:** `git@github.com:<github-user>/workbench-data.git` (checked at once).
- **GitHub owner username(s):** `<github-user>`
- **Git author email(s):** The commit email(s) (`git config user.email`) so local discovery only registers repositories the user authored.
- **Local scan roots:** Directories where the code lives (e.g., `~/Documents, ~/code, ~/projects`).
- **LLM privacy reviewer (default: no):** whether `workbench push` should also send changed text to Claude Haiku for a privacy check. The built-in secret, path and email scan runs either way. Change it later with `privacy_review` in `~/.workbench/config.toml`.
- **AI for background work:** `claude` (Claude Haiku through Claude Code), `command` (any program that reads a prompt on stdin and prints the answer) or `none`; whether it may record coding messages and fill new cards; and repos to keep away from it. Change any of it later with `workbench ai`.

It then clones `workbench-data` to `~/.workbench/data`, previews the exact hook and skill files it will write to `~/.claude`, `~/.gemini`, and `~/Library/LaunchAgents/com.workbench.discover.plist`, and asks for confirmation (`yes`).

### Register the repositories

```bash
workbench discover --local
```

All Git repositories under the scan roots that match the configured Git email or GitHub username are registered in a single commit and appear on the dashboard with a **New** badge. The scheduled scan that `workbench setup` installs is a macOS `launchd` job; on Linux, run `workbench discover --local` manually or from `cron`.

New cards are blank. `workbench fill` can [fill them from their repositories](agents.md#fill-blank-cards).

## 3. Run the dashboard

### Option A: a server with Docker

Run these on the server.

**1. Find its Tailscale address.**

```bash
tailscale ip -4
# Example output: 100.101.102.103
```

**2. Get Workbench.**

```bash
git clone https://github.com/user7217/workbench.git ~/workbench
cd ~/workbench
```

**3. Create a deploy key.** It lets the server read and write `workbench-data` and nothing else.

```bash
mkdir -p secrets
ssh-keygen -t ed25519 -C "workbench-server-deploy-key" -f secrets/deploy_key -N ""
chmod 600 secrets/deploy_key
cat secrets/deploy_key.pub
```

On GitHub, open `https://github.com/<github-user>/workbench-data/settings/keys`, click **Add deploy key**, title it `workbench-server`, paste the printed key, check **Allow write access** and click **Add key**.

Create the key *before* starting the container. If the file is missing, Docker makes an empty folder in its place.

**4. Create the `.env` file**, with the address from step 1 as `WORKBENCH_BIND`:

```bash
cat > .env << 'EOF'
WORKBENCH_DATA_REMOTE=git@github.com:<github-user>/workbench-data.git
WORKBENCH_BRANCH=main
WORKBENCH_BIND=100.101.102.103
WORKBENCH_GITHUB_OWNERS=<github-user>
WORKBENCH_GITHUB_READ_TOKEN=
EOF
chmod 600 .env
```

`WORKBENCH_GITHUB_READ_TOKEN` can stay empty. With a [token](#a-token-for-private-repositories), the server also discovers private repositories. [Configuration](configuration.md#server-environment-variables) lists every variable.

**5. Start it.**

```bash
packaging/docker/update.sh          # runs the latest release
docker compose logs -f workbench
```

To run unreleased code from the clone instead: `docker compose up -d --build`.

**6. Check it** from a browser on the tailnet:

- Open `http://100.101.102.103:8420/api/status` — confirm `"last_error": null` and `"last_good_commit"` is populated.
- Open `http://100.101.102.103:8420` — confirm the Workbench UI loads. With MagicDNS on, `http://<server-name>:8420` works too.
- Change one status in the dashboard and check that an `edit(<project-id>): ...` commit appears in `workbench-data` on GitHub (this proves the deploy key can push), then change it back.

On each computer with the CLI, set `server_url = "http://<server-name>:8420"` in `~/.workbench/config.toml`, so changes from there show up at once.

Then turn on [automatic updates](#automatic-updates).

### Option B: the Mac app

```bash
brew install --cask user7217/workbench/workbench-dashboard
```

Open Workbench from `Applications`. If it was already running before step 2, choose **Restart Server** in its menu. [Desktop app](desktop.md) covers the install without Homebrew, the menu and updates.

### Option C: without Docker

```bash
workbench serve
```

Open `http://127.0.0.1:8420`. The data repository comes from `~/.workbench/config.toml`, and the server keeps its own clone in `~/.workbench/server`.

- **From other devices:** pass `--host <tailscale-ip>`. Never bind it to a public address.
- **GitHub discovery:** set `WORKBENCH_GITHUB_OWNERS="<github-user>"`.
- **Keep it running:** it stops when the terminal closes. Run it under `systemd` (Linux) or `launchd` (macOS).
- **From a clone:** build the UI before installing, with `(cd web && npm ci && npm run build)` and then `uv tool install --force .`. If the page returns `404` and the log says `Web UI not found`, this step was missed.

## What next

- [Everyday use](using.md): updating, adding, deleting and undoing
- [Coding agents and background AI](agents.md): updates that do not interrupt the session, and filling blank cards
- [claude.ai connector](web-connector.md): recording progress from chats (needs option A)

---

## Looking after the server

For option A.

### Automatic updates

The data reaches the server by itself: it is fetched every minute (`WORKBENCH_POLL_SECONDS`), or right after a push from a computer that has `server_url` in its [`config.toml`](configuration.md). Workbench itself changes only when [`packaging/docker/update.sh`](../packaging/docker/update.sh) moves it to a new release. It deploys **releases only**, never commits on `main` or unfinished tags:

1. It asks GitHub for the repository's latest release (published, not a pre-release). If the container already runs that version, it stops there.
2. It pulls `ghcr.io/user7217/workbench:<version>`. If that fails (for example while the release workflow is still building), nothing changes and the next run tries again.
3. It checks out the release tag in `~/workbench`, so `docker-compose.yml` matches the image, then recreates the container with the new image and removes older release images. The `workbench-data` volume (the server's clone and snapshot) is kept.

Install the hourly timer. It runs the script as the current user, who must be able to run `docker` (member of the `docker` group):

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

- **Pinning:** `WORKBENCH_VERSION=0.9.1` in `.env` keeps the server on that version; the script then does nothing until the line is removed.
- **Local edits:** the clone sits on the release tag (a detached `HEAD`), so it is a deploy copy, not a working copy. A local edit to a tracked file stops updates (logged in the journal); `.env` and `secrets/` are untracked and safe.
- **Breaking changes:** a release that needs action on the server (a new `.env` setting, say) says so under **Changed** in [CHANGELOG.md](../CHANGELOG.md). The timer still deploys it, so check the changelog when a release with such a note comes out, or pin the version first.
- **Without systemd:** a cron line does the same: `0 * * * * $HOME/workbench/packaging/docker/update.sh >> $HOME/workbench-update.log 2>&1`.
- **Stopping it:** `sudo systemctl disable --now workbench-update.timer`.

### Update by hand

```bash
cd ~/workbench && git fetch --tags && git checkout v0.9.1
WORKBENCH_VERSION=0.9.1 docker compose pull && WORKBENCH_VERSION=0.9.1 docker compose up -d --no-build
```

Checking out the tag keeps `docker-compose.yml` in step with the image. The image is public (it takes the visibility of the public repository), so pulling needs no login; a fork's image may start private, in which case set it to public under the package's page → Package settings, or `docker login ghcr.io` on the server. To run unreleased code from `main`, build it instead: `git checkout main && git pull && docker compose up -d --build`.

### HTTPS with Tailscale Serve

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

### On a phone

The dashboard has a phone layout (below 720px the sidebar becomes a tab bar along the bottom, with **Settings** as its last tab). To reach the server from a phone, install the Tailscale app on the phone, sign in to the same tailnet, and open `http://100.101.102.103:8420` (the server's Tailscale IP), or `https://<server-name>.<tailnet>.ts.net` with [Tailscale Serve](#https-with-tailscale-serve). Adding the page to the home screen from the browser's share menu gives it an icon like an app.

### After a reboot

Docker can start before Tailscale has assigned the server its `100.x.y.z` address. Binding to that address then fails with `cannot assign requested address` and the container does not come up. Reboot once to check. If it happens, make Docker wait for Tailscale with `sudo systemctl edit docker` and add:

```ini
[Unit]
After=tailscaled.service
Wants=tailscaled.service
```

Or use [Tailscale Serve](#https-with-tailscale-serve), which binds the container to `127.0.0.1` and avoids the problem.

### A token for private repositories

Without a token, the server's daily discovery sees public repositories only.

1. Go to GitHub **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**.
2. Set **Resource owner** to `<github-user>` and **Repository access** to **All repositories**.
3. Under **Repository permissions**, grant:
   - **Contents:** `Read-only` (used to read the oldest commit SHA of each repo)
   - **Metadata:** `Read-only`
4. Generate the token and copy the `github_pat_...` string.
5. Put it after `WORKBENCH_GITHUB_READ_TOKEN=` in `.env` and run `docker compose up -d`.

### Commands on the server

The `workbench` command exists only inside the container, and the container has no laptop config, so run commands on the laptop. The server picks up their commits on its next sync, or straight away when sync is pressed in the dashboard.

## Who can access what

Workbench uses three narrowly scoped credentials so no machine has more access than it needs:

| Machine | Credential | Scope & Purpose |
| :--- | :--- | :--- |
| **1. Laptop** | The laptop's normal Git SSH key (`~/.ssh/...`) or credential helper | Pulls and pushes metadata commits from the `workbench` CLI to `<github-user>/workbench-data`. |
| **2. Server (Git Push/Pull)** | Dedicated SSH Deploy Key (`./secrets/deploy_key`) | Registered **only** on `<github-user>/workbench-data` with **Allow write access** enabled. Allows the server to fetch updates and commit inline web UI edits. |
| **3. Server (Optional Discovery)** | Fine-grained GitHub Personal Access Token (`WORKBENCH_GITHUB_READ_TOKEN`) | **Read-only** access (`Metadata: Read-only` and `Contents: Read-only`) across the owner's repositories so the server's daily background job can discover new non-fork, non-archived GitHub repos. |
