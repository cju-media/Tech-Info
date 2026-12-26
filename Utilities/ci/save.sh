#!/bin/bash
# save.sh "commit message": commits what is staged (git add it first) and pushes it.
#
# Many workflows save to the same branch at the same time. This takes in what the others
# pushed and tries again until it lands, and fails loudly if it can't. Where two changed the
# same lines, this run's version wins: every file saved here is generated or a state file.
cd "$(git rev-parse --show-toplevel)" || exit 1
branch="${GITHUB_REF_NAME:-main}"
wait="${SAVE_WAIT:-4}"

if git diff --staged --quiet; then echo "Nothing to save."; exit 0; fi
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git commit -q -m "$1" || exit 1
mine=$(git rev-parse HEAD)

# Two edits can merge line by line into something that is no longer JSON. Then use ours whole.
keep_json_valid() {
  local bad=0 file
  while IFS= read -r -d '' file; do
    git cat-file -e "$mine:$file" 2>/dev/null || continue
    python3 -c 'import json,sys; json.load(open(sys.argv[1], encoding="utf-8"))' "$file" 2>/dev/null && continue
    git show "$mine:$file" | python3 -c 'import json,sys; json.load(sys.stdin)' 2>/dev/null || continue
    echo "$file did not merge cleanly; keeping this run's version."
    git checkout -q "$mine" -- "$file"; bad=1
  done < <(git diff --name-only -z --diff-filter=AM "origin/$branch" HEAD -- '*.json')
  [ $bad = 0 ] || git commit -q --amend --no-edit
}

for attempt in 1 2 3 4 5 6 7 8; do
  if git pull -q --rebase --autostash -X theirs origin "$branch"; then
    if git diff --quiet "origin/$branch" HEAD; then echo "Already saved by another run."; exit 0; fi
    keep_json_valid
    if git push -q origin "HEAD:$branch"; then echo "Saved."; exit 0; fi
  else
    # Never leave it half way: a push from there would send nothing and still succeed.
    git rebase --abort 2>/dev/null
  fi
  echo "Attempt $attempt did not go through; trying again."
  sleep $((wait * attempt > 0 ? RANDOM % (wait * attempt) + 1 : 0))
done
echo "::error::Could not save: $1"
exit 1
