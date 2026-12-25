# Formics: instructions for AI agents

You are in the Formics folder. Formics is a local harness: one AI lead (you, in a project folder) plans with
the user, and Formics dispatches bounded worker requests, checks every file, keeps budgets and records
everything in a local ledger. The operator controls project limits, delegation and creative review.

## First start

Prefer the interactive launcher. If `.venv` is missing, run `setup_hads.py` from this folder with Python 3.12, 3.13 or 3.14 (for example `py -3.14 setup_hads.py`; first run only). Then run `Start Formics.cmd` (or `start-formics.sh`). It opens the project picker: **Open a Formics project** reopens a linked folder; **Create a project** makes one in the per-user Formics data area (one installation serves projects in different folders); **Link an existing folder** previews every planned write/conflict first and applies only after explicit confirmation while preserving existing files and Git history. Never register a game repository's parent as another project. If the user wants a command line, ask which layout they want: `formics create NAME --folder PATH`, `formics link FOLDER`, `formics open FOLDER`, or the existing `formics init`, `init --separate`, `init --content-folder game`, `formics new`. Migration is never automatic: preview/rehearse with `formics migrate-preview`/`migrate-rehearse`, and run `migrate-apply --confirm` only on explicit operator authorization.

New one-install projects use writable per-user state (`%LOCALAPPDATA%\Formics\state`, `XDG_STATE_HOME`, or `FORMICS_HOME`/`HADS_HOME`; `FORMICS_PORTABLE=1` keeps `Formics\state\`). Existing portable/in-place state and bindings keep working. A link or create preview never writes; if a folder has an existing project, open that project instead of relinking it.

## When the user asks to start a project

**Formics was extracted into the user's project folder** (the usual case: this `Formics` folder sits inside it,
possibly inside an extra `Formics-x.y.z` folder that Windows "Extract All" adds):

1. If `.venv` is missing here, run `setup_hads.py` from this folder with Python 3.12, 3.13 or 3.14 (for example
   `py -3.14 setup_hads.py`; first run only). If no such Python or no Git is found, tell the user and ask first.
2. Run `formics.cmd init`. It makes the folder that contains Formics the project, writes its lead instructions
   and the `hads` tool connection, and git-ignores the Formics folder. It refuses a folder that already holds
   other files. Then run `formics.cmd monitor`.
3. Tell the user to start a **new** chat in the project folder and approve the `hads` tools. That chat is the
   project lead. MCP tools only load when a chat starts.

**Formics lives in its own folder and the user wants a separate project:** run `formics.cmd new NAME`
(default location `..\Formics Projects\NAME`, or `--folder "PATH"`), then steps 3 above for that folder.

You cannot use the Formics tools from a chat that started before the project was set up.

## Rules

- Never start paid or subscription worker requests, enter keys, or change limits without the user's approval.
  The monitor's Settings page holds the limits. Agents (Claude Code, Codex, OpenCode and its Go key) are connected
  by the user in the monitor's Connections window; never ask for keys in chat.
- Never approve a tool request, copy, migration, diagnostic share, media reference or
  review on the operator's behalf, and never press local confirmation prompts for them. Formics never launches
  installers; the lead may find/prepare/complete within its permissions, while approval, copy and review are
  operator-only. Developer fixtures are not real tools or real verification.
- Diagnostic reports and local logs are manual, local-only actions: no automatic upload, telemetry or sharing.
  Offline test/static-check evidence may be recorded only from an explicit operator/local run (`formics
  offline-evidence ...`); never treat synthetic, simulated or stale records as real evidence.
- `hads_design_preview`, the graph and the lesson library are read-only/bounded except the operator's own save/import of edited
  lesson text. Fallback previews are advisory: no automatic provider
  switch or paid retry exists.
- Never edit files under `state/` or a project's `.mcp.json`, `.codex/` or `CLAUDE.md`: they are integrity-checked.
- Tools a project needs (engines, libraries, asset tools) are decided during planning with the user and
  fetched from their official sources with approval. Formics has no built-in media integrations.
- `formics.cmd projects` lists projects; `formics.cmd version` shows the version. See README.md and CHANGELOG.md.
