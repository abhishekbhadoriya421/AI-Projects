#!/data/data/com.termux/files/usr/bin/bash
# pypocket: talk to the PyPocket app from Termux.
#
# Install (once, with "Termux connection" switched on in the app):
#   curl -s http://127.0.0.1:8765/client > $PREFIX/bin/pypocket && chmod +x $PREFIX/bin/pypocket
#   pypocket login <token shown in the app>
#
# Then:  pypocket help
set -u
CONF="$HOME/.pypocket"
PORT=8765
TOKEN=""
[ -f "$CONF" ] && . "$CONF"
BASE="http://127.0.0.1:$PORT"

die() { echo "pypocket: $*" >&2; exit 1; }

need_curl() { command -v curl >/dev/null 2>&1 || die "curl missing: pkg install curl"; }

# api METHOD ENDPOINT [curl args...]
api() {
  local method="$1" ep="$2"; shift 2
  [ -n "$TOKEN" ] || die "not logged in. Run: pypocket login <token from the app>"
  local out code
  out=$(mktemp)
  code=$(curl -sS -o "$out" -w '%{http_code}' -X "$method" -H "X-Token: $TOKEN" "$@" "$BASE$ep") \
    || { rm -f "$out"; die "can't reach the app on port $PORT. Open PyPocket → ⋮ → Termux connection, and switch it on."; }
  if [ "$code" != "200" ]; then
    cat "$out" >&2; rm -f "$out"; exit 1
  fi
  cat "$out"; rm -f "$out"
}

# stream METHOD ENDPOINT [curl args...]  (live output, e.g. run)
stream() {
  local method="$1" ep="$2"; shift 2
  [ -n "$TOKEN" ] || die "not logged in. Run: pypocket login <token from the app>"
  curl -sS -N --fail-with-body -X "$method" -H "X-Token: $TOKEN" "$@" "$BASE$ep" \
    || die "request failed (is the app's Termux connection on?)"
}

push_file() {  # local remote
  api POST /write --url-query "path=$2" --data-binary "@$1" -H "Content-Type: application/octet-stream" >/dev/null \
    && echo "↑ $1 → $2"
}

pull_file() {  # remote local
  mkdir -p "$(dirname "$2")"
  api GET /cat --get --data-urlencode "path=$1" > "$2" && echo "↓ $1 → $2"
}

usage() {
  cat <<'EOF'
pypocket: use the PyPocket app from Termux

  pypocket login <token> [port]     save the token shown in the app
  pypocket ping                     check the connection
  pypocket ls [folder]              list files in the app workspace
  pypocket tree [folder]            all files, recursively
  pypocket cat <file>               print a file
  pypocket push <local> [remote]    copy a file or folder into the app
  pypocket pull <remote> [local]    copy a file or folder out of the app
  pypocket mkdir <folder>           create a folder
  pypocket rm <path>                delete a file or folder
  pypocket mv <from> <to>           rename / move
  pypocket open <file>              open a file in the app's editor
  pypocket run <file.py> [args…]    run with the app's Python (numpy, pandas,
                                    sklearn, matplotlib). If <file.py> exists
                                    here in Termux, it is pushed first.
                                    Pipe input:  pypocket run quiz.py < answers.txt
  pypocket exec '<code>'            run a line of Python, e.g. 'import numpy; print(numpy.__version__)'
  pypocket where                    where the workspace lives on the phone

Paths are relative to the app's workspace root.
EOF
}

need_curl
cmd="${1:-help}"; shift || true
case "$cmd" in
  login)
    [ $# -ge 1 ] || die "usage: pypocket login <token> [port]"
    printf 'TOKEN=%q\nPORT=%q\n' "$1" "${2:-8765}" > "$CONF"; chmod 600 "$CONF"
    TOKEN="$1"; PORT="${2:-8765}"; BASE="http://127.0.0.1:$PORT"
    api GET /ping && echo "saved to $CONF" ;;
  ping) api GET /ping ;;
  where) api GET /ping | sed -n 's/^workspace: //p' ;;
  ls) api GET /ls --get --data-urlencode "path=${1:-}" ;;
  tree) api GET /tree --get --data-urlencode "path=${1:-}" | cut -f1 ;;
  cat) [ $# -ge 1 ] || die "usage: pypocket cat <file>"; api GET /cat --get --data-urlencode "path=$1" ;;
  mkdir) [ $# -ge 1 ] || die "usage: pypocket mkdir <folder>"; api POST /mkdir --url-query "path=$1" ;;
  rm) [ $# -ge 1 ] || die "usage: pypocket rm <path>"; api POST /rm --url-query "path=$1" ;;
  mv) [ $# -ge 2 ] || die "usage: pypocket mv <from> <to>"; api POST /mv --url-query "from=$1" --url-query "to=$2" ;;
  open) [ $# -ge 1 ] || die "usage: pypocket open <file>"; api POST /open --url-query "path=$1" ;;
  push)
    [ $# -ge 1 ] || die "usage: pypocket push <local> [remote]"
    src="${1%/}"; dst="${2:-$(basename "$src")}"; dst="${dst%/}"
    if [ -d "$src" ]; then
      (cd "$src" && find . -type f -not -path '*/.git/*' -not -path '*/__pycache__/*') | sed 's|^\./||' |
        while IFS= read -r f; do push_file "$src/$f" "$dst/$f" || exit 1; done
    elif [ -f "$src" ]; then
      push_file "$src" "$dst"
    else
      die "no such file: $src"
    fi ;;
  pull)
    [ $# -ge 1 ] || die "usage: pypocket pull <remote> [local]"
    src="${1%/}"; dst="${2:-$(basename "${src:-workspace}")}"; dst="${dst%/}"
    list=$(api GET /tree --get --data-urlencode "path=$src" 2>/dev/null) || list=""
    if [ -n "$list" ]; then
      printf '%s\n' "$list" | cut -f1 | while IFS= read -r f; do
        rel="${f#"$src"}"; rel="${rel#/}"
        pull_file "$f" "$dst/$rel" || exit 1
      done
    else
      pull_file "$src" "$dst"
    fi ;;
  run)
    [ $# -ge 1 ] || die "usage: pypocket run <file.py> [args…]"
    file="$1"; shift
    if [ -f "$file" ]; then
      remote="termux/$(basename "$file")"
      push_file "$file" "$remote" >/dev/null || exit 1
    else
      remote="$file"
    fi
    qs=(--url-query "path=$remote")
    for a in "$@"; do qs+=(--url-query "arg=$a"); done
    if [ -t 0 ]; then
      stream POST /run "${qs[@]}" --data-binary ""
    else
      stream POST /run "${qs[@]}" --data-binary @-
    fi ;;
  exec)
    [ $# -ge 1 ] || die "usage: pypocket exec '<python code>'"
    printf '%s' "$*" | stream POST /exec --data-binary @- ;;
  help|-h|--help) usage ;;
  *) usage; exit 1 ;;
esac
