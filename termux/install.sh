#!/data/data/com.termux/files/usr/bin/bash
# Celltamer — one-time setup on Android (Termux). Run from inside the cloned repo:  bash termux/install.sh
set -e
cd "$(dirname "$0")/.."
echo "→ Updating Termux and installing Python, pip and git…"
yes "" | pkg upgrade -y >/dev/null 2>&1 || true
pkg install -y python python-pip git iproute2 >/dev/null
# A Python upgrade can leave an older, broken pip behind ("No module named pip._internal...")
if ! python -m pip --version >/dev/null 2>&1 || ! python -c "import pip._internal.operations.install.wheel" 2>/dev/null; then
  echo "→ Repairing pip…"
  pkg reinstall -y python-pip >/dev/null
fi
echo "→ Installing Python packages (pure Python, no compiling)…"
python -m pip install --quiet -r requirements-phone.txt
mkdir -p data
# the app was called NetPulse before: remove its old shortcuts
rm -f "$PREFIX/bin/netpulse" "$PREFIX/bin/netpulse-update"
# shortcut: type 'celltamer' in Termux to start it
cat > "$PREFIX/bin/celltamer" <<EOS
#!/data/data/com.termux/files/usr/bin/bash
cd "$(pwd)"
command -v termux-wake-lock >/dev/null && termux-wake-lock
exec python celltamer_phone.py
EOS
chmod +x "$PREFIX/bin/celltamer"
# shortcut: 'celltamer-update' pulls the latest version from GitHub
cat > "$PREFIX/bin/celltamer-update" <<EOS
#!/data/data/com.termux/files/usr/bin/bash
cd "$(pwd)" && git pull && python -m pip install --quiet -r requirements-phone.txt && echo "Updated — restart Celltamer."
EOS
chmod +x "$PREFIX/bin/celltamer-update"
echo
echo "✓ Done. Start Celltamer with:   celltamer"
echo "  Then open http://127.0.0.1:8765 in Chrome on this phone."
echo "  Update later with:            celltamer-update"
