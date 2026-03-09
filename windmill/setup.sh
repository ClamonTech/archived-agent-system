#!/usr/bin/env bash
set -euo pipefail

# Setup Windmill workspaces, users, and scripts via the Windmill CLI.
# Run this after 'deploy.sh local' or 'deploy.sh prod' has started services.
#
# Prerequisites:
#   - Windmill is running
#   - wmill CLI installed: pip install wmill
#
# Usage:
#   ./windmill/setup.sh <windmill_url> <admin_token>
#
# Example:
#   ./windmill/setup.sh http://localhost:8000 <token_from_windmill_ui>

WINDMILL_URL="${1:?Usage: ./windmill/setup.sh <windmill_url> <admin_token>}"
ADMIN_TOKEN="${2:?Usage: ./windmill/setup.sh <windmill_url> <admin_token>}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

GREEN='\033[0;32m'
NC='\033[0m'
info() { echo -e "${GREEN}[INFO]${NC} $*"; }

export WM_TOKEN="$ADMIN_TOKEN"
export WM_BASE_URL="$WINDMILL_URL"

# --- Create workspaces (one per project, add more as needed) ---
info "Creating workspaces..."
wmill workspace add default --url "$WINDMILL_URL" --token "$ADMIN_TOKEN" 2>/dev/null || true

# --- Create users ---
info "Creating users..."
# Users are created via Windmill UI or API. Prompt admin to do it.
echo ""
echo "  Next steps (do these in the Windmill UI at $WINDMILL_URL):"
echo ""
echo "  1. Log in as admin"
echo "  2. Go to Settings → Users"
echo "  3. Create user: alice (alice@example.com)"
echo "  4. Create user: bob (bob@example.com)"
echo "  5. Add both users to the workspaces they need access to"
echo "  6. Each user: go to Account → Tokens → Create Token"
echo "     This token is used for API calls:"
echo "     curl -H 'Authorization: Bearer <token>' $WINDMILL_URL/api/..."
echo ""
echo "  7. Store git tokens as Windmill secrets:"
echo "     For each user, go to Variables → Add Variable:"
echo "       Path: u/alice/git_token"
echo "       Value: ghp_xxxx (their GitHub PAT)"
echo "       Secret: YES (encrypts the value)"
echo ""
echo "     Same for bob: u/bob/git_token"
echo "     These are encrypted in Postgres, decrypted only at runtime."
echo ""

# --- Push scripts ---
info "Pushing scripts to Windmill..."

for script in "$SCRIPT_DIR"/scripts/*.py; do
    name=$(basename "$script" .py)
    info "  Pushing script: $name"
    wmill script push "f/scripts/$name" "$script" \
        --language python3 \
        2>/dev/null || echo "    (script may already exist, skipping)"
done

info "Done. Scripts are now available as API endpoints."
echo ""
echo "  API endpoints:"
echo "    POST $WINDMILL_URL/api/w/<workspace>/jobs/run/p/f/scripts/run_agent"
echo "    POST $WINDMILL_URL/api/w/<workspace>/jobs/run/p/f/scripts/list_available"
echo "    POST $WINDMILL_URL/api/w/<workspace>/jobs/run/p/f/scripts/check_permissions"
echo ""
echo "  Example:"
echo "    curl -X POST $WINDMILL_URL/api/w/default/jobs/run/p/f/scripts/run_agent \\"
echo "      -H 'Authorization: Bearer <user_token>' \\"
echo "      -H 'Content-Type: application/json' \\"
echo "      -d '{\"skill\": \"code_review\", \"model\": \"claude-sonnet\", \"task_input\": {\"file_path\": \"src/main.py\"}}'"
