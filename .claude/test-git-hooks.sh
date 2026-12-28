#!/bin/sh
# Checks the hooks from git-hooks/ on throwaway repositories. Run: sh .claude/test-git-hooks.sh
hooks=$(cd "$(dirname "$0")/git-hooks" && pwd)
tmp=$(mktemp -d) || exit 1
trap 'rm -rf "$tmp"' EXIT
cd "$tmp" || exit 1  # never touch the repository the script was started from
export GIT_CONFIG_GLOBAL=/dev/null GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
unset GIT_CONFIG_COUNT
failed=0

# check <blocked|allowed> <start branch> <commands>: runs them in a fresh clone with the hooks on
check() {
    rm -rf "$tmp/repo" "$tmp/origin.git"
    cp -r "$tmp/origin.template" "$tmp/origin.git" && cp -r "$tmp/repo.template" "$tmp/repo"
    before=$(git -C "$tmp/repo" rev-parse main; git -C "$tmp/origin.git" rev-parse main)
    (cd "$tmp/repo" && git switch -q "$2" && git config core.hooksPath "$hooks" && eval "$3") >"$tmp/log" 2>&1
    status=$?
    after=$(git -C "$tmp/repo" rev-parse main; git -C "$tmp/origin.git" rev-parse main)
    if [ "$1" = blocked ]; then
        [ $status -ne 0 ] && [ "$before" = "$after" ] && grep -q BLOCKED "$tmp/log" && return
    else
        [ $status -eq 0 ] && return
    fi
    failed=1
    echo "FAIL ($1 expected) on $2: $3"
    sed 's/^/    /' "$tmp/log"
}

# origin has main (one commit ahead of the clone's main) and work, both also exist in the clone
(
    set -e
    git init -q -b main "$tmp/seed"
    cd "$tmp/seed"
    git commit -q --allow-empty -m base
    git switch -q -c work && git commit -q --allow-empty -m work && git switch -q main
    git clone -q --bare . "$tmp/origin.template"
    git clone -q "$tmp/origin.template" "$tmp/repo.template"
    git -C "$tmp/repo.template" branch -q work origin/work
    git commit -q --allow-empty -m newer && git push -q "$tmp/origin.template" main
    git -C "$tmp/repo.template" remote set-url origin "$tmp/origin.git"
) >"$tmp/log" 2>&1
[ $? -eq 0 ] || { echo "setup failed"; cat "$tmp/log"; exit 1; }

check blocked main 'git commit --allow-empty -m x'
check blocked main 'git commit --no-verify --allow-empty -m x'
check blocked main 'git merge work'
check blocked main 'git merge --no-ff -m x work'
check blocked main 'git pull --no-rebase origin work'
check blocked main 'git reset --hard work'
check blocked work 'git branch -f main work'
check blocked work 'git branch -D main'
check blocked work 'git pack-refs --all && git branch -D main'
check blocked work 'git checkout -B main work'
check blocked work 'git fetch . work:main'
check blocked work 'git push origin work:main'
check blocked work 'git push origin main work'
check blocked work 'git push origin :main'
check blocked work 'git push --all -f'
check allowed main 'git pull --ff-only'
check allowed main 'git fetch -q && git merge --ff-only origin/main'
check allowed main 'git switch -c feat && git commit --allow-empty -m x && git push -u origin feat'
check allowed work 'git commit --allow-empty -m x && git push origin work'
check allowed work 'git fetch -q && git merge -m x origin/main && git rebase origin/main'
check allowed work 'git pack-refs --all --prune && git gc -q'

[ $failed -eq 0 ] && echo "all cases ok"
exit $failed
