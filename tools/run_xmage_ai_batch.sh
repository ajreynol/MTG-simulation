#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="${ROOT_DIR:-$(cd "$SCRIPT_DIR/.." && pwd)}"
XMAGE_DIR="${XMAGE_DIR:-$ROOT_DIR/xmage}"
XMAGE_SERVER_DIR="${XMAGE_SERVER_DIR:-$XMAGE_DIR/mage-server}"
MAGE_CLIENT_LIB="${MAGE_CLIENT_LIB:-$XMAGE_DIR/mage-client/lib}"
JAVA_SRC="${JAVA_SRC:-$ROOT_DIR/tools/XMageAIBatchRunner.java}"
JAVA_OUT_DIR="${JAVA_OUT_DIR:-$ROOT_DIR/tools}"
XMAGE_BASE_DIR="$(cd "$(dirname "$XMAGE_DIR")" && pwd)"
LOCAL_JDK_DIR="$ROOT_DIR/java/temurin8-jdk"

find_java_bin() {
  if [[ -x "$LOCAL_JDK_DIR/bin/java" ]]; then
    printf '%s\n' "$LOCAL_JDK_DIR/bin/java"
  elif [[ -x "$LOCAL_JDK_DIR/bin/java.exe" ]]; then
    printf '%s\n' "$LOCAL_JDK_DIR/bin/java.exe"
  elif [[ -x "$XMAGE_BASE_DIR/java/jre1.8.0_201.jre/Contents/Home/bin/java" ]]; then
    printf '%s\n' "$XMAGE_BASE_DIR/java/jre1.8.0_201.jre/Contents/Home/bin/java"
  else
    command -v java || true
  fi
}

find_javac_bin() {
  if [[ -x "$LOCAL_JDK_DIR/bin/javac" ]]; then
    printf '%s\n' "$LOCAL_JDK_DIR/bin/javac"
  elif [[ -x "$LOCAL_JDK_DIR/bin/javac.exe" ]]; then
    printf '%s\n' "$LOCAL_JDK_DIR/bin/javac.exe"
  else
    command -v javac || true
  fi
}

classpath_sep() {
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*) printf ';' ;;
    *) printf ':' ;;
  esac
}

java_path() {
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*)
      if command -v cygpath >/dev/null 2>&1; then
        cygpath -w "$1"
      else
        printf '%s\n' "$1"
      fi
      ;;
    *)
      printf '%s\n' "$1"
      ;;
  esac
}

JAVA_BIN_DEFAULT="$(find_java_bin)"
JAVAC_BIN_DEFAULT="$(find_javac_bin)"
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

CLASS_FILE="$JAVA_OUT_DIR/XMageAIBatchRunner.class"
if [[ ! -f "$CLASS_FILE" || "$JAVA_SRC" -nt "$CLASS_FILE" ]]; then
  if [[ -z "$JAVAC_BIN" || ! -x "$JAVAC_BIN" ]]; then
    echo "javac not found. Run ./install_deps.sh or set JAVAC_BIN to a valid compiler path." >&2
    exit 1
  fi
  CLIENT_LIB_CP="$(java_path "$MAGE_CLIENT_LIB")/*"
  JAVA_OUT_CP="$(java_path "$JAVA_OUT_DIR")"
  JAVA_SRC_PATH="$(java_path "$JAVA_SRC")"
  if "$JAVAC_BIN" --help 2>&1 | grep -q -- '--release'; then
    "$JAVAC_BIN" --release 8 -cp "$CLIENT_LIB_CP" -d "$JAVA_OUT_CP" "$JAVA_SRC_PATH"
  else
    "$JAVAC_BIN" -source 8 -target 8 -cp "$CLIENT_LIB_CP" -d "$JAVA_OUT_CP" "$JAVA_SRC_PATH"
  fi
fi

# Run from XMage server dir so CardRepository reads the populated server cards DB.
cd "$XMAGE_SERVER_DIR"
CP_SEP="$(classpath_sep)"
MAGE_CLIENT_CP="$(java_path "$MAGE_CLIENT_LIB")/*"
JAVA_OUT_CP="$(java_path "$JAVA_OUT_DIR")"
exec "$JAVA_BIN" -cp "$MAGE_CLIENT_CP${CP_SEP}$JAVA_OUT_CP" XMageAIBatchRunner "$@"
