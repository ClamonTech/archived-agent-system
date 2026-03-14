# 🚀 Getting Started

A step-by-step guide to going from zero to your first automated PR.

## 1. 📦 Prerequisites

Ensure the following are installed and available on your `PATH`:

| Tool | Version | Check |
|------|---------|-------|
| Python | 3.9+ | `python3 --version` |
| git | 2.30+ | `git --version` |
| GitHub CLI | 2.x | `gh --version` |
| Claude Code CLI | latest | `claude --version` |

## 2. 🛠️ Installation

```bash
git clone https://github.com/anthropics/agent-system.git
cd agent-system
pip install -r requirements.txt
```

## 3. 🔐 Authentication

Both GitHub and Claude need active sessions:

```bash
# GitHub — grants repo, PR, and issue access
gh auth login

# Claude Code — connects your Anthropic account
claude auth login
```

Verify with `gh auth status` and `claude auth status`.

## 4. ➕ Adding Your First Repo

```bash
python run.py owner/repo --init
```

`--init` auto-detects the stack (language, build tool, test framework) and writes a baseline `config.yaml` entry for the repo. Review the generated config before proceeding.

## 5. 🧪 First Dry Run

```bash
python run.py owner/repo --dry-run
```

This walks through the full pipeline without pushing branches or opening PRs. Check the console output for any config or permission issues before going live.

## 6. 🧠 Brainstorming a Project

```bash
python run.py --brainstorm owner/repo
```

Interactive brainstorm mode produces a `PROJECT.md` with goals, milestones, and a rough issue breakdown. Edit the file to taste, then let the planner turn it into trackable issues.

## 7. 👹 Running the Daemon

```bash
python daemon.py --repo owner/repo
```

The daemon polls for new or updated issues and processes them in order. It runs one tick, sleeps for the configured interval, then repeats.

## 8. ♾️ Continuous Mode for Greenfield

```bash
python daemon.py --repo owner/repo --interval 0
```

Setting `--interval 0` removes the sleep between ticks, so the daemon continuously picks up the next issue as soon as the current one finishes. Ideal for greenfield repos where you want rapid sequential progress.

## 9. 📊 Monitoring

Several ways to keep an eye on what the system is doing:

```bash
# Recent run history
python run.py --history 5

# Web dashboard
python dashboard.py
# Then open http://localhost:8080

# Health check endpoint (when daemon is running)
curl http://localhost:8080/health
```

## 10. ⚠️ Common First-Run Issues

### Auth errors
- `gh auth status` must show your target org/repo as accessible.
- If using a fine-grained PAT, ensure it has `contents: write`, `pull_requests: write`, and `issues: read+write` scopes.

### Missing dependencies
- Run `pip install -r requirements.txt` again after pulling updates.
- Some repos need additional toolchains (Node, Go, Rust). The `--init` step warns about these.

### Private repos
- `gh auth login` must include the `repo` scope (selected by default for HTTPS).
- SSH clones require your key added to the GitHub account that `gh` authenticated with.
- If the daemon can clone but not push, check branch protection rules — you may need to allow the bot account to bypass them.
