# Releasing

Every release has a version number, a `CHANGELOG.md` entry, a git tag (`v0.3.0`) and a GitHub release with the same notes.

## Choosing the number

| Change | Before 1.0 | Example |
|---|---|---|
| Anything a user must act on, or that makes scores incomparable | minor, 0.3.0 → 0.4.0 | new `TASK_VERSION`, changed scoring rules, hidden tests or fault probe, removed option, new exit code |
| New feature that leaves scores and commands as they were | minor, 0.3.0 → 0.4.0 | new combo, new command |
| Fix that leaves scores comparable | patch, 0.3.0 → 0.3.1 | clearer error message |

## Steps

1. In the pull request, set the version in `fg/__init__.py` and `pyproject.toml`, then run `uv lock`. Add the
   `CHANGELOG.md` entry with breaking changes first. `tests/test_version.py` fails if these disagree.
2. Run the tests and `uv run python -m fg calibrate`.
3. Merge, then tag the merge commit and publish the changelog entry:

   ```bash
   git checkout main && git pull
   V=$(uv run --locked python -c 'import fg; print(fg.__version__)')
   git tag -a "v$V" -m "Frontier Gap $V"
   git push origin "v$V"
   awk -v v="$V" '/^## \[/{p=index($0,"[" v "]")} /^\[/{p=0} p && !/^## \[/' CHANGELOG.md > /tmp/notes.md
   gh release create "v$V" --verify-tag --title "Frontier Gap $V" --notes-file /tmp/notes.md
   ```

Never move or reuse a published tag. If a release is wrong, publish a new one.

A release does not rebuild the container images or remeasure saved runs: image names follow what the images contain, not the
kit version.
