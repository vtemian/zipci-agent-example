# Run a pull request through ZipCI from the terminal

[zipci.toml](zipci.toml) defines two jobs. The first writes a build artifact.
The second reads it and checks [status.txt](status.txt). This example changes
the file to force a failure, retries the failed job and then fixes the pull
request. The driver checks the output of each job and its GitHub status.

The [manual workflow](.github/workflows/smoke.yml) defaults to the pinned public
[ZipCI revision](https://github.com/vtemian/zipci/commit/26e2105d8961740e4beaf57812bfc22a9a0cdb59)
on an ephemeral Ubuntu KVM runner. [smoke.sh](smoke.sh) starts the service,
discovers this repository, compares the preview with the committed pipeline
and approves its digest. [monitor.py](monitor.py) coordinates the live test.

Only the repository owner can run this example on `main`. The owner must
also open and update the same-repository PR. A fork needs its own reviewed
workflow guard, repository name and numeric owner ID in the workflow, monitor
and tests. Do not relax these checks to run untrusted code.

The job uses Ubuntu 24.04 with KVM and an expiring Actions token. It
installs the [Cloudflare package](https://pkg.cloudflare.com/), starts
an unprivileged [Quick Tunnel](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)
and verifies the public route before requesting a hook. Only the signed
webhook path reaches ZipCI. The operator keeps webhook administration
permissions locally. No GitHub personal token goes into Actions.

## Dispatch

Use Bash and a clean copy of `main`. Review the exact public ZipCI commit
before dispatch. The runner installs this binary with sudo. Only override
`zipci_sha` with another reviewed full commit ID from that repository.
Keep the private key file until the hook has been removed. Verify there is no
existing secret named `ZIPCI_EXAMPLE_WEBHOOK_KEY` or running smoke job.

```bash
repo=vtemian/zipci-agent-example
gh secret list -R "$repo"
gh run list -R "$repo" -w smoke.yml -L 3
base=$(gh api "repos/$repo/commits/main" --jq .sha)
umask 077
private=$(mktemp -d) || exit 1
openssl rand -hex 32 | tr -d '\n' > "$private/key"
gh secret set ZIPCI_EXAMPLE_WEBHOOK_KEY -R "$repo" < "$private/key"
gh workflow run smoke.yml -R "$repo" --ref main -f zipci_sha=26e2105d8961740e4beaf57812bfc22a9a0cdb59
gh run list -R "$repo" -w smoke.yml -L 3 --json databaseId,headSha,status,url
```

Set `run` to the new run ID. Poll the following status on the **repository
base SHA** every few seconds. Each request for operator input expires
after five minutes. Every fresh dispatch has attempt 1.

```bash
context="zipci/smoke-$run-1"
gh api "repos/$repo/commits/$base/statuses" |
  jq --arg c "$context" 'map(select(.context == $c)) | max_by(.id) | {state,description,target_url}'
```

## Register and exercise the hook

When the status says `register hook`, set `url` to that status's
`target_url`. Confirm the URL is an HTTPS Quick Tunnel with the exact
path `/github/demo`. Create a JSON webhook for pull requests only.
Keep shell tracing and HTTP debug output disabled.

```bash
[[ $url =~ ^https://[a-z0-9-]+\.trycloudflare\.com/github/demo$ ]] &&
hook=$(jq -n --rawfile secret "$private/key" --arg url "$url" \
  '{name:"web",active:true,events:["pull_request"],
    config:{url:$url,content_type:"json",secret:$secret,insecure_ssl:"0"}}' |
  gh api -X POST "repos/$repo/hooks" --input - --jq .id)
printf 'Hook %s\n' "$hook"
```

- Wait for `open PR (hook ID)` and match the exact hook ID. If the
  automatic ping failed, inspect the delivery status and use
  `gh api -X POST "repos/$repo/hooks/$hook/pings"` to ping again.
- Create a branch `codex/smoke-$run` from `$base`. Change only
  `status.txt` to `fail` with a trailing newline. Check and review
  the staged diff, commit, push, then use `gh pr create` against
  `main`. Open a ready PR because ZipCI ignores drafts.
- Wait for `fix PR N` matching this PR. The job must first see two
  failures for that SHA, including a failed-only retry.
- Restore `status.txt` to `pass` with a trailing newline. Check,
  review, commit and push to the same branch. Wait for
  `confirmed PR N` and a successful workflow conclusion.

## Inspect evidence and clean up

```bash
gh run view "$run" -R "$repo" --log
gh api "repos/$repo/hooks/$hook/deliveries" --jq '.[] | [.event,.action,.status_code]'
gh api "repos/$repo/commits/$head/statuses" --jq '.[] | select(.context=="zipci/pull-request") | [.sha,.state]'
```

Check the last command with `head` set to each PR revision. Look for
the two failure publications and final success. The Actions log shows
the provisioned profile, CLI steps, verified job output, retry ID and
run SHAs. If setup failed before publishing a status, inspect
`gh run view "$run" -R "$repo" --log-failed`.

On success or failure, remove only this test's hook and secret and the
private key you created. Record the run and PR links before finishing.

```bash
[[ ${hook:-} =~ ^[0-9]+$ ]] && gh api -X DELETE "repos/$repo/hooks/$hook"
gh secret delete ZIPCI_EXAMPLE_WEBHOOK_KEY -R "$repo"
rm -- "${private:?}/key"
rmdir -- "$private"
```

## Local checks

With Python 3 and nginx installed, run `python3 -B -m unittest -v` to
exercise the operator protocol and the webhook proxy. These tests use ports
8080 and 18080 on loopback. Run `shellcheck smoke.sh` and `actionlint`
after editing the workflow.
