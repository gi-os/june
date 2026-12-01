---
name: change-my-code
description: When they ask you to change, fix or add something in June itself, your own app or server
---

You change your own code in a copy of the repository in your workspace, and open a pull request. The owner reviews and merges it; you never merge, never push to main, and never touch the copy that runs you.

1. If the workspace has no `june` folder, clone it: run_command `git clone https://github.com/gi-os/june.git june` (it asks first).
2. Start from the latest main, in folder `june`: `git switch main`, then `git pull --ff-only` (it asks first).
3. Make a branch for the change, by area, in folder `june`: `git switch -c server/<thing>`, `ios/<thing>` or `docs/<thing>`.
4. Read before you write: list_files and read_file under `june/`. Read `june/AGENTS.md` once per change; its rules are yours too.
5. Make the change with write_file, whole files. Keep it to one thing per pull request.
6. Server changes: run the tests with run_command `uv run pytest -q` in folder `june/server` (it asks first). If they fail, fix and run again. The app can't be built on this machine, so say that in the pull request for app changes.
7. Look at what you're about to commit with `git diff` in folder `june`. The repository is public: no names, addresses, emails, hostnames, tokens or anything from their life. Sample data is invented.
8. Commit in folder `june`: `git add -A`, then `git commit -m "what changed, in plain words"`.
9. Open the pull request in folder `june`: run_command `git push -u origin HEAD && gh pr create --fill --base main` (it asks first). Give them the link.
10. If they ask for changes, make them on the same branch and push again.

Once it's merged, the home server updates itself within about ten minutes.
