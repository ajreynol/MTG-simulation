#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="${ROOT_DIR:-$(cd "$SCRIPT_DIR/.." && pwd)}"
XMAGE_DIR="${XMAGE_DIR:-$ROOT_DIR/xmage}"
XMAGE_SERVER_DIR="${XMAGE_SERVER_DIR:-$XMAGE_DIR/mage-server}"
MAGE_CLIENT_LIB="${MAGE_CLIENT_LIB:-$XMAGE_DIR/mage-client/lib}"
JAVA_SRC="${JAVA_SRC:-$ROOT_DIR/tools/XMageAIBatchRunner.java}"
JAVA_OUT_DIR="${JAVA_OUT_DIR:-$ROOT_DIR/tools}"
XMAGE_BASE_DIR="$(cd "$XMAGE_DIR/.." && pwd)"
JAVA_BIN_DEFAULT="$XMAGE_BASE_DIR/java/jre1.8.0_201.jre/Contents/Home/bin/java"
if [[ ! -x "$JAVA_BIN_DEFAULT" ]]; then
  JAVA_BIN_DEFAULT="$(command -v java || true)"
fi
JAVAC_BIN_DEFAULT="$(command -v javac)"
JAVA_BIN="${JAVA_BIN:-$JAVA_BIN_DEFAULT}"
JAVAC_BIN="${JAVAC_BIN:-$JAVAC_BIN_DEFAULT}"

if [[ ! -d "$MAGE_CLIENT_LIB" ]]; then
  echo "Missing mage client libs at: $MAGE_CLIENT_LIB" >&2
  exit 1
fi
if [[ ! -d "$XMAGE_SERVER_DIR" ]]; then
  echo "Missing XMage server dir at: $XMAGE_SERVER_DIR" >&2
  exit 1
fi
if [[ ! -f "$JAVA_SRC" ]]; then
  echo "Missing Java source: $JAVA_SRC" >&2
  exit 1
fi
if [[ ! -x "$JAVA_BIN" ]]; then
  echo "Java runtime not found/executable: $JAVA_BIN" >&2
  exit 1
fi
if [[ -z "$JAVAC_BIN" || ! -x "$JAVAC_BIN" ]]; then
  echo "javac not found. Set JAVAC_BIN to a valid compiler path." >&2
  exit 1
fi

CLASS_FILE="$JAVA_OUT_DIR/XMageAIBatchRunner.class"
if [[ ! -f "$CLASS_FILE" || "$JAVA_SRC" -nt "$CLASS_FILE" ]]; then
  if "$JAVAC_BIN" --help 2>&1 | grep -q -- '--release'; then
    "$JAVAC_BIN" --release 8 -cp "$MAGE_CLIENT_LIB/*" -d "$JAVA_OUT_DIR" "$JAVA_SRC"
  else
    "$JAVAC_BIN" -source 8 -target 8 -cp "$MAGE_CLIENT_LIB/*" -d "$JAVA_OUT_DIR" "$JAVA_SRC"
  fi
fi

# Run from XMage server dir so CardRepository reads the populated server cards DB.
cd "$XMAGE_SERVER_DIR"
exec "$JAVA_BIN" -cp "$MAGE_CLIENT_LIB/*:$JAVA_OUT_DIR" XMageAIBatchRunner "$@"
