# Agent System

A multi-agent system powered by CrewAI and Claude Code CLI. Uses your Claude subscription — no API key needed.

A manager agent wakes up on a schedule, reads the task board, delegates work to specialized agents (coder, reviewer, tester), and they create new tasks for the next cycle.

## How It Works

```
Cron fires every 30 min
  → Manager reads tasks/board.md
  → Delegates to Coder / Reviewer / Tester
  → Agents do work, update the board with results and new tasks
  → Cron fires again → repeat
```

## Architecture

```
agent-system/
├── src/
│   ├── llm.py          # Custom LLM: calls Claude Code CLI
│   ├── agents.py       # Agent definitions (manager, coder, reviewer, tester)
│   └── crew.py         # Crew setup and execution
├── tasks/
│   └── board.md        # Shared task board (agents read/write this)
├── logs/               # Run logs (one per execution)
├── run.py              # Entry point
├── setup.sh            # One-time setup script
└── requirements.txt    # Python deps (crewai)
```

## Setup

### Prerequisites

- Python 3.10+
- Node.js (for Claude Code CLI)
- A Claude Max subscription

### Install

```bash
git clone git@github.com:ClamonTech/agent-system.git
cd agent-system
chmod +x setup.sh
./setup.sh
```

### Authenticate Claude Code

```bash
claude login
```

This opens a browser for OAuth. Authenticate once, and it works for all future runs.

## Usage

### Run manually

```bash
python run.py /path/to/your/repo
```

### Run on a schedule

```bash
crontab -e
```

Add:
```
*/30 * * * * cd /path/to/agent-system && python3 run.py /path/to/repo >> logs/cron.log 2>&1
```

### Edit the task board

Add tasks to `tasks/board.md`:

```markdown
## To Do

- [ ] Refactor the authentication module
- [ ] Add unit tests for the payment service
- [ ] Review PR #42 for security issues
```

The manager agent picks up tasks and delegates them automatically.

## Agents

| Agent | Role | Can delegate |
|---|---|---|
| **Manager** | Reads task board, prioritizes, assigns work | Yes |
| **Coder** | Writes code, fixes bugs, implements features | No |
| **Reviewer** | Reviews code for quality, bugs, security | No |
| **Tester** | Writes and runs tests, reports coverage | No |

## Adding Agents

Edit `src/agents.py` to add new agents:

```python
devops = Agent(
    role="DevOps",
    goal="Manage infrastructure and deployments",
    backstory="You are a DevOps engineer...",
    llm=llm,
    allow_delegation=False,
    verbose=True,
)
```

Then add them to the dict returned by `create_agents()`.

## Logs

Each run creates a log in `logs/`:
```bash
ls logs/
# run_20260309_220000.log
# cron.log
```

## Server Deployment

```bash
# On your server (Ubuntu)
sudo apt install python3-pip nodejs npm
npm install -g @anthropic-ai/claude-code
claude login

git clone git@github.com:ClamonTech/agent-system.git /opt/agent-system
cd /opt/agent-system
pip install -r requirements.txt

# Set up cron
crontab -e
# */30 * * * * cd /opt/agent-system && python3 run.py /path/to/repo >> logs/cron.log 2>&1
```

No Docker needed. No database. Just Python + Claude Code + cron.
