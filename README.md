# Formics

Formics is a desktop app that lets one AI plan a project with you while cheaper AI workers build it.

You talk to a **lead**, such as Claude Code or Codex, in your project folder. The lead plans with you and writes down what you agreed. Formics then hands small, exact jobs to workers, checks every file they return, keeps count of the money and shows you what needs your decision. The lead spends its effort on thinking, and the bulk of the writing goes to models that cost cents.

It runs on your own computer, with your own accounts. There is no Formics server, no sign-up and no telemetry.

![The Map: each team with its files](docs/map.png)

*An example project with pretend workers.*

## What it does

- **Plans before it builds.** Your wishes, decisions and "never do this" go into a design and a project book. Workers get the lines that matter for their file.
- **Shows you pictures first.** The lead can have options drawn, and you pick the look before anything is built.
- **Runs many workers at once.** Big projects get departments with their own manager, goal and budget.
- **Checks everything.** Each file goes through syntax, content and safety checks, and is reviewed by the lead, a manager or you.
- **Works on code you already have.** Link a folder, and workers change only the places that need it. Files up to 1.5 MB are fine.
- **Tries the result.** Web pages open in your browser without internet access. Godot 4 games can be started, played by script and photographed (Windows).
- **Keeps a hard spending limit** for each project.
- **Explains itself.** Hover over a control for a hint, or open the Guide inside the app.

If a project has a code graph made with [Graphify](https://github.com/Graphify-Labs/graphify), Formics shows it on the Map, lets the lead ask it and keeps it up to date.

![A code graph](docs/code-graph.png)

*The code of Formics itself.*

## What you need

- Windows 10 or 11. A Linux and macOS launcher is included, but it is much less tested.
- [Git](https://git-scm.com).
- [Claude Code](https://docs.anthropic.com/en/docs/claude-code/overview) or the [Codex CLI](https://github.com/openai/codex) for the lead, signed in to your own account.
- Something for the workers, see [Connect your AI](#connect-your-ai).
- Optional: Node.js 24 with npm, for the bundled OpenCode client and JavaScript checks.

Python 3.12 to 3.14 is used when you have it. Otherwise the launcher fetches a private copy into the Formics folder.

## Install

```
git clone https://github.com/Is-Jety/Formics.git
```

Then double-click **Start Formics.cmd**, or run `./start-formics.sh` on Linux and macOS. The first start installs what Formics needs into its own folder and takes a few minutes. After that the project picker opens.

You can also download the ZIP from GitHub and unpack it. Pick a place where the folder can stay, because projects remember where Formics is.

## Your first project

1. In the project picker choose **Create a project**, or **Link an existing folder** for code you already have. Linking shows every file it would write and asks first.
2. Connect your AI (next section) and look at the spending limit in **Settings**. It starts at 5 dollars.
3. Open the project folder in Claude Code or Codex. Start a **new** chat, allow the `hads` tools and say what you want to build.
4. Keep Formics open beside it. **Home** shows what waits for you.

The app is called Formics. Its tools and Python package still carry the older name `hads`.

## Connect your AI

Formics comes without accounts or keys. Open **Settings**, **Connections**:

| Connection | Used for | Paid through |
|---|---|---|
| Claude Code, Codex | the lead, and workers when you allow them | your own subscription |
| OpenCode Go | cheap metered workers | your own OpenCode Go key |
| Add an agent | any OpenAI-compatible API, a local model such as Ollama, the Anthropic API or a command-line program | your own key, if one is needed |

On Windows, keys are kept in the Windows Credential Manager. Do not paste keys into a chat.

**Workers cost real money.** Formics stops at the limit you set, but its numbers are its own count. Check your provider's bill too.

## Your data

- Each project has a private record: the plan, every request and every file version. It is stored on your PC, in `%LOCALAPPDATA%\Formics\state` on Windows and `~/.local/state/Formics/state` elsewhere. Set `FORMICS_HOME` to use another folder. Back it up together with the project.
- Workers get the parts of your project that their job needs, so those parts go to the AI provider you connected. Text that looks like a password or key is held back, but do not rely on that alone.
- Formics asks workers for text only, then checks it and writes the file itself. Command-line agents that you add yourself follow their own rules, so check what they may do.
- Checks do not make generated code safe. Look at what you run, and work on a copy of anything important.

## Commands

The app covers daily use. There is also a command line in the `Formics` folder:

```
formics.cmd doctor           check the installation
formics.cmd create NAME      show what a new project would write. Add --confirm to make it
formics.cmd link FOLDER      the same for an existing folder
formics.cmd projects         list your projects
formics.cmd monitor NAME     open one
```

## State of the project

Formics is young and changes quickly. It has been used for small web games, 3D Godot games with up to 88 files and changes in existing code. Expect rough edges, mostly outside Windows. Report problems under [Issues](https://github.com/Is-Jety/Formics/issues). Do not post keys or private project files there.

What changed is in [CHANGELOG.md](CHANGELOG.md). If an AI helps you set up Formics, point it to [Formics/AGENTS.md](Formics/AGENTS.md).

## License

[Apache License 2.0](LICENSE). Parts of the Map are adapted from [LiteGraph.js](https://github.com/jagenjo/litegraph.js) by Javi Agenjo under the MIT license. The notice is in `Formics/hads/graph_view.py`.
