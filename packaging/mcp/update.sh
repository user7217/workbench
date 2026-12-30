#!/usr/bin/env bash
# Builds and starts the claude.ai connector, for the first install and for every update.
# Run as the connector's own user (docs/web-connector.md, "Build and run"), after the dashboard has
# been updated: the two must run the same version.
#
# The image is built with `docker build --network host` instead of `docker compose build`. The
# connector's user cannot reach private addresses, which can include the DNS server Docker gives
# to build containers, and the `dns:` entry in compose.yml only applies to the running container.
# (`network: host` in compose.yml is not an option: Compose releases before the fix for
# docker/compose#14345 can refuse it.) Only the build uses the host's network.
set -euo pipefail

# In a function, so that bash has read all of it before `git pull` may replace this file
main() {
    cd "$(dirname "${BASH_SOURCE[0]}")/../.."
    git pull --ff-only
    docker build --network host -f packaging/mcp/Dockerfile -t workbench-mcp:local .

    cd packaging/mcp
    docker compose up -d --no-build

    local check="import urllib.request as u; u.urlopen('http://127.0.0.1:8000/.well-known/oauth-authorization-server', timeout=4)"
    local tries=0
    until docker exec workbench-mcp python -c "$check" >/dev/null 2>&1; do
        tries=$((tries + 1))
        if [ "$tries" -ge 20 ]; then
            echo "The connector did not start. Its log:" >&2
            docker compose logs --tail 20 workbench-mcp >&2
            exit 1
        fi
        sleep 2
    done
    echo "The connector is running: $(docker exec workbench-mcp workbench --version)"

    if [ "$(docker network inspect workbench-web --format '{{len .Containers}}')" -lt 2 ]; then
        echo "Warning: the tunnel is not on the workbench-web network, so claude.ai gets a 502." >&2
        echo "Fix: docker network connect workbench-web <cloudflared container>" >&2
        exit 1
    fi
}

main "$@"
