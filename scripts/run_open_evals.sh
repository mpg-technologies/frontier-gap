#!/usr/bin/env bash
# Run a batch: several combos from kit/eval/combos.yaml one after another, then score them.
#
#   scripts/run_open_evals.sh                     # a new batch: 5 runs of each combo in COMBOS below
#   scripts/run_open_evals.sh pi-deepseek-1214    # a new batch of the combos you name
#   scripts/run_open_evals.sh --resume            # finish the last unfinished batch, paying only for what is left
#   RUNS=3 scripts/run_open_evals.sh              # runs per combo; set OUT for the report path (.md; the web page goes beside it)
#
# Every start is a new batch, even for a combo you ran before. It shows the cost and asks first (--yes accepts it).
# If the last batch is unfinished it stops, so you choose --resume or --new.
# Compare batches: fg compare runs --expanded --batch A --batch B    See them: fg batch list
#
# A model that fails its preflight is skipped. A crash or a wrong provider stops the whole batch (exit 3).
# Exits non-zero if anything is incomplete.
set -uo pipefail
cd "$(dirname "$0")/.."

# Keep the Mac awake for the whole job.
if [ -z "${FG_AWAKE:-}" ] && command -v caffeinate >/dev/null; then
  FG_AWAKE=1 exec caffeinate -i "$0" "$@"
fi

COMBOS=(claude-deepseek-1214 claude-qwen4-35b-morph claude-mistral-5-flash)
failed=()

mkdir -p runs
exec > >(tee -a runs/run_open_evals.log) 2>&1

fg() { uv run --locked python -m fg "$@"; }
log() { echo "== $(date '+%F %T') $*"; }
runs_left() { fg batch left "$1" --batch "$BATCH"; }

if [ -n "${OUT:-}" ]; then
  dir=$(dirname -- "$OUT")
  if [ ! -d "$dir" ] || [ ! -w "$dir" ] || [ -d "$OUT" ] || [ -d "${OUT%.md}.html" ]; then
    log "cannot write the reports to OUT=$OUT; nothing was run"
    exit 1
  fi
fi
plan=$(fg batch open ${RUNS:+--runs "$RUNS"} --default-combos "$(IFS=,; echo "${COMBOS[*]}")" "$@") || exit $?
read -r BATCH RUNS combos <<< "$plan"
read -r -a COMBOS <<< "$combos"
OUT=${OUT:-runs/batch-$BATCH.md}
HTML=${OUT%.md}.html  # the same results as a web page

log "batch $BATCH: $RUNS runs each of ${COMBOS[*]}, kit at $(git rev-parse --short HEAD)"
fg images build || { log "image build failed"; exit 1; }
log "checking the scorer against known results"
fg calibrate || { log "the scorer gives wrong results on known projects; nothing was run"; exit 1; }

for combo in "${COMBOS[@]}"; do
  log "$combo: preflight"
  left=$(runs_left "$combo") || exit 1
  if [ "$left" -le 0 ]; then
    log "$combo: all $RUNS runs already done"
    continue
  fi
  if ! fg doctor --combo "$combo" --deep --runs "$left"; then
    log "$combo: preflight failed, skipping"
    failed+=("$combo")
    continue
  fi

  log "$combo: $left runs to do"
  fg run --combo "$combo" --batch "$BATCH" --runs "$RUNS"
  status=$?
  if [ "$status" -eq 3 ]; then
    log "STOPPED: a run of $combo went wrong in a way that would spoil or waste more runs. See above."
    exit 3
  fi
  [ "$status" -eq 0 ] || log "$combo: fg run exited with an error"

  left=$(runs_left "$combo") || exit 1
  log "$combo: $((RUNS - left)) of $RUNS runs done"
  [ "$left" -le 0 ] || failed+=("$combo")
done

log "scoring"
fg evidence runs --batch "$BATCH" || failed+=(evidence)
fg evidence runs --acceptance --batch "$BATCH" || failed+=(acceptance)
fg compare runs --expanded --batch "$BATCH" --out="$OUT" --html="$HTML" || failed+=(compare)

if [ "${#failed[@]}" -gt 0 ]; then
  log "batch $BATCH has problems: ${failed[*]}. Finish it with --resume"
  exit 1
fi
log "batch $BATCH done: $OUT and $HTML"
