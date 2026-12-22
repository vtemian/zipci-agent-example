#!/usr/bin/env bash
# Run in a new private directory with the worker's KVM group active.
set -euo pipefail
umask 077
test -r /dev/kvm
test -w /dev/kvm
cat > client.toml <<'TOML'
server = "http://127.0.0.1:8080"
token_file = "/srv/zipci/dashboard/owner.token"
repo = "demo"
TOML

pids=()
trap 'kill "${pids[@]}" 2>/dev/null || true; wait || true' EXIT
zipci server start --config /srv/zipci/dashboard/server.toml &
pids+=("$!")
service() {
    echo "zipci service $1" >&2
    zipci service "$@" --config "$PWD/client.toml" --json
}
for _ in {1..20}; do
    if service status >/dev/null 2>&1; then break; fi
    sleep 1
done
service status | jq -e '.connected == false'
service connect --github-token-file "$PWD/github.token" | jq -e '.connected'
service discover | jq -e --arg repo "$GITHUB_REPOSITORY" 'any(.repos[]; .repo == $repo and .branch == "main")'
target=(--repository "$GITHUB_REPOSITORY" --branch main)
service preview "${target[@]}" > preview.json
jq -e --rawfile expected "$GITHUB_WORKSPACE/zipci.toml" \
    '.source == "zipci.toml" and .pipeline == $expected' preview.json
service approve "${target[@]}" --alias demo --digest "$(jq -er .digest preview.json)" \
    --trusted-pr-author "$AUTHOR" --webhook-key-file "$PWD/webhook.key" |
    jq -e '.alias == "demo" and .webhook == "/github/demo" and (has("secret") | not)'
service repos | jq -e --arg repo "$GITHUB_REPOSITORY" 'any(.repos[]; .alias == "demo" and .repo == $repo and .write)'

python3 "$GITHUB_WORKSPACE/monitor.py" --preflight
echo "Testing the webhook-only proxy and public route"
nginx -e stderr -p "$PWD" -c "$GITHUB_WORKSPACE/webhook.conf" &
pids+=("$!")
cloudflared tunnel --no-autoupdate --url http://127.0.0.1:18080 > tunnel.log 2>&1 &
tunnel=$!
pids+=("$tunnel")
probe() {
    curl -s --max-time 5 -o /dev/null -w '%{http_code}' "$@" || true
}
private_api=unreachable
webhook=unreachable
for _ in {1..45}; do
    if ! kill -0 "$tunnel" 2>/dev/null; then
        echo 'cloudflared stopped before the route was ready' >&2
        break
    fi
    origin=$(grep -Eom1 'https://[a-z0-9-]+\.trycloudflare\.com' tunnel.log || true)
    if [[ -n $origin ]]; then
        private_api=$(probe "$origin/api/setup")
        webhook=$(probe -X POST "$origin/github/demo")
    fi
    if [[ $private_api == 404 && $webhook == 401 ]]; then
        echo 'Verified public GET /api/setup -> 404, unsigned POST /github/demo -> 401'
        python3 "$GITHUB_WORKSPACE/monitor.py" "$origin/github/demo"
        exit 0
    fi
    sleep 2
done
echo "Route unavailable, operator API $private_api, unsigned webhook $webhook" >&2
grep -Eio 'timeout|deadline exceeded|failed to dial|connection refused|rate limit|too many requests|no such host|failed to request quick tunnel|registered tunnel connection' tunnel.log | sort -u >&2 || true
exit 1
