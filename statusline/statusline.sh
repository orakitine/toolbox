#!/usr/bin/env bash
#
# Claude Code status line script.
#
# Reads a single JSON object from stdin (see Claude Code statusLine docs for
# the schema) and prints ONE line of status information:
#
#   1. Session name (when the session has one), bold
#   2. Model display name + effort level, and a fast-mode marker
#   3. Current directory (abbreviated with ~)
#   4. Git branch + dirty marker "*" (only shown inside a git repo)
#   5. Context tokens in use / window size, colored by Claude Code's own
#      context percentage: green <50%, yellow 50-80%, red >80%
#   6. Prompt-cache time left before it expires ("cache 47m"), red when cold
#   7. 5-hour rate-limit % + time-to-reset (only when the account has one)
#   8. Weekly rate-limit % + reset time, plus per-model weekly limits
#      (e.g. "Fable:5%") read from a usage cache file, see below
#
# Per-model weekly limits are not in the statusLine JSON. They come from the
# same usage endpoint `/usage` reads. This script never calls the network: it
# reads a cache file of that endpoint's JSON (STATUSLINE_USAGE_CACHE, default
# $TMPDIR/claude-pool-cache.json). When the cache is older than 5 minutes and
# STATUSLINE_USAGE_REFRESH names a command, that command is started detached
# in the background to rewrite the cache (at most once every 2 minutes). With
# no cache file the per-model part is simply left out.
#
# JSON parsing prefers `jq` (fast) and falls back to `python3` if jq isn't
# installed. Designed to stay well under the 100ms budget.

input="$(cat)"

# ---------------------------------------------------------------------------
# ANSI colors. The terminal already renders the status line dimmed, so we
# just use the plain 8-color codes rather than bold/bright variants.
# ---------------------------------------------------------------------------
RESET=$'\033[0m'
GREEN=$'\033[32m'
YELLOW=$'\033[33m'
RED=$'\033[31m'
CYAN=$'\033[36m'
BLUE=$'\033[34m'
MAGENTA=$'\033[35m'
GREY=$'\033[90m'

# Return the color code for a percentage using the green(<50)/yellow(50-80)/
# red(>80) step scheme. Prints nothing if the value isn't a usable number.
color_for_pct() {
  local pct="$1"
  case "$pct" in
    ''|*[!0-9.]*) return ;;
  esac
  local i="${pct%%.*}"
  [ -z "$i" ] && i=0
  if [ "$i" -lt 50 ]; then
    printf '%s' "$GREEN"
  elif [ "$i" -le 80 ]; then
    printf '%s' "$YELLOW"
  else
    printf '%s' "$RED"
  fi
}

# ---------------------------------------------------------------------------
# Parse the fields we need out of stdin JSON in a single pass (avoids
# spawning jq/python3 more than once, which matters for latency).
# Fields, unit-separator (0x1f) separated: model_display, current_dir, ctx_used_pct,
# five_hour_used_pct, five_hour_resets_at, seven_day_used_pct,
# seven_day_resets_at
# ---------------------------------------------------------------------------
if command -v jq >/dev/null 2>&1; then
  parsed="$(printf '%s' "$input" | jq -r '
    def epoch: if . == null then ""
      elif type == "number" then floor
      else (try (sub("\\.[0-9]+"; "") | fromdateiso8601) catch "")
      end | tostring;
    [
      (.model.display_name // "Claude"),
      (.workspace.current_dir // .cwd // ""),
      (.context_window.used_percentage // "" | tostring),
      (.rate_limits.five_hour.used_percentage // "" | tostring),
      (.rate_limits.five_hour.resets_at | epoch),
      (.rate_limits.seven_day.used_percentage // "" | tostring),
      (.rate_limits.seven_day.resets_at | epoch),
      (.session_name // ""),
      (.effort.level // ""),
      (if .fast_mode == true then "1" else "" end),
      (.context_window.total_input_tokens // "" | tostring),
      (.context_window.context_window_size // "" | tostring),
      (if .prompt_cache == null then "" elif .prompt_cache.warm == true then "1" else "0" end),
      (.prompt_cache.expires_at | epoch)
    ] | map(gsub("\u001f"; " ")) | join("\u001f")
  ')"
else
  # Fallback for machines without jq: same extraction logic in python3.
  parsed="$(printf '%s' "$input" | python3 -c '
import sys, json

try:
    data = json.load(sys.stdin)
except Exception:
    data = {}

def g(d, *keys):
    for k in keys:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d

model = g(data, "model", "display_name") or "Claude"
cwd = g(data, "workspace", "current_dir") or (data.get("cwd") if isinstance(data, dict) else None) or ""
used_pct = g(data, "context_window", "used_percentage")
five_used = g(data, "rate_limits", "five_hour", "used_percentage")
five_resets = g(data, "rate_limits", "five_hour", "resets_at")
seven_used = g(data, "rate_limits", "seven_day", "used_percentage")
seven_resets = g(data, "rate_limits", "seven_day", "resets_at")

# Normalize resets_at to a Unix epoch: it may arrive as a number or an
# ISO-8601 string like "2026-07-17T23:00:00Z".
def epoch(v):
    if isinstance(v, str) and v:
        from datetime import datetime
        try:
            return int(datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp())
        except ValueError:
            return None
    if isinstance(v, (int, float)):
        return int(v)
    return None

def s(v):
    return "" if v is None else str(v)

pc = g(data, "prompt_cache")
warm = "" if not isinstance(pc, dict) else ("1" if pc.get("warm") else "0")
print("\x1f".join(str(x).replace("\x1f", " ") for x in [model, cwd, s(used_pct), s(five_used), s(epoch(five_resets)),
                 s(seven_used), s(epoch(seven_resets)),
                 s(g(data, "session_name")), s(g(data, "effort", "level")),
                 "1" if g(data, "fast_mode") is True else "",
                 s(g(data, "context_window", "total_input_tokens")),
                 s(g(data, "context_window", "context_window_size")),
                 warm, s(epoch(g(data, "prompt_cache", "expires_at")))]))
')"
fi

# Fields are split on the ASCII unit separator, not a tab: tab is IFS
# whitespace, so bash collapses consecutive tabs and every field after an
# empty one (e.g. a missing 5-hour limit) shifted left by one.
IFS=$'\x1f' read -r model_display cur_dir ctx_used_pct five_used_pct five_resets_at seven_used_pct seven_resets_at \
  session_name effort_level fast_mode ctx_tokens ctx_size cache_warm cache_expires_at <<< "$parsed"

BOLD=$'\033[1m'
now_epoch="$(date +%s)"

# "339k", "1M", "1.5M": compact token counts for the context segment.
fmt_tokens() {
  local n="$1"
  case "$n" in ''|*[!0-9]*) return ;; esac
  if [ "$n" -ge 1000000 ]; then
    local whole=$(( n / 1000000 )) tenth=$(( (n % 1000000) / 100000 ))
    if [ "$tenth" -eq 0 ]; then printf '%sM' "$whole"; else printf '%s.%sM' "$whole" "$tenth"; fi
  elif [ "$n" -ge 1000 ]; then
    printf '%sk' "$(( (n + 500) / 1000 ))"
  else
    printf '%s' "$n"
  fi
}

# "Fri 2am": a reset time a few days away, in local time.
fmt_day_time() {
  local t
  t="$(date -r "$1" +'%a %-I%p' 2>/dev/null || date -d "@$1" +'%a %-I%p' 2>/dev/null)"
  printf '%s' "$t" | tr 'APM' 'apm'
}

# Middle-truncate a string to $2 chars, keeping head and tail around a "…".
mid_truncate() {
  local s="$1" max="$2"
  if [ "${#s}" -le "$max" ]; then
    printf '%s' "$s"
    return
  fi
  local head=$(( (max - 1) * 3 / 5 ))
  local tail=$(( max - 1 - head ))
  printf '%s…%s' "${s:0:head}" "${s: -tail}"
}

# ---------------------------------------------------------------------------
# 2. Current directory, abbreviated:
#    - $HOME → ~
#    - worktree paths <repo>/.claude/worktrees/<wt> collapse to "<repo> ⧉<wt>"
#    - if still over $MAX_DIR_LEN, fish-style shortening: middle path
#      components reduced to their first char (two for dot-dirs), last two
#      components kept in full; finally middle-truncated as a hard cap.
# ---------------------------------------------------------------------------
MAX_DIR_LEN=40

dir_display="${cur_dir/#$HOME/~}"
[ -z "$dir_display" ] && dir_display="$(pwd)"

wt_name=""
if [[ "$dir_display" == *"/.claude/worktrees/"* ]]; then
  wt_name="${dir_display##*/.claude/worktrees/}"
  repo_path="${dir_display%%/.claude/worktrees/*}"
  dir_display="${repo_path##*/} ⧉${wt_name}"
fi

if [ "${#dir_display}" -gt "$MAX_DIR_LEN" ] && [[ "$dir_display" == */* ]]; then
  IFS='/' read -r -a _comps <<< "$dir_display"
  _n=${#_comps[@]}
  _short=""
  for (( _i = 0; _i < _n; _i++ )); do
    _seg="${_comps[_i]}"
    if (( _i < _n - 2 )) && [ -n "$_seg" ] && [ "$_seg" != "~" ]; then
      case "$_seg" in
        .?*) _seg="${_seg:0:2}" ;;
        *)   _seg="${_seg:0:1}" ;;
      esac
    fi
    if (( _i == 0 )); then
      _short="$_seg"
    else
      _short="$_short/$_seg"
    fi
  done
  dir_display="$_short"
fi
dir_display="$(mid_truncate "$dir_display" "$MAX_DIR_LEN")"

# ---------------------------------------------------------------------------
# 3. Git branch + dirty marker, only when cwd is inside a git repo.
#    --no-optional-locks so this never blocks on a concurrent git process.
#    The branch is dropped entirely when it just restates the directory
#    already shown (worktree branches like "worktree-<dir>" or "<dir>");
#    the dirty "*" then attaches to the directory segment instead. Long
#    branch names are middle-truncated.
# ---------------------------------------------------------------------------
MAX_BRANCH_LEN=28

git_segment=""
if git -C "$cur_dir" --no-optional-locks rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  branch="$(git -C "$cur_dir" --no-optional-locks branch --show-current 2>/dev/null)"
  [ -z "$branch" ] && branch="$(git -C "$cur_dir" --no-optional-locks rev-parse --short HEAD 2>/dev/null)"
  dirty=""
  if [ -n "$(git -C "$cur_dir" --no-optional-locks status --porcelain 2>/dev/null)" ]; then
    dirty="*"
  fi
  dir_tail="${cur_dir##*/}"
  redundant=""
  for cand in "$dir_tail" "$wt_name"; do
    [ -z "$cand" ] && continue
    case "$branch" in
      "$cand"|"worktree-$cand"|*/"$cand") redundant=1 ;;
    esac
  done
  if [ -n "$redundant" ]; then
    [ -n "$dirty" ] && dir_display="${dir_display}*"
  elif [ -n "$branch" ]; then
    branch="$(mid_truncate "$branch" "$MAX_BRANCH_LEN")"
    git_segment="${MAGENTA}${branch}${dirty}${RESET}"
  fi
fi

# ---------------------------------------------------------------------------
# 4. Context-window usage %, color-coded.
# ---------------------------------------------------------------------------
# Claude Code's used_percentage is not always tokens / window size (on a 1M
# window it has read 85% at 339k), so the tokens are shown as such and the
# percentage only picks the color. Falls back to the percentage alone.
ctx_segment=""
if [ -n "$ctx_used_pct" ] || [ -n "$ctx_tokens" ]; then
  ctx_color="$(color_for_pct "$ctx_used_pct")"
  tok="$(fmt_tokens "$ctx_tokens")"
  size="$(fmt_tokens "$ctx_size")"
  if [ -n "$tok" ] && [ -n "$size" ]; then
    ctx_segment="${GREY}Ctx:${RESET}${ctx_color}${tok}/${size}${RESET}"
  elif [ -n "$ctx_used_pct" ]; then
    ctx_segment="${GREY}Ctx:${RESET}${ctx_color}${ctx_used_pct%%.*}%${RESET}"
  fi
fi

# ---------------------------------------------------------------------------
# Prompt cache: minutes until it expires. Stepping away past that costs a full
# re-read of the context on the next message.
# ---------------------------------------------------------------------------
cache_segment=""
if [ "$cache_warm" = "1" ]; then
  cexp="${cache_expires_at%%.*}"
  if [ -n "$cexp" ] && [ -z "${cexp//[0-9]/}" ]; then
    cleft=$(( (cexp - now_epoch) / 60 ))
    if [ "$cleft" -le 0 ]; then
      cache_segment="${RED}cache cold${RESET}"
    elif [ "$cleft" -le 10 ]; then
      cache_segment="${GREY}cache ${RESET}${YELLOW}${cleft}m${RESET}"
    else
      cache_segment="${GREY}cache ${cleft}m${RESET}"
    fi
  fi
elif [ "$cache_warm" = "0" ]; then
  cache_segment="${RED}cache cold${RESET}"
fi

# ---------------------------------------------------------------------------
# 5. 5-hour rate-limit usage % + time-to-reset, color-coded.
# ---------------------------------------------------------------------------
five_segment=""
if [ -n "$five_used_pct" ]; then
  five_color="$(color_for_pct "$five_used_pct")"
  five_int="${five_used_pct%%.*}"
  reset_str=""
  resets_int="${five_resets_at%%.*}"
  if [ -n "$resets_int" ] && [ -z "${resets_int//[0-9]/}" ]; then
    now_epoch="$(date +%s)"
    remaining=$(( resets_int - now_epoch ))
    if [ "$remaining" -gt 0 ]; then
      hrs=$(( remaining / 3600 ))
      mins=$(( (remaining % 3600) / 60 ))
      reset_str=" (${hrs}h${mins}m)"
    fi
  fi
  five_segment="${GREY}5h:${RESET}${five_color}${five_int}%${RESET}${GREY}${reset_str}${RESET}"
fi

# ---------------------------------------------------------------------------
# 6. 7-day (weekly) rate-limit usage % + reset date, color-coded. The reset
#    is days away, so a calendar date ("Aug 14") reads better than a
#    countdown; within the last 24h it switches to "XhYm" like the 5h segment.
# ---------------------------------------------------------------------------
week_segment=""
if [ -n "$seven_used_pct" ]; then
  week_color="$(color_for_pct "$seven_used_pct")"
  week_int="${seven_used_pct%%.*}"
  week_reset_str=""
  wresets_int="${seven_resets_at%%.*}"
  if [ -n "$wresets_int" ] && [ -z "${wresets_int//[0-9]/}" ]; then
    now_epoch="$(date +%s)"
    remaining=$(( wresets_int - now_epoch ))
    if [ "$remaining" -gt 86400 ]; then
      wdate="$(fmt_day_time "$wresets_int")"
      [ -n "$wdate" ] && week_reset_str=" (${wdate})"
    elif [ "$remaining" -gt 0 ]; then
      hrs=$(( remaining / 3600 ))
      mins=$(( (remaining % 3600) / 60 ))
      week_reset_str=" (${hrs}h${mins}m)"
    fi
  fi
  week_segment="${GREY}Wk:${RESET}${week_color}${week_int}%${RESET}"
fi

# Per-model weekly limits from the usage cache ("Fable:5%").
_tmp="${TMPDIR:-/tmp}"
USAGE_CACHE="${STATUSLINE_USAGE_CACHE:-${_tmp%/}/claude-pool-cache.json}"
if [ -z "${STATUSLINE_USAGE_REFRESH+set}" ] && [ -x "$HOME/.claude/chief/bin/pool.sh" ]; then
  STATUSLINE_USAGE_REFRESH="$HOME/.claude/chief/bin/pool.sh --no-cache"
fi
scoped_str=""
if [ -f "$USAGE_CACHE" ]; then
  cache_age=$(( now_epoch - $(stat -f %m "$USAGE_CACHE" 2>/dev/null || stat -c %Y "$USAGE_CACHE" 2>/dev/null || echo 0) ))
  # Older than an hour is too stale to show.
  if [ "$cache_age" -lt 3600 ] && command -v jq >/dev/null 2>&1; then
    while IFS=$'\t' read -r sname spct; do
      [ -z "$sname" ] && continue
      scolor="$(color_for_pct "$spct")"
      scoped_str="${scoped_str} ${GREY}${sname}:${RESET}${scolor}${spct}%${RESET}"
    done < <(jq -r '.limits[]? | select(.kind == "weekly_scoped")
      | [(.scope.model.display_name // .scope.surface // "scoped"), (.percent // "" | tostring)] | @tsv' \
      "$USAGE_CACHE" 2>/dev/null)
  fi
else
  cache_age=999999
fi
if [ "$cache_age" -gt 300 ] && [ -n "${STATUSLINE_USAGE_REFRESH:-}" ]; then
  lock="${USAGE_CACHE}.refreshing"
  lock_age=$(( now_epoch - $(stat -f %m "$lock" 2>/dev/null || stat -c %Y "$lock" 2>/dev/null || echo 0) ))
  if [ "$lock_age" -gt 120 ]; then
    touch "$lock" 2>/dev/null
    ( nohup bash -c "$STATUSLINE_USAGE_REFRESH" >/dev/null 2>&1 & ) 2>/dev/null
  fi
fi
if [ -n "$week_segment" ] || [ -n "$scoped_str" ]; then
  [ -z "$week_segment" ] && scoped_str="${scoped_str# }"
  week_segment="${week_segment}${scoped_str}${GREY}${week_reset_str}${RESET}"
fi

# ---------------------------------------------------------------------------
# Assemble the final line: join non-empty segments with " | ".
# ---------------------------------------------------------------------------
model_str="${CYAN}${model_display}${RESET}"
[ -n "$effort_level" ] && model_str="${model_str}${GREY}·${effort_level}${RESET}"
[ "$fast_mode" = "1" ] && model_str="${model_str} ${YELLOW}⚡fast${RESET}"

parts=()
[ -n "$session_name" ] && parts+=("${BOLD}$(mid_truncate "$session_name" 32)${RESET}")
parts+=("$model_str" "${BLUE}${dir_display}${RESET}")
[ -n "$git_segment" ] && parts+=("$git_segment")
[ -n "$ctx_segment" ] && parts+=("$ctx_segment")
[ -n "$cache_segment" ] && parts+=("$cache_segment")
[ -n "$five_segment" ] && parts+=("$five_segment")
[ -n "$week_segment" ] && parts+=("$week_segment")

out=""
for p in "${parts[@]}"; do
  if [ -z "$out" ]; then
    out="$p"
  else
    out="$out | $p"
  fi
done

printf '%s\n' "$out"
