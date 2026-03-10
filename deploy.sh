#!/usr/bin/env bash
set -euo pipefail

# Deploy agent-system on a fresh Ubuntu machine.
# Usage: ./deploy.sh              # install + setup cron from config.yaml
#        ./deploy.sh --no-cron    # install only, skip cron setup

INSTALL_DIR="/opt/agent-system"
SKIP_CRON="${1:-}"

echo "=== Agent System Deployment ==="

# ── System dependencies ──────────────────────────────────────────────────────

echo "[1/7] Installing system packages..."
sudo apt-get update -qq
sudo apt-get install -y -qq git curl python3 python3-pip nodejs npm > /dev/null

# ── GitHub CLI ───────────────────────────────────────────────────────────────

if ! command -v gh &> /dev/null; then
    echo "[2/7] Installing GitHub CLI..."
    curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
        | sudo dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg 2>/dev/null
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
        | sudo tee /etc/apt/sources.list.d/github-cli.list > /dev/null
    sudo apt-get update -qq
    sudo apt-get install -y -qq gh > /dev/null
else
    echo "[2/7] GitHub CLI already installed."
fi

# ── Claude Code CLI ──────────────────────────────────────────────────────────

if ! command -v claude &> /dev/null; then
    echo "[3/7] Installing Claude Code CLI..."
    sudo npm install -g @anthropic-ai/claude-code > /dev/null 2>&1
else
    echo "[3/7] Claude Code CLI already installed."
fi

# ── Clone repo ───────────────────────────────────────────────────────────────

if [ -d "$INSTALL_DIR" ]; then
    echo "[4/7] Updating existing installation..."
    cd "$INSTALL_DIR"
    git pull origin main
else
    echo "[4/7] Cloning agent-system..."
    sudo git clone https://github.com/ClamonTech/agent-system.git "$INSTALL_DIR"
    sudo chown -R "$USER:$USER" "$INSTALL_DIR"
fi

cd "$INSTALL_DIR"
mkdir -p logs

# ── Python dependencies ──────────────────────────────────────────────────────

echo "[5/7] Installing Python dependencies..."
pip3 install -q -r requirements.txt

# ── Authentication ───────────────────────────────────────────────────────────

echo "[6/7] Checking authentication..."

if ! gh auth status &> /dev/null; then
    echo "  ⚠ GitHub CLI needs auth. Run: gh auth login"
fi

if ! claude --version &> /dev/null 2>&1; then
    echo "  ⚠ Claude Code needs auth. Run: claude login"
fi

# ── Cron jobs from config ────────────────────────────────────────────────────

if [ "$SKIP_CRON" = "--no-cron" ]; then
    echo "[7/7] Skipping cron setup (--no-cron)."
else
    echo "[7/7] Installing cron jobs from config.yaml..."
    python3 run.py --setup
fi

# ── Done ─────────────────────────────────────────────────────────────────────

echo ""
echo "=== Deployment complete ==="
echo "  Installed at: ${INSTALL_DIR}"
echo ""
echo "Next steps:"
echo "  1. Edit config.yaml to add your repos"
echo "  2. Set env vars: export AGENT_GIT_NAME='YourName' AGENT_GIT_EMAIL='you@example.com'"
echo "  3. gh auth login"
echo "  4. claude login"
echo "  5. python3 run.py --setup          # install cron jobs"
echo "  6. python3 run.py owner/repo --dry-run  # test"
echo ""
echo "Logs:     tail -f ${INSTALL_DIR}/logs/cron.log"
echo "Versions: git -C ${INSTALL_DIR} tag -l"
