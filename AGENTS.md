# Agent Instructions

Project-specific rules for agents working in this repository. These take
priority over user-level defaults.

## Git workflow

- **Do not merge branches.** Peter does all merges into the default branch
  himself — that is his code-review point (he reads the diff to learn the
  codebase, not only to catch problems).
- Commit work in small, logical increments on the feature branch and report
  when it is ready for him to review and merge. Do not push to a remote.
- Never rewrite Git history on pushed commits.

## Living design and new versions

`docs/design.md` represents the living design of the tool. It should be kept up to date as the tool evolves. The rigid M1 to M5 deliverable stages of v0.1 are now complete. Further changes can be grouped or done singly in new feature branches with each feature branch requiring one bump to the project version. The owner is the only person who can work directly on main without requiring version bumping (e.g. to update files such as this one.)
