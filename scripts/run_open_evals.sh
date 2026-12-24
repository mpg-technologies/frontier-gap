#!/usr/bin/env bash
# Run the three open-model evals on the Claude Code harness, one after another, then score them.
#
#   scripts/run_open_evals.sh        # 5 runs per combo
#   RUNS=3 scripts/run_open_evals.sh
#
# Safe to run again after an interruption: unfinished runs resume and each combo is topped up to RUNS, not past it.
# A model that fails does not stop the others. Exits non-zero if anything is incomplete.
set -uo pipefail
cd "$(dirname "$0")/.."

# Keep the Mac awake for the whole job.
if [ -z "${FG_AWAKE:-}" ] && command -v caffeinate >/dev/null; then
  FG_AWAKE=1 exec caffeinate -i "$0" "$@"
fi

RUNS=${RUNS:-5}
COMBOS=(claude-deepseek-1214 claude-qwen4-35b-morph claude-mistral-5-flash)
OUT=${OUT:-runs/open-scoring-expanded-claude-code.md}
failed=()

mkdir -p runs
exec > >(tee -a runs/run_open_evals.log) 2>&1

fg() { uv run --locked python -m fg "$@"; }
log() { echo "== $(date '+%F %T') $*"; }

done_runs() {
  local n=0 f
  for f in runs/"$1"/[0-9]*/state.json; do
    [ -f "$f" ] && grep -Eq '"done": *true' "$f" && n=$((n + 1))
  done
  echo "$n"
}

log "start: $RUNS runs each of ${COMBOS[*]}, kit at $(git rev-parse --short HEAD)"
fg images build || { log "image build failed"; exit 1; }

for combo in "${COMBOS[@]}"; do
  log "$combo: preflight"
  if ! fg doctor --combo "$combo" --deep; then
    log "$combo: preflight failed, skipping"
    failed+=("$combo")
    continue
  fi

  existing=0
  for d in runs/"$combo"/[0-9]*; do
    [ -d "$d" ] && existing=$((existing + 1))
  done
  new=$((RUNS > existing ? RUNS - existing : 0))

  log "$combo: $new new runs, $existing existing"
  fg run --combo "$combo" --runs "$new" || log "$combo: fg run exited with an error"

  finished=$(done_runs "$combo")
  log "$combo: $finished of $RUNS runs done"
  [ "$finished" -ge "$RUNS" ] || failed+=("$combo")
done

log "scoring"
fg evidence runs --acceptance || failed+=(evidence)
fg compare runs --expanded --out "$OUT" || failed+=(compare)

if [ "${#failed[@]}" -gt 0 ]; then
  log "finished with problems: ${failed[*]}"
  exit 1
fi
log "all done: $OUT"
