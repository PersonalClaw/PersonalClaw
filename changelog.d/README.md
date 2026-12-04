# changelog.d: one file per change

A change writes its CHANGELOG line here, in a file of its own, and not in `CHANGELOG.md`. Two
changes then never edit the same lines, so merging one never makes another conflict. The release
folds every file into `CHANGELOG.md` and deletes them.

## Writing one

Name the file after your branch: `changelog.d/<branch-name>.md`, in lowercase words joined by `-`.
It holds the sections your change belongs in, spelled as `CHANGELOG.md` spells them, and one line
per entry, in the CHANGELOG's form (`- **<headline>**`, one line; see CONTRIBUTING.md's CHANGELOG
section):

```markdown
### Fixed

- **The headline a user reads.**
```

The sections are `Highlights`, `⚠️ Breaking changes — read before upgrading`, `Added`, `Changed`,
`Removed`, `Fixed`, `Security`, `For maintainers` and `Notes`. Nothing else goes in the file: no
`## ` heading, no prose. `python scripts/changelog.py check` checks every file here.

## How it is read

Until the release, every reader folds the files in as it reads: Settings › Updates on a source
checkout, the update check's list of what an update brings, and the CHANGELOG checks. The fold
appends each section's entries after the ones `CHANGELOG.md` already has there, file after file
in name order. `python scripts/changelog.py fold --diff` prints what it adds.

## The release

`python scripts/changelog.py release X.Y.Z` folds the files in, turns `## [Unreleased]` into
`## [X.Y.Z] — <date>` under a new, empty one, and deletes the files. The release's introduction
is written by hand under its heading, as before (docs/maintainers/release-runbook.md).

## A branch written before this folder

`python scripts/changelog.py move --base origin/main` moves the entries your branch added under
`CHANGELOG.md`'s `## [Unreleased]` into `changelog.d/<branch-name>.md`; commit both files.
`python scripts/changelog.py pick --name <name> <commit>...` cherry-picks commits onto `HEAD` and
writes the entries each adds to `CHANGELOG.md` into that file instead. It starts only from a
checkout with no change to a tracked file and no file marked assume-unchanged or skip-worktree.

A line already under `CHANGELOG.md`'s `## [Unreleased]` is reworded the same way: take it out of
`CHANGELOG.md` and write the new wording in your change's file. An edited line left in
`CHANGELOG.md` reads as a new entry there, and the CHANGELOG check refuses it.
