# claude.ai Connector

With the connector, a chat on claude.ai (web, desktop or mobile) can read Workbench and record what it established. It is a small remote MCP server that runs beside the dashboard on the home server.

- **Using it:** [What a chat can do](#what-a-chat-can-do), [How a save is checked](#how-a-save-is-checked), [Undo, revoke and rotate](#undo-revoke-and-rotate)
- **Running it:** [Setup](#setup), [Updating](#updating), [Limits and failure modes](#limits-and-failure-modes)
- **Why it is safe:** [How it is secured](#how-it-is-secured)

The server code is `src/workbench/mcp/` and its container is `packaging/mcp/`.

## What a chat can do

Ask in plain words: "what in Workbench is this about?", "record what we finished", "add the calibration problem to the rover". The connector has to be switched on in the chat's **+** menu.

A **card** is a project or a learning path.

| Tool | What it does |
| :--- | :--- |
| `list_projects` | Every card: id, name, status, last change; child projects show their parent. Also what is in the bin |
| `find_items` | Searches every card (or one) for the items a conversation is about: the best matches with their full notes, the items linked to them, and each card's version |
| `show_card` | A card as an outline of its open items, with finished and deeper ones counted and a project's build so far on top, or one item in full with its dependencies both ways |
| `save_changes` | Up to 40 changes to one card in one commit: status, notes, summary and dependencies of existing items, and new items |
| `suggest_item` | A suggestion in the project's inbox, for the owner to keep or dismiss |
| `create_card` | A new, empty project or learning path |
| `delete_card` | Moves a project or learning path to the bin ([more](data-format.md#the-bin)) |
| `delete_item` | Removes an item and everything in it |
| `restore_deleted` | Brings back a card from the bin, or a deleted item from git history to where it was |

There are no rename, move, purge or empty-the-bin tools. Names are limited to 80 characters,
summaries to 300 and notes to 1000; ids must match the slug pattern. Errors from the dashboard
(for example an unknown item id) reach the model with the dashboard's own message.

Finding the right item is what most of this depends on: [Finding items: the graph](graph.md) explains the search.

## How a save is checked

- **Read before write.** `save_changes` needs the card's `version`, which only `find_items`,
  `show_card`, `create_card` and the previous save print. If the card changed after that version
  was read (its items, their place or order, or the card's own fields; the inbox does not
  count), nothing is saved and the answer lists what changed.
- **No lookalikes.** A new item or card whose name is nearly that of an existing one is refused,
  unless the chat names the existing one in `different_from`. In a learning path, only items under
  the same topic are compared.
- **All or nothing.** One refused change saves none of them.
- **A look at the neighbours.** After a save, the answer names open items linked to or worded like
  the ones that changed, and repeats long notes that were replaced.
- **Deletes need the name.** `delete_card` and `delete_item` take the name as well as the id and
  refuse when they do not match. Deleting an item is refused while another item depends on it or a
  child project sits under it.

## Setup

What is needed first:

- The dashboard running in Docker on the home server ([Setup](setup.md#option-a-a-server-with-docker)).
- An unprivileged user for the connector, `mcpsvc`, with rootless Docker. The examples use uid 1001; `id -u mcpsvc` gives the real one, which then replaces 1001 everywhere, the firewall file included.
- [The host firewall](#the-host-firewall) for that user.
- A public hostname, `mcp.example.com` here, and a `cloudflared` container in `mcpsvc`'s Docker.

### GitHub OAuth app

On github.com, under the owner's account: **Settings > Developer settings > OAuth Apps > New
OAuth App**.

| Field | Value |
| :--- | :--- |
| Application name | `Workbench connector` (shown on GitHub's sign-in page) |
| Homepage URL | `https://mcp.example.com` |
| Authorization callback URL | `https://mcp.example.com/auth/callback` |
| Enable Device Flow | off |

Register it, copy the **Client ID**, and generate a **client secret** (shown once).

### The allowed GitHub account id

The allowlist uses the numeric account id, not the login, because a login can be renamed and
then registered by someone else:

```bash
curl -s https://api.github.com/users/<login> | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])"
```

### Dashboard side: the agent socket

On the home server, in the dashboard's `.env` (next to the main `docker-compose.yml`):

```bash
WORKBENCH_AGENT_DIR=/srv/workbench-agent      # host directory, mounted at /agent
WORKBENCH_AGENT_SOCKET=/agent/agent.sock      # path inside the dashboard container
WORKBENCH_AGENT_SOCKET_UID=1001               # mcpsvc: rootless container root maps to it
WORKBENCH_AGENT_SOCKET_GID=1001
```

Create the directory so that uid 1001 can reach the socket inside it without listing anything
else (every parent directory must be traversable by uid 1001, which is why a path under another
user's home usually does not work):

```bash
sudo mkdir -p /srv/workbench-agent
sudo chmod 0711 /srv/workbench-agent
docker compose up -d        # in the dashboard's directory; it creates agent.sock (0600, 1001:1001)
ls -l /srv/workbench-agent  # srw------- 1 1001 1001 ... agent.sock
```

### The connector's `.env`

As `mcpsvc` (a full login session, so rootless Docker's environment is set, for example
`sudo machinectl shell mcpsvc@`), get the code over HTTPS and create the `.env`:

```bash
git clone https://github.com/user7217/workbench.git ~/workbench
cd ~/workbench/packaging/mcp
cp .env.example .env && chmod 600 .env
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # → WORKBENCH_MCP_SECRET_KEY
```

| Variable | Value |
| :--- | :--- |
| `WORKBENCH_MCP_PUBLIC_URL` | `https://mcp.example.com` (scheme and host only) |
| `WORKBENCH_MCP_GITHUB_CLIENT_ID` | The OAuth app's client id |
| `WORKBENCH_MCP_GITHUB_CLIENT_SECRET` | The OAuth app's client secret |
| `WORKBENCH_MCP_ALLOWED_GITHUB_ID` | The numeric id from [the step above](#the-allowed-github-account-id) |
| `WORKBENCH_MCP_SECRET_KEY` | At least 32 random characters; signs tokens and encrypts the store |
| `WORKBENCH_AGENT_DIR` | `/srv/workbench-agent` (the directory from [the agent socket](#dashboard-side-the-agent-socket)) |
| `WORKBENCH_MCP_ALLOWED_REDIRECT_URIS` | Optional; comma-separated. Default: `https://claude.ai/api/mcp/auth_callback,https://claude.com/api/mcp/auth_callback` |

Set inside the container by `compose.yml` and not meant to change: `WORKBENCH_MCP_STATE_DIR=/state`,
`WORKBENCH_AGENT_SOCKET=/agent/agent.sock`, `WORKBENCH_MCP_HOST=0.0.0.0`, `WORKBENCH_MCP_PORT=8000`.

The server refuses to start (exit code 2, every missing or malformed setting listed in the log)
unless all of the auth settings are present and valid. It never runs without the login.

### Build and run as `mcpsvc`

`mcpsvc` keeps its own copy of the repository (cloned in the step before): the main user's home is not readable by it.

```bash
docker network create workbench-web                  # once
docker network connect workbench-web <cloudflared>   # once: the existing tunnel container
cd ~/workbench/packaging/mcp
./update.sh                                          # "The connector is running: workbench ..."
docker compose logs --tail 20 workbench-mcp          # "Workbench MCP server: https://.../mcp"
```

`update.sh` pulls the code, builds the image from `packaging/mcp/Dockerfile`, starts it and waits
until it answers. The image installs the package with its `mcp` extra from `uv.lock`. It is built
over the host's network, because [the host firewall](#the-host-firewall) can cut build containers off from
their DNS server (`dns error` while downloading packages); the running connector does not use the
host's network. No port is published. If Docker reports that CPU or memory limits are unsupported, the user's systemd
instance does not delegate those cgroup controllers to rootless Docker (`Delegate=cpu cpuset io
memory pids` in a drop-in for `user@.service`, see Docker's rootless documentation).

The `cloudflared` container must also get `workbench-web` back if it is recreated; adding the
network to its own compose file (as an external network) makes that permanent.

To update: `./update.sh` in the same directory. Sign-ins survive
([Tokens and restarts](#tokens-and-restarts)).

### Cloudflare

**Tunnel route.** In **Zero Trust > Networks > Tunnels > (the tunnel) > Public hostnames**, add
`mcp.example.com` with service type **HTTP** and URL `workbench-mcp:8000`. (For a tunnel
configured by file: an ingress rule `hostname: mcp.example.com`,
`service: http://workbench-mcp:8000`.)

**WAF custom rule** (**Security > WAF > Custom rules**), action **Block**:

```
(http.host eq "mcp.example.com"
 and not ip.src in {160.79.104.0/21 153.61.208.0/20}
 and not http.request.uri.path in {"/authorize" "/consent" "/auth/callback"})
```

The ranges are Anthropic's published **outbound** addresses, used for connector traffic, as
listed on [Anthropic's IP addresses page](https://platform.claude.com/docs/en/api/ip-addresses)
on 2026-11-26. Check that page and update the rule when it changes. The three exempt paths are
the browser's part of the sign-in ([Sign-in flow](#sign-in-flow-which-urls-are-hit)); they only start a GitHub sign-in, and only the
allowed account ends up with a token.

**Rate-limit rule** (**Security > WAF > Rate limiting rules**): for
`http.host eq "mcp.example.com"`, block an IP that exceeds a modest rate (for example 60
requests per minute, or the closest period the Cloudflare plan offers) for 10 minutes. Normal use
is a few requests per tool call.

If **Bot Fight Mode** or a managed challenge is on for the zone, it can challenge Anthropic's
server-to-server requests; when the connector fails to connect, **Security > Events** shows
whether Cloudflare blocked or challenged the requests.

### Add the connector in claude.ai

1. **Customize > Connectors > Add custom connector**: name `Workbench`, URL
   `https://mcp.example.com/mcp`, **Continue**.
2. Keep the detected sign-in settings (the connector supports Claude's published client identity
   and dynamic registration; no client id or secret needs entering), then **Add**.
3. **Connect**: the browser opens the connector's consent page (check that it names claude.ai's
   callback), then GitHub's sign-in for the `Workbench connector` app. Sign in with the allowed
   account. Any other GitHub account ends in a failed connection.
4. On the connector's page, under **Tool permissions**, set `delete_card` and `delete_item` to
   ask for approval every time. Text in a web page or file opened in a chat can try to make the
   model delete something, and this is the step that puts a person in between. Optional: the same
   for the other write tools.

### Upload the skill

The skill tells claude.ai's model when and what to record (search first, update what is there
before adding, its own ideas as suggestions, deletes only on request, the status and privacy
rules). On a machine with
Workbench installed:

```bash
workbench web-skill --out workbench-web.zip
```

Upload the zip in **Customize > Skills** and turn it on. In a chat, the connector is switched on
or off from the **+** menu.

### Check it

```bash
curl -s https://mcp.example.com/.well-known/oauth-protected-resource/mcp   # 403 from Cloudflare: the WAF rule works
docker exec workbench-mcp python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8000/.well-known/oauth-authorization-server').read()[:80])"
```

Then ask a chat to list the Workbench projects. A write shows up as a `web(...)` commit in
`workbench-data` and on the dashboard.

## Updating

The dashboard and the connector are separate images and must run the same version:

1. Update the dashboard, then the connector (`./update.sh` in `packaging/mcp`, as `mcpsvc`).
2. In claude.ai, open the connector's page and refresh its tools, or disconnect and connect it
   again, so new and renamed tools appear. Check **Tool permissions** afterwards.
3. Run `workbench web-skill` again and replace the uploaded skill.

Between the two updates the tools answer `Not found`; nothing is changed.

## Undo, revoke and rotate

| Goal | How |
| :--- | :--- |
| Undo one change | On the laptop, `workbench history <project>` lists recent commits with their SHAs; `workbench undo <sha>` reverts the `web(...)` commit in `workbench-data` and pushes. The dashboard picks it up on its next sync |
| Bring back something deleted | Ask the chat to restore it, or use the dashboard's bin or `workbench restore <id>` for a project or learning path |
| Stop claude.ai using it | Remove the connector in claude.ai (**Customize > Connectors**, connector menu, **Remove**) |
| Revoke every token now | github.com **Settings > Applications > Authorized OAuth Apps > Workbench connector > Revoke**: the connector's account check fails within 5 minutes (the cache) and every request gets 401 |
| Sign everyone out and wipe state | Set a new `WORKBENCH_MCP_SECRET_KEY` and `docker compose up -d`; optionally `docker compose down -v` first to delete the old store |
| Rotate the GitHub client secret | Generate a new secret on the OAuth app, put it in `.env`, `docker compose up -d`, then delete the old secret on GitHub. Existing sign-ins keep working |
| Change the allowed account | Set `WORKBENCH_MCP_ALLOWED_GITHUB_ID` and restart; tokens of the previous account stop working at once (the id is checked on every request) |
| Cut the connector off the dashboard | Empty `WORKBENCH_AGENT_SOCKET` in the dashboard's `.env` and `docker compose up -d` there (no socket, no access), or `docker compose down` as `mcpsvc` |

## Limits and failure modes

- **Dashboard down or restarting**: tools answer that the dashboard is not reachable and that
  nothing was changed. The socket directory is mounted rather than the socket file, so a
  recreated socket is picked up without restarting the connector.
- **GitHub API unavailable**: new sign-ins fail and, once the 5-minute cache runs out, tool calls
  get 401 until GitHub answers again.
- **Anthropic changes its outbound IPs**: the WAF rule blocks the connector; update the rule from
  Anthropic's page.
- **A stolen claude.ai token** (the JWT) works until the GitHub grant is revoked or the key is
  rotated, and only for the tools above; every change it makes is a revertable commit.
- **Prompt injection**: text in a page or file can make the model call the write tools. Nothing it
  can do is permanent: every change is a commit, cards go to the bin and items can be restored.
  The skill limits what it records and deletes, and claude.ai's per-tool approval ([set here](#add-the-connector-in-claudeai))
  asks before a delete.

## How it is secured

```
claude.ai (Anthropic's servers)          owner's browser (sign-in only)
          │ HTTPS                                   │ HTTPS
          ▼                                         ▼
  Cloudflare: IP allowlist rule + rate-limit rule (mcp.<domain>)
          │
          ▼  Cloudflare Tunnel (outbound-only connection from the home server)
  ┌────────────────── rootless Docker of user mcpsvc (uid 1001) ──────────────────┐
  │  cloudflared ──► workbench-web network ──► workbench-mcp :8000               │
  │                                             (GitHub login, one account)       │
  └──────────────────────────────────────────────────│────────────────────────────┘
                                                     │ Unix socket /agent/agent.sock (0600, uid 1001)
                                                     ▼
                                     dashboard server: restricted agent API
                                                     │ git commit "web(...)", push
                                                     ▼
                                               workbench-data repo
```

### Layers

Each layer limits what the next one can be asked to do:

| Layer | What it does | What it stops |
| :--- | :--- | :--- |
| **Cloudflare WAF rule** | Lets only Anthropic's published outbound IP ranges reach the hostname, except the three browser sign-in paths | Scanners and anyone else on the internet reaching the MCP and token endpoints |
| **Cloudflare rate-limit rule** | Caps requests per IP | Brute force and floods against the sign-in pages |
| **Cloudflare Tunnel** | `cloudflared` dials out to Cloudflare; no port is opened on the router or the host | Direct connections to the home server |
| **GitHub login (OAuth)** | Every MCP request needs a token issued after a GitHub sign-in, and only the GitHub account whose numeric id is `WORKBENCH_MCP_ALLOWED_GITHUB_ID` gets one | Use by anyone but the owner, even through Anthropic's IPs |
| **Rootless container as `mcpsvc`** | Container root is host uid 1001, an unprivileged user; read-only root filesystem, all capabilities dropped, `no-new-privileges`, memory/CPU/process limits | A compromised server process gaining host privileges or filling the host |
| **Host firewall for uid 1001** | nftables drops everything `mcpsvc` sends to private address ranges and redirects its DNS to 1.1.1.1 | The container reaching the LAN, the dashboard's HTTP port, the router, or Tailscale |
| **Socket-only path to the dashboard** | The only way to the dashboard is a Unix socket file, mode 0600, owned by uid 1001 | Anything other than `mcpsvc`'s processes talking to the agent API |
| **Restricted agent API** | Reads and search, item changes, suggestions, new projects and learning paths, deletes that can be restored; every input validated; ids checked against the slug pattern | Permanently deleting, emptying the bin, moving or renaming anything, or reaching any other dashboard route |
| **`web(...)` commits** | Every write is its own commit in `workbench-data`, labelled `web(<project>/<item>): ...` | Silent changes: every edit can be reviewed and reverted with git |

The container holds no GitHub deploy key and has no repository access: the dashboard does the
committing. The GitHub OAuth app it uses only reads the signed-in account's profile
(`read:user`) to learn its id.

### The host firewall

The file deployed on the home server, `/etc/nftables.d/mcpsvc-egress.nft`:

```
table inet mcpsvc_egress
delete table inet mcpsvc_egress
table inet mcpsvc_egress {
  set private_v4 { type ipv4_addr; flags interval
    elements = { 10.0.0.0/8, 100.64.0.0/10, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16 } }
  set private_v6 { type ipv6_addr; flags interval; elements = { fc00::/7, fe80::/10 } }
  chain dns_redirect { type nat hook output priority dstnat; policy accept;
    meta nfproto ipv4 meta skuid 1001 udp dport 53 dnat ip to 1.1.1.1
    meta nfproto ipv4 meta skuid 1001 tcp dport 53 dnat ip to 1.1.1.1 }
  chain output { type filter hook output priority filter; policy accept;
    meta skuid != 1001 accept
    ct state established,related accept
    ip daddr @private_v4 limit rate 6/minute log prefix "mcpsvc-blocked: "
    ip daddr @private_v4 counter drop
    ip6 daddr @private_v6 limit rate 6/minute log prefix "mcpsvc-blocked: "
    ip6 daddr @private_v6 counter drop }
}
```

A oneshot systemd unit, `mcpsvc-egress.service` (`Before=user@1001.service`), loads it at boot,
so the rules are in place before `mcpsvc`'s rootless Docker starts. Rootless Docker's traffic
leaves the host as uid 1001, so the rules cover the containers too. Public destinations stay
open: the connector's GitHub calls (the OAuth code exchange at `github.com` and the account check
at `api.github.com`) and the tunnel's connection to Cloudflare are allowed. Blocked attempts
show in the kernel log with the prefix `mcpsvc-blocked:`.

The Unix socket is not network traffic, so the firewall does not affect it.

### Sign-in flow (which URLs are hit)

The connector URL is `https://mcp.example.com/mcp`. FastMCP's OAuth proxy acts as the
authorization server claude.ai talks to, and GitHub is the identity provider behind it.

| Step | Request | From |
| :--- | :--- | :--- |
| 1 | `POST /mcp` without a token → `401` with `WWW-Authenticate: Bearer resource_metadata=".../.well-known/oauth-protected-resource/mcp"` | Anthropic |
| 2 | `GET /.well-known/oauth-protected-resource/mcp`, then `GET /.well-known/oauth-authorization-server` | Anthropic |
| 3 | Client identity: claude.ai's Client ID Metadata Document (advertised as supported), or `POST /register` (dynamic client registration); only claude.ai's callback URLs are accepted | Anthropic |
| 4 | `GET /authorize?...&code_challenge=...` (PKCE S256) → the connector's **consent page** `/consent` | Browser |
| 5 | Consent approved → `github.com/login/oauth/authorize` → GitHub sign-in → `GET /auth/callback` | Browser |
| 6 | The connector exchanges GitHub's code at `github.com` (server to server), then redirects the browser to `https://claude.ai/api/mcp/auth_callback` | Browser |
| 7 | `POST /token`: the connector checks the GitHub account's id; any other account gets `invalid_grant` and no token | Anthropic |
| 8 | `POST /mcp` with `Authorization: Bearer <token>` for every tool call; each request re-checks the GitHub grant and the account id (answer cached for 5 minutes) | Anthropic |

Steps 4–6 come from the owner's browser, not from Anthropic, which is why the WAF rule in
[the Cloudflare setup](#cloudflare) exempts `/authorize`, `/consent` and `/auth/callback`.

### Tokens and restarts

- The token claude.ai holds is a JWT signed with a key derived from `WORKBENCH_MCP_SECRET_KEY`.
  It only points at a record in the connector's store; the GitHub token never leaves the server.
- The store (client registrations and the GitHub tokens, encrypted with a key also derived from
  `WORKBENCH_MCP_SECRET_KEY`) lives in the `state` volume at `/state/oauth-proxy/`.
- With the same key and volume, a restart or image update keeps everyone signed in. A new key
  signs everyone out and starts an empty store.
- GitHub OAuth app tokens do not expire and come without refresh tokens, so the connector's
  tokens last a year; revoking the grant on GitHub ends them earlier ([Undo, revoke and rotate](#undo-revoke-and-rotate)).
- The MCP endpoint is stateless (no session kept in memory), so a restart does not break a chat
  that is already connected.
