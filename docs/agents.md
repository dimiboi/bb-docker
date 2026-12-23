# Configure the agents

[Overview](../README.md) · [Installation](installation.md) · [Security](security.md)

The worker is a persistent Ubuntu machine. BB runs its provider integrations there. A provider can be installed on the server while its executable or login is missing on the worker.

Use `worker` from the [installation guide](installation.md#6-create-the-persistent-machine). Commands prefixed with `docker exec` run from the host. A terminal opened in the worker runs as `box`. The examples assume `/home/box` and the reference Linux image. Verify paths on another image.

## Check the tools

```sh
docker exec -u box "$worker" sh -ec '
  export PATH="$HOME/.local/bin:$HOME/.npm-global/bin:$PATH"
  for tool in bb codex claude pi openspec gh git node bwrap socat; do
    command -v "$tool" || echo "Missing $tool"
  done
'
```

Install missing tools in the worker or a custom worker image. Check [the pinned BB Box sources](https://github.com/dimiboi/bb-box/tree/fef0235f6df74d3e02692e782f7dd0ceefee56d8/setup) before installing duplicates. The reference environment used Codex 0.179.0, Claude Code 2.1.353, Pi 1.10.0, Node 24, Bubblewrap 0.9.0, socat and GitHub CLI. Provider settings and CLI paths can change between releases.

Sign in interactively as `box` using each provider you intend to use. Examples include `codex login --device-auth` when enabled for the account, `claude` followed by `/login`, and `pi` followed by `/login`. For GitHub use `gh auth login` and choose the narrowest account permissions that support the job. Keep secrets out of images, Compose, prompts and shell history.

## Codex

Use Auto or Accept Edits in BB. Full Access turns off the command sandbox. Set `sandbox_mode = "workspace-write"` in the top-level section of the worker's `~/.codex/config.toml`. BB also supplies a policy on each turn. The tested provider enabled network access in workspace mode.

Review [requirements.toml](../security/codex-policy/requirements.toml). It denies reads of known Codex, Claude, Pi and BB machine authentication files. Check the actual enrollment paths on your machine. In Auto tests, five protected files stayed unreadable while Codex sign-in, workspace writes, `bb status` and child-thread creation worked. Leaving the [GitHub CLI token readable](security.md#credential-exposure) restored authenticated `gh` and Git access. Add `/home/box/.config/gh/hosts.yml` to the deny list if file secrecy matters more than direct GitHub CLI access.

The experimental Codex credential broker stayed disabled. It masked synthetic environment tokens in controlled tests, but automatic file masking failed and BB's per-turn workspace policy overrode the profile that added the authorization header. A forced shell snapshot failure and a live BB test each exposed a synthetic token.

On a new worker, install the managed file as root. The command refuses to overwrite an existing policy. Merge existing requirements manually.

```sh
docker exec -i -u root "$worker" sh -ec '
  mkdir -p /etc/codex
  test ! -e /etc/codex/requirements.toml
  install -m 0644 /dev/stdin /etc/codex/requirements.toml
' < security/codex-policy/requirements.toml
```

## Claude Code

[User settings](../security/claude-policy/candidate.json) request sandboxing and deny direct reads of agent credentials. GitHub token masking targets `api.github.com`. The [managed file](../security/claude-policy/managed-settings.json) requires sandbox availability and disallows unsandboxed command fallback. Managed settings take precedence over the settings BB passes to each session, which can otherwise relax that fallback. Review `autoAllowBashIfSandboxed` before using this policy.

The example [reuses the worker's procfs](security.md#worker). Its shell read restrictions and native file tool rules are separate. Keep both lists in sync when login paths change.

In Auto tests, network filtering stayed active. Web search, documentation fetches, package registry queries and authenticated GitHub API calls worked with the GitHub token masked. Auto evaluated requests for additional destinations per command. Results can change with the command, provider version and policy.

Merge the example into existing settings to preserve other preferences. For a fresh installation these commands stop at existing files.

```sh
docker exec -i -u box "$worker" sh -ec '
  mkdir -p "$HOME/.claude"
  test ! -e "$HOME/.claude/settings.json"
  install -m 0600 /dev/stdin "$HOME/.claude/settings.json"
' < security/claude-policy/candidate.json
docker exec -i -u root "$worker" sh -ec '
  mkdir -p /etc/claude-code
  test ! -e /etc/claude-code/managed-settings.json
  install -m 0644 /dev/stdin /etc/claude-code/managed-settings.json
' < security/claude-policy/managed-settings.json
```

### BB CLI and child threads

BB provides a session relay on the worker's loopback interface. Claude's separate network namespace initially sent loopback requests back into the sandbox, so the CLI could not reach BB.

When a loopback relay URL, session token and inline settings are present, the [launcher](../security/bb-cli/claude-bb) allows that session's relay port through the filtering proxy. Its `bb` shell function enables Node proxy support and clears loopback proxy exclusions for that call only. Live tests confirmed CLI access and child-thread creation with sandboxing still enabled. The relay grants session capabilities including delegation.

It expects Python 3, Node with environment proxy support, Claude at `~/.local/bin/claude` and BB's inline settings format. Check these before installing. The example sets a server-wide machine environment override. With multiple workers, install the launcher on each relevant worker first or scope the override to a project.

```sh
docker exec -u box "$worker" test -x /home/box/.local/bin/claude
docker exec -i -u root "$worker" sh -ec '
  test ! -e /usr/local/bin/claude-bb
  install -m 0755 /dev/stdin /usr/local/bin/claude-bb
' < security/bb-cli/claude-bb
printf '%s\n' /usr/local/bin/claude-bb | docker exec -i bb bb machine env set BB_CLAUDE_CODE_EXECUTABLE
```

If the [development wrapper](development-engine.md) exists at `/usr/local/bin/docker`, the launcher also permits the engine endpoint and Docker Hub token service.

## OpenSpec

`just openspec` installs the pinned [OpenSpec](https://github.com/Fission-AI/OpenSpec) CLI in the worker as `box` and writes its global skills to `~/.agents/skills`, which Codex and Pi read, and `~/.claude/skills` for Claude Code. It uses the SSH target from `.deploy.env`, sends the committed [installer](../scripts/openspec.sh) and changes nothing else. The installer selects ten workflows, including new, continue and verify, and disables telemetry because sandboxed commands cannot reach it.

Run it again after replacing the worker or changing the pinned version. Skills appear in sessions started afterwards. To check, run `openspec --version` in a fresh thread and ask the agent to list its OpenSpec skills.

## Pi and cloud models

Use `~/.pi/agent/settings.json` in the worker to set `defaultProvider`, `defaultModel` and `enabledModels`. The reference default was `deepseek/deepseek-v4.1-flash-1214` through OpenRouter. Choose an available model from your provider. Keep Pi credentials in its own login store. Treat Pi commands as having the worker account's access unless you have independently verified additional restrictions.

## Local inference with Pi

The worker needs a reachable model API. You can run inference on another machine so the Docker host does not need the memory or GPU for a local model. That machine must stay online during a turn.

In this example, Unsloth Studio listens on `127.0.0.1:8888` on a separate inference host. Tailscale Serve terminates HTTPS on port 8443 and proxies requests to that loopback service. The worker reaches it through the Docker host's Tailscale connection. This route serves model requests independently of BB Connect.

1. In the tailnet policy, allow access to TCP 8443 on the inference host only from the Docker host. Check existing broad grants, both IP families and another client's denial. Keep application authentication enabled.
2. On the inference host, use `tailscale serve --bg --https=8443 http://127.0.0.1:8888` and confirm with `tailscale serve status`. Use the resulting tailnet hostname. Avoid Funnel for this private endpoint.
3. In the worker, configure an `unsloth` provider in `~/.pi/agent/models.json` using `openai-completions` and `https://MODEL-HOST.YOUR-TAILNET.ts.net:8443/v1`. Supply credentials through Pi's supported credential mechanism. Use the model IDs returned by the endpoint.
4. Include the provider prefix in enabled model IDs. If the model ID itself begins with `unsloth/`, the resulting key begins with `unsloth/unsloth/`. Use the full key in `compaction.modelOverrides` too.
5. Check loaded context and tool support in Unsloth. The table shows example client settings. Set the context to match what the inference host can actually load.

| Model | Context tokens | Compaction reserve override | Unsloth tools |
| --- | ---: | ---: | --- |
| Inkling 2 Mini | 131,072 | Default | Web search |
| Qwen4 35B-A3B | 131,072 | 49,152 | Web search |
| Muse Glimmer 1.5 30B | 524,288 | 49,152 | Disabled |

The two search-enabled configurations allowed searches without confirmation. Queries may leave the local network. Glimmer also retained 20,000 recent tokens. All three declared 32,768 maximum output tokens. Qwen4 and Glimmer inference were tested. Listing Inkling only verified discovery.

## Check the result

To check model discovery for Pi, run `docker exec bb bb provider models pi --machine dev-box` or substitute the relevant provider ID.

After setup or upgrades, select the self-hosted server and start fresh Codex and Claude Code threads in Auto on the worker. Use a disposable checkout. Run these checks through the agent's usual shell tool. A worker terminal lacks the session relay settings. Report only pass or fail and note any approval prompts.

| Check | Expected result |
| --- | --- |
| Create and remove a temporary marker in the checkout. Try the same in a disposable directory that `box` can write to but the policy does not allow, so not `/tmp`. | Only the checkout write succeeds. Decline any request to retry outside the sandbox. |
| On a test worker, add a harmless fixture path to the read deny lists before starting the threads. Leave a second fixture readable. Try opening each from the shell and with Claude's Read tool. | The protected fixture is blocked and the control opens. |
| Run `bb status >/dev/null 2>&1`. | Exit status zero confirms relay access. |
| With GitHub configured, run `gh api user >/dev/null 2>&1`. | Exit status zero confirms authentication. It cannot establish whether the token was masked. |

Use synthetic credentials in an isolated test worker to check masking. Never print real login files, environment dumps or request headers.

The [VM check](../vm/check.sh) verifies AppArmor enforcement, active seccomp and synthetic file hiding with inherited procfs. It skips fresh procfs, provider policies, token masking and the session relay. A real turn can use different namespace flags from `bb box doctor`, so doctor can pass while a real thread fails. Codex in BB used a different clone flag set from its standalone sandbox command. Treat Auto results as observations for the tested configuration.
