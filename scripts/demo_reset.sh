#!/usr/bin/env bash
# Reset the demo to a clean start, before each showcase:
#
#   ./scripts/demo_reset.sh          # asks first
#   ./scripts/demo_reset.sh --yes    # no question (e.g. when rehearsing)
#
# Brings MongoDB down and deletes its volumes (every plan, conversation, action
# log and policy in the local database), clears the demo service desk's tickets,
# then brings MongoDB back up and ingests the demo policies again.
#
# Why wipe everything rather than delete a few records: a plan created while a
# connector was off keeps its "not connected" problem for good (failed handoffs
# aren't retried, see TODO.md), and old tickets would carry the numbering on.
# A demo should start from exactly the state a new company would.
#
# Assumes Docker Desktop and Ollama (with qwen3-embedding:4b) are installed.
# Run it from anywhere; it works in the repo root.

set -euo pipefail
cd "$(dirname "$0")/.."

OLLAMA_URL="${OLLAMA_URL:-http://localhost:11434}"
TICKETS="var/demo-tickets.json"   # connectors.ticketing.settings.path in config/company.yaml

fail() { echo "✗ $*" >&2; exit 1; }

# -- check before deleting anything ------------------------------------------
command -v docker >/dev/null || fail "docker isn't on your PATH. Is Docker Desktop installed?"
docker info >/dev/null 2>&1 || fail "Docker isn't running. Start Docker Desktop and try again."
curl -sf "$OLLAMA_URL/api/tags" >/dev/null \
  || fail "Ollama isn't answering at $OLLAMA_URL. Open the Ollama app (or run: ollama serve) and try again."
uv run --quiet python -m onboarding_agent.check_config >/dev/null \
  || fail "config/ has problems; run: uv run python -m onboarding_agent.check_config"

if [[ "${1:-}" != "--yes" && "${1:-}" != "-y" ]]; then
  echo "This deletes ALL local MongoDB data (plans, conversations, policies) and the demo tickets."
  read -r -p "Reset the demo? [y/N] " answer
  [[ "$answer" =~ ^[Yy]$ ]] || { echo "Nothing changed."; exit 0; }
fi

# -- reset ---------------------------------------------------------------------
echo "→ Bringing MongoDB down and deleting its data"
docker compose down -v --remove-orphans

echo "→ Clearing the demo service desk"
rm -f "$TICKETS" "$TICKETS.lock"

echo "→ Bringing MongoDB up (waits until vector search is ready)"
docker compose up -d --wait

echo "→ Ingesting the demo policies"
uv run --quiet python -m onboarding_agent.policies.cli ingest seed/policies/policies.yaml

cat <<'DONE'

✓ Demo reset. Next (see docs/demo.md):
  App:    uv run --env-file .env uvicorn onboarding_agent.api.app:app --reload
  HR:     uv run python -m onboarding_agent.onboarding.cli invite-hr anna@larkspur.example
          then sign in and start onboarding for HR-EMP-00001
  IT:     uv run python scripts/demo_desk.py list
  Priya:  uv run --env-file .env python -m onboarding_agent.agent.cli HR-EMP-00001 --new
DONE
