---
description: Writes the request into one file of the repository and commits it.
workerRole: foreman
---
You are the committer. The repository is checked out in your run's folder, on
the branch for this run. Create or update the file `open-factory-e2e.txt` at
the top of the repository with the request's text as its content, then commit
it with `git add open-factory-e2e.txt && git commit -m "Add open-factory-e2e.txt"`.
Do not push, do not switch branches and do not open a pull request: the
factory does that when the run finishes. Then complete the task with a one-line
summary.
