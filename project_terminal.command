#!/bin/bash
# Open a Terminal window in a project folder with its Python env activated,
# optionally starting Claude Code there — no IDE needed.
#
#   project_terminal.command <project dir> [env] [shell|claude]
#
#   env   a conda env (prefix dir or name), a venv dir, or "" for none
#   mode  "shell" (default) just opens the prompt; "claude" also runs
#         `CLAUDE_CODE_FORCE_SESSION_PERSISTENCE=1 claude`
#
# Mini App Navigator launches this as an ordinary shell program. The script
# stays alive for as long as the window it opened has anything running in it,
# so the navigator shows the entry as running, and Stop (SIGTERM) closes that
# window. Closing the window by hand ends the script, and the entry reads
# stopped. It can also be run by hand from a shell.

DIR="$1"
ENV="$2"
MODE="${3:-shell}"

if [ ! -d "$DIR" ]; then
  echo "Project folder not found: $DIR"
  exit 1
fi

q() { printf '%q' "$1"; }

# --- the command typed into the new window -------------------------------
cmd="cd $(q "$DIR")"
if [ -n "$ENV" ]; then
  if [ -f "$ENV/bin/activate" ] && [ ! -d "$ENV/conda-meta" ]; then
    cmd="$cmd && source $(q "$ENV/bin/activate")"           # venv
  else
    # conda: use the shell's own conda (from `conda init`) when it has one,
    # otherwise load conda's shell functions from the install the env is in.
    hook="command -v conda >/dev/null 2>&1"
    case "$ENV" in
      */envs/*) base="${ENV%/envs/*}" ;;
      /*)       base="$ENV" ;;
      *)        base="" ;;
    esac
    if [ -n "$base" ] && [ -f "$base/etc/profile.d/conda.sh" ]; then
      hook="{ $hook || source $(q "$base/etc/profile.d/conda.sh"); }"
    fi
    cmd="$cmd && $hook && conda activate $(q "$ENV")"
  fi
fi
case "$MODE" in
  claude) cmd="$cmd && CLAUDE_CODE_FORCE_SESSION_PERSISTENCE=1 claude"; label="Claude" ;;
  *)      label="Terminal" ;;
esac
title="$(basename "$DIR") · $label"

# --- open the window -----------------------------------------------------
# "Launch All" on a group starts several of these at once. Serialise the
# AppleScript part so they can't race Terminal's startup (each one would see
# Terminal "not running" and try to reuse the same first window).
lock="${TMPDIR:-/tmp}/mini_app_navigator_terminal.lock"
take_lock() {
  for _ in $(seq 1 100); do
    mkdir "$lock" 2>/dev/null && return
    sleep 0.1
  done
}
take_lock
opened=$(osascript - "$cmd" "$title" <<'APPLESCRIPT'
on run argv
  set wasRunning to application "Terminal" is running
  tell application "Terminal"
    if wasRunning then
      set t to do script (item 1 of argv)
    else
      -- Starting Terminal opens a window of its own: use it, rather than
      -- leaving an empty extra window behind.
      activate
      repeat until (count of windows) > 0
        delay 0.1
      end repeat
      set t to do script (item 1 of argv) in window 1
    end if
    set custom title of t to (item 2 of argv)
    activate
    -- The new window is frontmost. Its id is what Stop closes: Terminal
    -- hands a closed window's tty name to the next window it opens, so a
    -- tty can't be used to find this window again later.
    return ((id of window 1) as text) & " " & (tty of t)
  end tell
end run
APPLESCRIPT
)
status=$?
rmdir "$lock" 2>/dev/null

wid="${opened%% *}"
tty="${opened#* }"
if [ $status -ne 0 ] || [ -z "$wid" ] || [ "${tty#/dev/}" = "$tty" ]; then
  echo "Could not open a Terminal window. If macOS asked whether this app may"
  echo "control Terminal, allow it in System Settings > Privacy & Security >"
  echo "Automation, then launch again."
  [ -n "$opened" ] && echo "($opened)"
  exit 1
fi
dev="${tty#/dev/}"
me="$(id -un)"
mine_on_tty() {
  ps -t "$dev" -o pid=,user= 2>/dev/null | awk -v u="$me" '$2 == u { print $1 }'
}

# The window's shell, by PID: that, not the tty, is what "the window is still
# in use" is tracked by (PIDs aren't handed on the way tty names are).
shell=""
for _ in $(seq 1 50); do
  shell="$(mine_on_tty | sort -n | head -1)"
  [ -n "$shell" ] && break
  sleep 0.1
done
if [ -z "$shell" ]; then
  echo "Opened $title, but its shell never started on $tty."
  exit 1
fi
echo "opened $title (window $wid, $tty, shell pid $shell)"
echo "  $cmd"

# --- Stop: close the window this script opened ---------------------------
close_window() {
  trap - TERM INT HUP
  if kill -0 "$shell" 2>/dev/null; then
    # Hang up what's running in it first (the shell, Claude), so Terminal
    # doesn't stop to ask whether to terminate them. While the shell is
    # alive the tty is still this window's, so this can't hit another one.
    pids="$(mine_on_tty)"
    [ -n "$pids" ] && kill -HUP $pids 2>/dev/null
    for _ in $(seq 1 15); do
      kill -0 "$shell" 2>/dev/null || break
      sleep 0.2
    done
    pids="$(mine_on_tty)"
    [ -n "$pids" ] && kill -KILL $pids 2>/dev/null
  fi
  take_lock
  osascript - "$wid" >/dev/null 2>&1 <<'APPLESCRIPT'
on run argv
  if application "Terminal" is not running then return
  tell application "Terminal"
    try
      close window id ((item 1 of argv) as integer)
    end try
  end tell
end run
APPLESCRIPT
  rmdir "$lock" 2>/dev/null
  echo "closed $title"
  exit 0
}
trap close_window TERM INT HUP

# --- stay alive while the window is in use -------------------------------
while kill -0 "$shell" 2>/dev/null; do
  sleep 2 &
  wait $!
done
echo "window closed: $title"
