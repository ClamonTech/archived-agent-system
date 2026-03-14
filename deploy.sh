#!/usr/bin/env bash
set -euo pipefail

# Deploy agent-system on a fresh machine.
#
# Usage:
#   ./deploy.sh                  # full install + interactive setup
#   ./deploy.sh --no-cron        # install only, skip cron setup
#   ./deploy.sh --docker         # build and run via Docker instead

INSTALL_DIR="/opt/agent-system"
MODE="${1:-}"

MIN_GIT_MAJOR=2; MIN_GIT_MINOR=39
MIN_GH_MAJOR=2;  MIN_GH_MINOR=40
MIN_PYTHON_MAJOR=3; MIN_PYTHON_MINOR=9

# ── Helpers ──────────────────────────────────────────────────────────────────

version_ge() {
    local actual_major=$1 actual_minor=$2 req_major=$3 req_minor=$4
    if [ "$actual_major" -gt "$req_major" ]; then return 0; fi
    if [ "$actual_major" -eq "$req_major" ] && [ "$actual_minor" -ge "$req_minor" ]; then return 0; fi
    return 1
}

check_tool_version() {
    local tool=$1 actual_ver=$2 req_major=$3 req_minor=$4
    local actual_major actual_minor
    actual_major=$(echo "$actual_ver" | cut -d. -f1)
    actual_minor=$(echo "$actual_ver" | cut -d. -f2)
    if ! version_ge "$actual_major" "$actual_minor" "$req_major" "$req_minor"; then
        echo "  ✗ $tool $actual_ver is below minimum ${req_major}.${req_minor}" >&2
        exit 1
    fi
    echo "  ✓ $tool $actual_ver"
}

# ── Docker mode ──────────────────────────────────────────────────────────────

if [ "$MODE" = "--docker" ]; then
    echo "=== Docker Deployment ==="

    if ! command -v docker &> /dev/null; then
        echo "Docker not found. Install: https://docs.docker.com/engine/install/"
        exit 1
    fi

    echo "[1/3] Building image..."
    docker build -t agent-system .

    echo "[2/3] Image built."
    echo ""
    echo "[3/3] Run with:"
    echo ""
    echo "  # Single tick"
    echo "  docker run --rm \\"
    echo "    -v \$(pwd)/config.yaml:/app/config.yaml \\"
    echo "    -v \$(pwd)/logs:/app/logs \\"
    echo "    -v \$HOME/.config:/root/.config \\"
    echo "    agent-system python run.py owner/repo"
    echo ""
    echo "  # Loop mode"
    echo "  docker run -d --name agent \\"
    echo "    -v \$(pwd)/config.yaml:/app/config.yaml \\"
    echo "    -v \$(pwd)/logs:/app/logs \\"
    echo "    -v \$HOME/.config:/root/.config \\"
    echo "    agent-system python run.py owner/repo --loop"
    echo ""
    echo "  # Dashboard + webhook"
    echo "  docker run -d --name agent-server \\"
    echo "    -p 8080:8080 \\"
    echo "    -v \$(pwd)/config.yaml:/app/config.yaml \\"
    echo "    -v \$(pwd)/logs:/app/logs \\"
    echo "    agent-system python server.py --host 0.0.0.0"
    echo ""
    echo "Note: mount your gh and claude auth configs via -v \$HOME/.config:/root/.config"
    exit 0
fi

# ── Standard deployment ──────────────────────────────────────────────────────

echo "=== Agent System Deployment ==="
echo ""

# ── Step 1: Detect OS and install system packages ────────────────────────────

echo "[1/8] Installing system packages..."
if command -v apt-get &> /dev/null; then
    sudo apt-get update -qq
    sudo apt-get install -y -qq git curl python3 python3-pip python3-venv > /dev/null
    # Node.js (for Claude Code CLI)
    if ! command -v node &> /dev/null; then
        curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash - > /dev/null 2>&1
        sudo apt-get install -y -qq nodejs > /dev/null
    fi
elif command -v dnf &> /dev/null; then
    sudo dnf install -y -q git curl python3 python3-pip nodejs > /dev/null
elif command -v brew &> /dev/null; then
    brew install git python3 node 2>/dev/null || true
else
    echo "  ⚠ Unknown package manager. Install manually: git, python3, pip, node"
fi

# ── Step 2: GitHub CLI ───────────────────────────────────────────────────────

if ! command -v gh &> /dev/null; then
    echo "[2/8] Installing GitHub CLI..."
    if command -v apt-get &> /dev/null; then
        curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
            | sudo dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg 2>/dev/null
        echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
            | sudo tee /etc/apt/sources.list.d/github-cli.list > /dev/null
        sudo apt-get update -qq && sudo apt-get install -y -qq gh > /dev/null
    elif command -v brew &> /dev/null; then
        brew install gh 2>/dev/null
    else
        echo "  ⚠ Install GitHub CLI manually: https://cli.github.com/"
    fi
else
    echo "[2/8] GitHub CLI already installed."
fi

# ── Step 3: Claude Code CLI ──────────────────────────────────────────────────

if ! command -v claude &> /dev/null; then
    echo "[3/8] Installing Claude Code CLI..."
    npm install -g @anthropic-ai/claude-code > /dev/null 2>&1
else
    echo "[3/8] Claude Code CLI already installed."
fi

# ── Step 4: Version checks ───────────────────────────────────────────────────

echo "[4/8] Checking tool versions..."

git_ver=$(git --version | grep -oE '[0-9]+\.[0-9]+' | head -1)
check_tool_version "git" "$git_ver" "$MIN_GIT_MAJOR" "$MIN_GIT_MINOR"

gh_ver=$(gh --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+' | head -1)
check_tool_version "gh" "$gh_ver" "$MIN_GH_MAJOR" "$MIN_GH_MINOR"

py_ver=$(python3 --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+' | head -1)
check_tool_version "python3" "$py_ver" "$MIN_PYTHON_MAJOR" "$MIN_PYTHON_MINOR"

claude_ver=$(claude --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+' | head -1 || true)
if [ -n "$claude_ver" ]; then
    echo "  ✓ claude $claude_ver"
else
    echo "  ⚠ claude version could not be determined"
fi

# ── Step 5: Clone or update repo ─────────────────────────────────────────────

if [ -d "$INSTALL_DIR" ]; then
    echo "[5/8] Updating existing installation..."
    cd "$INSTALL_DIR"
    git pull origin main
else
    echo "[5/8] Cloning agent-system..."
    sudo git clone https://github.com/ClamonTech/agent-system.git "$INSTALL_DIR"
    sudo chown -R "$USER:$USER" "$INSTALL_DIR"
fi

cd "$INSTALL_DIR"
mkdir -p logs

# ── Step 6: Python dependencies ──────────────────────────────────────────────

echo "[6/8] Installing Python dependencies..."
pip3 install -q -r requirements.txt

# Add bin/agent to PATH hint
chmod +x bin/agent

# ── Step 7: Authentication ───────────────────────────────────────────────────

echo "[7/8] Checking authentication..."
echo ""

AUTH_OK=true

if gh auth status &> /dev/null; then
    echo "  ✓ GitHub CLI authenticated"
else
    echo "  ✗ GitHub CLI needs auth"
    echo "    Run: gh auth login"
    echo ""
    AUTH_OK=false
fi

if claude --version &> /dev/null 2>&1; then
    echo "  ✓ Claude Code CLI installed"
    echo "    If not authenticated, run: claude auth login"
else
    echo "  ✗ Claude Code CLI needs auth"
    echo "    Run: claude auth login"
    AUTH_OK=false
fi

echo ""

# ── Step 8: Setup ────────────────────────────────────────────────────────────

if [ "$MODE" = "--no-cron" ]; then
    echo "[8/8] Skipping cron setup (--no-cron)."
else
    if [ "$AUTH_OK" = true ]; then
        echo "[8/8] Installing cron jobs from config.yaml..."
        python3 run.py --setup
    else
        echo "[8/8] Skipping cron setup — authenticate first, then run: python3 run.py --setup"
    fi
fi

# ── Done ─────────────────────────────────────────────────────────────────────

echo ""
echo "=========================================="
echo "  ✓ Deployment complete"
echo "  Installed at: ${INSTALL_DIR}"
echo "=========================================="
echo ""
echo "Quick start:"
echo ""
echo "  # 1. Authenticate (if not done)"
echo "  gh auth login"
echo "  claude auth login"
echo ""
echo "  # 2. Set git identity for agent commits"
echo "  export AGENT_GIT_NAME='Agent'"
echo "  export AGENT_GIT_EMAIL='agent@example.com'"
echo ""
echo "  # 3. Add a repo to config.yaml"
echo "  python3 run.py --init owner/my-repo"
echo ""
echo "  # 4. Or brainstorm a new project"
echo "  python3 run.py --brainstorm owner/my-repo"
echo ""
echo "  # 5. Test with a dry run"
echo "  python3 run.py owner/my-repo --dry-run"
echo ""
echo "  # 6. Start the agent"
echo "  python3 run.py owner/my-repo --loop              # periodic (every 15min)"
echo "  python3 run.py owner/my-repo --loop --interval 0  # continuous"
echo ""
echo "  # Or use the CLI wrapper"
echo "  export PATH=\"${INSTALL_DIR}/bin:\$PATH\""
echo "  agent start owner/my-repo --now"
echo ""
echo "Monitoring:"
echo "  python3 server.py                    # dashboard at http://localhost:8080"
echo "  python3 run.py --history 5           # recent run summaries"
echo "  tail -f logs/cron.log                # cron output"
echo ""
echo "Docs: ${INSTALL_DIR}/docs/"
