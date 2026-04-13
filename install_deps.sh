#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$SCRIPT_DIR"
DOWNLOAD_DIR="$ROOT_DIR/.deps/downloads"
BUILD_DIR="$ROOT_DIR/.deps/build"
LOCAL_PYTHON_DIR="$ROOT_DIR/.deps/python"
JAVA_DIR="$ROOT_DIR/java"
LOCAL_JDK_DIR="$JAVA_DIR/temurin8-jdk"
XMAGE_DIR="$ROOT_DIR/xmage"
XMAGE_TAG="${XMAGE_TAG:-xmage_1.4.58V1}"
XMAGE_URL="${XMAGE_URL:-https://sourceforge.net/projects/xmage.mirror/files/$XMAGE_TAG/mage-full_1.4.58-dev_2025-10-06_20-40.zip/download}"
ADOPTIUM_API_BASE="${ADOPTIUM_API_BASE:-https://api.adoptium.net/v3/binary/latest/8/ga}"
PYTHON_STANDALONE_API="${PYTHON_STANDALONE_API:-https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest}"
PYTHON_VERSION_PREFIX="${PYTHON_VERSION_PREFIX:-3.12}"
FORCE=0
DEBUG=0
SKIP_PYTHON=0
SKIP_JAVA=0
SKIP_XMAGE=0

usage() {
  cat <<'USAGE'
Usage: ./install_deps.sh [options]

Downloads repo-local dependencies needed by ./run:
  - Standalone Python 3.12 into ./.deps/python if Python 3.11+ is missing
  - Eclipse Temurin Java 8 JDK into ./java/temurin8-jdk
  - XMage 1.4.58 full distribution into ./xmage

Options:
  --debug        Print shell trace output and extra diagnostics.
  --force        Reinstall local Python, Java, and XMage even if they already exist.
  --skip-python  Do not download/install Python.
  --skip-java    Do not download/install Java.
  --skip-xmage   Do not download/install XMage.
  -h, --help     Show this help.

Environment overrides:
  XMAGE_URL      Download URL for the XMage full zip.
  XMAGE_TAG      XMage release tag, default xmage_1.4.58V1.
  PYTHON_VERSION_PREFIX
                 Python major.minor from python-build-standalone, default 3.12.
USAGE
}

log() {
  printf '%s\n' "$*"
}

section() {
  printf '\n==> %s\n' "$*"
}

debug_log() {
  if [[ "$DEBUG" == "1" ]]; then
    printf '[debug] %s\n' "$*"
  fi
}

fail() {
  printf 'install_deps.sh: %s\n' "$*" >&2
  exit 1
}

path_summary() {
  local path="$1"
  if [[ -d "$path" ]]; then
    log "  path: $path (directory)"
  elif [[ -f "$path" ]]; then
    local bytes
    bytes="$(wc -c < "$path" 2>/dev/null | tr -d '[:space:]' || true)"
    log "  path: $path (${bytes:-unknown} bytes)"
  else
    log "  path: $path (missing)"
  fi
}

list_dir_sample() {
  local dir="$1"
  local depth="${2:-2}"
  if [[ ! -d "$dir" ]]; then
    log "  cannot list missing directory: $dir"
    return
  fi
  log "  sample contents under $dir:"
  find "$dir" -maxdepth "$depth" -mindepth 1 | sed "s#^$dir#    .#" | head -n 40 || true
}

on_error() {
  local code="$?"
  local line="${BASH_LINENO[0]:-unknown}"
  printf 'install_deps.sh: failed near line %s with exit code %s\n' "$line" "$code" >&2
  printf 'install_deps.sh: rerun with ./install_deps.sh --debug for shell trace output\n' >&2
}
trap on_error ERR

while [[ $# -gt 0 ]]; do
  case "$1" in
    --debug)
      DEBUG=1
      ;;
    --force)
      FORCE=1
      ;;
    --skip-python)
      SKIP_PYTHON=1
      ;;
    --skip-java)
      SKIP_JAVA=1
      ;;
    --skip-xmage)
      SKIP_XMAGE=1
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      fail "unknown option: $1"
      ;;
  esac
  shift
done

if [[ "$DEBUG" == "1" ]]; then
  set -x
fi

detect_platform() {
  local kernel machine os arch archive_ext
  kernel="$(uname -s)"
  machine="$(uname -m)"

  case "$kernel" in
    Linux*)
      os="linux"
      archive_ext="tar.gz"
      ;;
    Darwin*)
      os="mac"
      archive_ext="tar.gz"
      ;;
    MINGW*|MSYS*|CYGWIN*)
      os="windows"
      archive_ext="zip"
      ;;
    *)
      fail "unsupported OS from uname -s: $kernel"
      ;;
  esac

  case "$machine" in
    x86_64|amd64)
      arch="x64"
      ;;
    arm64|aarch64)
      arch="aarch64"
      ;;
    *)
      fail "unsupported CPU architecture from uname -m: $machine"
      ;;
  esac

  printf '%s %s %s\n' "$os" "$arch" "$archive_ext"
}

command_exists() {
  command -v "$1" >/dev/null 2>&1
}

is_windows_platform() {
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*) return 0 ;;
    *) return 1 ;;
  esac
}

download_file() {
  local url="$1"
  local dest="$2"
  mkdir -p "$(dirname "$dest")"

  if [[ -f "$dest" && "$FORCE" -eq 0 ]]; then
    log "Using cached download: $dest"
    path_summary "$dest"
    return
  fi

  log "Downloading: $url"
  if command_exists curl; then
    curl --fail --location --retry 3 --retry-delay 2 --output "$dest" "$url"
  elif command_exists wget; then
    wget --tries=3 --output-document="$dest" "$url"
  else
    fail "need curl or wget to download dependencies"
  fi
  path_summary "$dest"
  [[ -s "$dest" ]] || fail "download produced an empty file: $dest"
}

fetch_url() {
  local url="$1"
  if command_exists curl; then
    curl --fail --silent --show-error --location "$url"
  elif command_exists wget; then
    wget --quiet --output-document=- "$url"
  else
    fail "need curl or wget to download dependencies"
  fi
}

windows_path() {
  local path="$1"
  if command_exists cygpath; then
    cygpath -w "$path"
  else
    printf '%s\n' "$path"
  fi
}

java_path() {
  local path="$1"
  if is_windows_platform; then
    windows_path "$path"
  else
    printf '%s\n' "$path"
  fi
}

extract_archive() {
  local archive="$1"
  local dest="$2"
  mkdir -p "$dest"
  log "Extracting: $archive"
  log "  destination: $dest"

  case "$archive" in
    *.tar.gz|*.tgz)
      command_exists tar || fail "need tar to extract $archive"
      tar -xzf "$archive" -C "$dest"
      ;;
    *.zip)
      if is_windows_platform && command_exists powershell.exe; then
        powershell.exe -NoProfile -Command "Expand-Archive -Force -LiteralPath '$(windows_path "$archive")' -DestinationPath '$(windows_path "$dest")'"
      elif is_windows_platform && command_exists powershell; then
        powershell -NoProfile -Command "Expand-Archive -Force -LiteralPath '$(windows_path "$archive")' -DestinationPath '$(windows_path "$dest")'"
      elif command_exists unzip; then
        unzip -q "$archive" -d "$dest"
      elif command_exists powershell.exe; then
        powershell.exe -NoProfile -Command "Expand-Archive -Force -LiteralPath '$(windows_path "$archive")' -DestinationPath '$(windows_path "$dest")'"
      elif command_exists powershell; then
        powershell -NoProfile -Command "Expand-Archive -Force -LiteralPath '$(windows_path "$archive")' -DestinationPath '$(windows_path "$dest")'"
      else
        fail "need unzip or PowerShell Expand-Archive to extract $archive"
      fi
      ;;
    *)
      fail "unsupported archive type: $archive"
      ;;
  esac
  list_dir_sample "$dest" 2
}

remove_dir() {
  local dir="$1"
  if [[ -n "$dir" && "$dir" == "$ROOT_DIR"/* && -d "$dir" ]]; then
    debug_log "removing directory: $dir"
    if rm -rf "$dir"; then
      return
    fi
    log "  rm failed for $dir; retrying with PowerShell Remove-Item"
    if command_exists powershell.exe; then
      powershell.exe -NoProfile -Command "Remove-Item -Recurse -Force -LiteralPath '$(windows_path "$dir")'"
    elif command_exists powershell; then
      powershell -NoProfile -Command "Remove-Item -Recurse -Force -LiteralPath '$(windows_path "$dir")'"
    else
      fail "could not remove directory and PowerShell is unavailable: $dir"
    fi
  elif [[ -d "$dir" ]]; then
    fail "refusing to remove path outside repo: $dir"
  fi
}

remove_file() {
  local file="$1"
  if [[ -n "$file" && "$file" == "$ROOT_DIR"/* && -f "$file" ]]; then
    debug_log "removing file: $file"
    rm -f "$file"
  elif [[ -f "$file" ]]; then
    fail "refusing to remove file outside repo: $file"
  fi
}

copy_dir_contents() {
  local src="$1"
  local dest="$2"
  mkdir -p "$dest"
  if command_exists cp; then
    cp -a "$src"/. "$dest"/
  elif command_exists powershell.exe; then
    powershell.exe -NoProfile -Command "Copy-Item -Recurse -Force -Path '$(windows_path "$src")\*' -Destination '$(windows_path "$dest")'"
  elif command_exists powershell; then
    powershell -NoProfile -Command "Copy-Item -Recurse -Force -Path '$(windows_path "$src")\*' -Destination '$(windows_path "$dest")'"
  else
    fail "need cp or PowerShell Copy-Item to move extracted directories"
  fi
}

move_dir_into_place() {
  local src="$1"
  local dest="$2"
  [[ -d "$src" ]] || fail "source directory missing: $src"
  remove_dir "$dest"
  log "Moving into place:"
  log "  from: $src"
  log "  to:   $dest"
  if mv "$src" "$dest"; then
    path_summary "$dest"
    return
  fi

  log "  mv failed; retrying with directory copy fallback"
  remove_dir "$dest"
  copy_dir_contents "$src" "$dest"
  path_summary "$dest"
}

validate_zip_archive() {
  local archive="$1"
  log "Validating zip archive: $archive"
  if is_windows_platform && command_exists powershell.exe; then
    powershell.exe -NoProfile -Command "try { Add-Type -AssemblyName System.IO.Compression.FileSystem; \$zip = [IO.Compression.ZipFile]::OpenRead('$(windows_path "$archive")'); \$zip.Dispose(); exit 0 } catch { Write-Error \$_.Exception.Message; exit 1 }"
  elif is_windows_platform && command_exists powershell; then
    powershell -NoProfile -Command "try { Add-Type -AssemblyName System.IO.Compression.FileSystem; \$zip = [IO.Compression.ZipFile]::OpenRead('$(windows_path "$archive")'); \$zip.Dispose(); exit 0 } catch { Write-Error \$_.Exception.Message; exit 1 }"
  elif command_exists unzip; then
    unzip -tq "$archive" >/dev/null
  elif command_exists powershell.exe; then
    powershell.exe -NoProfile -Command "try { Add-Type -AssemblyName System.IO.Compression.FileSystem; \$zip = [IO.Compression.ZipFile]::OpenRead('$(windows_path "$archive")'); \$zip.Dispose(); exit 0 } catch { Write-Error \$_.Exception.Message; exit 1 }"
  elif command_exists powershell; then
    powershell -NoProfile -Command "try { Add-Type -AssemblyName System.IO.Compression.FileSystem; \$zip = [IO.Compression.ZipFile]::OpenRead('$(windows_path "$archive")'); \$zip.Dispose(); exit 0 } catch { Write-Error \$_.Exception.Message; exit 1 }"
  else
    log "  warning: cannot validate zip because unzip/PowerShell is unavailable"
    return 0
  fi
}

download_valid_zip() {
  local url="$1"
  local dest="$2"
  if [[ -f "$dest" && "$FORCE" -eq 0 ]]; then
    log "Using cached download: $dest"
    path_summary "$dest"
    if validate_zip_archive "$dest"; then
      return
    fi
    log "Cached zip is invalid; deleting stale cache and downloading again."
    remove_file "$dest"
  fi

  download_file "$url" "$dest"
  validate_zip_archive "$dest" || {
    path_summary "$dest"
    fail "downloaded file is not a valid zip archive: $dest"
  }
}

print_config_summary() {
  local platform
  platform="$(detect_platform)"
  section "Configure"
  log "Root: $ROOT_DIR"
  log "Platform: $platform"
  log "Download cache: $DOWNLOAD_DIR"
  log "Build scratch: $BUILD_DIR"
  log "Force reinstall: $FORCE"
  log "Debug trace: $DEBUG"
  log "Tools:"
  log "  curl: $(command -v curl || true)"
  log "  wget: $(command -v wget || true)"
  log "  tar: $(command -v tar || true)"
  log "  unzip: $(command -v unzip || true)"
  log "  powershell.exe: $(command -v powershell.exe || true)"
  log "  powershell: $(command -v powershell || true)"
}

java_exe_name() {
  local base="$1"
  if [[ -x "$base/bin/java" ]]; then
    printf '%s/bin/java\n' "$base"
  elif [[ -x "$base/bin/java.exe" ]]; then
    printf '%s/bin/java.exe\n' "$base"
  else
    return 1
  fi
}

javac_exe_name() {
  local base="$1"
  if [[ -x "$base/bin/javac" ]]; then
    printf '%s/bin/javac\n' "$base"
  elif [[ -x "$base/bin/javac.exe" ]]; then
    printf '%s/bin/javac.exe\n' "$base"
  else
    return 1
  fi
}

python_exe_name() {
  local base="$1"
  if [[ -x "$base/bin/python3" ]]; then
    printf '%s/bin/python3\n' "$base"
  elif [[ -x "$base/bin/python" ]]; then
    printf '%s/bin/python\n' "$base"
  elif [[ -x "$base/python.exe" ]]; then
    printf '%s/python.exe\n' "$base"
  elif [[ -x "$base/bin/python.exe" ]]; then
    printf '%s/bin/python.exe\n' "$base"
  else
    return 1
  fi
}

python_is_compatible() {
  local python_bin="$1"
  "$python_bin" - <<'PY'
import sys
raise SystemExit(0 if sys.version_info >= (3, 11) else 1)
PY
}

find_system_python() {
  local candidate
  for candidate in python3 python; do
    if command_exists "$candidate" && python_is_compatible "$candidate" >/dev/null 2>&1; then
      command -v "$candidate"
      return 0
    fi
  done
  return 1
}

find_python_root() {
  local search_root="$1"
  local candidate
  while IFS= read -r candidate; do
    if python_exe_name "$candidate" >/dev/null 2>&1; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done < <(find "$search_root" -type d)
  return 1
}

find_jdk_root() {
  local search_root="$1"
  local candidate
  while IFS= read -r candidate; do
    if [[ -x "$candidate/bin/java" || -x "$candidate/bin/java.exe" ]] && [[ -x "$candidate/bin/javac" || -x "$candidate/bin/javac.exe" ]]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done < <(find "$search_root" -type d)
  return 1
}

find_xmage_root() {
  local search_root="$1"
  local server_dir candidate
  while IFS= read -r server_dir; do
    candidate="$(cd "$server_dir/.." && pwd)"
    if [[ -d "$candidate/mage-client/lib" && -d "$candidate/mage-server/lib" ]]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done < <(find "$search_root" -type d -name mage-server)
  return 1
}

python_triplet() {
  local platform os arch
  platform="$(detect_platform)"
  read -r os arch _ <<<"$platform"

  case "$os/$arch" in
    linux/x64) printf 'x86_64-unknown-linux-gnu' ;;
    linux/aarch64) printf 'aarch64-unknown-linux-gnu' ;;
    mac/x64) printf 'x86_64-apple-darwin' ;;
    mac/aarch64) printf 'aarch64-apple-darwin' ;;
    windows/x64) printf 'x86_64-pc-windows-msvc' ;;
    windows/aarch64) printf 'aarch64-pc-windows-msvc' ;;
    *) fail "unsupported Python standalone platform: $os/$arch" ;;
  esac
}

find_python_download_url() {
  local triplet metadata url
  triplet="$(python_triplet)"
  metadata="$(fetch_url "$PYTHON_STANDALONE_API")"
  url="$(
    printf '%s\n' "$metadata" |
      grep '"browser_download_url"' |
      grep "cpython-$PYTHON_VERSION_PREFIX" |
      grep "$triplet" |
      grep 'install_only_stripped' |
      grep '\.tar\.gz"' |
      sed -E 's/.*"browser_download_url": "([^"]+)".*/\1/' |
      head -n 1 || true
  )"
  if [[ -z "$url" ]]; then
    url="$(
      printf '%s\n' "$metadata" |
        grep '"browser_download_url"' |
        grep "cpython-$PYTHON_VERSION_PREFIX" |
        grep "$triplet" |
        grep 'install_only' |
        grep '\.tar\.gz"' |
        sed -E 's/.*"browser_download_url": "([^"]+)".*/\1/' |
        head -n 1 || true
    )"
  fi
  [[ -n "$url" ]] || fail "could not find a python-build-standalone asset for Python $PYTHON_VERSION_PREFIX on $triplet"
  printf '%s\n' "$url"
}

install_python() {
  local local_python url archive extract_dir python_root
  local_python="$(python_exe_name "$LOCAL_PYTHON_DIR" || true)"
  if [[ -n "$local_python" && "$FORCE" -eq 0 ]] && python_is_compatible "$local_python"; then
    log "Python: already installed at $local_python"
    return
  fi

  url="$(find_python_download_url)"
  archive="$DOWNLOAD_DIR/python-standalone.tar.gz"
  extract_dir="$BUILD_DIR/python-standalone"

  remove_dir "$extract_dir"
  mkdir -p "$extract_dir"
  download_file "$url" "$archive"
  extract_archive "$archive" "$extract_dir"
  python_root="$(find_python_root "$extract_dir")" || fail "downloaded Python archive did not contain a Python executable"
  remove_dir "$LOCAL_PYTHON_DIR"
  mv "$python_root" "$LOCAL_PYTHON_DIR"
  log "Python: installed at $(python_exe_name "$LOCAL_PYTHON_DIR")"
}

ensure_python() {
  section "Python"
  local python_bin
  python_bin="$(find_system_python || true)"
  if [[ -n "$python_bin" ]]; then
    log "Python: $("$python_bin" --version 2>&1)"
    return
  fi

  if [[ "$SKIP_PYTHON" -eq 1 ]]; then
    fail "Python 3.11+ is required because the repo uses datetime.UTC and modern type syntax."
  fi

  install_python
  python_bin="$(python_exe_name "$LOCAL_PYTHON_DIR")"
  log "Python: $("$python_bin" --version 2>&1)"
}

install_java() {
  section "Java"
  if [[ -x "$LOCAL_JDK_DIR/bin/java" || -x "$LOCAL_JDK_DIR/bin/java.exe" ]]; then
    if [[ "$FORCE" -eq 0 ]]; then
      log "Java: already installed at $LOCAL_JDK_DIR"
      return
    fi
    remove_dir "$LOCAL_JDK_DIR"
  fi

  local platform os arch archive_ext url archive extract_dir jdk_root
  platform="$(detect_platform)"
  read -r os arch archive_ext <<<"$platform"
  url="$ADOPTIUM_API_BASE/$os/$arch/jdk/hotspot/normal/eclipse?project=jdk"
  archive="$DOWNLOAD_DIR/temurin8-jdk-$os-$arch.$archive_ext"
  extract_dir="$BUILD_DIR/temurin8-jdk"

  remove_dir "$extract_dir"
  mkdir -p "$extract_dir" "$JAVA_DIR"
  download_file "$url" "$archive"
  extract_archive "$archive" "$extract_dir"
  jdk_root="$(find_jdk_root "$extract_dir")" || fail "downloaded JDK archive did not contain bin/java and bin/javac"
  remove_dir "$LOCAL_JDK_DIR"
  mv "$jdk_root" "$LOCAL_JDK_DIR"
  log "Java: installed at $LOCAL_JDK_DIR"
}

install_xmage() {
  section "XMage"
  log "XMage tag: $XMAGE_TAG"
  log "XMage URL: $XMAGE_URL"
  log "XMage target: $XMAGE_DIR"

  if [[ -f "$XMAGE_DIR/mage-server/lib/mage-server-1.4.58.jar" && -d "$XMAGE_DIR/mage-client/lib" ]]; then
    if [[ "$FORCE" -eq 0 ]]; then
      log "XMage: already installed at $XMAGE_DIR"
      return
    fi
    remove_dir "$XMAGE_DIR"
  fi

  local archive extract_dir xmage_root
  archive="$DOWNLOAD_DIR/$XMAGE_TAG.zip"
  extract_dir="$BUILD_DIR/$XMAGE_TAG"

  remove_dir "$extract_dir"
  mkdir -p "$extract_dir"
  download_valid_zip "$XMAGE_URL" "$archive"
  extract_archive "$archive" "$extract_dir"
  log "Searching extracted archive for XMage directories..."
  xmage_root="$(find_xmage_root "$extract_dir")" || {
    list_dir_sample "$extract_dir" 4
    fail "downloaded XMage archive did not contain mage-client/lib and mage-server/lib"
  }
  log "Found XMage root: $xmage_root"
  path_summary "$xmage_root/mage-client/lib"
  path_summary "$xmage_root/mage-server/lib"
  path_summary "$xmage_root/mage-server/lib/mage-server-1.4.58.jar"
  move_dir_into_place "$xmage_root" "$XMAGE_DIR"
  log "XMage: installed at $XMAGE_DIR"
}

write_env_file() {
  local python_bin java_bin javac_bin
  python_bin="$(python_exe_name "$LOCAL_PYTHON_DIR" || find_system_python || true)"
  java_bin="$(java_exe_name "$LOCAL_JDK_DIR" || true)"
  javac_bin="$(javac_exe_name "$LOCAL_JDK_DIR" || true)"

  cat > "$ROOT_DIR/.deps/env.sh" <<EOF
# Source this file only if you want explicit paths in your shell:
#   source .deps/env.sh
export PYTHON_BIN="$python_bin"
export XMAGE_DIR="$XMAGE_DIR"
export JAVA_BIN="$java_bin"
export JAVAC_BIN="$javac_bin"
EOF
}

classpath_sep() {
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*) printf ';' ;;
    *) printf ':' ;;
  esac
}

compile_runner() {
  section "Compile XMage batch runner"
  local javac_bin sep client_lib_cp java_out_dir java_src
  javac_bin="${JAVAC_BIN:-$(javac_exe_name "$LOCAL_JDK_DIR" || command -v javac || true)}"
  [[ -n "$javac_bin" ]] || fail "javac not found after Java setup"
  [[ -d "$XMAGE_DIR/mage-client/lib" ]] || fail "XMage client libs missing at $XMAGE_DIR/mage-client/lib"

  sep="$(classpath_sep)"
  client_lib_cp="$(java_path "$XMAGE_DIR/mage-client/lib")/*"
  java_out_dir="$(java_path "$ROOT_DIR/tools")"
  java_src="$(java_path "$ROOT_DIR/tools/XMageAIBatchRunner.java")"
  if "$javac_bin" --help 2>&1 | grep -q -- '--release'; then
    "$javac_bin" --release 8 -cp "$client_lib_cp" -d "$java_out_dir" "$java_src"
  else
    "$javac_bin" -source 8 -target 8 -cp "$client_lib_cp" -d "$java_out_dir" "$java_src"
  fi

  log "Runner: compiled tools/XMageAIBatchRunner.class (classpath separator '$sep')"
}

verify_install() {
  section "Verify"
  local python_bin
  python_bin="$(python_exe_name "$LOCAL_PYTHON_DIR" || find_system_python || true)"
  [[ -n "$python_bin" ]] || fail "Python 3.11+ not found"
  python_is_compatible "$python_bin" || fail "Python must be 3.11+"

  [[ -d "$XMAGE_DIR/mage-client/lib" ]] || fail "missing XMage client libs at $XMAGE_DIR/mage-client/lib"
  [[ -d "$XMAGE_DIR/mage-server" ]] || fail "missing XMage server at $XMAGE_DIR/mage-server"
  [[ -f "$XMAGE_DIR/mage-server/lib/mage-server-1.4.58.jar" ]] || fail "missing XMage server jar under $XMAGE_DIR/mage-server/lib"

  local java_bin javac_bin
  java_bin="${JAVA_BIN:-$(java_exe_name "$LOCAL_JDK_DIR" || command -v java || true)}"
  javac_bin="${JAVAC_BIN:-$(javac_exe_name "$LOCAL_JDK_DIR" || command -v javac || true)}"
  [[ -n "$java_bin" ]] || fail "java not found"
  [[ -n "$javac_bin" ]] || fail "javac not found"

  log "Java runtime: $("$java_bin" -version 2>&1 | head -n 1)"
  log "Java compiler: $("$javac_bin" -version 2>&1 | head -n 1)"
}

main() {
  mkdir -p "$DOWNLOAD_DIR" "$BUILD_DIR"

  print_config_summary
  ensure_python
  if [[ "$SKIP_JAVA" -eq 0 ]]; then
    install_java
  fi
  if [[ "$SKIP_XMAGE" -eq 0 ]]; then
    install_xmage
  fi

  write_env_file
  verify_install
  compile_runner

  cat <<EOF

Configure complete.

Start the XMage server in one terminal:
  tools/start_xmage_server_with_collectors.sh

Then run a matchup from another terminal:
  ./run infect "Dark Ritual"

EOF
}

main "$@"
