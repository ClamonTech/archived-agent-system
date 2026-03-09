# Agent System

AI agents that process GitHub issues autonomously. A manager agent triages issues, delegates to specialized agents (coder, reviewer, tester), and results are posted as comments.

Uses Claude Code CLI with your subscription — no API key needed.

## How It Works

```
Cron fires (every 30 min)
  → Manager reads open GitHub issues
  → Triages: assigns each to coder / reviewer / tester / skip
  → Labels issue "status:in-progress" (locks it)
  → Agents work in parallel (max 2 by default)
  → Post results as issue comments
  → Label "status:reviewing" when done
  → New issues created for discovered problems
```

## Architecture

```
agent-system/
├── src/
│   ├── claude.py       # Claude Code CLI wrapper (ask function)
│   ├── gh.py           # GitHub CLI wrapper (issues, labels, comments)
│   ├── agents.py       # Agent definitions (manager, coder, reviewer, tester)
│   └── runner.py       # Main loop: triage → assign → run → report
├── run.py              # Entry point
└── README.md
```

Zero dependencies. Just Python 3.10+ stdlib, `claude` CLI, and `gh` CLI.

## Setup

```bash
# 1. Clone
git clone git@github.com:ClamonTech/agent-system.git
cd agent-system

# 2. Authenticate
claude login     # Claude Code (uses your subscription)
gh auth login    # GitHub CLI

# 3. Test
python3 run.py owner/repo
```

## Usage

### Run once

```bash
python3 run.py ClamonTech/my-project
```

### Run on a schedule

```bash
crontab -e
```

Add:
```
*/30 * * * * cd /path/to/agent-system && python3 run.py ClamonTech/my-project >> logs/cron.log 2>&1
```

### Control parallelism

```bash
python3 run.py ClamonTech/my-project --max-parallel 3
```

## Issue Labels

The system manages these labels automatically:

| Label | Meaning |
|---|---|
| `status:in-progress` | Agent is working on it — others skip |
| `status:reviewing` | Work done, needs human review |
| `status:done` | Completed |
| `needs-info` | Manager needs clarification — skipped until updated |

## Agents

| Agent | System prompt | When assigned |
|---|---|---|
| **Manager** | Triages issues, outputs JSON assignments | Every run (first step) |
| **Coder** | Implements fixes, describes code changes | Bugs, features |
| **Reviewer** | Reviews code for quality/security/bugs | Review requests, PRs |
| **Tester** | Identifies test cases, checks coverage | Test requests |

## Adding Agents

Edit `src/agents.py`:

```python
DEPLOYER_PROMPT = """You are a DevOps engineer..."""

def run_deployer(context: str) -> str:
    return ask(context, system_prompt=DEPLOYER_PROMPT, timeout=600)
```

Then add the routing in `src/runner.py` `process_issue()`.

## Server Deployment

```bash
# On Ubuntu server
ssh your-server

# Install prerequisites
sudo apt install python3 nodejs npm
npm install -g @anthropic-ai/claude-code
sudo apt install gh

# Authenticate
claude login
gh auth login

# Clone and set up cron
git clone git@github.com:ClamonTech/agent-system.git /opt/agent-system
crontab -e
# */30 * * * * cd /opt/agent-system && python3 run.py ClamonTech/my-project >> logs/cron.log 2>&1
```

No Docker. No database. No framework.

## Adding Webhooks (later)

For instant response instead of polling, add a small HTTP listener:

```python
# webhook.py (future)
from http.server import HTTPServer, BaseHTTPRequestHandler
from src.runner import run

class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        run(repo="ClamonTech/my-project")
        self.send_response(200)
        self.end_headers()

HTTPServer(("", 9000), Handler).serve_forever()
```

Then point GitHub webhook to `http://your-server:9000`.
