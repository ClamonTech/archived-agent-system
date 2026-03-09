#!/usr/bin/env bash
set -euo pipefail

# Setup script for the agent system.
# Run once on a fresh machine (local or server).

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

info() { echo -e "${GREEN}[INFO]${NC} $*"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $*"; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# 1. Check Python
if ! command -v python3 &>/dev/null; then
    echo "Python 3 is required. Install it first."
    exit 1
fi
info "Python: $(python3 --version)"

# 2. Check Claude Code
if ! command -v claude &>/dev/null; then
    info "Installing Claude Code CLI..."
    if command -v npm &>/dev/null; then
        npm install -g @anthropic-ai/claude-code
    else
        echo "npm not found. Install Node.js first: https://nodejs.org"
        exit 1
    fi
fi
info "Claude Code: $(claude --version)"

# 3. Check Claude auth
if ! claude -p --output-format text "hello" &>/dev/null 2>&1; then
    warn "Claude Code not authenticated. Run: claude login"
fi

# 4. Install Python deps
info "Installing Python dependencies..."
pip install -r "$SCRIPT_DIR/requirements.txt"

# 5. Create dirs
mkdir -p "$SCRIPT_DIR/tasks" "$SCRIPT_DIR/logs"

# 6. Setup cron (optional)
echo ""
info "Setup complete."
echo ""
echo "  To run manually:"
echo "    python run.py /path/to/your/repo"
echo ""
echo "  To run on a schedule (every 30 min):"
echo "    crontab -e"
echo "    */30 * * * * cd $SCRIPT_DIR && python3 run.py /path/to/repo >> logs/cron.log 2>&1"
echo ""
echo "  To authenticate Claude Code:"
echo "    claude login"
echo ""
