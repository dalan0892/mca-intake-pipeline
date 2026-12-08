---
name: handling-pr-review
description: Works an open pull request to ready-to-merge without merging it - reads failing CI checks and fixes them, goes through every CodeRabbit comment (fix what is right, answer the rest with the reason) and resolves the threads through the GitHub GraphQL API. Use when a PR has red CI, new review comments, or unresolved CodeRabbit threads.
---

# Handling PR review

The rules are in [AGENTS.md](../../../AGENTS.md): "How a step is done" (review and merge),
"CI" and "Forbidden" (what a fix may never do). Never merge: the coordinator does.

## 1. CI

1. `gh pr checks [pr]` lists the checks; `gh run view [run-id] --log-failed` shows a failure.
2. Reproduce locally with the matching command (`make lint`, `make typecheck`, `make rules`,
   `make test && make diff-cover`, `make secrets`). Lane ownership and Branch & PR title
   failures go to the coordinator: labels and titles are theirs.
3. Fix the cause in your lane's files, commit with a Conventional Commits message, push.

## 2. CodeRabbit

1. Wait until CodeRabbit has posted its review (`gh pr view [pr] --comments`).
2. List the threads with their ids and the `databaseId` of each comment:

   ```bash
   gh api graphql -F owner=[owner] -F repo=[repo] -F pr=[pr] -f query='
     query($owner: String!, $repo: String!, $pr: Int!) {
       repository(owner: $owner, name: $repo) {
         pullRequest(number: $pr) {
           reviewThreads(first: 100) {
             nodes { id isResolved path line
               comments(first: 20) { nodes { databaseId author { login } body } } } } } } }'
   ```

   `id` of a thread is for resolving; `databaseId` of its first comment is for replying.
3. For each unresolved thread, decide:
   - **right and in the spec:** fix it, push, reply with what changed and the commit sha;
   - **wrong, or outside the spec:** reply with the reason (the spec's rule, a rule of
     `AGENTS.md`, or the behaviour that makes it wrong);
   - **right but outside the spec:** reply that it needs a new spec, and tell the coordinator.
4. Reply on the thread (REST, with the first comment's `databaseId`):

   ```bash
   gh api -X POST repos/[owner]/[repo]/pulls/[pr]/comments/[databaseId]/replies -f body='...'
   ```

5. Resolve the thread once answered:

   ```bash
   gh api graphql -F id=[thread-id] -f query='
     mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { isResolved } } }'
   ```

6. After a push, CodeRabbit may review again: repeat from step 2 until no thread is open.

## 3. Report

Tell the coordinator in a few lines: what was fixed (with shas), what was answered and why, and
the CI state. The coordinator tells D.

## Done when

- [ ] every CI check is green;
- [ ] every CodeRabbit thread is fixed or answered, and resolved;
- [ ] only files of your lane changed in the fixes;
- [ ] the PR is not merged by you.
