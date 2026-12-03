#!/bin/bash
# Build a publishable package: rebuild the dashboard, bundle it into the
# Python package, then build the sdist + wheel. Run before publishing.
set -euo pipefail
cd "$(dirname "$0")/.."

# Capture identity before building. The generated module belongs in artifacts,
# not the source checkout; a later editable install must remain unknown.
VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' src/duckterm/__init__.py)
BUILD_STAMP=src/duckterm/_build.py
if [ -e "$BUILD_STAMP" ] || [ -L "$BUILD_STAMP" ]; then
  echo "Refusing to overwrite an existing build stamp: $BUILD_STAMP" >&2
  exit 1
fi
"${PYTHON:-.venv/bin/python}" scripts/stamp_build.py "$VERSION"
trap 'rm -f "$BUILD_STAMP"' EXIT

echo "==> building dashboard"
(cd web && npm ci --silent && npm run build --silent)

echo "==> bundling dashboard into the package"
rm -rf src/duckterm/dashboard
mkdir -p src/duckterm/dashboard
cp -r web/dist/. src/duckterm/dashboard/

echo "==> building sdist + wheel"
rm -rf dist build ./*.egg-info
# The repo venv has `build` installed; a bare `python` only exists inside an
# activated venv, so this failed when run from a plain shell.
"${PYTHON:-.venv/bin/python}" -m build

echo "==> smoke check: the wheel's server module must import"
# A hunk-filtered commit once shipped an import whose module stayed
# uncommitted — the installed server crashed at startup. Import the server
# from the built wheel in a scratch venv so a broken wheel can't be released.
SMOKE=$(mktemp -d)
"${PYTHON:-.venv/bin/python}" -m venv "$SMOKE/venv"
"$SMOKE/venv/bin/pip" -q install dist/duckterm-*.whl
"$SMOKE/venv/bin/python" -c "import duckterm.server, duckterm.cli"
# 0.4.230 shipped the kits' scripts without their executable bit, and every
# autopilot run failed validation; validate the kits as installed.
"$SMOKE/venv/bin/python" - <<'PY'
from duckterm.autopilot import catalog
from duckterm.kits import manifest, validate

for path in catalog.KITS.iterdir():
    if manifest.has_manifest(path):
        errors = [f for f in validate.validate(manifest.load(path)) if f.level == "error"]
        if errors:
            raise SystemExit("\n".join(map(str, errors)))
PY
rm -rf "$SMOKE"

echo "==> done. Artifacts in dist/:"
ls -1 dist/
