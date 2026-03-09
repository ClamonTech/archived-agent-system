# Agent System

A model-agnostic, multi-user, multi-project agent runner built on Windmill and Postgres.

Windmill handles: authentication, API, job queuing, status tracking, UI.
Agent code handles: LLM interaction, tool execution, permission enforcement.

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
├── .env.example                     # Environment template
└── README.md
```

---

## How to Deploy Locally (Step by Step)

### Prerequisites

- Docker and Docker Compose installed
- At least one LLM API key (Anthropic, OpenAI, or local Ollama)

### Step 1: Configure environment

```bash
cd agent-system
cp .env.example .env
```

Open `.env` in an editor and set at least one LLM key:

```bash
# Pick one or more:
ANTHROPIC_API_KEY=sk-ant-...
OPENAI_API_KEY=sk-...

# Change the default database password:
POSTGRES_PASSWORD=your_secure_password
DATABASE_URL=postgres://windmill:your_secure_password@db:5432/windmill
```

If you want agents to use git tools locally, also set:
```bash
ALICE_GIT_TOKEN=ghp_...
BOB_GIT_TOKEN=ghp_...
```

### Step 2: Start services

```bash
./deploy.sh local -d --build
```

This starts:
- Postgres (database)
- Windmill server (UI + API on port 8000)
- Windmill worker (runs agent scripts, has your agent code baked in)

Wait ~30 seconds for everything to initialize. Check with:
```bash
./deploy.sh status
```

All 3 services should show as "running".

### Step 3: Log into Windmill

Open http://localhost:8000 in your browser.

Default admin credentials:
- Email: `admin@windmill.dev`
- Password: `changeme`

**Change the admin password immediately** after first login.

### Step 4: Create users

In the Windmill UI:

1. Click the gear icon (Settings) in the sidebar
2. Go to **Users** tab
3. Click **Add user**
4. Create user `alice` with email `alice@example.com`
5. Create user `bob` with email `bob@example.com`
6. Assign both to the `default` workspace

Each user config must match a YAML file in `config/users/`. The username part of the email (before `@`) must match the filename:
- `alice@example.com` → `config/users/alice.yaml`
- `bob@example.com` → `config/users/bob.yaml`

### Step 5: Create API tokens

Each user needs a token to call the API:

1. Log in as alice
2. Click your user icon → **Tokens**
3. Click **Create token** → copy it → save it somewhere safe
4. Repeat for bob

### Step 6: Push agent scripts to Windmill

You need the admin token from Step 5 (or create one as admin).

```bash
pip install wmill  # if not installed
./windmill/setup.sh http://localhost:8000 YOUR_ADMIN_TOKEN
```

This registers the agent scripts in Windmill. They are now callable via API.

### Step 7: Verify it works

```bash
# List what's available
curl -s -X POST http://localhost:8000/api/w/default/jobs/run_wait_result/p/f/scripts/list_available \
  -H "Authorization: Bearer ALICE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{}' | python -m json.tool
```

You should see the 4 models, 4 skills, and 2 rules.

### Step 8: Run your first agent task

```bash
curl -s -X POST http://localhost:8000/api/w/default/jobs/run_wait_result/p/f/scripts/run_agent \
  -H "Authorization: Bearer ALICE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "skill": "summarize",
    "model": "claude-sonnet",
    "task_input": {"text": "Windmill is an open-source workflow engine that supports Python, TypeScript, Go, and Bash scripts. It has built-in auth, job queuing, and a web UI."}
  }' | python -m json.tool
```

### Step 9: Check permissions (optional)

```bash
curl -s -X POST http://localhost:8000/api/w/default/jobs/run_wait_result/p/f/scripts/check_permissions \
  -H "Authorization: Bearer ALICE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"skill": "code_fix", "repo": "org/main-app"}' | python -m json.tool
```

---

## How to Deploy to Production (Step by Step)

### Prerequisites

- A cloud machine running Ubuntu 22.04 or 24.04 (fresh is fine — Docker not required)
- A domain name pointed to the machine's IP (e.g., `agent.yourdomain.com`)
- SSH access to the machine

### Option A: Automated setup (fresh Ubuntu server)

SSH into your server and run the setup script. It installs Docker, creates a deploy user, clones the repo, configures the firewall, and prepares `.env`:

```bash
# One-liner: download and run
ssh root@your-server
curl -sSL https://raw.githubusercontent.com/ClamonTech/agent-system/main/server-setup.sh \
  | bash -s -- --domain agent.yourdomain.com --email you@example.com
```

Or clone first, then run:
```bash
git clone git@github.com:ClamonTech/agent-system.git /opt/agent-system
cd /opt/agent-system
sudo ./server-setup.sh --domain agent.yourdomain.com --email you@example.com --start
```

What `server-setup.sh` does:
1. Updates system packages
2. Installs Docker + Docker Compose
3. Creates a `deploy` user with Docker access
4. Sets up UFW firewall (SSH + HTTP/HTTPS)
5. Clones the repo to `/opt/agent-system`
6. Creates `.env` with a random DB password
7. Optionally starts services (`--start`)

After it runs, add your LLM API keys:
```bash
sudo -u deploy nano /opt/agent-system/.env
# Set ANTHROPIC_API_KEY and/or OPENAI_API_KEY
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
# 1. Copy to server
scp -r agent-system/ user@your-server:/opt/agent-system/

# 2. SSH in and configure
ssh user@your-server
cd /opt/agent-system
cp .env.example .env
```

Edit `.env`:
```bash
# Database (use a strong password)
POSTGRES_PASSWORD=a_very_strong_password_here
DATABASE_URL=postgres://windmill:a_very_strong_password_here@db:5432/windmill

# LLM keys
ANTHROPIC_API_KEY=sk-ant-...

# Production
DOMAIN=agent.yourdomain.com
ACME_EMAIL=you@example.com
```

Do NOT set git tokens in `.env` for production. You'll store them as Windmill secrets in Step 5.

### Step 3: Deploy (if not using --start)

```bash
./deploy.sh prod --domain agent.yourdomain.com --build
```

This starts:
- Postgres
- Windmill server
- Windmill worker
- Caddy (reverse proxy, auto-provisions TLS from Let's Encrypt)

Caddy will automatically get an HTTPS certificate. Verify with:
```bash
./deploy.sh status
```

### Step 4: Initial Windmill setup

Open `https://agent.yourdomain.com` in your browser.

1. Log in as admin (`admin@windmill.dev` / `changeme`)
2. **Change the admin password**
3. Create users: alice, bob (Settings → Users)
4. Each user: log in, go to Tokens, create a token

Push agent scripts:
```bash
pip install wmill
./windmill/setup.sh https://agent.yourdomain.com YOUR_ADMIN_TOKEN
```

### Step 5: Store git tokens as Windmill secrets

This is the secure way — tokens are encrypted in Postgres.

For each user, in the Windmill UI:

1. Go to **Variables** in the sidebar
2. Click **Add variable**
3. Fill in:
   - Path: `u/alice/git_token`
   - Value: `ghp_xxxx` (the user's GitHub PAT)
   - **Check "Secret"** (this encrypts it)
4. Click Save
5. Repeat for bob: path `u/bob/git_token`

The agent code automatically reads these via `wmill.get_variable()` at runtime.

### Step 6: Verify

From your local machine (or anywhere with internet access):

```bash
# Test the API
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
# On the server:
./deploy.sh logs                    # all services
./deploy.sh logs windmill_worker    # agent execution logs
./deploy.sh status                  # service health
```

Jobs are also visible in the Windmill UI under **Runs**.

---

## Common Operations

### Run an agent task (async)

```bash
# Submit — returns job ID immediately
JOB_ID=$(curl -s -X POST https://<domain>/api/w/default/jobs/run/p/f/scripts/run_agent \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "skill": "code_review",
    "model": "claude-sonnet",
    "task_input": {"file_path": "src/main.py"}
  }')

echo "Job: $JOB_ID"

# Poll for result
curl -s https://<domain>/api/w/default/jobs/get/$JOB_ID \
  -H "Authorization: Bearer $TOKEN" | python -m json.tool
```

### Run an agent task (sync — wait for result)

```bash
# Use run_wait_result instead of run — blocks until done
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

Create a YAML file:
```yaml
# config/models/gemini-pro.yaml
name: gemini-pro
provider: google
model_id: gemini/gemini-pro
description: "Google Gemini Pro"
max_tokens: 4096
temperature: 0.7
```

Place it in `config/models/`. It's available immediately (config is mounted read-only into the worker).

### Add a new skill

```bash
# Create the skill directory and version file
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

1. Create `config/users/charlie.yaml` (copy from alice.yaml, change names)
2. Create the user in Windmill UI (Settings → Users)
3. Store their git token as a Windmill secret: `u/charlie/git_token`

### Rebuild after code changes

```bash
# Local
./deploy.sh stop
./deploy.sh local -d --build

# Production
./deploy.sh stop
./deploy.sh prod --domain agent.yourdomain.com --build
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
# Now inside the container:
python -c "from agent.loader import list_models; print([m.name for m in list_models()])"
```

---

## Auth and API

Windmill provides all auth and API functionality. There is no custom auth layer.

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

Model configs in `config/models/<name>.yaml`. Provider-agnostic via litellm.

```yaml
name: claude-sonnet
provider: anthropic
model_id: claude-sonnet-4-6
max_tokens: 4096
temperature: 0.7
```

Available models: `claude-opus`, `claude-sonnet`, `gpt-4o`, `ollama-llama3`.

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

Every agent run produces an `audit_log` in its output — a list of every tool call with status (executed/denied). The audit logger also writes structured JSON to the Windmill job logs.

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

Windmill auto-runs its own DB migrations on startup.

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
./deploy.sh logs         # check for errors
docker compose ls        # check if another project is using the same ports
```

### Windmill UI shows "connection refused"

Wait 30 seconds after starting — Windmill needs time to run migrations on first boot.

### Agent task fails with "Model not found"

Check that the model name in your request matches a file in `config/models/`. The name must match exactly.

### "User config not found" error

The Windmill username (email prefix) must match a file in `config/users/`. If alice logs in as `alice@example.com`, there must be a `config/users/alice.yaml`.

### Git push denied

Check the user's git permissions in their YAML config. Common causes:
- Branch not in `allowed_branches` patterns
- Branch is in `protected_branches` list
- `allow_push: false` for that repo

### Config changes not taking effect

The `config/` directory is mounted read-only into the worker. Changes to YAML files take effect on the next job run — no restart needed.

If you changed Python code in `agent/`, you need to rebuild:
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
| `ANTHROPIC_API_KEY` | If using Anthropic | Anthropic API key |
| `OPENAI_API_KEY` | If using OpenAI | OpenAI API key |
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
