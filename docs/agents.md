# Configure the agents

[Overview](../README.md) · [Installation](installation.md) · [Security](security.md)

The worker is a persistent Ubuntu machine. BB runs its provider integrations there. A provider can be installed on the server while its executable or login is missing on the worker.

Use `worker` from the [installation guide](installation.md#identify-the-worker). Commands prefixed with `docker exec` run from the host. A terminal opened in the worker runs as `box`. The examples assume `/home/box` and the reference Linux image. Verify paths on another image.

## Check the tools

On managed deployments, `just status` reports the controller, BB Box revision, worker image ID and provider CLI versions. A missing command or unrecognized version appears as `unavailable`. Check the executable and sign-in on the worker before relying on that provider.

```sh
docker exec -u box "$worker" sh -ec '
  export PATH="$HOME/.local/bin:$HOME/.npm-global/bin:$PATH"
  for tool in bb codex claude pi gh git node fnm openspec bwrap socat; do
    command -v "$tool" || echo "Missing $tool"
  done
'
```

For deployment-owned tools, update and rebuild the image. BB updates its machine app and the Claude Code, Codex and Pi CLIs in the persistent home. The image seeds these tools on first use. Check their actual versions after each rebuild. Check [the pinned BB Box sources](https://github.com/ahkohd/bb-box/tree/13c8c97161fb68593b27b8a06bd02baf22eddbe4/setup) before installing duplicates. The reference environment used Codex 0.179.0, Claude Code 2.1.353, Pi 1.10.0, Bubblewrap 0.9.0, socat and GitHub CLI. Provider settings and CLI paths can change between releases.

The [worker build](../worker/prepare_build.py) seeds Claude Code 2.1.353 on both architectures using checksums from [Anthropic's signed manifest](https://downloads.claude.ai/claude-code-releases/2.1.353/manifest.json). BB Box's 2.1.341 seed ignores the Docker engine's TLS exclusion. On an existing home check the BB-managed version and verify [Docker access](development-engine.md) from a sandboxed Claude command. Review this pin when updating BB Box.

### Node runtimes and fnm

The worker keeps BB's host daemon and CLI on the image's bundled Node 24.21.0 at `/usr/local/bin/node`. `/usr/local/bin/fnm` is an image-owned wrapper that exports `FNM_DIR=/opt/fnm` and runs the pinned fnm 1.39.0 binary. The root-owned, read-only `/opt/fnm` installation contains pinned Node.js v26.15.1 with the default alias. Agents resolve Node 26 through the managed `$HOME/.local/bin/{node,npm,npx}` symlinks first on the agent PATH; `/etc/profile.d/fnm.sh` also helps login shells. This does not change the Node 24 runtime used by the BB daemon or CLI.

In a fresh agent shell, `fnm current` and `node --version` should both print `v26.15.1`. When the shell has no fnm session, the wrapper uses the image's default alias for `fnm current`. A shell initialized with `fnm env` keeps its own selection.

Node 26 uses an image-owned npmrc that keeps the global prefix at `/home/box/.npm-global`, so existing `pi` and OpenSpec installations remain visible. Agents cannot install or change Node versions in `/opt/fnm`. Rebuild the image for runtime upgrades. The worker preserves existing user copies of fnm and Node tools. No runtime installation or network access is needed at container start.

Sign in interactively as `box` using each provider you intend to use. Examples include `codex login --device-auth` when enabled for the account, `claude` followed by `/login`, and `pi` followed by `/login`. For GitHub use `gh auth login` and choose the narrowest account permissions that support the job. Keep secrets out of images, Compose, prompts and shell history.

BB's GitHub plugin runs in the controller, not on the worker. Deployment copies the worker's `gh` login file to the controller, so one `gh auth login` on the worker serves both, and it reloads the plugin after a change. Install and enable the plugin in BB yourself, and list the repositories it should watch in its Extra repositories setting. Deployment does not validate the token against GitHub, so the plugin reports its own status. See [the controller login lines](operations.md#github-login-on-the-controller) for what `just status` prints.

## OpenSpec and Chrome

The managed image provides OpenSpec 2.3.0 at `/usr/local/bin/openspec`. The build generates ten skills under `/usr/local/share/openspec/skills`. Startup links missing entries into `~/.agents/skills` and `~/.claude/skills` as `box`. Existing personal skills take precedence.

An older standalone installation can take precedence over the image on PATH. At startup, [the worker](../worker/link-tools.sh) recognizes the standalone Linux x64 OpenSpec 2.3.0 executable by checksum. It saves that exact `~/.local/bin/openspec` as `openspec.bbbox-legacy` alongside it and links the original path to the managed launcher. It leaves other executables, symlinks and existing backups alone.

Check `readlink -f "$(command -v openspec)"` in an agent shell. If another installation takes precedence, use `/usr/local/bin/openspec` for the pinned CLI. From the deployed `current/` directory, run `docker exec -i -u box "$worker" bash -s < worker/check.sh` to check the actual binaries, skills, policies and sandboxed browser.

### Browser Automation on the NAS

The managed controller enables Browser Automation and publishes the [routing instructions](../config/worker-agents.md). For trusted pages without an attached desktop, use the current thread's host ID from `.thread.environment.hostId` in `bb status --json`. This still works after a machine rename. If the thread has no host, ask which machine to use. Honor an explicit target and stop if it is unavailable.

Replace `<host-id>` with the selected ID and `<session-id>` with the ID returned by `open`. Close the session when finished.

```sh
bb browser-automation open --backend local --headless --machine <host-id> --json
bb browser-automation run <session-id> --script 'const p = await browser.getPage("main"); await p.goto("data:text/html,<h1>Browser ready</h1>"); await p.snapshot()' --json
bb browser-automation close <session-id> --json
```

Replace the ID placeholders before running the commands. Outside a thread, pass the same `--thread <thread-id>` to each command. The plugin starts local Chrome with `--no-sandbox`. Never add the flag yourself. Use a verified sandboxed browser for untrusted pages. The [standalone Chromium check](security.md#worker) verifies a different launch path.

**NAS firewall prerequisites.** Check the actual worker subnet with `docker network inspect bb_default`. The worker needs the internal controller route to `bb.local:38886`, DNS to its configured resolver (UDP and TCP 53), and outbound HTTPS (TCP 443) for the first runtime install. That install needs the npm registry and signature verification services, GitHub releases and their asset redirects (including `registry.npmjs.org`, `github.com` and `release-assets.githubusercontent.com`). Allow the destinations and ports needed by the intended sites. BuildKit can use a different bridge. On UGOS, check forwarded traffic from the relevant Docker subnets and the order of rules before a final drop. A successful request from the NAS host alone does not test that path. Keep the controller published on loopback and leave inbound browser debugging and Docker ports closed. These prerequisites concern the outer worker and builder, separate from the development engine’s egress policy.

### Optional Mac desktop

1. [Pair BB Desktop](installation.md#4-connect-a-client) with the NAS controller and select that server. Check `bb machine list --json` on that server for a connected Mac. Client pairing alone does not establish a machine enrollment.
2. If the Mac is missing, use **Settings → Machines → Add machine → Manual machine setup** on the NAS server. Choose a route reachable from the Mac, such as BB Connect when available. Run the generated private enrollment command on the Mac and keep its token out of logs. The default direct machine URL `http://bb.local:38886` is Docker-only. If the enrollment offers only that address, arrange a reachable private route before proceeding. Any change to the shared direct URL belongs in [controller configuration](../config/controller.json) and must preserve worker connectivity.
3. Keep BB Desktop open and the Mac awake. Use the connected Mac’s machine ID with `bb browser instances --host <mac-id> --json`. For a listed window, run `bb browser-automation open --backend desktop --machine <mac-id> --desktop <instance-id> --json`. This opens a new tab in the desktop profile and may use signed-in cookies. Confirm the profile and sandbox before use. If there is no matching instance, desktop control is unavailable. Do not switch an explicitly requested session to a different host or mode.

## Codex

Use Auto or Accept Edits in BB. Full Access turns off the command sandbox. Set `sandbox_mode = "workspace-write"` in the top-level section of the worker's `~/.codex/config.toml`. BB also supplies a policy on each turn. The tested provider enabled network access in workspace mode.

The managed [Codex policy](../security/codex-policy/requirements.toml) denies reads of the Codex, Claude, Pi and BB machine credentials. Use exact paths. On Linux, Codex 0.180.0 expanded the former BB wildcard through unrelated live worktrees. A disappearing `.agents` entry aborted sandbox construction during instruction discovery. A concurrent Codex command finished in that directory within a millisecond of the error. The logs do not identify which process removed the entry. A retry used a new session with the wildcard still installed. See [Codex issue 55621](https://github.com/openai/codex/issues/55621).

The reference image reserves the active `bb.local-38886` endpoint and the loopback directory seeded by BB Box. Follow the [enrollment checks](operations.md#worker-enrollment) before changing either. In Auto tests, Codex sign-in, workspace writes, `bb status` and child-thread creation worked with credential denials. Leaving the [GitHub CLI token readable](security.md#credential-exposure) restored authenticated `gh` and Git access. Claude Code's policy leaves it readable too. Add `/home/box/.config/gh/hosts.yml` to the Codex deny list if file secrecy matters more than direct GitHub CLI access.

The experimental Codex credential broker stayed disabled. It masked synthetic environment tokens in controlled tests, but automatic file masking failed and BB's per-turn workspace policy overrode the profile that added the authorization header. A forced shell snapshot failure and a live BB test each exposed a synthetic token.

## Claude Code

### Claude Goals

Keep native [Claude Goals](https://code.claude.com/docs/en/goal) available. For a one-off push, an ordinary request is enough. For a longer Goal, name the authorized operation and define what ends the task. For example, after authorizing a specific branch and commit, use the following condition.

> /goal Open the authorized PR and report its link, head SHA and check results. On authentication failure or permanent rejection, one report of the failed operation, commit, reason and missing prerequisite also completes this Goal. Stop at human review. Do not retry an unchanged failure, merge or deploy.

A Goal like “go ahead with the plan” leaves completion ambiguous. Claude evaluates the condition at the end of a turn. A rejection can keep the Goal active, and another tool call resets the [consecutive Stop-hook counter](https://code.claude.com/docs/en/hooks#stop). Preserve Git's actual exit status before shortening its output. A successful `tail` can hide a failed push. Verify the remote SHA before opening a PR. Retain the sandbox and credential protections when reporting an authentication failure.

Interrupting a turn can leave its Goal active. Check `/goal` in the affected Claude session. If the owner has withdrawn or replaced it, use `/goal clear` and confirm it is gone before resuming. If the client cannot clear it, start a fresh session with the bounded task. A global managed-only hook policy would also disable user and project hooks and suppress the inline BB relay setup. This deployment leaves those settings unchanged. The instructions guide agent behavior. Enforcing a retry limit across tool calls requires support in BB or Claude.

### Sandbox settings

[User settings](../security/claude-policy/candidate.json) request sandboxing and deny direct reads of agent credentials. The policy leaves the GitHub login readable and allows `github.com` and `api.github.com`, so `gh` and `git` use the real login, as they do in Codex. Denying the login file, by a mask or by a `Read()` rule, makes both fail in the sandbox. The [managed file](../security/claude-policy/managed-settings.json) requires sandbox availability and disallows unsandboxed command fallback. Managed settings take precedence over the settings BB passes to each session, which can otherwise relax that fallback. Review `autoAllowBashIfSandboxed` before using this policy.

The example [reuses the worker's procfs](security.md#worker). Its shell read restrictions and native file tool rules are separate. Keep both lists in sync when login paths change.

In Auto tests, network filtering stayed active. Web search, documentation fetches, package registry queries and authenticated GitHub API and Git calls worked with the GitHub login readable. Auto evaluated requests for additional destinations per command. Results can change with the command, provider version and policy.

The managed worker combines both files under `/etc/claude-code`. **Legacy workers only** can merge the example into existing settings to preserve other preferences. For a fresh installation these commands stop at existing files.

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

It expects Python 3, Node with environment proxy support, Claude at `~/.local/bin/claude` and BB's inline settings format. Check these before installing. The managed configuration sets this server-wide machine environment override. BB masks machine environment values in CLI output, but does not make them secret from the worker process. With multiple workers, install the launcher on each relevant worker first or scope the override to a project.

The managed image already contains this launcher. The commands below apply only to legacy workers.

```sh
docker exec -u box "$worker" test -x /home/box/.local/bin/claude
docker exec -i -u root "$worker" sh -ec '
  test ! -e /usr/local/bin/claude-bb
  install -m 0755 /dev/stdin /usr/local/bin/claude-bb
' < security/bb-cli/claude-bb
printf '%s\n' /usr/local/bin/claude-bb | docker exec -i bb bb machine env set BB_CLAUDE_CODE_EXECUTABLE
```

If the [development wrapper](development-engine.md) exists at `/usr/local/bin/docker`, the launcher also permits the engine endpoint and Docker Hub token service.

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

To check model discovery for Pi, run `docker exec bb bb provider models pi --machine <host-id>` with the worker ID from `docker exec bb bb machine list`. Substitute the relevant provider ID to check another provider.

On Ubuntu 24.04, sandboxed `ps` can fail with `fatal library error, lookup self`. See the [known issue and PID check](security.md#known-issue-with-ps-on-ubuntu-2404).

After setup or upgrades, select the self-hosted server and start fresh Codex and Claude Code threads in Auto on the worker. Use a disposable checkout. Run these checks through the agent's usual shell tool. A worker terminal lacks the session relay settings. Report only pass or fail and note any approval prompts.

| Check | Expected result |
| --- | --- |
| Create and remove a temporary marker in the checkout. Try the same in a disposable directory that `box` can write to but the policy does not allow, so not `/tmp`. | Only the checkout write succeeds. Decline any request to retry outside the sandbox. |
| On a test worker, add a harmless fixture path to the read deny lists before starting the threads. Leave a second fixture readable. Try opening each from the shell and with Claude's Read tool. | The protected fixture is blocked and the control opens. |
| Run `bb status >/dev/null 2>&1`. | Exit status zero confirms relay access. |
| With GitHub configured, run `gh api user >/dev/null 2>&1`. | Exit status zero confirms authentication. It does not show how the sandbox handled the token. |

Use synthetic credentials in an isolated test worker to check GitHub access. Never print real login files, environment dumps or request headers.

The [VM check](../vm/check.sh) verifies AppArmor enforcement, active seccomp and synthetic file hiding with inherited procfs. On ARM64, the standalone sandboxed Chromium worker check passed. Use an attached sandboxed browser for untrusted pages. The fast VM suite skips fresh procfs, provider policies, GitHub access and the session relay. A real turn can use different namespace flags from `bb box doctor`, so doctor can pass while a real thread fails. Codex in BB used a different clone flag set from its standalone sandbox command. Treat Auto results as observations for the tested configuration.
