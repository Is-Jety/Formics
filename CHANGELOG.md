# Changelog

Formics uses semantic versioning. This file lists what changed between the public versions.

## 4.10.0 · 2026-12-25

The first public version of the full app. The version before it held only the offline controller and a simple monitor.

**New since 3.8.0**

- **The app.** One window with Home, Design, Assets, Map, Work, Reviews, Tools, Lead, Guide and Settings. A project picker creates projects or links existing folders.
- **A lead you talk to** in Claude Code or Codex, connected to the project through local tools.
- **Workers** through OpenCode Go, Claude Code, Codex, any OpenAI-compatible API, the Anthropic API, local models or a command-line program.
- **Steps from idea to finished project,** and a choice of how involved you want to be.
- **Design, project book and design pictures.** Agreed decisions and wishes reach the workers whose files they concern.
- **Departments.** Managers plan and check the files of their part. Up to three layers and 16 workers at once.
- **Assets.** Every character, object and sound has its own entry with its history.
- **Map.** By team, by idea, or as a code graph when the project has one made with Graphify. "What does it touch?" shows what a change would affect.
- **Existing code.** Files can be taken under care and changed in place, up to 1.5 MB each.
- **Linked projects.** One project can use the finished files of another.
- **Godot 4.** Script and scene checks, scripted play and pictures in a locked environment, and export as a program (Windows).
- **Try it.** Web projects open without internet access, also apps that need an address.
- **Spending limits,** cost by file and model, and limits per provider.

**Changed**

- The repository has a new layout: the app is in `Formics`, with the launchers beside it. Projects from 3.8.0 are not moved automatically.

## 3.8.0 · 2026-12-18

- First public version: offline controller, command line and a read-only monitor.
