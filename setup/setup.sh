#!/usr/bin/env bash
# Installs everything inside WSL (Ubuntu). Safe to run again to update.
# Called by Setup.bat on Windows, or run directly: bash setup/setup.sh
#   --system  only the apt packages (Setup.bat runs this as root: no password prompt)
#   --user    everything else
set -uo pipefail

PROJECT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOME_DIR="$HOME/.djtool"
BIN="$HOME_DIR/bin"
VENV="$HOME_DIR/venv"
mkdir -p "$BIN"
export PATH="$BIN:$HOME/.local/bin:$PATH"

step() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m!! %s\033[0m\n' "$*"; }

SYSTEM=1; USER_PART=1
case "${1:-}" in
  --system) USER_PART=0 ;;
  --user) SYSTEM=0 ;;
esac

if [ "$SYSTEM" = 1 ]; then
  step "System packages (ffmpeg, Chromaprint fpcalc, build tools)"
  SUDO=""; [ "$(id -u)" = 0 ] || SUDO="sudo"
  export DEBIAN_FRONTEND=noninteractive
  { $SUDO apt-get update -y && $SUDO apt-get install -y ffmpeg libchromaprint-tools curl unzip git build-essential jq; } \
    || warn "apt install failed - fix the error above and run setup again"
fi
if [ "$SYSTEM" = 1 ] && [ "$USER_PART" = 0 ] && [ "$(id -u)" = 0 ] && ! getent passwd 1000 >/dev/null; then
  # fresh Ubuntu without a user yet: make one, so the tool doesn't have to run as root
  step "Linux user"
  useradd -m -u 1000 -s /bin/bash dj
  grep -qs '^\[user\]' /etc/wsl.conf || printf '\n[user]\ndefault=dj\n' >> /etc/wsl.conf
fi
[ "$USER_PART" = 1 ] || exit 0

step "uv (Python installer)"
if ! command -v uv >/dev/null; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH="$HOME/.local/bin:$PATH"

step "Main Python environment (Essentia, Beat This!, mutagen, pyrekordbox...)"
uv venv --python 3.12 "$VENV" --allow-existing
uv pip install --python "$VENV/bin/python" --index-strategy unsafe-best-match \
  --extra-index-url https://download.pytorch.org/whl/cpu \
  -r "$PROJECT/requirements.txt" || warn "Some Python packages failed to install (see above)"

step "All-In-One (song sections) in its own environment"
# allin1 needs NATTEN, which only has ready-made Linux wheels for older PyTorch
uv tool install --force --python 3.10 allin1 \
  --with "torch==2.1.2" --with "torchaudio==2.1.2" --with "numpy<2" \
  --with "natten==0.15.1+torch210cpu" \
  --with "madmom @ git+https://github.com/CPJKU/madmom" \
  --find-links https://shi-labs.com/natten/wheels/cpu/torch2.1.0/index.html \
  --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match \
  || warn "All-In-One didn't install - sections will fall back to 16-bar phrases"

step "yt-dlp and spotDL (reading links)"
uv tool install --force yt-dlp || warn "yt-dlp failed"
uv tool install --force spotdl || warn "spotDL failed (only needed for Spotify links)"

# Download the newest Linux x64 asset of a GitHub release into $BIN
gh_release() {  # repo  name-pattern  install-name
  local repo="$1" pat="$2" name="$3" url tmp
  url=$(curl -fsSL "https://api.github.com/repos/$repo/releases/latest" \
        | jq -r '.assets[].browser_download_url' | grep -iE "$pat" | head -n1)
  if [ -z "$url" ]; then warn "No Linux download found for $repo"; return 1; fi
  tmp=$(mktemp -d)
  echo "Downloading $url"
  curl -fsSL "$url" -o "$tmp/dl" || { warn "Download failed: $url"; return 1; }
  case "$url" in
    *.zip) unzip -q -o "$tmp/dl" -d "$tmp/x" ;;
    *.tar.gz|*.tgz) mkdir -p "$tmp/x" && tar -xzf "$tmp/dl" -C "$tmp/x" ;;
    *) mkdir -p "$tmp/x" && cp "$tmp/dl" "$tmp/x/$name" ;;
  esac
  local exe
  exe=$(find "$tmp/x" -type f \( -iname "$name" -o -iname "sldl" -o -iname "slsk-batchdl" -o -iname "${name}*" \) \
        ! -iname "*.pdb" ! -iname "*.json" ! -iname "*.md" | head -n1)
  if [ -z "$exe" ]; then warn "Couldn't find $name inside the download"; return 1; fi
  # keep the whole folder (Sockseek may ship libraries next to the binary)
  rm -rf "$HOME_DIR/$name" && mkdir -p "$HOME_DIR/$name" && cp -r "$(dirname "$exe")"/. "$HOME_DIR/$name/"
  chmod +x "$HOME_DIR/$name/$(basename "$exe")"
  ln -sf "$HOME_DIR/$name/$(basename "$exe")" "$BIN/$name"
  echo "Installed $name"
}

step "Sockseek (Soulseek downloader)"
gh_release fiso64/sockseek 'linux.*(x64|amd64|x86_64)' sockseek || warn "Install Sockseek manually and set soulseek.sockseek_path"

step "fakeflac-go (fake-lossless detector)"
gh_release drichline/fakeflac-go 'linux.*(amd64|x86_64|x64)' fakeflac-go || warn "fakeflac-go missing - spectrum check will be skipped"

step "Config"
if [ ! -f "$PROJECT/config.yaml" ]; then
  cp "$PROJECT/config.example.yaml" "$PROJECT/config.yaml"
  echo "Created config.yaml - open it and fill in your Soulseek login and music folder."
fi

step "Genre/mood models"
"$VENV/bin/python" -m djtool models || warn "Model download failed - run 'djtool models' later"

step "Check"
"$VENV/bin/python" -m djtool doctor
echo
echo "Done. Double-click djtool.bat (Windows) to open the app or ./run.sh (WSL)."
