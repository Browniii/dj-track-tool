#!/usr/bin/env bash
# Runs djtool inside WSL/Linux with the environment setup.sh created.
export PATH="$HOME/.djtool/bin:$HOME/.local/bin:$PATH"
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
exec "$HOME/.djtool/venv/bin/python" -m djtool "$@"
