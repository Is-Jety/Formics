# Formics

Formics 3.8.0 is a local project controller with a command-line interface and a read-only desktop monitor. It records project decisions in SQLite, schedules work by dependency, tracks budgets and asks for approval before integrating proposed files.

This distribution runs offline. Its built-in worker processes scripted proposals. It does not generate code from a natural-language request or connect to a model account. The controller, Python package and command names retain the HADS identifiers.

## Install

Use Python 3.12 with Tk, Git and a terminal. Run these PowerShell commands from the checkout root.

```powershell
Set-Location .\HADS-Codex-Setup\HADS
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m hads doctor
```

## Open a project

Choose a separate Git repository and a unique project ID. The following commands create a new folder beside this checkout. Use an unused path.

```powershell
git init ..\..\..\formics-example
.\.venv\Scripts\python.exe -m hads init --project example --repo ..\..\..\formics-example --goal "Organize a small project"
.\.venv\Scripts\python.exe -m hads monitor --project example
```

In another terminal in the same controller directory, start the offline command loop.

```powershell
.\.venv\Scripts\python.exe -m hads chat --project example
```

Use `/help` for commands, `/status` for pending approvals and `/packet` for a handoff summary. A project starts paused. Use `/resume` to enable dispatch and `/quit` to pause and close. The monitor shows task progress, pending decisions, resource use and recent events.

## Integrations

The Python scheduler accepts a callable worker through `hads.scheduler.run(store, key, adapter=...)`. A worker receives one bounded request and returns a proposed result and measured input and output usage. The controller validates the response against the assignment scope and acceptance rules. An adapter runs as trusted controller code. Review it before installation.

The optional `hads.mcp_client.call` helper invokes a tool on a trusted local MCP stdio server. It starts an executable supplied by the calling application. No servers are configured by default. Hosted workers, provider credentials and generation tools are outside this distribution.

## Local state

Keep project repositories separate from the application. The default state folder is `state` at the checkout root. Set `HADS_HOME` before launching the controller and monitor to use another private directory. Back up state and project repositories separately. The source tree uses an explicit file allowlist.

## License

Formics is licensed under the [Apache License, Version 2.0](LICENSE).
