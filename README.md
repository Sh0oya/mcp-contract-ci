# mcp-contract-ci

Catch breaking MCP tool changes in the pull request, before your clients do.

[![CI](https://github.com/Sh0oya/mcp-contract-ci/actions/workflows/ci.yml/badge.svg)](https://github.com/Sh0oya/mcp-contract-ci/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![MCP 2025-06-18](https://img.shields.io/badge/MCP-2025--06--18-purple)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
[![GitHub Action](https://img.shields.io/badge/GitHub%20Action-available-2088FF?logo=githubactions&logoColor=white)](#github-action)

**mcp-contract-ci** is a contract test for [MCP](https://modelcontextprotocol.io/specification/2025-06-18) servers, shipped as a CLI and a GitHub Action. It snapshots the server's **tool contract** (the `tools/list` result: tool names, `inputSchema` and `outputSchema`) and **fails a pull request** when a change would break existing clients, such as a removed tool or a new required field. It works over stdio and Streamable HTTP.

If you ship or consume an MCP server, a renamed tool or a newly required field can break every client that already talks to it. This tool records `tools/list` and compares the live server to a committed snapshot. It is a contract test, not a fuzzer: it does not invent inputs or call write tools in CI.

Inspired by the MCP testing work [Pelle Brændgaard (@PelleB)](https://x.com/PelleB/status/2126300490510082529) published with Blofeld. This project reimplements a narrower CI idea. It is not a copy of that repository.

![Terminal output of mcp-contract-ci check: BREAKING, get_weather, inputSchema.properties.country, new required property country. Result: FAIL.](https://raw.githubusercontent.com/Sh0oya/mcp-contract-ci/main/docs/images/breaking-change.png)

<sub>Output of `mcp-contract-ci check` when a change adds a required `country` argument to `get_weather` (the fake server in `tests/fake_server`, `required` variant).</sub>

## Quick start

```bash
git clone https://github.com/Sh0oya/mcp-contract-ci.git
pipx install ./mcp-contract-ci        # or: uv tool install ./mcp-contract-ci
# in your project, point mcp-contract.yml at your server, then:
mcp-contract-ci snapshot --write
mcp-contract-ci check
```

Commit `mcp-contract.yml` and the snapshot file. Add the Action to a pull-request workflow so `check` runs on every PR. Update the snapshot only locally, when you intend to change the contract.

A minimal `mcp-contract.yml`:

```yaml
servers:
  - name: example
    transport: stdio
    command: python
    args: ["-m", "my_mcp_server"]
    snapshot: mcp-contract/example.json
```

## What it does / does not do

| Does | Does not |
| --- | --- |
| Connects over stdio or Streamable HTTP and lists tools (`initialize` + `tools/list`, including pagination) | Fuzz tools with random or adversarial inputs |
| Snapshots tool names, `inputSchema`, and `outputSchema` when present | Call write tools in CI (a read-only `--probe` is optional and off by default) |
| Fails the check when a tool appears, disappears, or its schema breaks clients | Design, authenticate, or deploy a production MCP connector |
| Warns, by default, when only a description or title changes | Replace a full MCP test suite or a security audit |
| Ships as a CLI and a GitHub Action | Support every MCP protocol revision automatically |

## Demo

Real output against the fake server included in this repository (`tests/fake_server`, served in two pages). The `FAKE_MCP_VARIANT` variable switches the fake server to a changed contract.

The contract is unchanged:

```console
$ mcp-contract-ci check
mcp-contract-ci check: server 'fake-server' (stdio, MCP 2025-06-18, 4 tools in 2 pages)
  snapshot: mcp-contract/fake-server.json

Result: PASS (contract unchanged)
```

Only a description changed. That is a warning, and the exit code is 0:

```console
$ FAKE_MCP_VARIANT=description mcp-contract-ci check
mcp-contract-ci check: server 'fake-server' (stdio, MCP 2025-06-18, 4 tools in 2 pages)
  snapshot: mcp-contract/fake-server.json

  WARNING   search_docs  description: description changed

Result: PASS (1 warning(s), 0 compatible change(s))
```

A tool now requires a new field. Existing clients will break, so the exit code is 1:

```console
$ FAKE_MCP_VARIANT=required mcp-contract-ci check
mcp-contract-ci check: server 'fake-server' (stdio, MCP 2025-06-18, 4 tools in 2 pages)
  snapshot: mcp-contract/fake-server.json

  BREAKING  get_weather  inputSchema.properties.country: new required property `country`

Result: FAIL (1 breaking, 0 warning(s), 0 info)
If this change is intended, run `mcp-contract-ci snapshot --write` locally and commit the snapshot.
```

A renamed tool shows up as one removal plus one addition. `diff` prints the same report and always exits 0:

```console
$ FAKE_MCP_VARIANT=renamed mcp-contract-ci diff
mcp-contract-ci diff: server 'fake-server' (stdio, MCP 2025-06-18, 4 tools in 2 pages)
  snapshot: mcp-contract/fake-server.json

  BREAKING  list_projects  tool removed (or renamed)
  BREAKING  projects_list  new tool (the contract changed; update the snapshot if intended)

Summary: 2 breaking, 0 warning(s), 0 info (`check` would fail)
```

## GitHub Action

```yaml
# .github/workflows/mcp-contract.yml
name: MCP contract
on: pull_request

permissions:
  contents: read

jobs:
  contract:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      # Set up whatever your server needs to start (Python, Node, uv...).
      - uses: actions/setup-python@v7
        with:
          python-version: "3.12"
      - run: pip install -e .
      - uses: Sh0oya/mcp-contract-ci@main   # or pin a commit SHA you have reviewed
        env:
          EXAMPLE_TOKEN: ${{ secrets.EXAMPLE_TOKEN }}   # only if your server needs one
```

The Action installs the CLI with `pipx` and runs `mcp-contract-ci check --format github`. Breaking changes become `::error` annotations, warnings become `::warning` annotations, and a Markdown table goes to the job summary. The job fails on exit code 1 (regression) or 2 (the check could not run).

| Input | Default | Meaning |
| --- | --- | --- |
| `config` | `mcp-contract.yml` | Path to the contract file |
| `server` | all | Check one server from the file |
| `strict` | `false` | Fail on warnings too |
| `probe` | `false` | Also call the read-only tools listed under `probe:` |
| `working-directory` | `.` | Where to run the check |

This repository runs its own Action against the fake server in CI ([`ci.yml`](.github/workflows/ci.yml), job “Contract check (demo)”). The same job asserts that a breaking change exits 1.

## Commands

| Command | What it does | Exit code |
| --- | --- | --- |
| `mcp-contract-ci snapshot` | Handshake, `tools/list` (all pages), print the canonical JSON | 0, or 2 on error |
| `mcp-contract-ci snapshot --write` | Same, and save it to the `snapshot:` path. Refused when `CI=true` unless you add `--force` | 0 / 2 |
| `mcp-contract-ci check` | Compare the live server with the committed snapshot | **0** unchanged or warnings only, **1** regression, **2** runtime error |
| `mcp-contract-ci check --strict` | Warnings fail too | 0 / 1 / 2 |
| `mcp-contract-ci check --probe` | Also call the tools listed under `probe:` (read-only only) | 0 / 1 / 2 |
| `mcp-contract-ci diff` | Readable summary of what changed | 0, or 2 on error |
| `mcp-contract-ci diff OLD.json NEW.json` | Compare two snapshot files, no server needed | 0 / 2 |

Common options: `--config/-c FILE` (default `mcp-contract.yml`), `--server/-s NAME`, `--verbose/-v` (print the last lines of the server's stderr when it fails, with secrets masked), and `--format text|json|github` for `check` and `diff`.

A runtime error means the server could not start, timed out, closed early, needed an environment variable that is not set, has no snapshot yet, or speaks a protocol revision this tool does not support.

## The contract file

See [`examples/mcp-contract.yml`](examples/mcp-contract.yml) for every option. Paths are relative to the file.

```yaml
defaults:
  timeout: 30                 # seconds per request
  on_new_tool: fail           # fail | warn
  on_metadata_change: warn    # warn | fail | ignore (description / title)

servers:
  - name: example
    transport: stdio
    command: python
    args: ["-m", "my_mcp_server"]
    env:
      EXAMPLE_TOKEN: ${EXAMPLE_TOKEN}       # from the environment, never in clear
    snapshot: mcp-contract/example.json
    probe:                                  # optional, used only with --probe
      - list_projects
      - tool: get_weather
        arguments: { city: Paris }

  - name: crm
    transport: http
    url: https://mcp.example.com/mcp
    headers:
      Authorization: Bearer ${CRM_MCP_TOKEN}
    snapshot: mcp-contract/crm.json
```

`${VAR}` and `${VAR:-default}` are expanded in `command`, `args`, `env`, `cwd`, `url` and `headers`. A variable that is not set stops the run with `environment variable EXAMPLE_TOKEN is not set (needed by server 'example' env.EXAMPLE_TOKEN)`, not with a stack trace from your server's auth code. A header or env entry that looks like a secret written in clear gets a warning, and the value is never printed.

## What counts as a regression

Tools are compared as a set keyed by `name`, so the order of `tools/list` does not matter. Schema changes are judged by direction. Clients *send* data that must match `inputSchema`, so narrowing it breaks them. Clients *read* data shaped by `outputSchema`, so widening it, or dropping a field it used to guarantee, breaks them.

| Change | Default |
| --- | --- |
| Tool removed or renamed | **breaking** |
| New tool | **breaking** (`on_new_tool: warn` to relax) |
| Input: new required property, existing property becomes required, property removed | **breaking** |
| Input: type narrowed, enum value removed, tighter `min*` / `max*`, new `pattern`, `additionalProperties: false` | **breaking** |
| Output: property removed, field no longer guaranteed, type widened, enum value added | **breaking** |
| `outputSchema` removed | **breaking** |
| A JSON Schema keyword this tool does not model changed (`oneOf`, `$ref`, `if`...) | **breaking** (review it) |
| Description or title of a tool | warning (`on_metadata_change`) |
| `annotations` (read-only / destructive hints), a `default` value | warning |
| New optional input property, wider input type, `outputSchema` added, schema descriptions | info |

## Safety

- No `tools/call` by default. `--probe` only calls tools you list under `probe:`, and it refuses any tool the server marks `readOnlyHint: false` or `destructiveHint: true`.
- Secrets come from environment variables. Values expanded from `env` and `headers` are masked as `***` in errors and in `--verbose` output.
- The stdio server is always cleaned up: stdin is closed, the server gets 2 seconds to exit, then it and its child processes are stopped (`taskkill /T` on Windows, the process group elsewhere). Every request has a timeout.
- `snapshot --write` refuses to run when `CI=true`. CI runs `check`.

## Limits

- The supported handshake is MCP revision **2025-06-18** (`initialize`, then `notifications/initialized`). Servers that negotiate 2025-03-26, 2024-11-05 or 2025-11-25 also work, since they share that handshake and the `tools/list` shape. A server that only speaks 2026-07-28 (`server/discover`, no `initialize`) fails with a clear error (`Protocol 2026-07-28 ... is not supported yet`, exit 2), not a false pass.
- Schema comparison covers the contract you would notice in a client (required fields, types, enums, bounds, removed properties). It is not a formal proof of JSON Schema compatibility. Keywords it does not model are reported as breaking so a human looks at them.
- You need a reachable server in CI (a stub or the real command). Secrets belong in environment variables, never in the committed YAML or logs.
- HTTP coverage targets Streamable HTTP (JSON or SSE responses, `Mcp-Session-Id`, `MCP-Protocol-Version`). The older HTTP+SSE transport is out of scope.

See the [MCP lifecycle](https://modelcontextprotocol.io/specification/2025-06-18/basic/lifecycle), [tools](https://modelcontextprotocol.io/specification/2025-06-18/server/tools), and [transports](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports) specs.

## FAQ

### How do I detect breaking changes in an MCP server?

Commit a snapshot of `tools/list` with `mcp-contract-ci snapshot --write`, then run `mcp-contract-ci check` on every pull request, or add the [GitHub Action](#github-action). The check exits 1 when a tool disappears, a new required input property appears, an input type narrows, or an output field is no longer guaranteed. The full list is in [What counts as a regression](#what-counts-as-a-regression).

### What is an MCP tool contract?

It is the part of a server that clients depend on: the tools returned by `tools/list`, and for each one its name, its `inputSchema` (the arguments clients send) and its `outputSchema` (the result clients read). Descriptions and titles change what the model reads, so a change to them is reported as a warning.

### Does it call my tools?

Not by default. A `check` only runs `initialize` and `tools/list`. With `--probe`, it calls the read-only tools you list under `probe:`, and it refuses any tool the server marks `readOnlyHint: false` or `destructiveHint: true`.

### Does it work with remote MCP servers over HTTP?

Yes, over Streamable HTTP (JSON or SSE responses, `Mcp-Session-Id`, `MCP-Protocol-Version`), with headers such as `Authorization: Bearer ${TOKEN}` filled from environment variables. The older HTTP+SSE transport is not supported.

### Which MCP protocol versions are supported?

The 2025-06-18 handshake, which servers that negotiate 2025-03-26, 2024-11-05 or 2025-11-25 also accept. A server that only speaks 2026-07-28 stops the check with a clear error and exit code 2, never a false pass.

### How is it different from a fuzzer like Blofeld?

[Blofeld](https://github.com/economico/blofeld) does property-based testing and fuzzing: it generates inputs and calls the tools. mcp-contract-ci never generates inputs. It compares the tool list and schemas with a committed snapshot, so it can run on every pull request, even against a server whose tools have side effects.

## Development

```bash
pip install -e ".[dev]"
pytest -q          # unit tests + fake stdio and HTTP servers
ruff check .
mcp-contract-ci check   # the repository's own contract, against tests/fake_server
```

The fake server (`tests/fake_server/server.py`, standard library only) can paginate, log to stderr, hang, exit early, spawn a child process, or behave like a 2026-07-28-only server, so each of these cases is tested.

## Related tools

Part of a set of three small tools for AI coding agents, by the same author. The other two:

- [agent-stack-lint](https://github.com/Sh0oya/agent-stack-lint): read-only lint for Claude Code, Cursor and Codex config, including MCP servers declared twice.
- [agent-secrets-hooks](https://github.com/Sh0oya/agent-secrets-hooks): Claude Code hooks that let the agent see environment variable names, never their values.

## Credits

The broader idea of testing MCP servers in a systematic way comes from **Pelle Brændgaard** ([@PelleB](https://x.com/PelleB)) and the Blofeld project:

- Thread: https://x.com/PelleB/status/2126300490510082529
- Original repository (MIT, copyright 2026 Economico, LLC): https://github.com/economico/blofeld

Blofeld is a property-based fuzzer. This repository only snapshots and compares the tool contract. It is not affiliated with Economico.

## Licence

MIT License. Copyright (c) 2026 Mathieu Haye.

## Français

Un CLI et une GitHub Action qui prennent un instantané du contrat d'un serveur MCP (`tools/list` et les schémas) et font échouer une PR si ce contrat régresse. Ce n'est pas un fuzzer : pas d'appels d'écriture en CI par défaut. L'idée de tester les serveurs MCP de façon systématique vient de @PelleB / Blofeld ; ce dépôt réimplémente un angle plus étroit, sans copier leur code. Le handshake visé est la révision 2025-06-18.

Need a HubSpot, Salesforce, or custom MCP connector designed, authenticated, and put into production? That's the kind of work I do: [mathieuhaye.fr](https://mathieuhaye.fr)
