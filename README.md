# Agent System

A model-agnostic, multi-user, multi-project agent runner built on Windmill and Postgres.

Windmill handles: authentication, API, job queuing, status tracking, UI.
Agent code handles: LLM interaction, tool execution, permission enforcement.

## Table of Contents

- [Architecture](#architecture)
- [LLM Providers](#llm-providers)
- [Deploy Locally](#deploy-locally)
- [Deploy to Production](#deploy-to-production)
  - [Option A: Automated Setup](#option-a-automated-setup-fresh-ubuntu-server)
  - [Option B: Manual Setup](#option-b-manual-setup-existing-server-with-docker)
  - [Deploy Key Setup (Private Repos)](#deploy-key-setup-private-repos)
- [Common Operations](#common-operations)
- [Auth and API](#auth-and-api)
- [Concepts Reference](#concepts-reference)
- [Upgrading](#upgrading)
- [Troubleshooting](#troubleshooting)
- [Environment Variables](#environment-variables)
- [deploy.sh Reference](#deploysh-reference)

---

## Architecture

```
agent-system/
├── docker/
│   ├── docker-compose.base.yml      # Core services: Postgres, Windmill server + worker
│   ├── docker-compose.local.yml     # Local overrides: ports on localhost
│   ├── docker-compose.prod.yml      # Prod overrides: Caddy TLS, restart policies
│   ├── Dockerfile.agent             # Windmill worker image with agent deps
│   └── Caddyfile                    # Reverse proxy (prod only)
├── config/
│   ├── users/                       # Per-user git identity + permissions
│   ├── models/                      # Shared model definitions (YAML)
│   ├── skills/                      # Shared skill definitions (versioned YAML)
│   └── rules/                       # Shared rule definitions (YAML)
├── agent/
│   ├── core.py                      # Agent loop (called by Windmill scripts)
│   ├── loader.py                    # Loads models/skills/rules from config/
│   ├── permissions.py               # Permission enforcer for tool calls
│   ├── git_permissions.py           # Git-specific permission enforcer
│   └── tools/
│       ├── __init__.py              # Tool registry
│       ├── builtin.py              # Built-in tool implementations
│       └── git_tools.py            # Git tools (clone, commit, push, etc.)
├── windmill/
│   ├── setup.sh                     # Push scripts to Windmill
│   └── scripts/                     # Windmill scripts (auto-exposed as API)
│       ├── run_agent.py             # Run an agent task
│       ├── list_available.py        # List models/skills/rules
│       └── check_permissions.py     # Check user permissions
├── scripts/
│   └── manage.py                    # CLI for managing shared configs
├── deploy.sh                        # Single entry point for local/prod deploy
├── server-setup.sh                  # Automated Ubuntu server setup
├── .env.example                     # Environment template
└── README.md
```

---

## LLM Providers

Two ways to connect to an LLM:

| Provider | Model name | Auth | Cost |
|---|---|---|---|
| **Claude Code** | `claude-code` | `claude login` (subscription) | Included in Claude Max ($100/mo) |
| **Anthropic API** | `claude-sonnet`, `claude-opus` | `ANTHROPIC_API_KEY` | Pay-per-use |
| **OpenAI API** | `gpt-4o` | `OPENAI_API_KEY` | Pay-per-use |
| **Ollama** | `ollama-llama3` | None (local) | Free |

**Claude Code** is the simplest — it uses your Claude subscription, no API key needed. Just run `claude login` on the machine and use `model: "claude-code"` in API calls.

---

## Deploy Locally

### Prerequisites

- Docker and Docker Compose installed
- Claude subscription (for `claude-code` model) or an LLM API key

### 1. Configure environment

```bash
cd agent-system
cp .env.example .env
```

**Option A: Claude Code (subscription)** — no API key needed:
```bash
claude login   # authenticate with your Claude subscription
```
Set `CLAUDE_CONFIG_DIR` in `.env` to your `~/.claude` path (or leave blank for default).

**Option B: API keys** — edit `.env`:
```bash
ANTHROPIC_API_KEY=sk-ant-...
OPENAI_API_KEY=sk-...
```

Either way, set a strong database password:
```bash
POSTGRES_PASSWORD=your_secure_password
DATABASE_URL=postgres://windmill:your_secure_password@db:5432/windmill
```

### 2. Start services

```bash
./deploy.sh local -d --build
```

Wait ~30 seconds for initialization. Check with:
```bash
./deploy.sh status
```

### 3. Log into Windmill

Open http://localhost:8000. Default credentials:
- Email: `admin@windmill.dev`
- Password: `changeme`

**Change the admin password immediately.**

### 4. Create users

In the Windmill UI: Settings → Users → Add user.

Create `alice` and `bob` (or whatever matches your `config/users/*.yaml` files). The email prefix must match the YAML filename — `alice@example.com` maps to `config/users/alice.yaml`.

### 5. Create API tokens

Each user: log in → user icon → Tokens → Create token. Save it.

### 6. Push agent scripts to Windmill

```bash
pip install wmill
./windmill/setup.sh http://localhost:8000 YOUR_ADMIN_TOKEN
```

### 7. Verify

```bash
curl -s -X POST http://localhost:8000/api/w/default/jobs/run_wait_result/p/f/scripts/list_available \
  -H "Authorization: Bearer ALICE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{}' | python -m json.tool
```

### 8. Run your first agent task

```bash
curl -s -X POST http://localhost:8000/api/w/default/jobs/run_wait_result/p/f/scripts/run_agent \
  -H "Authorization: Bearer ALICE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "skill": "summarize",
    "model": "claude-code",
    "task_input": {"text": "Windmill is an open-source workflow engine."}
  }' | python -m json.tool
```

> Use `"model": "claude-code"` for subscription, or `"claude-sonnet"` / `"gpt-4o"` for API keys.
```

### 9. Check permissions (optional)

```bash
curl -s -X POST http://localhost:8000/api/w/default/jobs/run_wait_result/p/f/scripts/check_permissions \
  -H "Authorization: Bearer ALICE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"skill": "code_fix", "repo": "org/main-app"}' | python -m json.tool
```

---

## Deploy to Production

### Prerequisites

- A cloud machine running Ubuntu 22.04 or 24.04
- SSH access to the machine
- A domain name pointed to the machine's IP (for TLS), or use without a domain for HTTP-only

### Option A: Automated setup (fresh Ubuntu server)

SSH into your server and run:

```bash
git clone git@github.com:ClamonTech/agent-system.git /opt/agent-system
cd /opt/agent-system
sudo ./server-setup.sh --domain agent.yourdomain.com --email you@example.com --start
```

> **Private repo?** You need a deploy key first. See [Deploy Key Setup](#deploy-key-setup-private-repos) below.

What `server-setup.sh` does:
1. Updates system packages
2. Installs Docker + Docker Compose
3. Creates a `deploy` user with Docker access
4. Sets up UFW firewall (SSH + HTTP/HTTPS)
5. Clones the repo to `/opt/agent-system`
6. Creates `.env` with a random DB password
7. Optionally starts services (`--start`)

After it runs, authenticate Claude Code (or add API keys):
```bash
sudo -u deploy claude login          # uses your Claude subscription
# OR: sudo -u deploy nano /opt/agent-system/.env   # set API keys
```

Then skip to **Step 4** below.

**server-setup.sh options:**

| Flag | Description |
|---|---|
| `--domain <domain>` | Domain for production TLS |
| `--email <email>` | Email for Let's Encrypt (required with --domain) |
| `--user <name>` | Deploy user to create (default: deploy) |
| `--repo <url>` | Git repo URL (default: ClamonTech/agent-system) |
| `--dir <path>` | Install directory (default: /opt/agent-system) |
| `--skip-firewall` | Skip UFW setup |
| `--start` | Auto-start services after setup |

### Option B: Manual setup (existing server with Docker)

```bash
# 1. Clone to server (requires deploy key for private repos)
ssh user@your-server
git clone git@github.com:ClamonTech/agent-system.git /opt/agent-system
cd /opt/agent-system

# 2. Configure
cp .env.example .env
```

Edit `.env`:
```bash
POSTGRES_PASSWORD=a_very_strong_password_here
DATABASE_URL=postgres://windmill:a_very_strong_password_here@db:5432/windmill
ANTHROPIC_API_KEY=sk-ant-...
DOMAIN=agent.yourdomain.com
ACME_EMAIL=you@example.com
```

Do NOT set git tokens in `.env` for production — use Windmill secrets instead (Step 5).

### Step 3: Deploy

```bash
./deploy.sh prod --domain agent.yourdomain.com --build
```

Caddy will automatically provision a TLS certificate. Verify:
```bash
./deploy.sh status
```

### Step 4: Initial Windmill setup

Open `https://agent.yourdomain.com` in your browser.

1. Log in as admin (`admin@windmill.dev` / `changeme`)
2. **Change the admin password**
3. Create users (Settings → Users)
4. Each user: log in → create a token

Push agent scripts:
```bash
pip install wmill
./windmill/setup.sh https://agent.yourdomain.com YOUR_ADMIN_TOKEN
```

### Step 5: Store git tokens as Windmill secrets

In the Windmill UI:

1. Go to **Variables** in the sidebar
2. Click **Add variable**
3. Path: `u/alice/git_token`, Value: `ghp_xxxx`, check **Secret**
4. Save. Repeat for each user.

The agent reads these via `wmill.get_variable()` at runtime.

### Step 6: Verify

```bash
curl -s -X POST https://agent.yourdomain.com/api/w/default/jobs/run_wait_result/p/f/scripts/run_agent \
  -H "Authorization: Bearer ALICE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "skill": "summarize",
    "model": "claude-sonnet",
    "task_input": {"text": "Hello world, this is a test."}
  }'
```

### Step 7: Monitor

```bash
./deploy.sh logs                    # all services
./deploy.sh logs windmill_worker    # agent execution logs
./deploy.sh status                  # service health
```

Jobs are also visible in the Windmill UI under **Runs**.

---

## Deploy Key Setup (Private Repos)

If the repository is private, the server needs a **deploy key** to clone it via SSH. This is more secure than using a personal access token.

### 1. Generate a deploy key on the server

```bash
ssh ubuntu@your-server
sudo -u deploy ssh-keygen -t ed25519 -C "deploy-key-agent-system" -f /home/deploy/.ssh/id_ed25519 -N ""
```

### 2. Print the public key

```bash
sudo -u deploy cat /home/deploy/.ssh/id_ed25519.pub
```

Copy the output.

### 3. Add it to GitHub

1. Go to your repo on GitHub → **Settings** → **Deploy keys**
2. Click **Add deploy key**
3. Title: `agent-system-server`
4. Paste the public key
5. Check **Allow write access** if the agents need to push
6. Click **Add key**

### 4. Verify

```bash
sudo -u deploy ssh -T git@github.com
# Expected: "Hi ClamonTech/agent-system! You've successfully authenticated..."
```

Now you can clone the private repo:
```bash
sudo -u deploy git clone git@github.com:ClamonTech/agent-system.git /opt/agent-system
```

---

## Common Operations

### Run an agent task (async)

```bash
JOB_ID=$(curl -s -X POST https://<domain>/api/w/default/jobs/run/p/f/scripts/run_agent \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "skill": "code_review",
    "model": "claude-sonnet",
    "task_input": {"file_path": "src/main.py"}
  }')

echo "Job: $JOB_ID"

curl -s https://<domain>/api/w/default/jobs/get/$JOB_ID \
  -H "Authorization: Bearer $TOKEN" | python -m json.tool
```

### Run an agent task (sync)

```bash
curl -s -X POST https://<domain>/api/w/default/jobs/run_wait_result/p/f/scripts/run_agent \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "skill": "code_review",
    "model": "claude-opus",
    "task_input": {"file_path": "src/main.py"}
  }' | python -m json.tool
```

### Add a new model

```yaml
# config/models/gemini-pro.yaml
name: gemini-pro
provider: google
model_id: gemini/gemini-pro
description: "Google Gemini Pro"
max_tokens: 4096
temperature: 0.7
```

Available immediately — config is mounted read-only into the worker.

### Add a new skill

```bash
mkdir -p config/skills/my_skill
cat > config/skills/my_skill/v1.yaml << 'EOF'
name: my_skill
version: 1
description: "What this skill does"
system_prompt: |
  You are a helpful assistant that...
tools:
  - read_file
  - grep_search
permissions:
  allow_network: false
  allow_file_write: false
  allow_shell: false
max_iterations: 10
EOF
```

### Update a skill (new version)

```bash
cp config/skills/code_review/v1.yaml config/skills/code_review/v2.yaml
# Edit v2.yaml — change version number and content
# Running jobs keep v1, new jobs use v2
```

### Add a new user

1. Create `config/users/charlie.yaml` (copy from alice.yaml, edit)
2. Create user in Windmill UI (Settings → Users)
3. Store git token as Windmill secret: `u/charlie/git_token`

### Rebuild after code changes

```bash
./deploy.sh stop
./deploy.sh local -d --build       # or: prod --domain X --build
```

### View logs

```bash
./deploy.sh logs                    # all services
./deploy.sh logs windmill_worker    # agent execution only
./deploy.sh logs db                 # database
./deploy.sh logs windmill           # windmill server
./deploy.sh logs caddy              # reverse proxy (prod only)
```

### Open a shell in the worker

```bash
./deploy.sh shell
python -c "from agent.loader import list_models; print([m.name for m in list_models()])"
```

---

## Auth and API

Windmill provides all auth and API. There is no custom auth layer.

### How auth works

```
User (browser or curl) → Bearer token → Windmill API
  → Windmill authenticates user
  → Runs the script as that user
  → Script gets username via wmill.get_user()
  → Maps to config/users/{username}.yaml
  → Agent runs with that user's permissions and git identity
```

### API endpoints

| Endpoint | Method | Description |
|---|---|---|
| `.../jobs/run/p/f/scripts/run_agent` | POST | Run agent (async, returns job ID) |
| `.../jobs/run_wait_result/p/f/scripts/run_agent` | POST | Run agent (sync, waits for result) |
| `.../jobs/run_wait_result/p/f/scripts/list_available` | POST | List models/skills/rules |
| `.../jobs/run_wait_result/p/f/scripts/check_permissions` | POST | Check user permissions |
| `.../jobs/get/<job_id>` | GET | Get job status/result |

Base URL pattern: `https://<domain>/api/w/<workspace>/`

All endpoints require: `-H "Authorization: Bearer <user_token>"`

### Workspaces = Projects

Windmill workspaces map to projects. Each workspace has its own users, roles, and job history. Create additional workspaces in the Windmill UI for project isolation.

---

## Concepts Reference

### Models

Model configs in `config/models/<name>.yaml`. Two backends:
- `provider: claude-code` — uses Claude Code CLI (subscription, no API key)
- Any other provider — uses litellm (API key required)

```yaml
# config/models/claude-code.yaml (subscription)
name: claude-code
provider: claude-code
model_id: claude-code
max_tokens: 4096

# config/models/claude-sonnet.yaml (API key)
name: claude-sonnet
provider: anthropic
model_id: claude-sonnet-4-6
max_tokens: 4096
temperature: 0.7
```

Available models: `claude-code`, `claude-opus`, `claude-sonnet`, `gpt-4o`, `ollama-llama3`.

### Skills

Versioned skill configs in `config/skills/<name>/v<N>.yaml`. Define the agent's behavior, tools, and permissions.

Available skills: `code_review`, `code_fix`, `summarize`, `research`.

### Rules

Global guardrails in `config/rules/<name>.yaml`. Applied to all agent runs.

Available rules: `safety` (blocked patterns, paths), `cost_control` (spending limits).

### Permissions

Two layers enforced on every tool call:

1. **Skill permissions** — what tools this skill can use, network/write/shell access
2. **Rule restrictions** — blocked patterns, blocked paths, iteration/timeout limits

Merge logic: `false` wins for booleans, union for blocklists, minimum for limits.

### Git Permissions

Per-user git controls in `config/users/<name>.yaml`:
- Which repos they can access
- Which branches they can push to
- Protected branches (cannot push even if otherwise allowed)
- Per-skill git identity (e.g., "Alice (code-fix-bot)")

### Tools

Built-in: `read_file`, `list_directory`, `grep_search`, `web_search`, `web_fetch`, `git_clone`, `git_status`, `git_diff`, `git_commit`, `git_push`, `git_create_branch`, `git_log`.

### Audit Trail

Every agent run produces an `audit_log` in its output — a list of every tool call with status (executed/denied). Structured JSON is also written to Windmill job logs.

---

## Upgrading

### Upgrade Windmill

Change the image tag in `docker/Dockerfile.agent`:
```dockerfile
FROM ghcr.io/windmill-labs/windmill:1.xxx.x
```

Then rebuild:
```bash
./deploy.sh stop
./deploy.sh local --build -d   # or prod --domain X --build
```

Windmill auto-runs DB migrations on startup.

### Upgrade a skill

Create a new version file. Running jobs keep their pinned version.
```bash
python scripts/manage.py add-skill code_review 2 path/to/v2.yaml
```

### Upgrade a model

Edit `config/models/<name>.yaml`. Changes take effect for new jobs immediately.

### Rollback a skill

```bash
mv config/skills/code_review/v2.yaml config/skills/code_review/v2.yaml.disabled
# Latest now resolves to v1
```

---

## Troubleshooting

### Services won't start

```bash
./deploy.sh logs
docker compose ls
```

### Windmill UI shows "connection refused"

Wait 30 seconds after starting — Windmill runs migrations on first boot.

### "Model not found"

Check that the model name matches a file in `config/models/` exactly.

### "User config not found"

The Windmill username (email prefix) must match a file in `config/users/`. `alice@example.com` needs `config/users/alice.yaml`.

### Git push denied

Check user's git permissions in their YAML config:
- Branch not in `allowed_branches`
- Branch in `protected_branches`
- `allow_push: false` for that repo

### Config changes not taking effect

YAML config changes take effect on next job run — no restart needed.

Python code changes in `agent/` require a rebuild:
```bash
./deploy.sh stop && ./deploy.sh local --build -d
```

---

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `POSTGRES_USER` | Yes | Postgres username |
| `POSTGRES_PASSWORD` | Yes | Postgres password |
| `DATABASE_URL` | Yes | Full Postgres connection string |
| `CLAUDE_CONFIG_DIR` | If using claude-code | Path to `.claude` dir (default: `/home/deploy/.claude`) |
| `ANTHROPIC_API_KEY` | If using Anthropic API | Anthropic API key |
| `OPENAI_API_KEY` | If using OpenAI API | OpenAI API key |
| `OLLAMA_BASE_URL` | If using Ollama | Ollama server URL |
| `ALICE_GIT_TOKEN` | Local dev only | Alice's git PAT (use Windmill secrets in prod) |
| `BOB_GIT_TOKEN` | Local dev only | Bob's git PAT (use Windmill secrets in prod) |
| `DOMAIN` | Prod only | Domain for TLS |
| `ACME_EMAIL` | Prod only | Email for Let's Encrypt |

## deploy.sh Reference

| Command | Description |
|---|---|
| `./deploy.sh local` | Start locally (foreground) |
| `./deploy.sh local -d` | Start locally (background) |
| `./deploy.sh local -d --build` | Rebuild and start locally |
| `./deploy.sh prod --domain X` | Start in production with TLS |
| `./deploy.sh prod --domain X --build` | Rebuild and start in production |
| `./deploy.sh stop` | Stop all services |
| `./deploy.sh status` | Show running services |
| `./deploy.sh logs [service]` | Tail logs (all or specific service) |
| `./deploy.sh setup` | Instructions to push scripts to Windmill |
| `./deploy.sh shell` | Shell into windmill_worker container |
