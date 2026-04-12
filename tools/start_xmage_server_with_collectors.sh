#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
SERVER_DIR="${1:-$ROOT_DIR/xmage/mage-server}"
SERVER_JAR="$SERVER_DIR/lib/mage-server-1.4.58.jar"
DEFAULT_JAVA="$SERVER_DIR/../../java/jre1.8.0_201.jre/Contents/Home/bin/java"
if [[ ! -x "$DEFAULT_JAVA" ]]; then
  if [[ -x "$ROOT_DIR/java/temurin8-jdk/bin/java" ]]; then
    DEFAULT_JAVA="$ROOT_DIR/java/temurin8-jdk/bin/java"
  elif [[ -x "$ROOT_DIR/java/temurin8-jdk/bin/java.exe" ]]; then
    DEFAULT_JAVA="$ROOT_DIR/java/temurin8-jdk/bin/java.exe"
  else
    DEFAULT_JAVA="$(command -v java || true)"
  fi
fi
JAVA_BIN="${JAVA_BIN:-$DEFAULT_JAVA}"

if [[ ! -f "$SERVER_JAR" ]]; then
  echo "Server jar not found: $SERVER_JAR" >&2
  exit 1
fi

if [[ ! -x "$JAVA_BIN" ]]; then
  echo "Java runtime not found/executable: $JAVA_BIN" >&2
  echo "Set JAVA_BIN to a compatible Java 8 path." >&2
  exit 1
fi

cd "$SERVER_DIR"
echo "Starting XMage server with: $JAVA_BIN"
exec "$JAVA_BIN" \
  -Dxmage.dataCollectors.printGameLogs=true \
  -Dxmage.dataCollectors.saveGameHistory=true \
  -Xmx1024m \
  -jar "$SERVER_JAR"
