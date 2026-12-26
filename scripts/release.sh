#!/usr/bin/env bash
# Cut a Fjord release from the current commit and publish it to GitHub
# Releases so you (and testers) can `pipx install` the wheel by URL.
#
#   scripts/release.sh beta     # pre-release (a PEP 440 pre-release version)
#   scripts/release.sh prod     # full release (a final version)
#
# The version comes from src/duckterm/__init__.py (single source of truth).
# BETA requires a pre-release version (e.g. 0.4.0b1); PROD requires a final one
# (e.g. 0.4.0) — the script refuses a mismatch so a beta can't ship as prod.
#
# Flow: fixes land on branches -> main. Cut a beta from main; you + friends
# install and test it. When it's proven, bump to the final version and cut prod.
set -euo pipefail
cd "$(dirname "$0")/.."

CHANNEL="${1:-}"
case "$CHANNEL" in
  beta|prod) ;;
  *) echo "usage: scripts/release.sh {beta|prod}" >&2; exit 2 ;;
esac

PY="${PYTHON:-.venv/bin/python}"
RELEASE_COMMIT="$("$PY" scripts/release_preflight.py)"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' src/duckterm/__init__.py)"

# A PEP 440 pre-release has a/b/rc; a final release has none. Match to channel.
if echo "$VERSION" | grep -Eq '(a|b|rc)[0-9]+$'; then IS_PRE=1; else IS_PRE=0; fi
if [ "$CHANNEL" = beta ] && [ "$IS_PRE" = 0 ]; then
  echo "beta needs a pre-release version (e.g. 0.4.0b1); __version__ is $VERSION" >&2
  exit 1
fi
if [ "$CHANNEL" = prod ] && [ "$IS_PRE" = 1 ]; then
  echo "prod needs a final version (e.g. 0.4.0); __version__ is $VERSION" >&2
  exit 1
fi

TAG="v${VERSION}"
if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
  echo "tag $TAG already exists — bump __version__ first" >&2
  exit 1
fi

# The latest release is also the stable native update endpoint. Never publish
# a wheel-only latest release that drops all three edition feeds.
MAC_ASSETS=()
if [ "$CHANNEL" = prod ]; then
  : "${DUCKTERM_MAC_RELEASE_DIR:?Supply the directory containing all three final signed/notarized Mac ZIPs and DMGs}"
  : "${DUCKTERM_SPARKLE_SIGN_TOOL:?Supply the absolute path to pinned Sparkle sign_update}"
  MAC_RELEASE_DIR="$(cd "$DUCKTERM_MAC_RELEASE_DIR" && pwd)"
  FEED_DIR="$(mktemp -d)/feeds"
  "$PY" scripts/build_update_feeds.py --archives "$MAC_RELEASE_DIR" --version "$VERSION" \
    --output "$FEED_DIR" --sign-tool "$DUCKTERM_SPARKLE_SIGN_TOOL" --account duckterm-updates
  "$PY" scripts/verify_mac_installers.py --archives "$MAC_RELEASE_DIR" --version "$VERSION"
  MAC_ASSETS=("$MAC_RELEASE_DIR/DuckTerm-Lite-$VERSION-macos-arm64.zip"
              "$MAC_RELEASE_DIR/DuckTerm-Code-$VERSION-macos-arm64.zip"
              "$MAC_RELEASE_DIR/DuckTerm-Full-$VERSION-macos-arm64.zip"
              "$FEED_DIR/appcast-lite-arm64.xml" "$FEED_DIR/appcast-code-arm64.xml" "$FEED_DIR/appcast-full-arm64.xml")
  for edition in Lite Code Full; do
    MAC_ASSETS+=("$MAC_RELEASE_DIR/DuckTerm-$edition-$VERSION-macos-arm64.dmg")
    # Legacy links retain their profile; only the new DuckTeams alias uses Code.
    # An old Lite download link must never open a different workspace.
    source_edition="$edition"
    for extension in dmg zip; do
      cp "$MAC_RELEASE_DIR/DuckTerm-$source_edition-$VERSION-macos-arm64.$extension" \
         "$FEED_DIR/DuckTerm-$edition-macos-arm64.$extension"
      MAC_ASSETS+=("$FEED_DIR/DuckTerm-$edition-macos-arm64.$extension")
    done
  done
  # Brand aliases copy verified archives without repacking signed app bundles.
  for extension in dmg zip; do
    cp "$MAC_RELEASE_DIR/DuckTerm-Code-$VERSION-macos-arm64.$extension" \
       "$FEED_DIR/DuckTeams-macos-arm64.$extension"
    cp "$MAC_RELEASE_DIR/DuckTerm-Full-$VERSION-macos-arm64.$extension" \
       "$FEED_DIR/DuckWorks-macos-arm64.$extension"
    MAC_ASSETS+=("$FEED_DIR/DuckTeams-macos-arm64.$extension"
                "$FEED_DIR/DuckWorks-macos-arm64.$extension")
    cp "$FEED_DIR/DuckTeams-macos-arm64.$extension" "$FEED_DIR/Fjord-Teams-macos-arm64.$extension"
    cp "$FEED_DIR/DuckWorks-macos-arm64.$extension" "$FEED_DIR/Fjord-Works-macos-arm64.$extension"
    MAC_ASSETS+=("$FEED_DIR/Fjord-Teams-macos-arm64.$extension"
                "$FEED_DIR/Fjord-Works-macos-arm64.$extension")
  done
fi

echo "==> building wheel for $VERSION ($CHANNEL)"
scripts/build_package.sh

WHEEL="$(ls -1 dist/duckterm-*.whl | head -1)"
# The build may take minutes; don't tag if another process changed this checkout.
"$PY" scripts/release_preflight.py --expected-commit "$RELEASE_COMMIT" >/dev/null
echo "==> tagging $TAG"
git tag -a "$TAG" "$RELEASE_COMMIT" -m "Fjord $VERSION ($CHANNEL)"
git push origin "$TAG"

PRERELEASE_FLAG=""
[ "$CHANNEL" = beta ] && PRERELEASE_FLAG="--prerelease"
TITLE="Fjord $VERSION"
[ "$CHANNEL" = beta ] && TITLE="$TITLE (beta)"

echo "==> creating GitHub release $TAG"
gh release create "$TAG" "$PWD/$WHEEL" "$PWD"/dist/duckterm-*.tar.gz "${MAC_ASSETS[@]}" \
  --title "$TITLE" \
  $PRERELEASE_FLAG \
  --notes "Install:
\`\`\`
pipx install $(basename "$WHEEL")   # from the attached wheel
\`\`\`
Or straight from the release URL (see the wheel asset below).

Run isolated so it never collides with another Fjord instance:
\`\`\`
DUCKTERM_INSTANCE=$CHANNEL duckterm serve
DUCKTERM_INSTANCE=$CHANNEL duckterm install-hooks
\`\`\`"

echo "==> stamping docs/releases.md current-versions table"
scripts/stamp_releases_doc.py

echo "==> done: $(gh release view "$TAG" --json url -q .url)"
echo "    commit docs/releases.md if its version table changed."
