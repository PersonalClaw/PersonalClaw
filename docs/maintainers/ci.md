# CI

## The ruleset on `main`

`main` in core and in the apps is protected by one repository ruleset, `main-protect`, checked
in as `.github/rulesets/main-protect.json` in each repository. It has **no bypass actor**: it
holds everyone, the maintainer and every App included, and nothing toggles it around a merge.
Its rules:

- `pull_request`: a change reaches `main` only as the merge of a pull request, with 0
  approvals, stale reviews dismissed on a push, and every conversation resolved, as classic
  protection held it. Squash is the only merge method (#3910), in the ruleset and in the
  repository settings, so every commit on `main` is a tree a pull request's checks tested. A
  squash keeps the author and every commit's `Signed-off-by`, which #3908's check reads on the
  push to `main`.
  GitHub's `require_extra_approval_for_unattributed_changes` is off, as nothing in classic
  protection asked for it.
- `required_linear_history`, `non_fast_forward` (no force push) and `deletion`.
- `required_status_checks`: the one required check, `merge-verdict`, bound to the merge
  controller's App (the one `release-tag-creation` names), on a branch up to date with `main`.
  Live since 2026-10-25 22:55 UTC (#3910).

Classic branch protection is gone; `tests/rails/test_ci_rulesets_tree.py` holds the file to these
rules and to its empty bypass list.

**Apply or change it** (the maintainer, with an admin login), from the repository's root:

```bash
gh api repos/PersonalClaw/PersonalClaw/rulesets --method POST --input .github/rulesets/main-protect.json
gh api repos/PersonalClaw/PersonalClaw/rulesets/<id> --method PUT --input .github/rulesets/main-protect.json
```

The first creates it; the second, with the id `gh api repos/PersonalClaw/PersonalClaw/rulesets`
lists, replaces it with the file. Use `PersonalClaw/PersonalClawApps` for the apps.

**Read it back** with the same login, which is the one way to see its bypass list, and compare it
with the file, leaving out what GitHub adds (ids, links, times, `source`):

```bash
gh api repos/PersonalClaw/PersonalClaw/rulesets/<id> \
  --jq '{name, target, enforcement, conditions, rules, bypass_actors}' | jq -S . \
  | diff - <(jq -S . .github/rulesets/main-protect.json)
```

The weekly [settings report](#the-settings-report) compares the rules every Monday, and fails on
any bypass used in the week.

**The emergency path** is an audited ruleset change, never a normal merge: edit the ruleset (the
audit log records who and when), do the one thing, put the file's version back, and open an
issue that says why. A bypass actor added for it shows in the next report as bypass use.

### The release tags

Two `v*` tag rulesets sit beside `main-protect` (#4584), apart because a ruleset's bypass list
covers every rule in it:

- `release-tags` refuses moving (`update`, `non_fast_forward`) and deleting a release tag, for
  everyone, with no bypass actor.
- `release-tag-creation` refuses creating one, with one bypass actor: the release controller's
  GitHub App, which creates a tag only from the tagging workflow on `main`, for a commit on
  `main`. So a hand-pushed `v*` tag is refused, the maintainer's included, and every tag's
  `release.yml` is one `main` holds.

Both are applied (2026-10-23): `release-tags` first, then `release-tag-creation`, naming the App
`personalclaw-ci-controller` (id 5444147), once a rehearsal through `release-tag.yml` had shown
the path end to end. `tests/rails/test_ci_rulesets_tree.py` holds both files to these rules, and
the creation ruleset to that one App with its real id. The weekly report lets exactly that App's
bypass through, on `refs/tags/v` and `refs/tags/rehearsal-v` (`allowed bypass` in
`.github/settings-expected.json`); any other bypass fails it.

**The tagging workflow.** `.github/workflows/release-tag.yml` is how a tag is made: the
maintainer dispatches it on `main` with the tag and the commit
(`gh workflow run release-tag.yml --ref main -f tag=vX.Y.Z -f commit=<sha>`).
`python -m tools.ci release-tag` (`tools/ci/release_tag.py`), from `main`'s own checkout, refuses
unless the tag is a release tag by `scripts/release_tags.py`, the commit is on `main`
(`trust.require_on_main`), its workflows, actions, `tools/ci` and the entry points they run are
`main`'s tip's (`trust.compare`), no tag of that name exists here or on the remote, and the
commit's own push run on `main` is green (#3911's gate, `release_tag.main_push_green`). That run
is read in `merge.yml` (`workflows.MAIN_PUSH`), and its newest run must have completed with
success: one still going, failed, cancelled, or whose gate read a shard as superseded or
unproven is refused, naming the run. No `release.yml` run may be unfinished
either (`release_tag.no_release_running`: queued, in progress, waiting or any other state before
it completes), named when one is: every release shares one concurrency group, where GitHub keeps
one waiting run and a newer one replaces it, so a tag made behind a running release could be left
with no release. The merge controller must have judged the commit's tree green, too
(`release_tag.controller_green`): a squash lands a pull request's head tree as a new commit, and
the controller judged that head, so the gate finds the one pull request merged into `main` as the
commit, reads the verdict on its head with `merge_verdict.verify` ([the merge verdict's
record](#the-merge-verdicts-record): the App `main`'s rule names, its newest run, completed
green, with one receipt), and holds the receipt's tree to the commit's own, read from the
checkout. Under `main`'s merge queue (0.4.0 A1) what lands is the queue commit, not the head:
the pull request squashed on `main`'s tip or on the queue commit of the entry ahead, which the
controller judged by its queue commit rules, below. So a commit that a `merge_group` run of
`merge.yml` ran on is read by the verdict on itself, when the run's branch
(`gh-readonly-queue/main/pr-<n>-<commit>`) names the pull request that landed it, and once `main`'s rules queue its merges, a
commit with no such run is refused: the head's verdict judged another tree whenever the head was
behind `main`. No pull request, two, a red or pending newest verdict, another poster's, or a receipt
of another tree is refused, naming it. The job reads all of it with its own token, given
`actions: read`, `checks: read` and `pull-requests: read` for that alone. Only then is the App's
token made, asked for `contents: write` alone and handed only to the step that creates the
annotated tag and its ref. The job runs only on `main`, in the `ci-controller` environment, which
deploys only from `main` and holds the App's key.
`-f rehearsal=true` creates `rehearsal-<tag>-<sha7>` instead: the same checks but breadth's and
the same App, under a name no `v*` rule and no release trigger sees, which is how the path is
proved without a release (on a scratch copy of the creation ruleset over
`refs/tags/rehearsal-v*`). The short commit lets a later commit rehearse the same tag, since tags
are never moved or deleted; the gate matches the full commit, never the name.

**Breadth in the gate.** The rehearsal tag's push starts `breadth.yml` on the commit
(`push: tags: [rehearsal-v*]`), off `main`, where nothing is reused, so nothing dispatches it and
no workflow holds `actions: write` for it. A release tag's gate (`release_tag.breadth_green`)
then reads breadth's runs of the commit off `main`. The newest must be a rehearsal tag's push,
finished, every `breadth-evidence-<sha256>` record of it downloaded and verified under its
digest, naming that run and the commit's tree. Together the records must hold every attempt and,
in the newest, every shard, none carried. Every gating leg (each OS, Python and architecture,
random-order, security, the installer smoke, the audit and the union checks) must be green on
every attempt a runner took it on; an attempt no runner took a shard on ran nothing of it and is
set aside for it (`release_tag._set_aside`, [below](#off-main-nothing-is-reused)). The advisory legs (`release_tag.ADVISORY_LEGS`: the next-Ubuntu canary and the two
legs that read its suite) measure rather than gate: each must have run, and each
red one must be owned by an open issue titled as breadth's report titles it (`breadth: <leg> is
red`), filed by that report or a maintainer, never by anyone else, since on a public repository
anyone may open an issue. The gate names each advisory red with its issue, so they stay visible
and owned without holding a release on a measurement. A red leg's job fails its run, so a run
whose only reds are advisory concludes `failure`: the records, not the conclusion, say which legs
were red, and a run that was cancelled, timed out or never started is refused. The run's commit is the tagged one, whose definitions the gate already holds
to `main`'s, so the `breadth.yml` that ran is `main`'s, and a rehearsal tag someone else pushed
cannot stand in for another tree. An earlier red run of the commit refuses unless the owner's
record, `.github/release-breadth-exceptions.json` on `main`, names that run with that commit and
why (#4712). Only the owner writes it, by hand, and that is a rule, not a check: agents act on
GitHub as the owner's account. Once the record names a red run, the owner may measure the commit
again by dispatching breadth on its rehearsal tag (`gh workflow run breadth.yml --ref
rehearsal-<tag>-<sha7>`), and that dispatch may then be the newest run; with no named red before
it, a dispatch decides nothing. The job reads the issues with `issues: read`. The gate never
waits: until the run exists and has finished, it
refuses, naming the run or saying none exists yet. The record's zip is read through the API's
redirect, and the token is never sent to the storage address it names.
`tests/rails/test_ci_release_tag_tree.py` holds the workflow's shape, both steps passing the
rehearsal on alike. A hand-pushed `v*` tag is refused, the maintainer's included (the
[release runbook](release-runbook.md#tagging) says how to tag).

The `release`, `release-client` and `website-follow` environments deploy only from `v*` tags,
so no branch's copy of `release.yml`, dispatched or pushed, can reach the PyPI publishers or the
website token. A dispatch on a tag still can: it runs the tag's own copy.

## Trust boundary

A candidate (a pull request, or a push to a branch other than `main`) must not be able to change
the code that decides whether that same candidate may merge or publish. The line between what
decides and what is decided is drawn here once, and the workflows, `tools/ci/` and the CI
contract table follow it.

### Trusted

- **The workflows GitHub runs from the default branch:** `pull_request_target`, `workflow_run`,
  `schedule`, and pushes or dispatches on `main`. GitHub takes these from `main`, whatever the
  candidate's copy says.
- **The default branch's copy of `tools/ci/`,** checked out by one of those workflows.
- **The push of a `v*` tag,** once only the release controller can create one, on a verified
  `main` commit. Until the tag rules are in place, a tag push is trusted only as far as the
  person who pushed it.

### Untrusted

Everything a candidate brings:

- its workflows, its `.github/actions/`, and its catalogue, planner and verdict code;
- every artifact and every job output of its run.

Candidate code means any job of a `pull_request` workflow, of a workflow a push to a branch
other than `main` runs, or of a workflow either of those calls, and any step that checks out a
pull request's ref. GitHub runs a fork's pull request with a read-only token and no secrets; a
same-repository branch gets whatever its own workflow asks for, which is why the rows below hold
every candidate job to a read-only token whoever opened it.

### How a trusted job reads a candidate

A trusted job reads candidate output only as data:

- It takes the pull request, the head commit and the tree from the event or the API, never from
  an artifact. `pr-feedback.yml` finds the one open pull request whose head is the run's head
  commit; the artifact's `pr.txt` is only cross-checked against it, and a mismatch posts
  nothing.
- It never checks out or runs candidate code. It checks out the default branch, and puts any
  artifact it downloads outside that checkout.
- It shows candidate text as text. `scripts/ci_pr_feedback.mjs` fences the lint output itself,
  with a fence longer than any backtick run inside it, so text that closes a block or adds a
  link stays inside the fence.
- It reads an artifact's files only so far: the relay reads at most 256 KiB of `violations.md`
  and 64 bytes of `pr.txt`, and shows at most 60000 characters, so an artifact past those caps
  is cut, never read whole.

`pr-feedback.yml` follows PR (`pr.yml`). The catalogue's one `lint_feedback` job, `static`, has
`run-job` keep each command step's
output, its first 60000 bytes (`run.OUTPUT_LIMIT`). When a step exits non-zero on a pull
request's run, `run-job` leaves the step's command and output as `violations.md`, with the pull
request's number from the run's own event as `pr.txt`, and the stage job uploads them. A
dispatched run has no pull request, so it leaves none. A red step of this job stops none of its
other steps (#5847): each reads the tracked tree alone, so each still runs, each red one's command
and output follows the one before it in `violations.md`, and the job stays red. A pull request with
a `black` diff and a `flake8` error hears of both in one push. So a step that reads what another
left belongs in a job of its own. An install before the tools, an interrupted step or a step past
the job's time still stops the job.

### Definitions: which files judge

The definitions are the files that decide which jobs run, what each one runs and how the
verdict is computed: `.github/workflows/**`, `.github/actions/**`, `tools/ci/**` (the catalogue
included), the CI contract table, and every file a command names as its entry point, such as
the `Makefile` for a `make` target or a script under `scripts/`. Until the workflows run the
catalogue's commands, a workflow step is a command. Files an entry point loads are listed by
hand in `REVIEWED_HELPERS` in `tools/ci/trust.py`; add a helper there when an entry point starts
loading one.

`tools/ci/trust.py` compares the full set of those paths, each with its git mode and object id,
at the candidate's head with the default branch's. So an added, deleted or renamed file counts
as a change, and so does one whose content is unchanged but whose mode is: an executable bit, or
a file that becomes a symlink or a gitlink.

- **Equal:** the candidate's run used the trusted definitions, and its per-job results count.
- **Different:** the candidate's run is advisory. The verdict comes from a run of the default
  branch's definitions on the candidate's tree, which holds a read-only token, references no
  secret and saves no cache that `main` or a release restores. A changed controller judges only
  after it merges.

### Receipts

A GitHub receipt (the merge verdict's output, the push's reuse receipt and the release
manifest) names its judge beside what it judged: `controller_revision` (the commit of the
`tools/ci` copy the trusted job ran), `head_sha`, `tree_oid`, `external_revisions`, `toolchain`
and `evidence_digests`. `trust.check_receipt` refuses a receipt that lacks one, whose controller
revision is not a commit on `main`, or whose tree is not its head's tree. A local receipt names
no controller, because a local result never stands in for GitHub's. `trust.receipt_from` is the
format half of that check, with no git: the merge verdict's verifier uses it, and checks the
head's tree from the API.

### The merge verdict's record

The merge controller posts its verdict as a `merge-verdict` check run on the pull request's head,
with its GitHub App's token, and that check run is the record (#3910). Its output has a title and
a summary for people, and the receipt as canonical JSON in one fenced block
(`tools/ci/merge_verdict.py`). Only the App that posted a check run can change it, and it stays
with the commit. Neither an artifact (it expires, and any job can upload one under the same name)
nor a commit status (no room for the receipt) holds it. The main commit a squash lands is not in
it: the push job will record that in its own record, beside this one, when #3908 checks rule 4.

`python -m tools.ci verify-check-run <sha> --repo OWNER/NAME [--external NAME=SHA ...]` says
whether the verdict on a head counts: exit 0 accepted (it prints the receipt), 1 refused, 2 an
answer it could not read. `--help` exits 0 and a usage error 2, as argparse's do, so acceptance
is exit 0 with the `accepted:` line. Every rule fails closed:

- **Which App is believed:** the one `main`'s required-status-check rule names for
  `merge-verdict`. No such rule, a rule naming no App, two Apps, or GitHub Actions' own App
  refuses every verdict, so a candidate's own job named `merge-verdict` satisfies nothing. Until
  that ruleset exists, every verdict is refused.
- **Newest wins:** every `merge-verdict` check run on the head is read, page by page against the
  API's count, which must hold from page to page. The newest of that App's runs (the highest id,
  whatever order the API lists them in) decides, so a later pending or red run takes back an
  older green. Only a `completed` run concluded `success` is accepted; another App's runs
  neither count nor hide the controller's.
- **The identity:** exactly one receipt, with no key given twice, naming this head; the head's
  tree as the API reads it (a squash-merged head is not on `main`, so local git cannot); a
  controller revision on `main`; and every external revision the caller expects.

`.github/workflows/merge-verdict.yml` posts the record (the next section).
`tests/test_ci_merge_verdict.py` holds each rule on planted check runs.

### The merge controller's decision

`tools/ci/merge_decision.py` decides what the controller will post: green, red or pending, with
a reason, and for a green the receipt, written in the record's one format. It is a library only;
no workflow calls it yet.

- **Which run counts:** `trust.compare` of the default branch's commit, `main`'s tip, and the
  head. A comparison whose base is not `main`'s tip is red: a base off `main` never picks which
  run counts, and nor does an older commit on `main`, against which a candidate that puts back a
  definition `main` has changed since shows no change. When no definition changed, the
  candidate's own run counts. When any did, that run is advisory and only a run of the default
  branch's definitions on the candidate's tree counts. So a job kept by name but changed to always
  pass, an edited `tools/ci/verdict.py` or an emptied `Makefile` target is judged by the default
  branch's copy.
- **The planned set** is an input. Until the planner lands, the caller reads it with
  `planned_jobs`: the merge tier of `tools/ci/catalogue.toml` at `main`'s tip, read from git,
  never from an older commit on `main`, the candidate's files or a worktree.
- **Red:** a planned job that is missing, cancelled, skipped or red, even when the candidate's own
  workflow dropped it (results are read with `verdict.from_needs` and judged with
  `verdict.decide`); the same of the `changes` job (`merge_decision.CATALOGUE_CHECK`), whose
  `catalogue-check` step runs main's `tools/ci` over the candidate's catalogue: no plan names
  it, so it is required beside every non-empty plan (an empty plan stays red as empty), and a
  check that was refused, skipped or never ran is red; results or a plan that cannot be read; a
  run naming the head with another tree, whichever run counted; a green whose receipt would lack
  its toolchain or evidence.
- **Pending:** no counted run yet, or one of an older head, of other definitions, or against
  other partner heads than the current ones, so a partner head that moves takes a green back.
  A red or pending output carries no receipt, so `verify-check-run` never accepts it.
- **A pull request's reading:** it judges with `verdict.decide`, never `decide_main_push`, so a
  cancelled planned job stays red as cancelled and is never read as superseded. A red on an
  earlier attempt is not in `needs`; reading it from the API is the controller workflow's job.

### The merge controller's poster

`.github/workflows/merge-verdict.yml` posts `merge-verdict` on a head each time a Merge run
(`merge.yml`) or a run of a gate (`nix.yml`,
`action-pins.yml`, `release-image-tooling.yml`) completes, or code scanning's CodeQL check
does. It is a `workflow_run` listener, so GitHub
runs main's copy of it and of
the `tools/ci` it runs, whatever the candidate brings. `python -m tools.ci merge-controller
decide` (`tools/ci/merge_controller.py`) reads everything through the API by the run's id:
the run, every attempt's jobs, both trees (`trust.compare_trees` over blobs the API returns, so
nothing of the candidate is fetched or checked out), the comparison with `main` and the run's
artifact digests. The rules, each failing closed; a red names every one the head fails, so one
verdict says all it must fix:

- **Which runs post:** only this repository's `merge.yml`, completed, on a `pull_request`, a
  dispatch, or a queue commit of main's merge queue (`merge_group`, below). Another workflow named
  Merge, which a candidate can add, a push and a schedule post nothing.
- **A queue commit** (0.4.0 A1, #5805). GitHub builds one for each entry of main's merge queue:
  the entry's pull request squashed on main's tip or on the queue commit of the entry ahead. Its
  run is judged by the rules here a pull request's is, and by these, all through the API:
  - **its entry:** the run's branch, `gh-readonly-queue/main/pr-<n>-<commit>`, names the pull
    request and the commit the queue built it on, never the pull request's head, and the run
    lists no pull request. So main's merge queue, read once, must list an entry whose queue
    commit is the run's head, for pull request `<n>`, open into main, built on that commit. A
    queue commit no entry lists any more gets no verdict: nothing waits on it;
  - **what it is built on:** its one parent is that commit, which is main's tip or the queue
    commit of the entry directly ahead. Each of those is on main already or has its own verdict
    before GitHub merges past it, so every tree main reaches was judged. This takes the place
    of the up-to-date rule below;
  - **what it brings:** its change against that parent is exactly its pull request's, file by
    file with the same `+/-` lines;
  - **its pull request's head** has a green verdict, which holds that head's dependency review,
    commit policy and CodeQL, each of the pull request's own change;
  - **its gates:** the head's gates (below) ran on the head's merge with main as it was then,
    and the queue commit is that change on a main that may have moved since, a tree no gate ran
    on. Each gate's workflow also starts on `merge_group`, which takes no filter, so every gate
    runs on every queue commit (each takes a few minutes), and each gate's `merge_group` runs on
    the queue commit are read as a head's are: there must be one, and every one passes on every
    attempt. Main's copy of a gate that starts no run on `merge_group` is unread, so red. With no
    run listed, a queue commit whose own copy starts none is red, and one whose copy does waits;
    the run's completion wakes the poster. No gate red on a queue commit is flake-class;
  - **its definitions** are compared with main's tip, so a definition an entry ahead changed
    counts, and main's contract runs over the queue commit itself;
  - **once:** a queue commit's verdict that waits on nothing is never posted again, so no later
    look can turn a commit already on main red.

  Once main's rules queue its merges (a `merge_queue` rule among the rules for `main`, read
  from the API, so exactly when GitHub queues them), a pull request's head may be behind main: its definitions are
  compared with the commit it was built on, and its queue commit is what lands.
- **The retry note** (0.4.0 A5, #5809). A change gets 2 retries; the red after them goes to a
  person (quarantine, fix or infrastructure). A red on a pull request's run or a queue commit's
  whose reasons do not all wait says, right after `Red` in its title and in its summary, `retry n of 2` (or `retry
  budget spent`) and whether it is flake-class, and why. It changes no conclusion; one it cannot
  read says `retries not counted` and why.
  - **The count:** the run's attempts after the first; each earlier head of the pull request
    (its force-pushes, among the newest 10 events) whose newest verdict is a red that waits on
    nothing and that has the head's tree or its `+/-` lines in the same files; and each time main's
    merge queue removed the head as it is now for failed checks, since a re-enqueue is a retry.
  - **Flake-class:** every reason is the `results` job's; every job that did not pass is a
    `python-suite`, `python-suite-macos`, `e2e`, `e2e-shard` or `web-unit` job's, failed in tests
    its `results` job names or cancelled or timed out with none; and each failed test was
    classified by its rerun (a flake or a repeated failure, never a rail's, a security test's, an
    unclassified or a quarantined one), reads no file the pull request changes (as the flake rule
    reads it; `pyproject.toml`, which every pytest run reads, is read by its keys at the change's
    own base, a pull request's merge base or the commit a queue commit was built on, and a change
    to only the formatter's, the import sorter's or the type checker's settings, or to a
    dependency group the suite's `uv sync` installs on neither side, `dev` and
    `tool.uv.default-groups` with every group they include, is read by none), and has a flaky
    history: an open `Flaky test: <id>` issue that the flaky-tests workflow's account or a
    maintainer (owner, member, collaborator) filed, since anyone can open an issue of any title. A
    job that failed on CI's own `infrastructure` error, with no failed test in it, does not stop a
    red being flake-class (#5848), but only where CI's own code alone can have written it: the job's
    first failed step is `Set up the toolchain`, the setup action, which runs before any of the
    head's code and writes the error when the runner's package mirror or Homebrew could not install
    a program the job names, after its own retries. Any other step runs the head's tests or tools,
    which can print the same error (the dependency audit's own step runs the head's `tools/ci/`), so
    that red is held as any other is. None of it holds when the head changes what the setup step
    runs or reads, which the run takes from the head: a tier workflow (`merge.yml`, `pr.yml`), what
    writes the error (`INFRA_WRITERS`: a local action or `tools/ci/audit.py`), or the setup's inputs
    (`.nvmrc`, `.python-version`, `pyproject.toml` and `tools/ci/catalogue.toml`). A failure on main
    in the last 7 days is not read yet, so fewer reds are flake-class, never more. A red's verdict
    writes one `::notice` titled `failed test` that counts its failed tests, then one per test (one
    JSON object each, at most 8): a step keeps ten notices, so a red whose named tests fall short of
    the count is not flake-class. A queue entry two entries list is a named red, never a crash.
  - **A queue commit's red** carries the same note, so the lane's tooling can re-enqueue a
    flake-class red that did not rerun in place (rule 4, below, says when it does; the note then
    says why not): its pull request's removals from the queue and the run's attempts count, and
    the pull request's earlier heads are held to its head's tree and change, as on its own red.
    Its failed tests are read against the queue commit's own change against its parent, which is
    what they ran on.
- **A head that changes a CI definition,** against `main`'s tip, is judged by two things, both
  green (#4584 step 4): its own run, by every rule here, which shows the change works as
  written; and `main`'s CI contract over its definitions, which shows it weakens nothing
  `main`'s contract holds CI to. The contract is `main`'s copy of every CI rail
  (`tests/rails/test_ci_*.py` and the workflow rails `tools/ci/contract.py` lists) and their
  helpers, run against the head's tree: the head's `tools/ci`, catalogue and workflows are what
  is tested, and its own copy of the contract is replaced before anything runs, so editing it
  cannot help. The timeout marks list (`tests/timeout-marks.toml`) names the head's own tests as
  well as the contract's, so the contract writes one of its own: `main`'s entries for the files
  it put there, at `main`'s caps, and the head's entries for every other test. A change that
  alters a contract row lands in two merges: the row first, passing
  `main`'s old row, then its use (the `docker` word: #5510, then #5507). Relaxing a row is
  narrowing a check, and goes to core review. A new `continue-on-error` or `|| true` site is
  such a change, since its entry in `tests/ci_masking.py` is `main`'s: the entry lands first
  marked `pending`, which may match nothing while its file is absent from the tree, then the
  site, then a change that drops the mark.

  The `contract` job points the branch `contract-run/<head>` at `main`'s tip with the controller
  App's token and runs `main`'s `contract.yml` there with its own token (`actions: write`). The
  branch is `main`'s tip, so the workflow that runs is `main`'s and every push trigger there is
  `main`'s alone, and what the run writes to the Actions cache is that branch's, never `main`'s,
  since it runs the head's `tools/ci`. It holds `contents: read` alone, no secret and no
  environment, keeps no credential and saves no cache: setup-uv runs with its cache off, not
  through the setup action, which saves one (the contract row "main's contract run holds nothing
  worth taking and saves no cache"). It lays out the head's tree beside its checkout
  (`git worktree`) and runs `python -m tools.ci contract` with `main`'s locked environment. A
  contract run counts only when it is `contract.yml`, dispatched on the head's branch at
  `main`'s tip and named for the head (its `run-name`, `Contract <head>`); one at an older tip
  runs again. It is started only from the head's own `pull_request` run once that run has passed
  the fork approval gate, once per head and tip, and beside the run rather than after it:
  - **When the run starts.** The poster also follows a pull request's Merge run's `in_progress`
    (merge.yml's, by its path), and `decide --start` dispatches the contract when a job of
    attempt 1 ran on a runner (a `runner_id` and a `runner_name`, read from the jobs API: a fork's
    run that waits for a maintainer's approval runs none, and a queued, waiting, skipped or
    `action_required` job does not count), the
    head is not behind `main` and changes a definition, and it has no contract run or branch at
    `main`'s tip yet. It reads only the run's repository, path, event, status, head and attempt,
    nothing a fork's author names, and posts nothing. A re-run's start starts nothing. GitHub
    sends a run's `in_progress` again as its jobs start (13 times for #5640's Merge run), so the
    poster's concurrency group keys on the event's action as well as the run: a run's starts
    collapse to one running and one pending, and its completion never queues behind them.
  - **When the run completes,** as before, when no contract ran for the head at this tip, and only
    if the attempt it completed ran a job on a runner: a fork's run reported completed with
    `action_required` starts nothing.
  The contract takes about 4.4 minutes and a Merge run 22 to 34, so it has nearly always reported
  when the run completes, and the verdict is posted then. Over the 14 definition heads merged
  from 2026-10-24 to 2026-10-27, starting it after the run added 10.2 minutes to the verdict at the
  median, 15.2 at p90 and 34.8 at worst.

  Until it reports, the head is a red that waits on it ("waiting: main's CI contract over its
  definitions is ..."), marked waiting like a red that waits on CodeQL. The `contract` job
  dispatches it with the job's token, and GitHub starts no workflow for that token's events, so
  the run's completion raises no `workflow_run` (Contract 40180833095 passed at 09:32:43 on
  2026-10-25 and no poster run followed). So `contract.yml`'s last job, `wake`, dispatches the
  poster on `main` for the head, whatever the contract concluded: a dispatch made with the job's
  token does start a run. It holds `actions: write` alone, runs no action and nothing of the head,
  and checks its `inputs.head` against its own branch before the one dispatch. The poster takes a
  `workflow_dispatch` on `main` alone, keyed on that head so two heads' wakes never replace each
  other. Its decide step checks the head is a full commit id before the controller reads it, and
  posts nothing for one that isn't. Then `decide --head` judges the head by the one judge a
  completed Merge run's poster calls (`rejudge`). The contract's verdict is its `contract` job's,
  not its run's, so a failing `wake` never reads as a failed contract, and nothing is waited for:
  `wake` runs after that job. Every poster run still judges waiting reds again (below), and a
  Contract run a person runs again still wakes the poster. Every completed run also sweeps away contract
  branches no longer at `main`'s tip.

  The judge is not in the head's process. The rails import the head's `tools/ci`, so they run in
  a child pytest, and `main`'s `tools/ci/contract.py` reads the child's junit report from a path
  it names: green only when the child exited 0 and the report holds every rail with no failure
  and no error. A head whose `tools/ci` exits 0 on import writes no report, so it is red.

  What the contract run does not defend against: the child runs the head's code, because that is
  what it tests, so a head built to forge the child's report is not caught by the contract run.
  It catches a head that weakens CI by mistake or by a shortcut: a dropped job, an edit to its
  own copy of the contract, a removed plant, a forced exit. A head built to forge the report is
  covered by the other controls: core review of every `tools/ci` change, commit provenance (see
  "Commit provenance") and squash-only merges. Running the data rails with no head code in the
  process at all is the follow-up #5518, after 0.3.0.

  The old trusted run (main's definitions on the head's tree, on `trusted-run/<head>`) ran each
  such head's own tests against definitions without its change, so it could only fail; its
  leftover branches are swept away after a day.
- **Up to date:** a head behind `main` is red, so the squash lands the tree the run tested. Its
  definitions are not compared (against `main`'s tip it would read as changing every definition
  `main` changed since), so no contract runs for it until it updates.
- **The run's verdict:** merge.yml's `results` job, which judges the run with main's `verdict.py`,
  concluded `success` on every attempt. Missing, cancelled, skipped or red on any attempt is red,
  and a rerun never turns a red into a green. One red is excused, on a pull request's or a
  dispatch's run, never a queue commit's: attempt 1's `failure`, on a rerun, when attempt 1's jobs
  show every job but `results` passed, was skipped or was one no runner took (at least one, read
  as the verdict reads a job, `verdict.listed_job` and `never_acquired`), and only then are
  `results`' annotations read, and they must hold the one notice titled "red only for jobs no
  runner took" naming exactly those jobs. The listing is the proof, and the notice main's
  verdict's word that nothing else was red (`--attempt` below). The later attempts' verdicts judge
  those jobs, each attempt held to `success`, and the green says attempt 1 was red only for them.
  A listed job `verdict.listed_job` refuses, two such notices, or annotations that can't be read
  are unread, so red. A queue commit's run excuses nothing of the kind: its attempt-1 red is its
  posted verdict, so its entry is queued again, but for the rerun in place below.
- **A flake-class queue red reruns its failed jobs in place (#5809 piece 3).** When a queue
  commit's attempt 1 is red only for its `results`, its retry note says flake-class with a retry
  left, each red job failed (not cancelled or timed out, which may leave no attempt-1 record) and
  is one no other catalogue job waits for or is waited by (it runs in `test`, whose one dependent
  is `results`, so its rerun reruns nothing else), and `main`'s merge queue's
  check limit (read from `main`'s rules, 120 minutes) leaves at
  least 45 minutes, and the longest red job's attempt-1 time plus 15, the poster posts
  `merge-verdict` in progress, with no conclusion, titled "Rerunning in place". GitHub keeps an
  entry whose required check has no conclusion, so the entry stays queued. The note's fence names
  the run, attempt 1, its deadline (12 minutes before the limit) and the failed jobs. The poster's
  `rerun` job, the one job besides `contract` whose token holds `actions: write`, reads the run
  again (a queue commit's attempt 1, red, its red jobs the note's, the note still the App's newest
  verdict), reruns those jobs (GitHub's rerun of a run's failed jobs and what needs them), waits
  until attempt 2 completes or the deadline, at most 95 minutes, and dispatches the poster on
  `main` for the queue commit. It runs no action but `main`'s checkout and nothing of the
  candidate's, and it holds one Linux runner while the jobs rerun, which counts against the
  account's concurrent jobs. It deploys nowhere, so `post` hands it the App's id as its `app`
  output: `CONTROLLER_APP_ID` is a variable of the `ci-controller` environment alone, and a job
  outside that environment reads it as empty (the rail holds every workflow's jobs to that).
  Attempt 2 is judged by `main`'s verdict in its `results`: still red,
  since a rerun never turns a red green there, but when every reason is a key red only on an
  earlier attempt and attempt 2's own listing shows every other job green or skipped, its one
  notice "red only on an earlier attempt" names those keys as a JSON list. The poster excuses
  attempt 1, and attempt 2's red with it, only when the note is its own (the App's, by id),
  attempt 2 is the queue commit's run's attempt 2 exactly, it reran exactly attempt 1's red jobs
  and `results` (a job reran when it started at or after attempt 2 did: GitHub gives a carried
  job a new id but its old times), its listing shows every other job green or skipped, and the
  one notice names exactly the note's jobs (two notices are unread); the rest of the queue
  commit's rules hold as on attempt 1. A pull request's rerun, or a third attempt, reads no such
  notice. Any other end posts attempt 1's red: `rerun-fallback` runs
  whenever `rerun` did not succeed and judges the queue commit with its rerun ended (attempt 2's
  verdict if it completed, else attempt 1's red), posting only while the note is the newest
  verdict, or while the queue commit has no verdict at all (the note never posted); and the sweep beside each Merge run's completion does the same for a note past its
  deadline. A rerun attempt still running before the note's deadline gets no verdict yet: the
  rerun job can end before its attempt does (GitHub refused its rerun because one was asked by
  hand, or the job was cancelled or lost its runner), so the fallback waits for that attempt as
  the poller would have: its note read once, the run read every 30 seconds on a reader of its
  own, for up to the poller's 95 minutes. A rerun the poller asked raises no wake when it
  completes, so the fallback judges it then; one asked by hand is left to the wake its
  completion raises, so nothing judges it twice. Past the note's deadline, 12 minutes before the
  queue's limit, or the wait's own bound, attempt 1's red posts inside that limit; while the note
  is unread, the wait ends where its deadline would fall, counted from the run's start. The wait's
  reads go on the job's own token, `github.token`, whose limit (1,000 requests an hour) every
  job's token in the repository shares: one fallback's whole wait is about 190 reads, and
  several fallbacks waiting at once add up. One in-place rerun per queue commit: a red on attempt 2 posts, with its retry counted,
  for the lane's re-enqueue, but for jobs no runner took, below. Pull requests' runs are
  unchanged.
- **A queue red only for jobs no runner took reruns them again, up to attempt 4.** GitHub cancels
  a hosted job no runner took about 15 minutes after it is created ("The job was not acquired by
  Runner of type hosted even after multiple attempts"); on 2026-12-01 it did so to macOS shards
  six times. Such a job ran nothing of the change, read as `main`'s verdict reads it
  (`verdict.never_acquired`: cancelled, with no step, no runner name and no runner id, never
  "cancelled" alone). When every red job of attempt 1 is one, the rerun needs no flake-class red
  and no retry left, and the queue's time it needs adds the ten-minute wait. The `rerun` job waits
  ten minutes before each rerun of such jobs, and an attempt red again only for them, each one the
  note's, reruns them again, up to attempt 4, while the wait and the longest job a runner took on
  attempt 1 fit before the note's deadline (with no time for the first, it reruns nothing and its
  fallback posts attempt 1's red). The attempt it stops at is judged: it reran exactly the jobs
  the attempt before it had red and `results`, each attempt between was red only for jobs no
  runner took, and its own listing is green, or red again only for such jobs, which posts "no
  runner took ... on attempts 1 to 4" (or to the attempt it stopped at). A job no runner took on
  attempt 1 is never named red earlier: `main`'s verdict fills it from the first attempt that ran
  it, so the notice names only the note's jobs a runner took. The sweep leaves such an attempt to
  the `rerun` job while another fits, and judges it once none does. The retry note counts no
  attempt red only for jobs no runner took, so a red after them has its budget as before. A
  mixed attempt, or a job a runner took and then cancelled, is judged as before.
- **The dependency review, by main's own read (#4585 step 6):** the poster reads the dependency
  graph's comparison of `main`'s tip with the head itself, both by sha and three dots, so only the
  head's own changes count. It judges it by the action's rule with core's settings, its defaults:
  an added package version with a known vulnerability of any severity, in the runtime scope, is
  red, and so is one in any other scope but development (one the graph does not know, or a new
  one), which fails closed. A red names each package, where it is added and its advisories in a
  fenced block in its summary, and none of that text in its title. An answer that is not a list of
  entries, a 404 (the graph off, or not yet built for the head) and a read refused on every try
  are red, never read as no change.
  `dependency-review.yml` runs the head's copy of the action on `pull_request`, as feedback, and
  its run is never read (#3908).
- **The commit policy, by main's own check (#3908):** the poster runs `main`'s
  `scripts/check_commit_provenance.py` itself, in `pr` mode (rules 1, 3 and 5, with `main`'s
  `MAINTAINERS`, both from its own checkout), over the pull request's commits as the commits API
  lists them and its title. The pull request is the one the run lists, or, for a fork's run, which
  GitHub lists none on, the one open pull request into `main` from the run's head branch whose head
  is the run's head: none or several is red. So is an open pull request into another base with the
  same head: GitHub does not say which pull request started a run, the other's run is built on its
  own base, and the verdict is read on the head the two share. The list must hold the pull request's
  own count and end at the run's head, so a push between the reads, or a pull request longer than
  the 250 commits the API lists, is red. A red names each commit and rule in a fenced block in its
  summary, with the fix for each rule, and none of the commits' text in its title. `dco.yml` runs
  the head's copy of the same check on `pull_request`, as feedback, and its run is never read: a
  pull request that edits the check or `MAINTAINERS` is still judged by `main`'s. #5601's head went
  red on DCO after GitHub's Update branch gave it a merge commit with no sign-off, while the
  verdict, which did not read DCO then, stayed green. That merge commit is refused on purpose, with
  no exemption: a commit's committer is text anyone can write, so naming GitHub proves nothing, and
  a merge commit can carry a conflict resolution no one signed off. A red's rule 1 fix says to
  update with rebase. A queue commit's own message, which is what lands, is held to rule 5 too,
  since a title edited after the head's green verdict is what the queue builds it from.
- **The path-filtered gates:** a workflow of its own that a pull request's paths start, not the
  plan, is a gate (`tools/ci/workflows.py`'s `GATES`, each with its jobs and its outside-input
  steps). Every `pull_request` run of the gate's workflow file on the head is read, by its path, its
  event and the head (the run takes its steps from the head's copy; only the path is `main`'s), so a
  candidate's own workflow of the same name, a dispatch, a push or a run on an older head counts for
  nothing. Each must pass on every attempt: the gate's jobs `success` and no other job red. A run
  that ran no job (one GitHub could not start, which posts no check run) is red. Of a run a newer
  one on the head cancelled, which a close, a reopen or a re-push does, only what that cancel did is
  set aside: its last attempt's cancelled jobs, the jobs that attempt never got to and its own
  conclusion. A job that failed or timed out on any attempt, and any red of an earlier attempt,
  holds, so a rerun, a close or a reopen never turns a red into a green. GitHub ends a job that
  reaches its `timeout-minutes` as `cancelled`, so a cancelled job that ran for its whole bound
  (`main`'s copy, 360 minutes where it names none) is read as timed out: the bound is `main`'s, so a
  head that raises its own gets `main`'s. A job no runner took (one cancelled in the queue, whose
  time is its wait) is never read as timed out. A cancelled job that names a failed step is red at
  that step. A job the cancel ended before it concluded is set aside whatever it was doing, so on
  that path the newer run on the head is what must pass. `main`'s copy of the gate's filter decides
  only whether no run is red: a head that changes a path it names, read from the two trees with no
  cap, needs one, and one that has none is red without waiting (a diff of more than 300 files starts
  none). The filter is read as GitHub reads it (`workflows.filter_matches`), and one with a pattern
  beyond `*`, a last `**` and plain paths, or a `pull_request` filtered by more than its paths, is
  unread, so red. A run still going is a red that waits, its fence word the gate's file. Its
  completion wakes the poster, which judges the head again from its Merge run. A gate's red is
  flake-class only when each of its red jobs was cancelled before
  its bound or failed at a step that fetches only outside inputs (GitHub's set-up, the checkout, the
  Nix installer), so the retry note (above) reads it as one a retry may clear; not so for a head
  that changes the gate's workflow or a local action, since its run takes those steps from the head;
  and a timeout is the change's own. A gate job and its steps hold no `if:` and no
  `continue-on-error` (`tests/rails/test_workflow_path_filters_tree.py`), which the head's copy
  could use to read a red as green. Each gate's concurrency group keys on the pull request's
  number, and any other run's (a queue commit's, a push's, a dispatch's) on its commit, so two pull
  requests never share one: not even two from one branch into two bases, whose runs on the one head
  the verdict reads together, so a red in either is red. A dispatch on a pull request's branch
  cancels nothing. Never re-run an older gate run on a pull request while a newer one runs: it
  joins the same group and cancels the newer run. A row of the CI contract holds every workflow a
  pull request's events start to one the verdict reads itself (`READ`), a gate, or `NOT_GATING` with
  why it gates nothing; one whose `pull_request` runs by `paths` or `paths-ignore` is a gate.
- **CodeQL, read from what it ran:** the newest run of GitHub's dynamic CodeQL workflow
  (`dynamic/github-code-scanning/codeql`) on the head finished, with an `Analyze (<language>)`
  job concluded `success` for each language `main`'s default-setup analyses name; each of those
  languages' analyses of the head processed on the pull request's ref (`refs/pull/<n>/head`, the
  head's commit), since a job's success means its results were uploaded, not yet read; and no
  alert open on that ref that is not open on `main`. A line that moves gets a new fingerprint,
  so its alert a new number: an alert the pull request seems to bring counts as moved, not
  brought, when it pairs one to one with an alert open on `main` and not reported on the pull
  request, by the same rule id, the same path and the same source lines at each one's place,
  whitespace read as one space (the head's file at the head, `main`'s at the commit its alert
  names, through the contents API). The pull request's ref reports only the alerts in its diff
  (refs/pull/5610/head showed none while `main` had 415), so "not reported" is nearly all of
  `main`'s alerts, not what the pull request removed. A line repeated in a file
  (`os.path.isfile(path)`) would let a new copy pair with an untouched one, so for each rule,
  path and block the pairs are capped at `main`'s copies of the block less the head's copies
  outside its diff. And a `main` alert pairs only when the pull request took its lines away:
  each of its lines at its commit is one the compare's patch of the file removes or rewrites, so
  a new copy never pairs with an alert whose line still stands, however many unalerted copies the
  head took away. That compare also holds `main`'s own commits since the alert's, so the removal
  must be the pull request's: an alert at a commit before `main`'s tip pairs only when `main` has
  not changed its file since, and one whose file it has changed pairs with nothing and makes the
  red wait for `main`'s CodeQL to analyse its tip. A re-indent or a move pairs; a copy added
  beside one that stays, or a line only shifted by lines added above it, is brought. A file that cannot be read, or one the compare
  shows no patch of (too large, or past its 300 files), is unread, never a pair; anything
  unpaired is brought; the
  verdict's title and summary name every moved pair (#5610). A scratch pull
  request that planted one `js/code-injection` showed exactly that alert there and not on
  `main`, with all three analyses green. The `CodeQL` summary check is never read for its
  conclusion: GitHub computes it when the first language's analysis uploads, so it reads
  `neutral` on most pull requests. An analysis code scanning lists with an `error` is final: a
  default-setup CodeQL run cannot be re-run, so a language whose only analyses of the head errored
  is a red that waits on nothing, named once no other language still processes, and it is
  flake-class (a new head is a new analysis), so the lane's tooling retries it by itself. A red
  with a reason that waits on CodeQL (not run, still running, still processing), on its contract
  run or on a gate's run is marked waiting in its output,
  whatever its other reasons, and such heads are judged again until nothing waits, so a red never
  says it waits on something that has finished: a head red for another reason gets its final
  reasons, the contract's result among them, and its contract branch is deleted. The mark goes with
  the last wait, so no head is judged again for ever. Such heads are judged again: when GitHub's
  CodeQL workflow completes (followed by name, matched by its run's path), when the summary check
  completes (`check_run`, which starts a runner only for code scanning's CodeQL check), and by the
  sweep, for open pull requests whose newest verdict is a waiting red, posting only a verdict that
  changed. The sweep runs every ten minutes by its cron, but GitHub fires that schedule far less
  often: 7 times of 144 in the 24 hours to 09:47 UTC on 2026-10-25, 110 to 283 minutes apart. So
  a poster run woken by a Merge run's completion (a pull request's, a queue commit's or main's)
  or by a contract run's wake also judges again the three heads whose waiting verdict is oldest
  (`WAITING_PER_RUN`), past its own head and only when the one GraphQL read answers. Every other
  run judges its own head alone. Before, every run swept, and a pull request's one push woke the
  poster for its dependency review, its sign-off check, CodeQL twice and each gate it starts: on
  2026-11-18, 46 run wakes in the 2 h 20 min to 09:20 UTC, 7 of them a Merge run's, each sweep about
  120 of the job token's API reads, which ran the token's hourly budget out. A Merge run completes
  several times an hour while heads are under review (7 in that window), so a waiting head is
  picked up within about 20 minutes of activity, where it was within a few. That sweep passes over
  a verdict that has waited more than 6 hours (`WAITING_MAX_AGE`): its own wakes and the schedule's
  sweep still judge it, but it no longer holds one of the three places for good, as three dependency
  bumps waiting on a CodeQL analysis that never came did on 2026-11-18. The CodeQL workflow's
  wake is proved: the completion of main's CodeQL run 40071173659 started poster run 40072081053.
  The sweep stays all the same, for one gap: that wake fires when
  the run completes, right after its last language uploads, and a head judged before that upload is
  processed waits with nothing left to wake it, since the summary check fired at the first upload.
  The sweep closes that gap, and it is the only wake for a head whose contract run has reported. Its
  first read is one GraphQL query of every open pull request's head and the App's verdicts on it:
  when none waits, the sweep ends there; otherwise only the heads that wait are read again, through
  the REST reads that stay the gate, and a query that gives no answer leaves the sweep reading every
  head.
- **What takes a runner:** both jobs' one condition starts one only for what can judge a pull
  request's head. The schedule, a dispatch of the poster on `main` (a contract run's wake, never
  off `main`) and a completed dispatch off `main` (a contract run, a dispatch proof) always do. A
  pull request's wakes, code scanning's CodeQL check, a completed run of a pull request (its own
  Merge run, a gate's, CodeQL's on `refs/pull/*`) and a
  pull request's own Merge run starting do only while the repository variable `MERGE_VERDICT_LIVE`
  is `true`. It is `false` until #3915's flip
  runs merge.yml on pull requests, because until then a head has no Merge run to judge, and the
  flip sets it: forgotten, nothing posts on a pull request and `merge-verdict` cannot be
  required, so it fails closed. A push run, a dispatch on `main`, CodeQL on `main` and any other
  check run never take one, and nor does any other run's start. decide checks each again through
  the API, which is the gate: the condition only spares the queue. Measured on 2026-10-24, 08:34 to 14:34Z: 144 poster runs, of
  which 2 posted, whose runners waited a median 686 to 993 s.
- **The schedule lags under load.** GitHub drops or delays a cron when its runners are busy: the
  same six hours started the sweep once, not 36 times. It is the backstop for the one gap above,
  so a late sweep only makes a waiting red wait longer; it never posts a wrong verdict.
- **The receipt:** a green names the controller's commit on `main`, the head and its tree, the
  runner and the definitions commit (`main`'s tip, or for a head that changes them the head, with
  the contract run that judged them), and the digests of the run's `ci-record-*` artifacts as the
  API reports them. With no record artifact there is no evidence, so no green. The partner head
  is not recorded yet; the partner rule comes with the apps half of #3910.

The verdict is `success` or `failure`, never neutral; an answer the API would not give is
`failure`, named as unread. The `post` job reads with its own token (`contents: read`,
`actions: read`, `security-events: read`), in the `ci-controller` environment, which only `main` may deploy to. Only when
there is a verdict to post does it mint the controller App's token, with `checks: write` alone,
and only the step that posts holds it. The `contract` job, in the same environment, mints it with
`contents: write` alone, for the step that points the head's contract branch at `main`'s tip.
`post` refuses a body that is not one completed `merge-verdict` check run, or a green without its
receipt.

It is required: `main-protect` requires `merge-verdict` from the controller App, strict (the head
up to date with `main`), since 2026-10-25 22:55Z (#3910 piece 5), after posted verdicts matched
their pull requests' real results under #4584 step 4. The verdict's text says nothing of being
advisory. `tests/test_ci_merge_controller.py` drives the rules against a fake API, and
`tests/rails/test_ci_merge_verdict_poster_tree.py` holds the workflow's shape.

### Reachability

`trust.require_on_main` refuses a commit that is not an ancestor of `main`. Only a full commit
id is accepted, and a shallow clone refuses, because it cannot show ancestry.

### The rows that hold it

`tests/rails/test_ci_contract.py` holds six workflow rules, each with a planted violation per form:

- No `pull_request_target` or `workflow_run` workflow checks out candidate code: a checkout of
  the pull request's or the run's head, a `refs/pull/` ref, `github.head_ref`, the pull
  request's test-merge commit (`merge_commit_sha`), the head repository, `gh pr checkout`, or a
  `git fetch` of a pull request's ref.
- No job that runs candidate code holds a write permission or a secret: a write grant,
  `write-all`, no `permissions` at all (the repository default is unknown to the file), a
  `secrets.` reference anywhere in the job, or `secrets: inherit`.
- `contract.yml`, which runs a head's code for its contract run, holds nothing worth taking:
  `contents: read` alone, no job's own permissions but `wake`'s `actions: write` (which runs no
  action and no git, uv or python), no `secrets.` reference, no environment and no cache save
  (`actions/cache` or `actions/cache/save`, setup-uv with its cache on, setup-node with a cache,
  or a local action, which may cache). A restore alone is fine.
- Only `release.yml` holds a publishing permission (`contents`, `packages`, `id-token`,
  `attestations` or `deployments` write, or `write-all`) or any deployment environment. A new
  environment has to argue its way into `release.yml`. The one other is `settings-report`, on
  `settings-report.yml`'s `report` job alone, in a workflow that runs only on its schedule or a
  dispatch: it holds the settings report's read-only credential and deploys only from `main`
  (see [The settings report](#the-settings-report)). The one environment outside release.yml
  that is not main-only is `android-signing`, on `android-apk.yml`'s `sign` job alone. It holds
  the Android release key behind the owner's approval and deploys only from `v*` tags (a release,
  or a dispatch on a tag that builds its APK as a workflow artifact). Its workflow runs only when
  it is called or dispatched and declares its own read-only permissions, since a called workflow
  with none takes its caller's. The job holds no publishing permission (release.yml attests and
  publishes what it signed). Only `release-artifacts.yml` may call the workflow, in either the
  local or the qualified `<owner>/<repo>/.github/workflows/<file>@<ref>` spelling, and only
  `release.yml` and `release-rehearsal.yml` may call `release-artifacts.yml`, which is called and
  never run any other way.
- The Android release key signs only a checked APK, and leaves nothing behind (`android-apk.yml`,
  the row `the android release key signs only a checked apk`):
  - the workflow runs only when called or dispatched, a dispatch's one input is `sign`, and no
    checkout names a ref or a repository, so a run builds its own commit;
  - the `sign` job runs only on a `v*` tag ref, and `release-artifacts.yml` asks for signing only
    on one, so a rehearsal or a dispatch on main skips it by its `if`;
  - it signs this run's `android-unsigned` alone, and from decoding the key to removing it, no
    checkout and none of the repository's code runs;
  - every secret is read in the `sign` job alone, from a step's own `env:` (never the job's, a
    `with:` or a command line);
  - the key is decoded to the runner's temp folder and removed by an always() step after every
    step that reads it;
  - apksigner takes the passwords from the environment;
  - the signed APK's certificate is compared with `ANDROID_CERT_SHA256`, and a debug certificate
    refused, before the `android-apk` artifact is uploaded, and only on that step's success;
  - the `build` job holds no secret and uploads only `android-unsigned`;
  - nothing in the workflow traces the shell.
- No workflow that runs candidate code posts `merge-verdict`, the one check the default branch's
  controller posts: no job whose id or name is `merge-verdict` (in any case, a matrix-built name
  included), and no step, action input, key or workflow-level value that names it. A job name the
  row cannot read (a matrix that is an expression, a matrix value that is one, any other
  expression) is refused, since it could be `merge-verdict`. A tier workflow's stage job is the
  exception: its matrix is its tier's plan (see "The tier workflows"), so the row reads it as
  every entry the tree's catalogue can give that tier, and each entry's key is a leg. A trusted
  workflow, or a push to `main`, may post it; that only the controller does is #3910's to hold
  once its workflow exists.
- Every concurrency group a candidate's run joins, the workflow's and each job's (once per literal
  matrix leg, a tier workflow's planned matrix read as its tier's entries), keys on its pull
  request or its head: a pull request's run on its pull request, since two pull requests from one
  branch share a head, and any other run on its commit. The row evaluates each group against the
  runs of several unrelated candidates, each event as GitHub fills it in: two pull requests, two
  forks with the same branch name, two pull requests from one branch into two bases, pushes to two
  feature branches, and the same pull requests
  under `pull_request_target`, whose `github.ref` and `github.sha` are main's for every pull
  request. It refuses a group two candidates share, in one workflow or across two, and one that
  two runs for one head do not share: a second run, or a re-run (the same run id and commit, a
  later `run_attempt`). A called workflow is held for its callers, and a `workflow_run` listener
  of a candidate workflow is held to the first rule against each candidate's run. A context the
  row does not model (`vars`, `inputs`, `needs`, an unreadable matrix) is refused, never read as
  empty. A `github` property the row leaves out (`github.workflow`, `github.actor`, ...) is the
  exception: it reads as empty, as GitHub reads a missing property, so the row does not hold a
  group keyed on one. A `workflows:` entry of a listener is read as a glob, and a listener of a
  `pull_request_target` workflow is held like one of a `pull_request` workflow. A push to a feature branch counts as the pull request whose head it is. A push to `main`
  and a scheduled run are not a candidate's, so `main`'s own grouping is not this row's. The
  candidates include two Dependabot pull requests and a fork's on a branch named as Dependabot
  names its own. The one group two candidates may share is one only Dependabot heads join, where
  every run waits its turn: no cancel-in-progress, and `queue: max` (see "The tier workflows").
- No two workflows that run on one pull request share a concurrency group, the workflow's or a
  job's, unless every run in it waits its turn there, as every Dependabot head's runs do. A pull
  request runs main's copy of a `pull_request_target` workflow and its head's copy of a
  `pull_request` one, so a workflow moved off `pull_request_target` runs from both trees on the
  pull request that moves it. On PersonalClaw/PersonalClawApps#554 each moved workflow's two copies
  shared a group and the head's runs were cancelled, so dco.yml and dependency-review.yml moved
  into `dco-pr-<number>` and `dependency-review-pr-<number>`, and a test beside the row reads
  main's tree as well as the head's: `tools.ci contract` runs the rails with main's pytest
  settings, so the settings' folder is main's.

Main's `tools/ci` now reads a pull request's catalogue (see "Main's copy reads a pull request's
catalogue" under "The catalogue"), and these rows still run in the candidate's own suite. A
candidate that edits this table changes a definition (`trust.CONTRACT_TABLE`), so `main`'s copy
of it also runs over the candidate, as its contract run (see "The merge controller's poster").

## The catalogue

`tools/ci/catalogue.toml` lists CI's validation jobs, one `[[job]]` entry each, and
`tools/ci/catalogue.py` reads it into typed jobs. `python -m tools.ci run-job` and `run` run its
jobs on a maintainer's machine (see "Local runs"), and `pr.yml` and `merge.yml` run each planned
change and merge job through `run-job` (see "The tier workflows"), so those entries' steps, cap,
runner, Python and env are the catalogue's own. `breadth.yml` still runs its own `run:` lines.
The contract table's row "every catalogue command is the workflow's" holds each breadth entry to
the `breadth.yml` jobs it maps to, in both directions, and every entry to the rest:

- Each step is one of those jobs' `run:` lines, token for token, from the same working directory
  and with the same step `env`. An entry's steps come in `breadth.yml`'s order, and none comes
  twice.
- Or each of those jobs runs the entry as `python -m tools.ci run-job <id>`, with
  `--shard ${{ matrix.shard }}/N` for an entry of N shards, and the steps run from the catalogue
  itself: #5600 moves the legs this way, one merge each. A `run:` line beside it that is one of
  the entry's steps is still the entry's. The cap, runner, Python, env and installs are held as
  before.
- Every `run:` line of a mapped job is one entry's step. The only lines left out are a closed
  list in the row, each named for what it does: the runner's identity, the installs the
  toolchain names, and breadth's evidence lines (a leg's inputs, the one leg's decision to
  carry, what it ran, its result read back) with the scratch interpreter they run on. A listed line that no mapped job runs any more fails the row too, so
  the list holds only lines that exist. Each breadth job is one entry's at most.
- An install is toolchain, never a step: `uv sync`, `npm ci`, the Playwright browser install and
  Electron's binary (`sh tools/ci/install_electron.sh`, which `npm ci` does not run) are
  refused as steps, and each install an entry's toolchain names (`uv-sync`, `npm-ci`, `chromium`,
  `electron`, `userns`) is one its `breadth.yml` jobs run; `run-job` runs each of a change or merge entry's
  installs itself (`INSTALL_ARGV`). Each entry names every install it needs, so no entry leans
  on another job's installs.
- The cap, the runner, the Python (the one `setup-uv` sets before the entry's steps), the
  environment and the shard count are its breadth jobs'. Every entry's JUnit reports are the ones
  its steps write.
- An entry whose pytest steps name a security-marked module, by its file or by a folder that
  holds one, is `security` posture. The census in `tests/security_census.py` says which modules
  are marked.
- Each entry's tiers, `security`, `live` and `reuse` are the ones the row's table gives it, so
  changing one takes an edit in both places.
- Every `breadth.yml` job is an entry's or orchestration (`freshness` and `report`). An entry with a
  `script` list (`install-smoke`) holds its job's `sh <script>` steps, one per script, in order:
  `sh <path>` is the one way the supply-chain check reads a script a step runs. Each of those
  scripts is the tree's and opens with `set -eu`, so a command that fails fails the job.
- No job outside the catalogue runs a test, in any workflow file. The row
  "no-workflow-job-outside-the-catalogue-runs-a-test" reads every job no entry is mapped to,
  with the local actions it calls, and refuses a command whose word is a test runner:
  `pytest`, `python -m pytest` (or `unittest`, `tox`, `nox`), `vitest`, `playwright`, `jest`,
  `mocha`, `tox`, `nox`, `npm test`, `npm run test*`, and `make test`, `check`, `gate`,
  `e2e*` or `test-*`. It reads the command behind `NAME=value`, `env`, `cd ... &&`, `uv run`,
  `npx` and `npm exec`. A word that only names a runner (`echo pytest`, `pip install
  pytest`) runs none. A new test goes in an entry, whose command the row above holds to its
  job.
- A tier workflow runs each test through run-job. The row
  "a-tier-workflow-runs-each-test-through-run-job" refuses a step of `pr.yml`, `merge.yml` or
  `breadth.yml` that runs a test runner itself, read as the row above reads one, outside the
  `breadth.yml` steps that still do until #5600 moves them. That list never grows: the
  Contract run judges a head with main's copy of the row, so a head can't add to it. A listed
  step that goes is refused too, unless its job now runs `python -m tools.ci run-job`, so each
  leg moves in one merge.
- Every other row that reads what a tier job runs reads a step that runs an entry through run-job
  as the entry's command, through one reader, `tests/ci_run_job.py`: one step per command step,
  its `run:` the step's argv with each placeholder as a workflow spells it, its `env` the step's
  with the command's. An entry the catalogue refuses is still read from its TOML, so a row judges
  what the leg would run. A run-job call with anything beside it (`|| true`, `; exit 0`, a
  redirect) is read as written, so the masking row names a mask on it. Each step it reads names
  its run-job step's id as `run-job-step`. So the basetemp, planned-ids, shard-share,
  worker-count, coverage-on-a-push and exit-status rows, the row holding each whole-tree check to
  a step that fails its job, the collection-parses guard, freshness, non-reusable-legs and
  `--no-cov` rows, the security corpus's own-job rail and the JUnit report rails hold a leg the
  same whether its steps are written out or run through run-job. A whole-tree check run among an
  entry's steps may sit in a continue-on-error step only when the entry its leg records carries
  that step's red. A plant that edits a leg's command edits the entry's argv and the leg's
  written-out line alike, and the row is read twice, over `breadth.yml` as written and with the
  eight legs #5600 moves through run-job (the four suite legs, rails-macos, collection-parses and
  the two security legs), with the same verdict on every plant both ways. The rows that hold the
  run-job line itself, the two above and the catalogue row, read workflows as written; their
  plants on a written-out leg read planned-ids-random-order's collection, which stays written
  out. random-order's own rows hold it in either form: its two orders written out, or its entry
  run through run-job, where a plant edits the entry or the run-job step.
- The harness's `replay` and `exemplars` profiles are local shortcuts, not catalogue
  entries: CI already runs what they gate. `python-suite` runs
  `tests/test_harness_replay.py` (every replay scenario against its baseline) and
  `tests/test_harness_replay_scenarios.py` (the two required scenarios and their fold), both
  quick; `tests/test_harness_exemplars.py` (each exemplar's smoke script, over a pinned set of
  slices) is deep, so the nightly breadth runs it; and `web-unit`'s `npm run test:web` includes
  `web/src/harness/replayFold.test.ts`.
  The row "the-harness-replay-and-exemplar-gates-run-in-the-merge-tier" holds each link: a
  gate file out of the suite's universe, a gate test renamed, a slice the pinned set does not
  name, or a change to `web-unit`'s command, the two test scripts or the vitest file set
  fails it.
- `breadth.yml` names each suite leg and its shard count as literals (`--leg ubuntu --shard
  ${{ matrix.shard }}/4`), as the catalogue's suite entries do. Its steps that must not install the
  project first
  run the uv-managed interpreter of the job's Python, `"$(uv python find "$PY")"`, which the
  catalogue writes `{python}`; `run-job` fills it from `uv python find <python>`. The
  randomized-order leg's seeds are spelled `${{ github.run_number }}1` and `...2`, which the
  catalogue writes `{run_number}1` and `{run_number}2`.

The map from entry to job lives in that row.

### The setup action

The stage jobs of `pr.yml` and `merge.yml` set up their toolchain with one
composite action, `.github/actions/setup`. It runs setup-uv with the one uv release and the exact
Python the job names (`python-version`), and setup-node from `.nvmrc` when the job asks for it
(`node: "true"`, with `node-cache`, `npm` by default). setup-uv keeps uv's cache, pruned, and the
managed Python `uv sync` installs beside it (`cache-python`): uncached, 2 to 4 of a merge run's 23
fetches took 20 to 215 s inside the job's budget. The uv-cache rail lets a step cache the
interpreter only with `enable-cache: true`, and never on the release path (a `release*`
workflow, one a release tag's push starts, or one either calls), which uses no such step. The
release path restores no uv cache at all: each of its setup-uv steps sets `enable-cache: false`.
`programs` names the programs of a catalogue job's toolchain that `run-job` finds on PATH and
does not install
(`tools/ci/plan.py`'s `SETUP_PROGRAMS`: `tmux`, `shellcheck`, `dash`, `ffmpeg`, `docker`), space-separated,
as the plan's matrix gives them: every name is checked before anything installs, and any other
name fails the step with nothing installed (none is read as a pattern); each one PATH lacks is
then installed from the runner's package manager (`apt-get` on Linux, after one `apt-get update`
and with `--no-install-recommends` and each fetch retried 3 times; `brew` on macOS; nothing
elsewhere). An install that still fails fails the step under an `infrastructure` title before any
test runs, so a flaky mirror never reads as a test red. `docker` is never installed: it is the
runner image's and only checked for, so a runner without it fails the step. Empty, the default,
installs none. `docker` is in the vocabulary
before any job names it because the plan of a pull request is made by `main`'s `tools/ci`
(`pr.yml`'s plan step): a toolchain word a job uses must be on `main` before the change that
uses it, or the planner refuses that change's catalogue. `ffmpeg` (which brings `ffprobe`) is in the
vocabulary before the suite names it for the same reason: the tests that build and read a video
skip without it (#3918).

On Linux, `ffmpeg` comes from one pinned static build, not the archive. When `programs` names
it, three steps before the programs step put that build's `ffmpeg` and `ffprobe` on PATH, so the
programs step passes ffmpeg over:
- **The build.** FFmpeg-Builds' month-end release (formerly BtbN/FFmpeg-Builds), GPL variant,
  for the encoders Ubuntu's ffmpeg has (libx264, libopus). ffmpeg.org's download page links these
  builds, and month-end tags are kept for years. `tools/ci/pinned-downloads.toml` records it:
  URL, SHA-256, version, provenance, licence, and how to move it. It is fetched for CI alone,
  never re-hosted or shipped.
- **The check.** The bytes are held to the pinned SHA-256 before anything unpacks, a copy
  restored from `actions/cache` included. Other bytes are a red under an `infrastructure` title,
  never a fallback: they are not an outage. Only `bin/ffmpeg` and `bin/ffprobe` unpack, named by
  the archive's own listing, and each must call itself the pinned version.
- **The fallback.** A fetch that fails (the host down, the asset gone) falls back to the programs
  step, which installs ffmpeg from the mirror as before. A warning and the job summary say the
  shard is on the mirror, so an upstream outage is never worse than before the pin.
- **The cache.** Only a push to `main` saves it, only when it was not restored, and only a copy
  this step held to the pin. A pull request's run and a queue commit's only read it.

The archive outage of 2026-11-19 reddened every suite shard at this step for over an hour, which
is why. Each job keeps the rest itself:

- the checkout, before the action, because a local action loads only from a checkout;
- the Runner identity step, first, so a failed checkout still logs the image. The runner
  identity row reads it from the job's own steps and fails one inside a local action;
- its installs (`uv sync`, `npm ci`), which `run-job` runs from the toolchain each entry names;
- its reports' upload, after `run-job`: a composite action has no post step.

The toolchain rows (Python, uv, the uv Python preference, Node, npm, the runner identity), the
catalogue row and the uv-cache rail read a job's steps with each local action it calls read in
place (`tests/rails/local_actions.py`), as the runner reads them for that call: the call's
inputs fill the action's `${{ inputs.* }}`, its `env:` sits beneath each step's own, and a step
whose `if:` compares an input to a literal, bare or as the whole of one `${{ }}`, is read only
when that call runs it, the comparison ignoring case as GitHub's does. Text outside the
`${{ }}`, such as a block scalar's newline, makes the condition a string GitHub fills in, which
is always true, so that step is held. So is a step behind any other condition the reader cannot
evaluate, and one whose input is itself an expression or a YAML boolean (the rails parse YAML
1.1, which reads `yes` and `on` as `true`, where GitHub hands on the word): a step it cannot
rule out is still held. A local action read from `action.yaml`, or called from inside another,
is read the same way, with the outer call's inputs and `env:`, and a call of one the reader
cannot read fails the row. A setup step inside the action counts at the index of the call. Each
of those rows has a plant inside the action.

A change under `.github/actions/` runs the planned jobs, the browser run's (`e2e-shard`,
`e2e-pinned`, their merge `e2e` and the UI quality check `ui-quality`), `desktop-smoke` and
`apps-contract`, as a change to a workflow does: each sets up its toolchain through the action, so
it defines them too.
The planner plans the whole tier for it (`tools/ci/areas.toml`). The rails check that every
local action `apps-contract` calls, and each one that action calls, plans that job, and that
every one a tier workflow's job calls plans the whole tier.

`python -m tools.ci list` prints every job. `python -m tools.ci explain <tier>` says what a tier
proves and what it does not, and lists each of its jobs' commands. Both read only the catalogue
and import only the standard library, as everything `python -m tools.ci` imports must.

### Fields

Every entry declares:

- `id`;
- `tiers`, from `change`, `entry`, `merge`, `breadth`, `weekly` and `release`;
- `inputs`, as git pathspecs;
- `external_inputs`: what the job reads that the tree does not pin, such as the apps checkout,
  the advisory feed, the package index or the shard history;
- `toolchain` and `cache`;
- `security`: `security` when its result is security evidence, else `ordinary`. A `security`
  job is never selected out; the job's result is never rerun or reused, and a security-marked
  test is never rerun; an ordinary failed test inside it gets one diagnostic rerun (see "The
  diagnostic rerun" under "The quarantine"). On a pull request's run the verdict's flake rule
  reads that same attempt's own rerun and may pass ordinary flakes only: a security-marked
  failure is never rerun, so it stays red, and the job is passed only when every security-marked
  test in it passed on attempt 1. No result is reused across heads;
- `timeout_min`, 2 or more, since a local run stops a job a minute before its cap.

An entry may also set `platform`, `python`, `live`, `reuse`, `env`, `workers`, `workers_env`,
`mem_gb`, `junit`, `shards`, `needs_node`, `needs_browser`, `after` (the jobs whose output it
uses), `install_exemptions`, each exemption with its reason, `retiring`, the issue that
retires the job, as `"#<number>"` (see "Main's copy reads a pull request's catalogue"),
`nightly`, the breadth job that runs a live job's steps every night (see "Planning a run"), and
`lint_feedback`: a failed step's output is the pull request's lint remediation, which
`pr-feedback.yml` posts. One job sets it, of the change tier. `prepush = false` leaves a
change-tier job out of `run change --pre-push`, the pre-push hook's run, for a test suite CI
gates; every other change-tier job runs in it. `rerun` is how run-job's diagnostic rerun reruns
a failed test: `alone`, the default, or `replay-order`, for a job whose pytest steps run seeded
orders (see "The one-order flake"); `replay-order` on an entry with no step that runs
`--random-order-seed` is refused. A key the reader does not know is refused, so a
misspelt field fails rather than being ignored.

Every pytest step writes a JUnit report (`--junitxml`) unless it only collects (`--collect-only`),
and `junit` lists what the steps write. Every step that installs or fetches packages the lock does
not hold is named in `install_exemptions`, word for word, with the reason it may: `uv pip install`,
`uv tool install`, `uv add`, `pip install` however its interpreter is spelled (also behind
`uv run` and its options, read with their values), `uv run --with`, `--with-editable` and
`--with-requirements`, `uvx` and `uv tool run`, and `npm install`. An `npx` step runs a bin that
the nearest `package-lock.json` above its workdir installs, so it fetches nothing; `npx
--package` is refused. An exemption that names no install of the entry's steps fails too, so the
list cannot outlive what it excused. The locked installs are the toolchain's (`uv-sync`,
`npm-ci`), which the reader refuses as steps. The
contract table's row "every-pytest-step-writes-junit-and-every-install-off-the-lock-is-named"
holds both, with a plant for each install form.

`workers` is the job's worker count, a whole number or `auto`. Every pytest step's `-n` must equal
it, and a step that passes `-n` needs it. `workers_env` names the variable through which another
tool reads it: `web-unit`'s `VITEST_MAX_WORKERS`, which `run-job` sets to the runner's core count.
A job that sets `workers` passes it through a pytest `-n` or a `workers_env`. `workers_env` may
not name a variable the runner owns.

A job has either a `command` or a `script` with its `container`, never both. A `script` is one
repository path or a list of them, each run in turn in the container as `sh <path>`; a path is
inside the repository, in its one normal form (no `./`, no empty or `.` part) and without
whitespace, and named once. A command is a list of steps. Each step is an argv run from the
repository root, or from `workdir` under it, with its own `env` set on top of the job's: the
workflow step's own `env:`, such as a flag that turns a skip into a failure. A value only the runner
knows is written as a placeholder: `{runner_temp}`, `{shard}`, `{base}` (the commit a diff is taken
against), `{python}` (the uv-managed interpreter of the entry's `python`) or `{run_number}` (the
run's number, which every attempt of the run keeps; another value every run, so a job whose steps
name it is never reused, by TTL or by tree). An argument or an `env`
value containing `$`, or a placeholder the catalogue does not have, is refused, so no step reads the
environment around the catalogue. An `env` name is a variable name (`[A-Z_][A-Z0-9_]*`), and not one
the runner owns (`tools.ci.run.runner_owns`: `PATH`, `HOME`, `TMPDIR`, the locale, git's variables
and `PERSONALCLAW_HOME`), so no entry the loader reads is refused when it runs. A `workdir` holds no
`$` and no placeholder. A sharded job's steps name `{shard}`; an unsharded job's do not.

`needs_node` and `needs_browser` agree with the toolchain: `needs_node` exactly when it installs
`node`, `needs_browser` exactly when it installs `chromium`. A pathspec's magic is read as git
reads it, in the long form (`:(exclude)`) or the short one (`:!`, `:^`, `:/`), and a pathspec
that leaves the repository is refused in either form.

### Reuse

`reuse` says when a job's result may stand for a later run with the same inputs:

- `never`, the default when `reuse` is absent;
- `tree`: any run of the same tree and external inputs;
- `ttl:<hours>`: within that many hours, the hours a positive whole number.

A `security` job or a `live` job is never reused, by TTL or by tree: its evidence is about the
run, not the tree. Each external input has a kind (`catalogue.EXTERNAL_INPUT_KINDS`), and the
reader holds a job's reuse to it:

- `revision` (`apps-partner`): its commit is part of the result's identity, so tree reuse is
  allowed.
- `plan-only` (`shard-history`): it decides which shard runs a file, never what is tested, so
  tree reuse is allowed.
- `unpinned` (`package-index`, `browser-download`): what it fetches can change while the tree
  does not, so a job that reads one is never reused by tree. A TTL is allowed.
- `live` (`advisory-feed`): it changes with the time of the run and not with the tree, so the
  reader refuses a job that reads it without `live = true`. `catalogue.parse_reuse` is the one parser of these values; any other reader
imports it.

A local run's reuse of a recorded pass is under [Verdict reuse](#verdict-reuse).

### The tiers

- **merge:** what a pull request into `main` must pass. Both suite jobs run the quick tier
  (`pytest -m quick`, the tiers of `tools/ci/tier.py`). The deep security-marked modules run in
  `security-deep` on Linux, in two shards that each run their part of one pick: those no import
  closure reaches on every run, the rest when the change reaches them. Each `python-suite-macos` shard then runs its part of the same pick on macOS, since
  some branch there (the keychain, the credential store, the sandbox). The whole deep tier runs in the nightly breadth, whose legs select no tier. Its security
  evidence is the suite's own run of the quick security-marked modules, `python-suite` and
  `python-suite-macos`, and `security`, the one run of the security corpus (`tests/security` and
  the supply-chain scanner's tests), which no suite shard collects. The catalogue is refused if
  this tier lacks the `rails` job,
  lacks any of the three, holds one as anything but `security`, or runs one off its own
  platform: `python-suite` and `security` run on an `ubuntu-` runner and `python-suite-macos` on
  a `macos-` one. So no other security job stands in for one of them, and no platform's run is
  lost. The merge verdict reads a planned job that is missing, skipped or cancelled as red, so
  a merge verdict on a run without `security` is red. `[tier.merge] jobs` lists the tier's
  jobs, checked both ways: every job whose tiers claim `merge` is in the list, and the list
  names only such jobs, so dropping a job from the merge tier takes two edits. A catalogue
  without the list is refused. `[tier.merge] every_push` lists the merge-tier jobs a push to
  `main` runs whatever its tree check answers; when given, it names only merge-tier jobs, none
  twice, and every one of `catalogue.EVERY_PUSH_JOBS` (the security corpus, `security-deep`
  and `apps-contract`) the tier runs. A catalogue that names none plans the whole tier for a tested
  push.
- **entry:** what a pull request's run must pass to enter the merge queue, once the queue
  gates `main`. The merge tier stays the whole gate: the queue's run plans it, judged by main's
  plan. `[tier.entry] jobs` lists the tier's jobs, checked both ways as the merge list is.
  Every one is a merge-tier job too, and the list must hold `rails`, `rails-checks`, `security`
  and `security-deep` (`catalogue.ENTRY_NEEDS_JOBS`), so a pull request enters the queue with
  every rail held, each in one leg, and the security corpus and its deep tests run. The table is optional: a catalogue
  without it runs no job in the tier. Today it is the merge tier less `python-suite-macos`, which
  the queue's run of the merge tier and breadth's nightly `suite-macos` still run
  (`tests/rails/test_ci_plan_tree.py`'s `LEFT_TO_THE_QUEUE` names each job the tier leaves to
  the queue, and that rail also holds breadth's two full suites to their nights). Until the queue
  gates `main`, no run plans it: `merge.yml` asks `plan-tier`, below.
- **change:** the fast jobs, run before a commit.
- **breadth:** the checks run on `main` that are too slow or too wide for every pull request,
  among them the security corpus again, on Linux and on macOS.
- **weekly** and **release:** reserved for the long checks and for what a release is cut from.
  No job is in them yet.

`explain` prints, for each tier, what it proves and what it does not.

### Main's copy reads a pull request's catalogue

A pull request's catalogue is read by main's `tools/ci`, with main's catalogue as the loader's
reference (`catalogue.load` with `reference`, its rules in `catalogue.against`). Against main's,
a pull request's catalogue is refused when it:

- drops a `security` or `live` job main has, by removing its entry or renaming it, unless main's
  copy marks that entry `retiring = "#<issue>"`;
- turns one of those jobs `ordinary`, or no longer `live`;
- takes one out of a tier main runs it in (adding a tier is fine), except the `entry` tier;
- runs no security job in the `breadth` tier while main runs one there, whatever main marks.

So a security or live job leaves in two merges. The first marks it `retiring`, naming the issue
that retires it; the job stays in the catalogue and still runs. Once that is on `main`, a second
pull request drops the entry, and only that: main's mark allows the drop, never a change of
posture or tiers to a job that stays. A mark the pull request adds in the change that drops the
entry is its own, not main's, so it allows nothing. An ordinary job leaves in one merge, and a
new job needs nothing from main.

A security or live job may leave the `entry` tier in one merge: the merge tier, which the
queue's run plans, still holds it, so the evidence a merge is judged by never shrinks. The
exemption names that tier alone, and never covers `security`, which with `rails` and
`rails-checks` the entry tier always holds.

**In `merge.yml`,** the `changes` job's `catalogue-check` step runs `python -m tools.ci
catalogue-check --catalogue <the checkout's> --against <main's>` from the folder the plan step
archived main's `tools/ci` into, so main's loader and rules read the pull request's catalogue,
never its own. It exits 0 with no objection, 1 on a refusal or a catalogue either side cannot
read, and 2 on a usage error; each line it prints starts `catalogue-check:`, so none reads as a
workflow command (a line break in a problem, which can quote the pull request's text, is printed
escaped). A refusal fails the job, and the merge decision requires that job of the run
it counts, beside the plan (see "The merge controller's decision"), so a refusal reds the merge
verdict too. The step fails closed: when main's copy, or main's catalogue in it, is missing, the
job is red, and any exit but 0 is red. A run of `main` checks nothing, since its catalogue is
main's own; every other run, a dispatch off `main` included, is checked. The planner reads the
catalogue against the same reference, so a catalogue main refuses plans nothing, and the verdict
reads an empty plan, red, beside the red check.

`tests/test_ci_catalogue_check.py` plants each refusal and each allowance.
`tests/rails/test_ci_tier_workflow_steps_tree.py` runs the step as written, over this checkout's
`tools/ci` as main's, beside a checkout whose own copy of the rules accepts everything, and runs
the real planner over a catalogue main refuses. `tests/test_ci_merge_decision.py` holds the decision red on a refused, skipped,
cancelled or missing check.

The contract table's rows still run in the candidate's own suite (see "The rows that hold it"
under "Trust boundary"). Running them from main's copy is #3915's.

### Adding a job

1. Add a `[[job]]` entry with every required field. A change or merge job is its entry: the tier
   workflows run it through `run-job`. A breadth job's commands are copied from its
   `breadth.yml` job's `run:` lines.
2. Add its id, its `breadth.yml` jobs (none for a change or merge job), its tiers and its posture
   to the table in the row "every catalogue command is the workflow's". Any `run:` line of its
   `breadth.yml` steps that validates nothing goes in that row's list of such lines, under what
   it does.
3. Run that row and `python -m tools.ci explain <tier>`.

A workflow command changed without its entry, or an entry changed without its workflow, fails
the row.

### Planning a run

`tools/ci/plan.py` (`python -m tools.ci plan <tier>`, changed paths on stdin or `--paths`, `-z`
for NUL-separated) turns a diff into the jobs to run and prints them as JSON: `tier`, `full`,
`jobs`, `reasons` (why each job is in), `full_reasons` and `rails_floor`. The area map is
generated from the catalogue's declared inputs; `tools/ci/areas.toml` holds only the explicit
overrides (`--areas`, beside the catalogue by default):

- **A declared input schedules its job.** A changed path a job's `inputs` reach schedules that
  job. So does a path one of its steps runs: a script or folder a step names, and a sibling
  script that script imports.
- **Only an input names a path.** A path is known when an input other than the whole tree
  names it: an include selects it, or an exclude leaves it out by name. A step or an override
  schedules a job but makes no path known.
- **An `[[override]]` only adds.** Each names its `paths`, the catalogue `jobs` it adds (or
  `whole_tier = true`) and a `reason`. The loader refuses an override with no reason or one
  naming a job the catalogue lacks. Since it makes no path known, an override never takes a
  job out of a plan: a path no input names still plans the whole tier, the override's jobs and
  reason in it. The overrides today are the workflows (`.github/workflows/`), the local actions
  their jobs call (`.github/actions/`), `tools/ci/`, the locks and manifests and the image
  smoke's own inputs (all whole-tier), the installer (`static`) and the SDK snapshot script
  (`apps-contract`).
- **Always planned:** the `rails` job (all three legs) and `rails-checks`, whose `rails check`
  holds every rail to exactly one leg, every `security` job, every `live` job but one marked
  `nightly`, and each job an `after` of a planned one names. A live job's `nightly` names the
  breadth job that runs its steps every night, whatever changed, so the plan selects the job by
  its inputs like any other. The loader refuses the mark on a job that is not live or is
  security posture, and one naming a job that is not live, not of the breadth tier, or runs other
  steps. Read against `main`'s catalogue, a mark `main`'s copy of the job does not carry counts
  for nothing (`catalogue.trusted_marks`), so the pull request that adds one still plans the job,
  as a `retiring` mark allows nothing until `main` carries it. `rails-checks` also runs the gate
  aggregate and the npm advisory floors; the asset licences are `static`'s, whose inputs are the
  whole tree, so the pre-push hook checks them too. The loader refuses a merge tier whose rails
  run in legs without `rails-checks`, as it refuses one without `rails`.
- **Fail-safe: the whole tier.** An empty diff, a path no input but the whole tree names, a
  path that is not a plain path inside the repository (empty, absolute, `..`, not in its
  normal form, a newline, a carriage return or a NUL in it, not a string), a list that cannot
  be read, `--full`, and any error inside the planner. A pathspec that matches every path
  (`:(glob)**`, `:/`, `*`) still schedules its job but names no path, so a path only such
  inputs reach runs the whole tier: a forgotten path runs everything, never nothing.
- **Pathspecs are read as git reads them.** The loader takes a pathspec only in git's normal
  form (no `.` or empty part, since git reads `.` as the tree but `:(top).` as nothing) and
  refuses a wildcard the planner would read otherwise than git: a backslash, a `[` it never
  closes, a `/` or a `[:name:]` in a class, `literal` with `glob`, and an exclude of every path
  (`:!`, `:(exclude)*`, `:(exclude,glob)**`: a path of wildcards alone), which git 2.54 reads
  beside an include as every path and git 2.55 as none, so an exclude names the paths it skips.
  A test holds the matcher to `git ls-files` over the forms it accepts.
- **The rails floor** is the median, over a folder of telemetry history (`--history`), of each
  `merge.yml` push run's rails minutes: the slowest of its three legs, `rails (1/3)` to
  `rails (3/3)` (named by matrix key). A run with a leg that did not pass, a leg missing or a leg
  named twice measures nothing, and so does a head it cannot measure from (no job list, minutes that are not a finite
  positive number); with none it reads
  `{"minutes": null, "runs": 0}`, never a guessed number. On CI it is read with `--repo
  <owner/name>` from `main`'s history instead: the newest three completed `merge.yml` runs on
  `main` whose history the collector itself uploaded, a cancelled run skipped and a red one
  counted when its rails jobs passed, and only a history line naming that run. Each `gh` call
  gets what is left of 60 seconds, so the read ends within them; any failure, running out of
  time included, gives what was read and a warning on stderr. The floor is a report, never a
  gate: nothing it reads changes the plan's jobs.
- **`--trusted-areas <file>`** adds the overrides of a trusted areas file (main's), read
  against the catalogue beside it, to the tree's own: the overrides in force are the union of
  the two. Their reasons say they are main's. A job one of main's adds that the tree's
  catalogue does not have makes that override's paths whole-tier instead.
- **`--outputs`** prints the two GitHub output lines on stdout, `full=true|false` and
  `jobs=<JSON list>`, and the plan as JSON on stderr, with anything the floor read printed.
- **`--matrix`** prints the plan as a job matrix instead: one entry per planned job and shard,
  in plan order, each with its `id`, `key`, `shard` (`i/N`, or empty for a job that takes no
  `--shard`, so a workflow passes `--shard` only when it is set), `runs-on`, `timeout`,
  `python`, `node`, `browser`, `container` (a script job's, or empty), `after` and `stage`, all
  taken from the catalogue. Each also carries what a workflow's test stage needs: `slug`, the
  key as the record artifact's name spells it (`verdict.record_slug`, since a workflow cannot
  work it out from the key), `history` (the checkout needs the whole history: a step names
  `{base}`, which `run-job` reads as the merge-base with `origin/main`), `programs` (the toolchain's `SETUP_PROGRAMS`, which the setup action installs)
  and `external` (the job's external inputs: the shard plan, a partner checkout). `after`
  names the planned jobs whose output the entry's job uses (the catalogue's `after`), and
  `stage` is 1 for an entry that waits for none, else one more
  than the latest stage it waits for: a `strategy.matrix` starts every entry at once, so a
  workflow runs one matrix per stage, each after the one before (in the merge tier `web-build`
  is stage 1, `package` and the e2e legs 2, and `e2e`, which merges the legs, 3). An entry's
  `key` is the key `run-job` writes in that shard's record (`python-suite (2/4)`), and `keys`
  lists them all: the plan a results stage judges the uploaded records against. With
  `--outputs` it adds `matrix=` (holding `include` alone, since any other key of a
  `strategy.matrix` would become a dimension), `keys=`, and one `matrix-<job>=` line for each
  workflow job that runs part of it, each holding `include` alone (`plan.stage_jobs`): `build`,
  the stage-1 entries a later entry waits for; `test`, every other stage-1 entry, which starts
  beside `build`; and `test-<k>` for stage `k` from 2, after the stage before it (`test-2` after
  `build`). So a long stage-1 entry no other entry needs, a suite shard, never holds back the
  stages that wait on the build. A planned job the catalogue does not hold, or an `after` that
  makes a cycle, exits 2. `pr.yml` and `merge.yml` call it (see "The tier workflows").
- **Exit codes:** 0 with a plan; 2, printing nothing, when the tier has no job in the catalogue
  (`weekly` and `release` have none yet), or the catalogue or its overrides, or the
  `--trusted-areas` file or the catalogue beside it, cannot be read, so a caller plans
  everything.

**Which tier a run plans** is `python -m tools.ci plan-tier --event <event> --queue-var
<MERGE_QUEUE_LIVE> --repo <owner/name>` (`plan.tier_for`). It prints `entry` for a pull
request's run once the merge queue gates `main`, and `merge` otherwise. Gated means both hold:
the repository's `MERGE_QUEUE_LIVE` is `true`, and `main`'s rules hold a `merge_queue` rule. The
rules are read with `GH_TOKEN` by the merge controller's `queue_live`, and only when the first
check holds. A rule it cannot read counts as no queue. Either check alone prints `merge`: the
variable without the rule would plan the entry tier for a pull request that still merges
straight to `main`. The merge queue's own runs, pushes and every other event print `merge`.
`merge.yml`'s plan step asks main's copy (the judge folder) before it plans, with
`MERGE_QUEUE_LIVE` passed in its env, and an answer that is neither tier plans nothing, so the
run is red. `pr.yml` shares the step and plans the change tier without asking.

`run --changed` plans the same way, from `git diff --name-only --no-renames -z` against the
base, so a move names both the path it left and the path it reached.

`desktop-smoke`, `apps-contract`, `python-suite`, `image`, `client`, `documents`, `package`, `audit`,
`web-unit`, `desktop-unit`, `mobile-unit` and `web-build` name their inputs; every other job declares the whole tree today, the
browser run's less what cannot reach it. `client`'s are its folder and uv's settings at the root
(`pyproject.toml`, `.python-version`). `documents`' are the documents package and each `__init__.py` above it, its own `tests/documents/`, the lock its `uv run --locked --only-group=documents` installs from, and uv's settings. `package`'s are what setuptools reads (its config, `src/`,
the README, the licence) with the web workspace and the root's npm manifests `web/dist` is built
from, and what `verify_wheel.py` names, followed into each script it names. `audit`'s are what it
audits: `uv.lock` and `pyproject.toml`, every npm manifest and lock, and its own code and waivers.
`web-unit`'s, `desktop-unit`'s, `mobile-unit`'s and `web-build`'s are the workspaces their
`npm run` steps run in, every workspace's manifest (npm reads each on every run), and what that
code names outside them: `src/`, which the web parity tests read, the design docs, brand files and
guides the tests hold the app to, and the scripts they run. The web, desktop and mobile tests are
three jobs, each on its own workspace's reads: a desktop change plans no web suite, a backend
change no desktop or mobile tests, and only a mobile change (or the npm manifests, or the release
stamp) plans the mobile tests. `desktop-unit` still reads `web/src/` (several of its tests read the web app's own sources) and
`tools/ci/` (its Electron install test). `mobile-unit` reads `scripts/stamp_android.py`: its dev
build test holds the stamp's names to the copy hook's. One run of each job's steps under a file-read recorder found no read of a tracked
path outside those lists but `mobile/package.json`, now listed, and `web-build`'s licence check,
whose whole-tree half is `static`'s on every change. `tests/rails/test_ci_job_inputs_tree.py` holds
each of the seven to a census of its reads, with a planted read per form the census follows and a
dropped entry per list. A docs page none of them reads plans none of them.

Three workflows of their own, no catalogue job, start by a `paths:` filter instead of the plan:
`nix.yml`, `action-pins.yml` and `release-image-tooling.yml`. Each is a gate of the merge
verdict (`tools/ci/workflows.py`'s `GATES`), and the contract fails a workflow a pull request
starts that no list names. The gateway image's build is the catalogue's `image` entry, whose
inputs `tests/rails/test_ci_image_tree.py` holds.
`tests/rails/test_workflow_path_filters_tree.py` holds each filter to a census of what its jobs
read: the workflow's file, each local action a step uses, each path a `run:` step names (each
Python script followed into what it names), and for a step that runs `nix`, the flake, its lock
and every path a `.nix` file names relative to itself. Every trigger's list is the same, a new
filtered workflow fails until the rail holds it, and a step that builds the project (`uv build`)
names its reason, since no filter names the whole project. `desktop-smoke`'s are `desktop/` and
`web/`, the shell and the dashboard it loads (#3942): it packs the shell with electron-builder's
Linux dir build on a stub backend that runs the checkout's gateway, holds the packed `app.asar`
to `build.files`, starts the app under Xvfb and watches it, over a DevTools pipe rather than a
port, load the gateway's origin and draw the chat. It then hands the running app
`personalclaw://` links by a second launch, as another app does (#3827): `personalclaw://settings`
opens `#/settings`, a link to no route moves nothing, and a new thread's `?prompt=` link shows its
draft in the composer and sends nothing, which it reads off every request body, non-GET address
and WebSocket frame the page sends. Reloading the address the link left, and the same link
again, bring back the same draft and still send nothing. A code cockpit's link,
`personalclaw://code/<id>?pane=changes&diff=<file>&task=<task>`, opens the cockpit of a paused
code loop the stub backend seeds before its gateway starts (in the smoke's own home: the seed
refuses the default one) where it points: the address keeps the link's pane, file and task, and
the center draws the diff of that file, which the stub writes new in the loop's workspace. Nothing
that leaves the page carries the loop's id or the task's.
`personalclaw://threads/new?mode=plan` opens a new thread in Plan and writes nothing. Each of
those two addresses, copied, brings back the same review or task mode in the same window (a
reload) and in a new one (a new document at the address in the same signed-in session, by way of
`about:blank`, its session storage cleared and its script state gone), and sends
the gateway nothing but reads. Seven planted copies must each fail for their own reason: the
asar without a module `main.js` requires, a preload that throws, a shell that drops every link,
one whose link delivery presses Enter on the draft, one whose link delivery resumes the cockpit's
loop, a preload that sends a write from each page a reopened address loads, and a shell whose link
delivery drops a cockpit link's diff and task. A backend change
is e2e's to catch: the smoke proves the shell starts, draws and follows a link, not the gateway.
It is a fast smoke from the source tree, never a packaged-release test. The browser run's inputs
are the whole tree less the paths
that cannot reach it, each exclusion carrying its reason in the catalogue, and its three jobs
name the same ones. `apps-contract`'s are the triggers of the SDK classifier CI ran it by before
the plan, less the classifier's own file and the workflow file that ran it, since the workflows
plan the whole tier. `python-suite`'s are every top-level entry but
`flake.nix` and `flake.lock`. The suite reads every tracked path: its publication-hygiene tests
list the tracked tree and open each file in it, and suite modules name `docs/`, `web/`,
`deploy/` and the root files besides. `tests/rails/test_ci_python_suite_inputs_tree.py` holds
the list to that census (the hygiene check's own `tracked_files`, and every repository path a
suite module names), so a tracked path the list does not name fails the rail however a test
reads it. The flake is left out by choice, and the rail holds the choice in one row: the suite
reads it too, but it is what the Nix workflow builds and checks, a workflow of its own and no
catalogue job, so a change to it alone is named by no input and plans the whole tier.

The list does not decide whether `python-suite` runs: it is a security job, so every plan holds
it, as every plan holds `python-suite-macos`, `browse-live`, `namespace-sandbox` and
`security-deep`. It decides which paths are known.
Because it names `src/`, a `src/` diff is known: the plan is not the whole tier, and
`apps-contract` runs only when the diff reaches one of its inputs. So two kinds of rule now
decide plans alone, and `tests/rails/test_ci_plan_tree.py` holds each across the tree:
`apps-contract`'s inputs, held to the classifier's triggers and planned on every tracked path the
classifier ran the job on, and the whole-tier overrides of folders (`.github/workflows/`,
`.github/actions/`, `tools/ci/`, `deploy/docker/`), each planning the whole tier for every tracked
file under it. A docs-only plan without the suite needs a security-posture decision, not a
narrower list, and an entry leaves the list only when no suite test reads it, which waits on the
publication-hygiene tests' real-tree runs moving to `tests/rails`. Narrowing another job is a
change of its own: its inputs, the reason, and a planted path in `tests/rails/test_ci_plan_tree.py`,
which also plants a path per override and finds the override's reason in its plan.

**In the tier workflows,** the `changes` job plans the workflow's tier (for `merge.yml`, the tier
`plan-tier` names: the entry tier for a pull request's run once the queue gates `main`) over
what the commit changed against `main`'s tip, passed NUL-separated so a name with a newline in it stays one name
(see "The tier workflows"). The planner that runs is `main`'s, never the checkout's: the step
fetches `main`'s tip, archives its `tools/ci` into a folder of its own and runs it there over the
checkout's catalogue and overrides, so a pull request's catalogue is its input and never its
judge. Main's areas file, which that archive carries, is passed as `--trusted-areas`: its
overrides are added to the checkout's, read against main's own catalogue, so the overrides in
force are the union of main's and the pull request's. A pull request that drops or narrows the
workflows', `tools/ci`'s or `deploy/docker`'s override still runs the whole tier for them, one
that drops a job-adding override still runs that job, and one that removes the job itself runs
the whole tier for that override's paths. A listing of the changed paths that cannot be read,
or an enumeration that fails, is the empty list, which plans the whole tier. Main's catalogue is
also the reference the checkout's is read against, so a catalogue main refuses plans nothing
(see "Main's copy reads a pull request's catalogue"). The step publishes only the keys and the
stage jobs' matrices, read back first; an answer that is not a plan publishes nothing and fails
the job, so the verdict is red. `tests/rails/test_ci_tier_workflow_steps_tree.py` runs the step
as written, against planted answers and the real planner. `browse-live` is in every plan: a
security job is never planned out, and its evidence is never reused, so a push to `main` whose
tree a pull-request run tested runs it too (`[tier.merge] every_push`).

To add a rule, prefer a declared input of the job it affects; use an override only for a path
that is no job's input but changes a job's result, and give it a reason that says how.

## The verdict

`tools/ci/verdict.py` is the one function that turns a plan's job results into green or red. It
is green only when the plan is not empty, every planned job has a result, every result for it on
every attempt is `success`, and every result names the candidate's head and partner revisions.
A per-job record names only the partners its own job read (`apps-contract`'s and `browse-live`'s
name the apps checkout, every other job's names none), so the verdict is given each planned key's partners
(`--key-partners`, which the plan reads from the job's catalogue entry: its `revision` inputs),
and a record must name exactly its key's, each one the candidate names, at the candidate's
revision. Given none, a record is held to the candidate's partners exactly. A `needs` result
carries the run's whole identity, which must name exactly the candidate's partners. Each of these
reads red, with a reason naming the job:

- a planned job with no result, or one that was cancelled, skipped or failed;
- a result word GitHub does not use;
- a result with no head, or for an older head, or for an older head of a partner repository, or
  for a partner the candidate does not name;
- a record that names no partner its job reads, or names one its job does not read;
- a red on an earlier attempt, even when a rerun went green;
- an empty plan;
- a job outside the plan that failed, was cancelled or gave a result word GitHub does not use,
  on any attempt. One outside the plan that was skipped or passed changes nothing.

It reads GitHub's `toJSON(needs)` and refuses any other shape: each job is named once, holding
exactly `result` and `outputs`. JSON keeps only the last of a repeated key, so a job's failure
followed by its success would otherwise read green. `needs` holds each job's latest attempt
only, so the command cannot see a red on an earlier attempt; the controller will read attempts
from the API. The head it stamps on a pull request's results is the pull request's head, never
`github.sha`, which is the test-merge commit.

`python -m tools.ci verdict`, or `python3 -I tools/ci/verdict.py` from a trusted job's checkout of
the default branch, exits 0 green, 1 red and 2 on input it cannot read. Any usage error is input
it cannot read: there is no `-h`, because a help page would exit 0 having judged nothing, and an
option given twice is refused rather than the last one winning. It appends its reasons, or why
it could not read its input, to the step summary.

`--records <folder>` adds the per-job records one run's test stage uploaded, one artifact per
folder as `download-artifact` lays them out, read with `from_job_records`, and `--run-id <id>`
(`github.run_id`) names that run: each is refused without the other. Each test-stage entry
uploads its record as `ci-record-<key slug>-<run id>-<attempt>` (`verdict.record_artifact`), so
a rerun never overwrites the first attempt's records, and each record must sit alone in the
folder that name gives its own key and attempt in this run: another run's artifact, a renamed
one, a second upload of a record, or two records in one folder is refused. With `--records` a
planned key is met only by its record, so one with no record reads `missing`, and a matrix
entry that never started is red even when `needs` shows the matrix job as green; a `needs` job
named as a planned key is refused, since it would stand in for that record. A record of another
head reads `stale head`; one naming another run reads `another run`, and a local one, which
names no run, `no run`.

`--attempt <n>` is the run's own attempt (`github.run_attempt`, 1 to 999999 in ASCII digits, 1
by default). The `needs` results are stamped with it. The records keep the attempt each names,
and one naming a later attempt than the run's is refused, so a rerun's record never stands in
an earlier attempt's reading. Also refused: a link anywhere in the folder, a file beside
the artifact folders, a file over 1 MB, and any record the reader would refuse.

On a rerun, a planned key with no attempt-1 record reads `missing on attempt 1`: a key attempt 1
left no record for (a runner that died, a cancelled entry) stays red, as a red on attempt 1 does,
and a rerun carries only what attempt 1 recorded. One kind of job is the exception. `--first-jobs
<file>` gives attempt 1's jobs, as `gh api --paginate --slurp` lists them (with `--records` only,
held to the run and attempt 1). A planned key whose attempt-1 job GitHub completed as cancelled with
no step, no runner name and no runner id, as "The job was not acquired by Runner" leaves one, may be
filled by attempt 2's record, held as any record is, and reads `missing on attempt 2` without one.
`--later-jobs <file>` (with `--first-jobs` only, on a rerun) gives each later attempt's jobs up to
`--attempt`, a JSON object of each attempt's number to its listing (#5848). With it, a later
attempt's record fills such a key so long as every attempt before that one shows no runner took
the job either, as on #6209, whose macOS shards no runner took on attempts 1 to 3 and that
attempt 4 filled green. That job ran nothing, so it left no result for a rerun to hide. A job a
runner took, cancelled or not, a key the listing names no job of, and a job the listing describes
any other way stay `missing on attempt <n>` for the first such attempt. A key no runner took on
every attempt so far reads `not acquired`, still red. When that is the whole of why the run is red
(aside from a stage job whose `needs` result is `abandoned` while the attempt's own listing shows
nothing else red), `decide` also writes one `::notice` titled "red only for jobs no runner took"
that names those keys; `decide_main_push` writes none, since nothing
reads a push run's notice. The flake rule passes nothing on a run a rerun filled this way. The
rule holds on a push to `main` too, and on any run it fills a job still queued when its run was
cancelled. Each tier workflow's results step lists attempt 1's jobs on every attempt and passes
them as `--first-jobs` (on attempt 1 the listing is the run's own, taken once the jobs it judges
are done). A listing it can't take is passed as none, with a warning, and the verdict then reads
no job as one no runner took. On a rerun it also lists each later attempt's jobs and passes them
as `--later-jobs`, but only once the judge it read from main names that option, so the change
that added it ran as before on its own pull request. A later listing it can't take passes none,
with a warning, and then only attempt 2's record fills a job no runner took on attempt 1. On a
pull request's or a dispatch's run, the merge controller reads each red attempt's listing and
notice (rule 4, "The run's verdict" above): attempts 1 to n may each be red only for jobs no
runner took, every one before it excused the same way, so a later attempt that fills those jobs
green counts toward a merge.

**The failed tests the records name.** A record read with `from_job_records` carries its failed
tests: on a failure, each test `run-job`'s diagnostic rerun classified `flake` or `repeated
failure`, or left `not classified` (a rail, a security-marked test, a rerun that said nothing of
it), with the record's reason; on a pass, each `quarantined` failure an entry of
`tests/quarantine.toml` waived. The verdict lists every one, by job, attempt and test, after its
reasons. A job whose only failure is a flake reads red as a `failure`, with the flake listed,
unless the flake rule below passes it, and the same failure under a valid quarantine entry is a
pass that reads green, with the quarantined failure listed. On a pull request's run, given its
changed paths (`--changed`), that holds only when the pull request changes no file the
quarantined test's run reads, as the flake rule reads it (the test's own file, each conftest above
it, the pytest configuration; for Vitest and end-to-end tests, theirs): a failure the change
reaches through those, the test's own files, reads red, `quarantined failure the change reads`,
naming the file. A quarantine waives the known failure it was made for, never one the change
reaches through the test's own files. What the test reaches beyond them (a module it imports,
say) the selection map will name, once the flake rule and this read it (#5809). A pull request's or a queue commit's run
given no changed list (its `ci-changes` or its jobs list could not be read) waives none: each
quarantined failure is red, and says so. The verdict reads which run it judges from
`GITHUB_EVENT_NAME`, which the runner sets and no step can overwrite. A push to main has no
change to hold it to, and waives as before.

**The flake rule.** Given a pull request's changed paths (`--changed`, NUL-separated) and its
run's jobs on the attempt (`--jobs`, as `gh api --paginate --slurp` lists them), a run whose only
failures are flakes reads green, and the verdict names each one, when all of these hold. On a pull
request's Merge run, `changes` writes the paths as the `ci-changes` artifact, from the test
merge's own diff against its first parent (a rename as both its paths), and only when the
checkout is that pull request's test merge; `results` lists the run's jobs and gives both to
main's verdict. Neither step can fail its job, and a push's run writes neither.

- each failing job failed one way only: on attempt 1, one step exited 1 and every other exited 0,
  the diagnostic rerun ran alone in a new process and exited 0, and every test its record names
  is a `flake`. A rail, a security-marked test and a test the rerun skipped are never classified,
  so a job that names one stays red; so does a repeated failure beside a flake. A record that
  says how many of its planned steps never started (`unstarted_steps`, `job-record/4`) must name
  none: a job whose time ran out after its rerun passed and before its next step began holds no
  exit for that step, so it stays red. A `job-record/3` record does not say, and is read as
  before. A `job-record/5` record is version 4's with one more key on each rerun test, how it
  first failed (`first_failure`: `failed` or `timed out`, `verdict.FIRST_FAILURES`, and no other
  word). The rule never reads it: a flake is a flake however it first failed, and the failed-test
  list says "first timed out" beside a test's standing;
- the pull request changes no file the test's run reads: for pytest its own file, every
  `conftest.py` above it and `pyproject.toml`; for Vitest its own file, `web/vitest.config.ts`,
  `web/vite.config.ts` and `web/src/test/`. A test the pull request adds or edits is never
  passed, and nor is one under a conftest or configuration it changes;
- the run holds at most two such tests;
- nothing else in the run fell short: every other planned key is green, and every job of the
  attempt that did not pass is a failing key's, failed in its run-job line alone.

A cancelled or timed-out shard is never a flake: it has no rerun, or no record, and its other
tests never ran. An end-to-end test passes only on `run-job`'s rerun of it alone, which its
record's argv shows (`npx playwright test --workers=1 --retries=0`, and no other option that adds
workers or tries): Playwright's own retry runs beside the other workers. Its run reads its own
spec, `web/playwright.config.*` (which holds the harness gateway's launcher),
`scripts/spa_dist_freshness.py` (the preview's first step) and every file under `web/e2e/` but
another spec. Without a changed list, or with an empty one, the rule passes nothing, and a
push's run is never given one. The verdict writes one `::notice` titled `flake passed` per test
it passes, and the merge controller names them in its green title. Each passed flake reaches the
per-test history (#3948) with the tested push's history, whose pull request run it was. A test's
id is the suite's text, so each one is written on its own line inside one code span: a backtick
reads as a quote, and a line break or any other character that is not printable as its escape.
GitHub refuses a step summary over 1 MiB whole, the reasons with it, so the step summary lists
the failed tests within 512 KiB and says how many more there are; the log lists every one.
`run <tier>` lists them with its verdict too. The merge controller's `merge-verdict` check run
reads `needs`, not a run's records, until #3910's controller reads them, so it lists none yet.

On a push to `main` only, `decide_main_push` takes one more input (`--superseded`): the planned
jobs `tools/ci/superseded.py` proved were replaced by a newer push. Such a job, cancelled or with
no record (it never started), reads `superseded`, and is still red; so does the stage job it was a
leg of, which `needs` reads cancelled, when every planned fault is superseded by one commit.
A shard its concurrency group replaced before any runner took it is also a job no runner took, so
given attempt 1's jobs a rerun's attempt-2 record may fill it, as on any run (`--attempt` above):
a re-run to green counts as green, as the release runbook's tagging already reads it. On attempt
1, a shard the proof names reads `superseded` whether `decide` called it missing or, given attempt
1's jobs, not acquired.
`decide`, the reading of every candidate, takes no such input, and the verdict refuses it on any
other run. `merge.yml`'s `results` makes the proof in a step of its own on a push to `main` (see
"A burst of merges" below). The verdict step, which `pr.yml` runs word for word, passes it when it
is there.

The `results` job of `pr.yml` and of `merge.yml` calls it, main's copy, with `--records`,
`--run-id` and `--attempt` (see "The tier workflows"); the default branch's controller will, so a
candidate and its judge read the same results the same way. On a push to `main`, main's tip is the
pushed commit, so the verdict step reads `verdict.py`, and `changes` archives the planner, at the
commit the push replaced: `JUDGE`, which merge.yml sets (`github.event.before` on a push to
`main`, empty on any other run, which reads `main`) and pr.yml, with no push stage, leaves empty,
as it does `PUSH_PLAN`. The steps' text is the same in both. A commit never judges its own push, as
`tree-check`'s and the superseded proof's copies are the replaced commit's too. The row
`a-commit-never-judges-its-own-push` holds it, with a plant per wrong ref: the pushed commit's,
main's tip on a push, and `before` on a pull request (its previous head).
`tests/test_ci_verdict.py` holds every red to a row, every refusal to a row naming its reason,
and a green plan to a control.

## The tier workflows

`pr.yml` (the change tier's fast feedback) and `merge.yml` (the merge tier's verdict) are the
candidate workflows of #3915, in one shape: plan, build, test, results. Both run on every pull
request and on `workflow_dispatch`, and `merge.yml` on every push to `main` and on each queue
commit of main's merge queue (`merge_group`, `checks_requested`; 0.4.0 A1) too. Neither posts a
check of its own: `merge-verdict` is the trusted controller's alone (#3910).

- **A queue commit's run** is a pull request's run in all but its base: `changes` plans the
  `merge` tier over what it changed against the commit the queue built it on (`COMPARED`, the
  event's `merge_group.base_sha`: main's tip or the queue commit of the entry ahead), which is its
  own entry's change; the flake rule's changed list is that commit's one parent diffed against it,
  and refused (no flake passed) when the checkout is not that entry's queue commit; and `results`
  hands the verdict both of the flake rule's lists, as on a pull request (the verdict takes them
  on a `pull_request` or a `merge_group` run, by `GITHUB_EVENT_NAME`). Its concurrency group is
  its own commit's, never cancelled, and the poster judges it by its "queue commit" rules.
- **A pull request of 300 files or more can't pass the queue.** The poster reads a queue commit's
  change, and its pull request's, from the compare API, which lists no more than that, so such a
  queue commit's verdict is red, named as unread. Split the pull request.

- **`tree-check`** (`merge.yml`) is the push stage's first question: did a green pull-request run
  of `merge.yml` test this tree. It runs the previous `main` commit's `tools/ci/tree_tested.py`,
  read from the API at `github.event.before`, over `merge.yml`'s own `pull_request` runs;
  anything but `tested=true|false` is `false`, and
  any event but a push to `main` answers `false` at once. Only `changes` reads the answer, as its
  plan step's `PUSH_PLAN`: a tested push plans `[tier.merge] every_push` alone (`plan --tested`:
  the security corpus, `apps-contract` and `browse-live`, which run on every push whatever the
  answer, the owner's rule of 2026-10-19), an untested one the whole tier (`--full`), and every
  other run what it changed. pr.yml's plan step is the same text, given no push plan.
- **`changes`** first reads the partner head the run tests against, the apps repository's `main` as
  one full object id (`git ls-remote`), and publishes it as `apps-partner`: every entry that reads
  the apps repository checks out that commit, and `results` names it as the candidate's partner. A
  head that is not one object id fails the job, so the verdict is red. Then it plans the workflow's
  tier (`TIER`: `change` or `merge`) over what the commit changed against `main`'s tip, with
  `main`'s planner, archived from `main`'s tip into a folder of its own, and
  `plan --outputs --matrix`. Only the keys, each key's partners (`key-partners`, one list
  per key) and the matrices of the stage jobs the workflow runs (`STAGE_JOBS`) are published, each
  read back as JSON first. An answer that is not a plan the workflow can run publishes nothing and
  fails the job: no answer, a planner that fails, keys missing, empty or given twice, partners by
  key that are not one list per key, a stage job the workflow does not run, a stage job's matrix
  that is not a list of entries alone, an entry in a container (neither tier has one), a slug no
  artifact name can hold, or stage jobs that run other entries than the keys name. So does a `main`
  whose `tools/ci` cannot be fetched. The verdict then reads an empty plan and a failed job: red,
  never a skip. Both workflows plan with the same step text.
- **Main's catalogue check** is `merge.yml`'s `changes` job's last step (the job
  `merge_decision.CATALOGUE_CHECK` names): main's `catalogue-check` over this run's catalogue. A refusal fails the job, which `results` reads in `needs`, so the merge tier's
  verdict is red. A run of `main` itself checks nothing: its catalogue is main's own.
- **`shard-plan`** (`merge.yml`) makes the run's one shard plan for the suite's legs (an entry
  whose job reads `shard-history`). Each leg names `main-push` for its history
  (`--leg test-shard:main-push:junit-test-shard-:3`): `merge.yml`'s push runs to `main`
  (`tools/ci/workflows.py`). Until those runs have recorded a history every file weighs the
  same, since the history of the workflow `merge.yml` replaced is not read.
- **The stage jobs** run the matrix: `build`, `test`, `test-2` and `test-3` in `merge.yml`, and
  `test` alone in `pr.yml`, whose tier's jobs wait for no other job's output. Each is skipped when
  the plan gives it no entry, and runs after the stage before it whatever that stage's result
  (`!cancelled()`). Every stage job has the same steps: the checkout (the whole history for an
  entry whose `history` is set), the partner checkout, at the head `changes` published, for an
  entry that reads `apps-partner`, the setup action with the entry's `python`, `node` and
  `programs`, the shard plan for one that reads `shard-history`, the build (`web-dist`) for one
  that waits on `web-build` and the browser legs' blob reports for one that waits on them (each
  download goes through `.github/actions/download`, never download-artifact alone: it tries
  download-artifact three times, 20 and then 60 seconds apart, and fails on the third failure,
  since one artifact-service timeout, in run 46182168374, left a suite leg with no record. Each
  call names its artifact as a literal `name` or `pattern`: given neither, download-artifact
  downloads every artifact of the run and succeeds. The contract row
  `a-stage-jobs-download-is-tried-three-times` holds the action and its calls to that); then
  one line,
  `python3 -m tools.ci run-job "$JOB" [--shard "$SHARD"] --out "$RUNNER_TEMP/run-job"`; then,
  whatever it answered, the entry's record under `ci-record-<slug>-<run id>-<attempt>`
  (`verdict.record_artifact`) and its reports, on a failure the `lint-feedback` run-job left (a
  `lint_feedback` entry's alone; see "How a trusted job reads a candidate"), and `web-build`'s
  dist and each browser leg's blob for the entries that wait on them. Last, if the record's
  upload failed, it is uploaded once more ("Upload the entry's record, again", over what the
  first left): GitHub's artifact service failed 2 of about 1,400 record uploads in 50 merge runs,
  and a job with no record reads as missing. The first upload is the one step of a stage job
  that carries `continue-on-error`. If the retry fails too, the job is red and has no record.
  Each entry's cap is its job's `timeout_min`, its runner its job's `platform`, and one red entry
  cancels no other.
- **`results`** runs whatever ran before it unless the run was cancelled (`!cancelled()`, so a
  cancelled run publishes no verdict), after every other job, and judges the
  plan's keys against `toJSON(needs)` and the records the run's entries uploaded, with `main`'s
  `tools/ci/verdict.py`, fetched with git (one commit, no API call) and run under
  `python3 -I`, with the partner head
  `changes` published as the candidate's partner and its partners by key: a planned entry with no
  record, a cancelled, skipped or red one, a record of another head, partner head, run or later
  attempt, a record naming other partners than its job reads, and a failed job of the run each
  read red. So do a run with no published partner head and a `verdict.py`
  that cannot be read. The verdict is the job's last step and runs unless the run is cancelled
  (`!cancelled()`), so a run whose `changes` published no plan is judged, red, never skipped.

Each workflow's runs of one pull request share one concurrency group (`pr-<number>`,
`merge-<number>`), and a newer push to it cancels the older run; a push to `main` and a dispatch
key on their commit (`merge-<sha>`) and are never cancelled in flight: a later dispatch of the
commit waits, and never waits on the other tier's run. `merge.yml`'s stage jobs alone have a
group of their own: on `main`'s first attempt a suite shard's entry shares
`merge-suite-<key>` with every push's (see "A burst of merges"), and every other entry, and a
re-run, keys on its pull request or commit.

A Dependabot head's runs are the exception. Every Dependabot head's runs, both tiers', wait in
one group, `dependabot-heads`, so one runs at a time. None is cancelled: no cancel-in-progress,
and `queue: max` keeps every waiting run, where the default `single` would replace the waiting
run with the next, which GitHub reports as cancelled. A Dependabot head's run is one whose pull
request's author is `dependabot[bot]`, a login no fork's branch name can borrow. On 2026-10-25
four Dependabot pull requests held 13 of the account's 20 jobs, twice, and starved the release
run's breadth. A Dependabot pull request's newer push no longer cancels its older run, which runs
in its turn and is read stale, and closing one cancels none of its runs (see "A closed pull
request's runs").

Records are kept 30 days: the controller and the push replay read them at merge, after the run.
The issue gave no retention, so 30 is the default until the owner sets one. Reports are kept a
week and the build three days.

`merge.yml` repeats the change tier's quick jobs, since its verdict is the merge tier's whole
plan.

The rows that hold them, in `tests/rails/test_ci_contract.py`, each with planted violations:

- "the-tier-workflows-run-only-their-closed-lists-of-lines": every job is a stage job or
  orchestration (`changes`, `shard-plan`, `results`); each orchestration step runs exactly the
  lines of one step the row lists for its job, in their order, each spelled exactly, its
  indentation too (a blank line or a comment aside), so a step that keeps its lines and moves
  one (publishing a plan before the check that refuses it) fails as an extra line does, and a
  listed step no job of either workflow runs fails too, and so does a results job that runs its
  verdict step twice or not at all; a stage job runs its runner's identity and the run-job line
  and nothing else, its other steps use only the checkout, the setup action and the artifact
  actions, and every stage job's steps are the same.
- "a-merge-tier-run-holds-at-most-14-jobs-at-once": a merge-tier run holds at most 14 jobs at
  once (#3915), so concurrent pull requests share the account's runners. Each of `merge.yml`'s
  stage jobs caps its entries with `max-parallel` (`test` 10; `build`, `test-2` and `test-3` 4
  each), the most jobs no `needs` orders, counting a stage job's cap and any other job as one, is
  at most 14 (`test` beside one of the others), and the plan lists every suite shard within its
  stage job's cap, so the cap never holds back the run's longest entries. The catalogue lists
  the two suite jobs first for that, since a plan lists a stage's entries in catalogue order. The cap is
  `max-parallel` rather than a smaller plan: it changes when entries start, not what the tier
  runs, and needs no change to main's planner. Plants: a stage job with no cap or one written as
  an expression, the test stage at 11, `test-2` at 5, `test-3` beside `test-2`, and the test
  stage at 5, which leaves a macOS shard waiting.
- "the-tier-workflows-run-their-tiers-matrix-and-judge-its-records": the plan step plans the
  workflow's tier for its stage jobs; the stage jobs are exactly the parts the tier's whole plan
  splits into, each reading its own part after the stage before, with the matrix's runner and cap
  and `fail-fast: false`; each uploads its record always, under the name the verdict reads for every
  entry's key, run and attempt, kept 30 days; an entry that reads the shard plan waits for the run's
  `shard-plan`; `results` runs always, after every other job, downloads the records with no
  condition and ends with the verdict over them and `needs`, held back by nothing but a cancelled
  run; `changes` publishes the partner head, every stage job's partner checkout checks it out, and
  the verdict names it, read from that output, as the candidate's partner; `changes` publishes the
  partners by key and the verdict holds every record to them, read from that output; one
  concurrency group per workflow and pull request or commit, cancelling only a pull request's
  superseded run, and every Dependabot head's runs of both tiers in one group, queued and never
  cancelled; no job's group of its own but `merge.yml`'s stage jobs'; no
  job is `merge-verdict`, by its id, its name or any key the tier's plan can give a stage job; and
  no expensive job (the suite's shards, the browser run, the package, the gateway image) is in
  both tiers' plans, so the expensive tier runs once per candidate.
- "every-push-runs-the-security-corpus-and-apps-contract-whatever-the-tree-check-says": merge.yml
  has its tree check, `changes` needs it and reads its answer only as the plan step's
  `PUSH_PLAN` (tested on a tested push, full on any other push, nothing on any other run), no
  other job reads it, and `[tier.merge] every_push` names the security corpus, `security-deep`
  and `apps-contract`. Plants: a stage job or the verdict reading the answer, every push planned as
  tested, the answer read off a push, `changes` without the tree check, no tree check, and
  `every_push` without `apps-contract` or with no list.
- "main's catalogue check stands in front of merge.yml's verdict": the check is the last step of
  the `changes` job, after the plan, with no condition and no `continue-on-error`, and `results`
  reads the job.
- "pr.yml carries no push stage": no push trigger, no job or step condition, no workflow, job or
  step env, no job or step input (`with:`) and no other expression anywhere in the file that reads
  a push, `main`'s ref, the commit a push replaced or a push event's own fields, and no tree check.
- "the tier workflows take no trusted trigger and hold no write": no `pull_request_target`,
  `workflow_run` or `workflow_call`; each workflow's own triggers exactly (`pr.yml` a pull request
  and a dispatch, `merge.yml` those and a push to `main`);
  declared permissions, every one `read` or `none`; no secret, in any spelling (`secrets.X`,
  `secrets['X']`, `toJSON(secrets)`, any case).

The supply-chain contract's action row reads every workflow, these included, so each action is
pinned by commit with its release. The Python row reads a stage job's `python-version` from the
plan's matrix as the Pythons the catalogue's jobs of its tier name, and the timeout row accepts
its `${{ matrix.timeout }}`, since the catalogue's loader holds every `timeout_min` to at least
`MIN_TIMEOUT_MIN`.
`tests/rails/test_ci_tier_workflow_steps_tree.py` runs the partner step, the plan step, the
catalogue check and the verdict step as written, against the real planner and planted answers.

**Named in one place.** `tools/ci/workflows.py` names the two tier workflows, and every reader
of a candidate's runs (the telemetry collector, the fetch, the shard history and the rails floor)
takes its names from there. `tests/rails/test_the_candidate_workflows_are_named_in_one_place_tree.py`
fails on any file under `tools/`, `scripts/`, `src/` or `.github/` that names `ci.yml`, the
workflow the two replaced, in its code, and on a `workflow_run` listener of `CI`.

## The pinned browser image

Every container-made baseline is made and compared in one environment (#3943): the official
Playwright image for the locked Playwright, named in `web/e2e/visual-image.json` by the digest of
its `linux/amd64` manifest, with the tag and the index digest it was read from beside it.
`tests/rails/test_pinned_playwright_image_tree.py` holds the pin's Playwright to the one the lock
resolves for `@playwright/test` (its `playwright`'s own `playwright-core`, not the older top-level
one another package brings), so a Playwright bump moves the lock and the pin in one change, and
fails any tracked file but the pin that names the image, by a tag or by a digest.

`web/e2e/run-pinned.mjs` runs one Playwright invocation against that image's browser. Only the
browser runs in the image, since the browser, the fonts and the renderer decide the pixels. The
test runner, the harness and the gateway it boots stay on the runner as in every browser leg, so
what the gateway sees (its network, tmux, docker) is the same as in every other run. On a
`linux/amd64` host it mounts the checkout and its own Node read-only at their own paths, so
nothing is installed. The image serves its browser with the locked playwright-core's `run-server`,
bound to 127.0.0.1 on the host's network and refused if it says otherwise, and the run connects
through Playwright's own `PW_TEST_CONNECT_WS_ENDPOINT`. None of the caller's variables enter the
image. Before the invocation it probes the image in a container with no network
(`web/e2e/visual-environment.mjs`: the image, its platform, the Playwright version, the browser
build, the WebGL renderer, and the fonts as a count and one sha256), and:

- a compare run fails when the probe differs from `web/e2e/visual-environment.json`, the manifest
  committed with the baselines, or when there is none, before any baseline is read, and passes
  `--update-snapshots=none`, so a missing baseline fails rather than being written;
- an update run (`--update`) writes the manifest from the probe and passes
  `--update-snapshots=changed`: it rewrites a golden that fails the compare and writes a missing
  one, and leaves one inside the tolerance as committed (`all` rewrote every golden whose bytes
  moved, 37 of them on one refresh that no compare would have failed).

Any other host is refused for now: automated contributors run it through CI alone.

The compare path is merge.yml's `e2e-pinned` leg: the UI matrix and its control on the `matrix`
home, then the visual rail, each an invocation of its own through `run-pinned.mjs`, their blobs
merged with the shard legs' by `e2e` and `ui-quality`. `docker` is a toolchain program of the
entry (the setup action checks the runner image has it and never installs it), so `run merge` and
`make gate` name the job as one this machine cannot run, rather than failing it. Each shard leg
runs its share of the shared specs and then one run on a home of its own, through
`web/e2e/on-shard.mjs` (a step runs on every shard, so it runs its command on one alone): the
idle-cost probe on shard 1, the stateful set and its second pass on shard 2. `e2e-stateful` is
gone, and `visual.spec.ts` is no longer local-only.
`.github/workflows/visual-baselines.yml` ("Refresh visual baselines") is the update path. On
dispatch it sets the checkout up as a browser leg does, runs the UI matrix and the visual spec
each with `--update` in an invocation of its own, and uploads the manifest and the `-linux` sets
as the `visual-baselines` artifact. It commits nothing and holds no write token; a lane reads each
diff and commits the intended ones in a pull request that names the change in light and dark.

A refresh is green when it wrote a complete set, and its job summary lists each file it added,
changed or deleted (`web/e2e/baseline-changes.mjs`, from `git status` over the sets and the
manifest). In the matrix, a step held to a baseline (the tree, the 44 px targets, axe, zoom, focus
order, contrast and overflow) does not fail on what differs from the committed one: that
difference is what the run writes (`stepVerdict`, `web/e2e/surfaceChecks.ts`). It is red for a
real failure:

- a crash, or a file it cannot write;
- a finding in a step held to zero (the detectors, reduced motion, keyboard-only), which no
  baseline can absorb;
- a surface with no output: a route scan that skipped or ran fewer steps than the matrix has
  (`assert-no-route-skips.mjs` on the matrix's report), or a surface the visual spec snapshots
  with no golden (`web/e2e/visual-coverage.mjs`, which `visualBaselineCoverage.test.ts` reads too);
- a matrix set that does not compare clean when the matrix runs again right after, as a merge
  leg compares it: a baseline it did not write, one a second run does not reproduce, or a dark
  tree that differs from the light one (one file holds both, and the light run writes it).

`tests/rails/test_visual_baselines_refresh_tree.py` holds the workflow to those checks, and
`web/e2e/surfaceMatrix.control.spec.ts` holds which steps a refresh may rewrite.

## A push to main, and the nightly breadth

### The tested tree

`merge.yml` runs on every push to `main`. Its first job, `tree-check`, asks whether a green
pull-request run of `merge.yml` already tested the tree the push lands. The answer is yes only when all of
these hold:

- exactly one pull request into `main` was merged as the pushed commit;
- that pull request's head has the same tree as the pushed commit;
- the head contains the previous `main` commit. A `pull_request` run tests
  `refs/pull/N/merge`, and that tree equals the head's only when the head contains its base;
- the first attempt of every `pull_request` run on that head concluded `success`. A green
  rerun of a red first attempt is not enough;
- those runs were this pull request's into `main`: the first was made after it was opened, and
  its base was never changed. A run names neither its pull request nor its base, and a base
  change starts no run, so a run made for another pull request on the same head, or before a
  retarget to `main`, may have tested another base.

A push whose commit has a `merge_group` run of `merge.yml` (a queue commit, 0.4.0 A1) is
answered by those runs alone: yes only when the commit contains the previous `main` commit and
the first attempt of every such run on exactly that commit concluded `success`. Once main's
rules queue its merges (a `merge_queue` rule for `main`, read from the API), that is the only yes: a commit
with no queue run of its own, with only a green re-run, or whose tree another commit's run
tested, is no. Only the queue's first entry has its pull request's head tree; every later one
holds the entries ahead too.

Anything else, and any error, is no. `changes` reads the answer: exactly `tested=true` plans
`[tier.merge] every_push` alone (the security corpus, `apps-contract` and `browse-live`), and
anything else the whole merge tier. So a push behind its base or a direct push runs the whole
tier, the macOS suite included.

The check is `tools/ci/tree_tested.py`, and the copy that runs is the previous `main` commit's,
read from the API at `github.event.before`. It is standard-library Python, run on the image's
own `python3 -I` with nothing checked out or installed. A pull request that changes the check is
judged by the copy it replaces, and the merge that adds the check runs the whole tier.

### The gateway image

The catalogue's `image` entry builds the gateway image the release ships and boots it once per
candidate (#3917), in two lines: a plain `docker build` of the `runtime` stage that keeps the
image's content ID (`--iidfile`), then the README smoke on that ID (`--image-id-file`), never a
tag. The single-container workflow that ran the same two lines on a pull request went with the
flip (#3915). Its inputs are every path the Dockerfile copies and the smoke reads, `src/personalclaw/`, `uv.lock`
and `deploy/docker/` among them, so a backend-only change boots the image it ships.

There is no layer cache. #3917 measured buildx with the Actions cache (scope `gateway-runtime`,
written by `main` alone): a warm build's job took 442 s with `load: true` and 318 s with the image
exported uncompressed, against the plain build's 163 s median, because reading the cached layers
back took 139 to 210 s, longer than building every layer, and writing them took 602 s a push. So no
workflow gives an image build a cache. `tests/rails/test_ci_image_tree.py` holds all of this.

Runs on `main` are grouped by commit and never cancelled, so no merge goes unchecked because
a later one replaced it. The suite's shards are the one exception (see "A burst of merges"
below): a commit whose shard was replaced is never read as checked, but red.
`merge.yml` runs on a push to `main` only: off `main` its one run is the pull request's, and a
newer push to the pull request cancels the older run. A branch with no pull request gets no run,
and GitHub starts no `pull_request` run while a pull request has a merge conflict, so such a
branch gets none until the conflict is resolved. It cannot merge in that state either.

### A burst of merges

The suite is the exception. On `main`'s first attempt, each shard's entry of `python-suite` and
`python-suite-macos` joins one group, `merge-suite-<key>` (`merge.yml`'s stage jobs'), that every
push's run shares, with `cancel-in-progress: false`. A running shard is never cancelled. While
it runs, the next shard to join waits, and a later request's waiting shard replaces the one
before it. So a burst of merges usually runs the suite on its newest commit, not once per
commit. Every other entry, and a re-run, keys on its commit.

The group replaces by order of joining, not by commit. An older push whose `tree-check` or
`shard-plan` runs slower can queue its shard after the newest commit's and evict it. Then the
newest commit's shard is the one cancelled, and that commit stays untested until someone
re-runs it. A re-run keys on its own commit, so it cannot be evicted again.

A commit whose shard was replaced is not verified on its own, and its run's verdict reads it red.
Before the verdict, `results` runs the previous main commit's `tools/ci/superseded.py` (read at
`github.event.before`, as `tree-check`'s copy is: on a push, main's tip is the pushed commit),
under `python3 -I`, for each suite job and its group (`--group-prefix merge-suite-`): a shard
cancelled before any step, whose check run carries GitHub's replacement annotation for its own
group, with a later push run of a descendant commit holding a job of its name, is proven
replaced, and the verdict reads it `superseded by <commit>`. Anything else, an answer the check
cannot give included, reads `cancelled`. Either way the run is red. The row
`a-push-to-mains-superseded-proof-is-the-previous-commits` holds that step: the copy, `-I`, a
push to main alone, the suite jobs and their group, the token, and the file the verdict reads. A skipped check would read as passing wherever a check is
required, so the verdict fails. The badge follows the newest run. No release gate reads CI
results yet: until #3911 lands, the [release runbook](release-runbook.md#tagging) tags only a
commit whose own `merge.yml` push run is green, and #3911 must enforce that.

The row `main-push-runs-and-is-never-cancelled` holds this, entry by entry of the merge tier's
plan: a suite shard's group is shared by every first-attempt push to `main`, one per shard;
every other entry's, and a re-run's, is its commit's; no stage group cancels; and no job but a
stage job has a group of its own.

### Commit provenance

Every commit that reaches `main` is checked by `scripts/check_commit_provenance.py` (the rules
are in [CONTRIBUTING.md](../../CONTRIBUTING.md#developer-certificate-of-origin-dco)), in two
places:

- **The merge verdict, on every pull request's head,** in `pr` mode: rules 1, 3 and 5, with
  `main`'s copy of the check and of `MAINTAINERS`, over the commits the API returns and the title
  (see "The merge controller's poster"), so a red keeps the pull request from merging. `dco.yml`
  runs the head's own copy of the same check on `pull_request`, with a token that can only read,
  as feedback that gates nothing. What that gives up: a fork pull request from an account new to
  GitHub runs no workflow until a maintainer approves its run, so the poster has nothing to judge
  before then either. Such a contributor's sign-off feedback used to come on their first push,
  from `dco.yml` on `pull_request_target`, and now comes after the approval, in the verdict's
  summary. CONTRIBUTING asks for the sign-off before the pull request is opened. The commits
  endpoint returns at most 250 commits, so a list short of the pull request's own count fails the
  check rather than passing half of it. It also answers for the pull request as it is when asked,
  so a list whose last commit is not the head being judged (a push since, or a list cut short or
  reordered) fails it too.
- **`provenance.yml`, on every push to `main`,** in `main` mode: rules 1, 2, 3 and 5, over
  `before..sha`. It is a workflow of its own because each push checks only its own range, so a
  run that never finished would leave its commits unchecked for good. One job with no `needs:`
  cannot be dropped by `tree-check`'s answer or by another job's outcome, and at a few seconds on
  one runner, grouped by commit and never cancelled, it stays so whatever a tested push lets
  `merge.yml` skip.
- **`verified-tree.yml`, on every push to `main`,** rule 4 (`python -m tools.ci verify-landed`,
  `tools/ci/landed.py`), over `before..sha`: each commit is the merge commit of exactly one
  merged pull request, a merge verdict that counts by `verify-check-run`'s rules (see "The merge
  verdict's record") stands behind it, and the commit's own tree is the receipt's `tree_oid`.
  Which verdict: a **queue commit**'s own, and any other commit's pull request's head's. A commit
  is a queue commit when a `merge_group` run of `merge.yml` ran on it in this repository; every
  such run must be its pull request's queue entry (`gh-readonly-queue/main/pr-<n>-<base>`), or the
  commit fails, and the newest is the queue run recorded. How that run concluded is the verdict's
  to judge, not this check's: a run whose only red is a test the flake rule passed concludes
  `failure` under a green verdict, and the queue commit's own verdict is what it is held to. A
  branch so named alone never makes one: a push to it is a `push` run. Main's rules never choose
  between the two, so a rerun after the queue goes live judges an earlier landing as it was
  judged when it landed. Each commit that passes is recorded, with the pull request, its head, the
  commit whose verdict was read and its queue run, the verified tree and the `main` commit, in the
  job summary and the run's `verified-tree-<sha>` artifact, kept 90 days. It is a workflow of its
  own for provenance's reasons, and because it reads the API: its token holds `checks: read`,
  `pull-requests: read` and `actions: read` beside `contents: read`, and provenance's stays
  `contents: read` alone.

`dco.yml` also runs when a pull request's title is edited, since rule 5 reads the title. Its job
token, which can only read, reaches one step, which only fetches the commits with `gh api`; the
check that parses them runs in the next step with no token. Each violation is also printed as an
`::error::` annotation, so a red run's summary names the commit.

Both main-push checks run the **previous** main commit's copy. `verified-tree.yml` archives
`BEFORE`'s `tools/ci` into a folder of its own and runs `verify-landed` from it, as `merge.yml` runs
main's planner, with the same rule for the push that adds it (`tools/ci/landed.py` never in
`BEFORE`'s history) and the same refusals. `provenance.yml` runs that commit's copy of the script and of `MAINTAINERS`, read
with `git show "$BEFORE:…"` and run as `python3 -I` from the runner's temporary folder, as
`tree-check` runs the previous copy of its check. A push cannot edit the check, add its own
committer to `MAINTAINERS` or drop a module beside the script to pass itself; a change to either
file judges the pushes after the one that lands it. The one push with no previous copy is the one
that adds the check: `BEFORE`'s history never held the script, so that push runs its own copy and
says so in the summary. A `BEFORE` that once had the script and has lost it is refused, and so
is a `BEFORE` the checkout cannot resolve (all zeros, or an old tip a forced update orphaned),
and so is a `BEFORE` whose history of the check git cannot read: a git failure is never read as
"never had the check".

**What a squash merge must carry.** On `main` nothing can be amended, so the squash commit itself
has to pass. In GitHub's squash dialog, delete the `Co-authored-by` lines GitHub adds for the
other authors when the squash is yours: rule 3 refuses them on a maintainer's commit. Keep the
commit author's email equal to the email in its `Signed-off-by`: rule 1 reads the author GitHub
records, so a contributor whose GitHub commit email differs from their sign-off fails on `main`
(two of the four contributor squashes in history do).

**What it does not cover.** `GitHub <noreply@github.com>` commits a squash merge, a web-editor
commit and a revert made from a pull request's page alike, and rule 2 passes all three; rule 4 is
what tells them apart, since only the squash is a merged pull request's merge commit with a
verdict behind it. A push to `main` that starts no run at
all (one made with a workflow's own token, say) is never checked either, because the next run
starts at its own `before`; rule 5 closes only the skip-marker case.

### A closed pull request's runs

A concurrency group cancels a run only when a newer run joins it, and closing a pull request
starts no run in the workflows that test it. `cancel-closed-pr-runs.yml` runs on
`pull_request` `closed`, merged or not. Each of its jobs joins one per-pull-request workflow's
group with `cancel-in-progress` and runs nothing but its Runner identity step: no checkout,
`permissions: {}`, and no `pull_request_target`. A job-level group and a workflow-level group are
one namespace across the repository's workflows (GitHub's "Control the concurrency of workflows
and jobs": group names "must be unique across workflows to avoid canceling in-progress jobs or
runs from other workflows"), so the job cancels that workflow's run.

Its keys are written for the close, not copied: when a pull request closes because it merged,
`github.ref` is the branch it merged into and `github.sha` its merge commit (GitHub's "Events
that trigger workflows", `pull_request`), so a key read from either would name the merge's
`main` run. `pr.yml`'s, `merge.yml`'s and the gates' (`nix.yml`, `action-pins.yml`,
`release-image-tooling.yml`) key on the pull request's number, which the close carries too. A workflow added later that runs on
`pull_request` needs a job here; the contract row below fails until it has one.

A closed Dependabot pull request's tier runs are not cancelled. They wait in the group every
Dependabot head's runs share, and a job here that joined it would cancel another Dependabot
head's run in flight. So they run in their turn, one at a time, and the row fails a job that
joins that group on a Dependabot pull request's close.

### `test-macos`

Pull requests into `main` run the suite on `macos-26` with Python 3.13 (`python-suite-macos`, the
`test-macos` leg of the shard plan), in three shards of whole test files planned from macOS's own
durations, two xdist workers each (a macOS runner's memory holds it there: at three workers its
7 GiB with no swap ran under real pressure, #3923) and no coverage. The macOS leg splits on its
own: three shards beside `python-suite`'s three, each
listing its own share of its own leg, and the shard plan holds every file in exactly one shard of
each. With `python-suite` on Ubuntu and 3.12, every
change that merges has run both operating systems and both Pythons. The security corpus is the exception: no shard collects it, so a pull request
runs it once, in `security`, on Ubuntu and 3.12, and breadth runs it each night on macOS on
3.13. The three shards take three of the five macOS runners the account runs at once (the free
plan's five), so a queue run still starts with two of them taken or missing. At five shards a run
held every one, and when the hosted `macos-26` pool ran thin (mostly 12 to 15 UTC and 19 to 22
UTC; 23 to 07 UTC almost never) a shard waited past its limit with no runner while the others had
passed, and the entry left the queue. At three the shards run about 29 minutes each (80 to 95
shard-minutes a run, measured on 12-01 and 12-02), inside the 50-minute limit.
Breadth's macOS jobs hold at most three at once
(`rails-macos` beside the `macos` leg, which runs one shard at a time with `max-parallel: 1`, or
beside `security-macos` and `planned-ids-macos`, which wait for it), so a pull request's run
beside a night's breadth always starts two of its shards, and the rest queue until breadth frees a
runner. Breadth queues behind a run that holds them all; its timeouts count only the minutes its
jobs run. The contract row "a-merge-run-may-take-every-macos-runner-and-breadth-leaves-it-some"
fails a merge tier that takes more than five, a macOS shard of more than two workers or of
`auto`, and breadth's macOS jobs holding more than three at once. Concurrent pull requests still
queue on macOS, and so does any job when GitHub's own macOS capacity is short: a shard of #5615's
run waited 31 minutes for a runner it never got, the first five with no other macOS job of the
account running.

### The suite's shards

Every suite leg runs in shards of whole test files, planned once per run by
`python -m tools.ci shards plan` (`tools/ci/shards.py`): in `merge.yml` by the `shard-plan` job,
and in `breadth.yml` by `freshness`. The plan is longest-processing-time greedy over per-file
seconds, heaviest file first into the lightest shard; a file with no record weighs the median.
`shards check` fails the run when a collectable file is in no shard or in two, so nothing is
dropped or run twice. Each shard downloads the plan, writes its own list with `shards list`
(which fails, writing nothing, for an empty shard: pytest given no selection collects every
test), and runs `pytest tests --shard-list FILE`, which collects from `tests` as a whole-suite
run does but imports only the files the list names (`tests/shard_list.py`). A breadth shard
records its list's digest as one of its inputs, so a result is carried only onto the files it
measured. Modules stay whole, so a module-scoped fixture is set up in one shard.

The plan leaves out `tests/rails`, which the `rails` job runs, and each file in `shards.JOB_OWNED`,
which the catalogue job named beside it runs by name: `tests/test_website_installer.py`, in `static`; `tests/test_npm_advisory_floors.py`,
in `rails-checks`; and the security corpus (the ten `tests/security` modules,
`tests/test_supply_chain_scanner.py` and `tests/test_supply_chain_gates.py`), in `security`.
`shards check` fails a plan that lists one, and a rail
(`tests/rails/test_each_tree_check_runs_in_one_place.py`) fails when a listed job is no catalogue
job or its command stops running the file, so a file left out of the shards never runs nowhere.

`shards check` holds the plan to files on every run. Each night `breadth.yml` also holds the
shards to test ids, as a net under it. Every suite shard passes `--shard-ids FILE`, which writes
each id the run collected, as many times as the run holds it (under xdist the controller writes
the list its workers collected, which xdist runs only when every worker's is the same), and
uploads it as `shard-ids-<leg>-<i>`; the randomized-order leg's two orders write the one file,
which then holds the later order's. For each suite leg, a `planned-ids-<leg>` job on that
leg's own runner and Python (its `PY` and setup-uv's, which `uv run pytest` collects on)
collects the planned suite (`shards universe` writes every file the plan covers, with the same
exclusions) and uploads `planned-ids-<leg>`. So a platform or a Python never reads as a
mismatch. `shard-union` then runs `shards union` over the four legs whose red is the run's
(ubuntu, macos, arm and random-order), which fails, naming each leg, on an id no
shard collected, an id the planned suite lacks, an id collected twice (by two shards or one),
an id the planned suite holds twice, an id file that is not text, and a shard or a planned
collection that uploaded no ids. It is red, never absent. The canary's shards are held to its
own collection by `shard-union-canary`, which, with `planned-ids-canary`, is
`continue-on-error` as the canary is: a red there is the next image's news, and `shard-union`
never reads the canary's ids. `planned-ids-macos` waits for the macOS suite, as
`security-macos` does, so it takes no macOS runner beside the suite's shards. The collections
run no test, so they are ordinary posture, and they run every night, since the unions read that
night's.

The per-file seconds come from #3948's telemetry record (see "CI telemetry" below): each file's
median first-attempt seconds over the leg's own reports in the three newest completed `main`
runs whose history the collector wrote, red ones included and cancelled ones skipped, on the
platform and worker count the leg's newest history recorded. It is the only source. Until the
first collected `main` run there is no record, and the plan weighs every file the same and says
so; that measured 1.29x on Linux and 1.33x on macOS on `main`'s run of d75e54a0, and lasts one
plan per leg. Only history the collector's own run uploaded is read: a `ci-telemetry.yml` run,
on `workflow_run`, on `main`, in this repository, whose history's first line names the CI run it
is read for. Any run, a fork's pull request included, can upload an artifact of the same name.
One run is not enough: a file's seconds swing with the runner it lands on (one file took
71-146 s over seven main runs), and replayed over those runs the median of three planned within
1.06x where one run planned up to 1.30x. Red runs count because their reports still time every
file they ran; reading green runs only froze the source for as long as `main` was red.

A file whose three runs differ by half its median or more weighs its 75th percentile over them
instead (`shards.WIDE`, `shards.typical`), so a file that swings is planned nearer its slow runs:
the slowest shard is what a run waits for. Over run 40112658197's three input runs,
`test_raw_durable_write_reds_the_gate.py` ranged 87% of its median and
`test_container_runtime_census.py` 51%, and each ran 24-32 s past its median in that run. The
plan's line says how many files weigh their percentile.

What no plan can balance is the runner itself. Over the same seven runs, all of one shard's
files together ran 0.66-1.52x their median on Linux and 0.70-1.95x on macOS, the whole
shard at once, as a slower host does. So each shard's log ends with "shard collection and
memory": each worker's collection seconds, its peak RSS at collection's end and over the run,
and the machine's CPUs, which shows a slow host for what it is.

Most of that is the host's CPU model. Over four main runs on Linux, a shard ran a median 1.09x
its plan on an EPYC 7763, 0.88x on an EPYC 9V74 and 0.71x on an EPYC 9V45, so two shards of one
run can finish about 1.5x apart on a plan balanced to 1.000x. Each report records its host's
model (`ci_cpu`), and the plan weighs its seconds by it: a model's factor is the median, over
the input runs' reports on that model, of what the report ran against what its files' plain
medians planned, and each report's seconds are divided by it before the median is taken. The
factors come from the three input runs only, never from the run being planned (`--run-id`), and
a report with no recorded model (one from before it was recorded, on macOS until #3923) weighs as it
ran. Replayed on one of those runs, judged with each shard's time divided by its host's factor,
this planned 1.10x where the plain medians planned 1.17x. In plain wall time no plan made in
advance can do better than the hosts the run draws, so the 1.15x bar is judged that way: each
shard's time divided by its host's factor, as the median over the newest five finished main
runs.
The durations only balance the shards: when neither source can be read, every file weighs the
same and the plan is still whole.

On `main`, `breadth.yml` keeps the plan. A breadth shard's list digest is one of its inputs, so
a plan made afresh each night, from durations that move a few percent, would hand every shard
other files, and the plan's digest would differ every night. Measured: two green `main`
runs a few hours apart planned 885 to 949 of each shard's files differently. So `freshness`
passes `--keep-from-main breadth.yml`, and the newest earlier `main` run's plan is reused for
every leg it still plans whole: the same test files, in the same number of shards. Any change
to the set of test files, or no readable earlier plan, plans afresh from the durations. The
plan is kept for a week, so the next night can read it. Off `main` nothing is reused, so no
earlier plan is read. `merge.yml` plans afresh on every run: nothing there is carried.

### `breadth.yml`

The rest of the platform breadth runs nightly (09:37 UTC), on dispatch, and on a rehearsal
tag's push, which is how a release measures its commit ([the release tags](#the-release-tags)):

- **`freshness`** runs first. On `main` it reads the newest `breadth-evidence-<sha256>` record
  of an earlier `main` run, refuses it unless its bytes hash to that digest, and follows a
  carried entry once, to the run that executed it. Every record a run holds is read (a rerun
  of failed jobs adds one per attempt, listed across every page and ordered by artifact id),
  and a measured red beats a later attempt's green on the same inputs. A key whose newest
  entry measured nothing (a shard that wrote no entry, a green whose issue could not be read)
  is looked for in older records, so a red behind it is still carried. A run with no record
  (cancelled, or its report wrote none) is skipped. A key whose carried origin cannot be read
  is left out, and its shard runs. When there are no earlier results, every shard runs. It
  also publishes the run's night: the date of the 09:37 UTC slot at or before the run's
  `created_at`, which every attempt of a run keeps.
- **The legs that may carry:** the rails on macOS 26 on 3.12, with breadth's one whole-tree
  `harness scan` (its outcome is the leg's with the rails'), and `collection-parses`: one
  whole-suite collection in one process with `tests/collection_parse_guard.py` loaded, red on any
  parse named as a file under the source index's roots, or of a whole `.py` file under them,
  while pytest collects, except by pytest's assertion rewrite and Hypothesis's own constants
  scan. It collects and runs no test, and no rail is security-marked. Each reads its own
  runner's image, architecture and toolchain, and on `main` it skips pytest and carries the
  earlier result, red or green, only when every input matches.
- **Legs that run every night:** the suite on Ubuntu 24.04 on 3.13, on macOS 26 on 3.12 (six
  shards, two at a time), and on Ubuntu 24.04 on arm64 on 3.13; the security
  corpus on Ubuntu 24.04 on 3.12 and on macOS 26 on 3.13, a canary on the next Ubuntu image
  (advisory), the randomized-order leg, the installer smoke, and the dependency audit.
  `NON_REUSABLE` in `tools/ci/breadth_evidence.py` names them. The suite legs
  are here because the suite runs the security-marked modules, and a security result is never
  carried from an earlier night: each runs every night, which costs runner time and nothing
  else. The canary differs from the ubuntu-24.04 leg
  only in image and Python, so a red is the new image's: pytest keeps its own temporary
  folders, since `RUNNER_TEMP` sits under the runner's home, where the suite's home guard
  refuses a test's folders and paths print as `~/...`.
- **No leg runs under the coverage tracer (#5846):** breadth's coverage leg, the suite a fifth
  time under `--cov` on `python-suite`'s runner and Python, was red on 26 of 41 nights, on time
  bounds the traced run missed and tests every untraced leg passed, and nothing gated on its
  number. A job may still measure the suite (the selection map is built from a traced run), but
  only as `continue-on-error`, so its red is never its run's
  (`tests/rails/test_supply_chain_tree.py`).
- **The union check** also runs every night: a `planned-ids-<leg>` collection for each suite leg,
  on that leg's runner and Python, and `shard-union`, which holds each gating leg's shards to it,
  each test id once, and `shard-union-canary`, the canary's, advisory as the canary is (see "The
  suite's shards").
- **`report`** runs last, whatever the legs concluded. It writes the record (canonical JSON) as
  the artifact `breadth-evidence-<sha256>`, kept 90 days, and puts the digest in the summary. It
  keeps one issue per red leg, titled `breadth: <leg> is red`, and reads only what the workflow's
  own bot wrote on it. One search, every page of it, finds all the bot's open `breadth: ` issues,
  and the report matches them to legs by exact title; GitHub calling the results incomplete, or
  pages that hold fewer issues than it counted, is unreadable. Each red adds its inputs to the
  issue. A green on inputs that differ from every red's closes it. A green on any red's inputs is
  a flake: it is added to the issue, does not close it, and the record keeps the leg red. A rerun
  of the run produces one, whatever the clock says, because it keeps the run's night. So does a
  later night of the security corpus, the canary or the randomized-order leg while none of their
  recorded inputs has changed: they stay red until a change of input, or until the issue is closed
  by hand. The randomized-order leg's seeds are no input (its entries keep them beside their
  inputs), so a green on the next night's seeds keeps its issue open. The installer smoke and the
  audit record the night as an input, because their outside state moves daily, so for them the
  next scheduled night is a changed input. It holds `issues: write` and writes issues only on
  `main`.
- **A shard that writes no entry is red,** never absent. Its runner was lost, or it failed
  before it recorded anything. It ran on no inputs, so its red never hides the inputs an
  earlier red ran on, and no later run carries it: the next run looks past it to the shard's
  last measured result.
- **When the issues cannot be read,** the report says so once, with gh's own error, and fails.
  No leg is red for it: every green keeps its green, marked `unsettled`, which no later run
  carries, and a red it measured stays a red. The record is still written, and no issue is
  opened, updated or closed. The issues step tries every leg, and fails at the end naming each
  one it could not write.

A record satisfies a release alone only when it holds every shard, none of them carried, and
all of them green and measured.

### Off `main`, nothing is reused

On a tag or a release branch, no earlier result is read or carried, and no leg issue is read.
`previous` writes an empty map and reads no earlier run (the `freshness` job still asks the API
for its own run's `created_at`, for the night), every `decide` says run whatever map it is
handed, the one leg that may carry downloads the map only on `main`, and every leg executes on every
dispatch. `report` reads none of `main`'s leg issues off `main`, so an open issue there can
neither turn a tag's green into a flake nor, by failing to load, pin it red. The record a
release reads is what that dispatch measured.

"Main" is the full ref, `refs/heads/main`: every command is handed `$GITHUB_REF`, never the
short `$GITHUB_REF_NAME`, which is `main` for a tag called `main` too.

Why: the reuse on `main` rests on the leg issues, which hold every red's inputs and turn a
green on them into a flake. Off `main` no issue is written, so reuse there had to rebuild that
memory from earlier records. Each round of that (blind keys, a window over a tag's own runs
and `main`'s, a check of the never-reused legs against every red in it) opened a new way for a
red to come back green, or for a key to stay blind across dispatches. A release is rare and
the full breadth is affordable for it, so off `main` it is measured, not reconstructed.

Every entry and every record names the run attempt that wrote it (`attempt`, from
`GITHUB_RUN_ATTEMPT`). Four rules hold within one run:

- **A key is held to the attempt its job last ran in.** On any rerun, on `main` too, `report`
  reads the run's jobs across every attempt (`jobs?filter=all`; each leg's job is named
  `breadth-leg <key>`). A rerun lists each job it did not repeat again under the new attempt, a
  copy with the same runner and start as the row it ran as, so a job is held to the attempt it
  last ran in, not the attempt it is listed under (`ran_in`; `filter=latest` lists every copy
  under the newest attempt, which read a leg the rerun left alone as stale). A rerun's entries
  are the newest of each name across attempts, so a shard that wrote none in the attempt it last
  ran in would be stood in for by an older one. A key is red, marked `shard_job`, when its job did
  not succeed in the attempt it last ran in, ran in a later attempt than its entry names, or is
  not listed in the attempt being reported. When the jobs cannot be read, or do not reach that
  attempt, every key is red.
- **A red stays red on a rerun.** Off `main`, on attempt N > 1, `report` reads the run's earlier
  attempts' records. A key red on any of them is red on this one, whatever its inputs, marked
  `red_on_an_earlier_attempt`. Without a record of each of attempts 1 to N-1, by the attempt
  each names, what a missing attempt measured is not known, so every key is red, marked
  `earlier_attempt_unread`.
- **A release refuses a gap or any red.** `satisfies_release` takes every record of the run and
  the run's newest attempt, read from the run itself. It accepts the run only when there is a
  record of every attempt from 1 to the newest, the newest attempt's record satisfies a release
  alone, and no attempt recorded a red. An attempt that measured a red and wrote no record
  (cancelled, a failed upload, still running) is a gap, so the run is refused rather than
  accepted on an older attempt's green.
- **An attempt no runner took a shard on is set aside for it.** GitHub can end a job before any
  runner takes it: cancelled, with no step and no runner (`verdict.never_acquired`). The shard ran
  nothing, so "Re-run failed jobs" may run it, and off `main` its red on that attempt is none.
  Every attempt a runner did take it on must be green, and so must the newest. The proof is that
  attempt's own job list, read by `report` and again by the release gate, never a record: a shard
  a runner took and lost leaves the same record and stays red, and so does every red of an attempt
  whose list can't be read. A rerun also runs what waits on the lost shard, so a shard green
  before may be the one no runner takes. `shard-union` is skipped while no runner took a shard it
  reads, and is set aside with it. A run with an attempt set aside passes over no one-order flake.
  A run can be filled for seven days, which is how long its shard plan and its shards' entries are
  kept.

A re-dispatch is a new run, and so a new measurement: dispatch 1 red, then dispatch 2 green,
gives dispatch 2 an all-green record. Whether a release may proceed while an earlier dispatch
of the same commit was red is the release gate's question (#3911), not this workflow's.

### The rows that hold it

`tests/rails/test_ci_contract.py` holds each of these with planted violations:

- `merge.yml` runs on every push to `main` and on no other push (no `**` or other branch, no
  `branches-ignore`, no bare `push:`, no tag, no negated branch, no path filter) and never
  cancels a `main` run, at the workflow or the job level. The suite's shards are the one
  exception: a running shard is never cancelled, but a newer push's waiting shard replaces an
  older one's, which reads red (see "A burst of merges");
- `python-suite-macos` runs `python-suite`'s split in the same tiers, and on every push to
  `main` exactly when `python-suite` does: the same pytest words but the worker count and the
  report path, its own shard of its own leg's plan, the same shard count, the same job and step
  env, the same working directory, and no `PYTEST_ADDOPTS`;
- `tree-check` runs the previous commit's copy, read-only;
- no `macos-14` leg anywhere (any size or case, in `runs-on` as a string, a list or a
  `{group, labels}` mapping, an expression's quoted literal, or any value of the matrix it
  names, or a catalogue entry's platform), and no coverage on a push or pull request: per
  command, one that names `--cov` or `--cov=…` measures coverage, and nothing else does, because
  the addopts measure none; no change- or merge-tier entry passes `--cov`;
- every pytest step that runs the suite names its worker count with `-n`, in a workflow and in a
  change- or merge-tier entry: a step that names no path, or names only `tests`, as every shard
  does. A step that names its own files runs in one process, pytest's default;
- every suite shard runs its share of its run's one plan: one job plans every leg and checks the
  plan, and each breadth shard waits on that job, downloads the plan, lists its own leg's shard of
  N (its matrix size, as the plan names it) and runs pytest over `tests` with that
  `--shard-list`; each suite entry of the tiers reads the plan (`shard-history`), lists its own
  leg's shard of its shard count, and `merge.yml`'s plan names its leg with that count;
- no step that runs the suite keeps pytest's temporary folders under the runner's home: no
  `--basetemp` and no `TMPDIR` under `RUNNER_TEMP`, the workspace, `$HOME` or `~`;
- no workflow command, and no change- or merge-tier entry's step, passes `--no-cov`, which would
  only undo a default that is not there;
- `freshness` first and `report` last;
- `NON_REUSABLE` matches the jobs, holds every leg that runs security-marked tests (the suite
  included), and no leg in it carries an earlier result;
- the evidence is named by its digest and kept 90 days;
- `report` writes only issues, and only on `main`;
- every breadth shard records what it ran: every job but `freshness` and `report`
  is a leg writing entries under one key no other job writes, its `decide --key` is that key,
  and the keys with their matrices' shard counts (every dimension, no `exclude`) are `SHARDS`;
  a managed Python is installed before `uv python find`; a crashed decision runs the shard;
  every `--tree` is the checkout's or freshness's with no fallback; the served installer is
  never hashed from a `curl … | sha256sum` pipe (continued lines joined), and an unreadable one
  exits red after its inputs are written; the installer smoke and the audit record freshness's
  night, read from the run's `created_at` and tied to the cron slot;
- off `main` nothing is reused: `freshness`, every `decide` and `report` pass the full ref
  (`$GITHUB_REF`); every `decide`, `ran` and `report` pass the run attempt; every leg's job is
  named `breadth-leg <key>`; no never-reused leg downloads `freshness`'s map, and a tree-keyed
  shard downloads it only on `refs/heads/main`;
- `collection-parses` runs one pytest command, word for word:
  `--collect-only -qq -n0 -p collection_parse_guard tests` and its JUnit report, and no
  `PYTEST_` variable reaches it from an `env` or a `run`. Without the guard, or over part of
  the suite (a narrower path, an `--ignore=…`, a `-k`), it would be green on a parse it never
  saw;
- every workflow that runs on `pull_request` has its run cancelled when the pull request closes:
  the row evaluates each workflow's group on a pull request's run and the canceller's on its
  close, merged and unmerged, from this repository and from a fork, and holds them equal with
  `cancel-in-progress`. It also fails a workflow with no group to join, a canceller job whose
  group a merge's push to `main` would share, and a canceller that runs anything, holds a
  permission or runs on any other event.

The rows check the edits a maintainer plausibly makes: a respelled flag, a new leg, a moved
condition, a fallback added for convenience. They do not evaluate expressions or shell, so a
deliberately adversarial rewrite (a coverage flag assembled from variables, a hash computed in
a helper script) can pass them; review is what holds those.

## CI telemetry

Every record of CI history, per run and per test, is written by one component in one versioned
schema: `tools/ci/telemetry.py` (`python -m tools.ci telemetry`), run by `ci-telemetry.yml` from
main's own code. Nothing else writes durations, first results, reruns or quarantines, and
the shard planner and the weekly report read it.

- **`collect`** runs when a CI, Merge or Breadth run completes. It counts only main's own runs: a
  CI or Merge run of a commit landing on `main`, and Breadth's scheduled or dispatched run on `main`, from this
  repository. It also counts Merge's run on a merge queue commit for `main` (`merge_group`): its
  branch must be the queue's ref, `gh-readonly-queue/main/pr-<number>-<40 hex>`, read whole
  (`telemetry.QUEUE_REF`), and the workflow's `branches:` and `if:` let it start by that prefix.
  It decides that from the run itself before it lists any artifact, and the job's
  `if:` holds the same rule, so a pull request's run starts no collector and is never collected.
- **A queue run** (version 7) tests what is enqueued for `main`: `main`, the entries ahead and
  one pull request. Its commit reaches `main` only when its group is not torn down, so its run
  line's `queue` names the pull request: the number from the ref (the run lists none) and the
  head the API gives at collection, null when it can't be read. Every other run's `queue` is
  null. The fetch lists `merge.yml`'s queue runs by their event, since no branch filter names
  them, and so does the shard planner, by when each was made among `main`'s own. Their seconds
  and their flakes count as any run's; only the flaky-tests job's close waits for proof (below).
  It writes `history-<run>-<attempt>.jsonl`: a first line naming the schema and its version,
  with the facts only the Actions API knows (queue delay, setup, time to the first failed job,
  verdict time, runner-minutes, cancelled work, artifact volume, schedule lag, one entry per
  job), then one line per job record the attempt uploaded, then one line per test case of that
  attempt's junit reports.
- **Where the reports are.** An artifact named `junit-*` is one report, named as the artifact.
  merge.yml uploads each entry's reports folder as `reports-<slug>-<attempt>`, and each
  `junit-*.xml` directly in its `reports/` (or at its root) is one report, named as the file:
  `junit-test-shard-1` either way. Nothing else in it is read. Two entries can write one file
  (ui-quality's vitest wrote `junit-web-unit.xml` until #5529), so a report two differently named
  artifacts hold is read from each, named `<report>@<artifact>`, and neither hides the other. An
  artifact uploaded twice under one name is read once, from the lower id. Such an archive is downloaded up to
  128 MiB, since it holds the entry's Playwright output too, and each report in it is still read
  up to 8 MiB. A rail (`tests/rails/test_ci_telemetry_schedules.py`) holds every junit upload of
  a collected workflow to a name the collector reads (`telemetry.REPORT_ARTIFACT_PREFIXES`): the
  flip renamed merge.yml's to `reports-*`, which the collector did not read, and every shard
  plan since weighed every file the same.
- **A tested push's suite.** A push whose tree a green pull request run already tested runs
  only the always-run jobs. Its history also takes the first attempt of that run, the one
  `tree-check` names, by the same rules (`tree_tested.decide`, with the pushed commit's parent as
  the commit it replaced): exactly one pull request into `main` merged as the pushed commit, its
  head with the pushed tree and holding that parent, its base never changed, and every run on
  that head green on its first attempt. The run must also be a `merge.yml` pull_request run of
  this repository, on that head. So a run on an older head, a fork's run, and an unmerged pull
  request's run are never read. Its test lines carry its own run id, attempt and head, for each
  report the push did not upload itself, and the run line's `tested_by` names the run, the pull
  request, the head and the tree. Each job record that run's first attempt uploaded is a
  `tested_record` line after the push's own record lines: the run and attempt it came from, then
  a record line's fields. So a flake the merge verdict passed on that run, Playwright's too, which
  no junit report carries, is in main's history. It's null, with neither its test lines nor its
  record lines kept, when no such run was found, or its reports or its records could not be read;
  the job's log says which. The collector reads pull requests and their events for it, as
  `tree-check` does.
- **A first result is never replaced.** Each attempt is collected on its own: from that
  attempt's own start, end and conclusion, its own jobs, and only the reports uploaded between
  its start and its end. So attempt 1's file keeps the first result even when it is collected
  after a rerun, and a rerun's file sits beside it, never over it. Jobs and artifacts are listed
  page by page against the API's count; a listing that comes up short writes nothing.
- **Where each test ran.** Each pytest process records, on its first test case, its platform
  (OS, machine and Python) and its number of xdist workers (`tests/run_facts.py`), and every test
  line of that report carries them. The planner keeps one platform's and one `-n`'s seconds
  apart, so a leg that moves to another `-n` plans from the first run that recorded it. On Linux
  and macOS it also records the host's CPU model (`/proc/cpuinfo`'s, or the
  `machdep.cpu.brand_string` sysctl), and the run line's `cpus` maps each report to it (null
  where none was recorded), which the planner weighs seconds by.
- **Versions.** Version 3 added the run line's `cpus` and nothing else, version 4 the job
  record lines and nothing else, version 5 the run line's `tested_by` and nothing else, and
  version 6 the tested run's `tested_record` lines and nothing else, and version 7 the run line's
  `queue` and nothing else. The planner, the report and
  the parity check read versions 1 to 7, so a history kept from before reads as one whose reports
  recorded no CPU model, whose run carried no job records and that no pull request run's suite or
  records filled in, and they refuse anything newer. The planner and the parity check read test
  lines alone; the report checks a `tested_record` line's shape and counts it in no figure, and
  refuses one in a history before version 6.
- **Artifacts are data.** An archive over 8 MiB (128 MiB for a `reports-*` one) is never
  downloaded, a report is read in memory up to 8 MiB, a report that is not UTF-8 or declares a
  DOCTYPE anywhere is refused, and nothing is extracted or run. A report that cannot be read fails the collection and writes nothing. The
  planner reads a history line by line, each line within 1 MiB and the whole within 256 MiB.
- **One line bound.** Every reader (the weekly report and its fetch, the planner, the parity
  check) refuses a whole history with a line over 1 MiB, its line break included
  (`telemetry.MAX_LINE_BYTES`, which each of them reads), so the collector writes none: a line
  that would pass it fails the collection and writes nothing.
- **`slots`** runs daily on its own schedule, because a scheduled run that never starts fires no
  completion event. It writes one line per slot each scheduled workflow was due in the last
  eight days: `ran` (with its lag), `pending` (no run yet, and the next slot has not come), or
  `missed` (the next slot passed with no run for this one). A slot before the workflow existed
  was never due, and a disabled workflow's slots say `disabled`. Scheduled runs here start
  hours late (one workflow's last ten nights: 239-469 minutes), so a slot is called missed only
  once the next one has passed.
- **Timely or best effort.** So a scheduled workflow whose result a gate or a report reads by a
  time is timely: an event that is not its cron starts it, a run it reads finishing or a pull
  request, and its cron stays as the fallback. Every other one is best effort, and a person reads
  what it finds whenever it runs. `tests/rails/test_scheduled_workflows_run_on_their_event_tree.py`
  classifies each scheduled workflow, a timely one with its event and a best-effort one with why
  nothing waits on it, and fails a scheduled workflow it does not hold and a timely one its event
  does not start (#5850).
- **Kept 90 days.** One main run's history measured 49 MB as JSON lines and 2.7 MB compressed,
  about what its junit reports take. The junit reports stay at 7 days: the history holds every
  figure they give, so 90 days of both would double the storage for nothing. At the 59 main CI
  runs measured in one busy week and one Breadth night a day, 90 days is about 860 histories,
  roughly 2.3 GB compressed.
- **The diagnostic rerun:** `rerun_result` is read from the `rerun_result` property `run-job`
  writes on each failed case it reran: `flake` or `repeated failure`, null for a case it did not
  rerun. Any other value, or one on a case that did not fail first, fails the collection.
- **Each job's record** (schema version 4): each test-stage entry uploads its job's record, the
  one `run-job` writes, as `ci-record-<key slug>-<run>-<attempt>`, and each record the attempt
  uploaded is one `record` line after the run line, by key: the job's `result`, its `rerun` (each
  failed test with the diagnostic rerun's word for it, null when it was not classified) and its
  `quarantined` failures. It is the one place every runner's classification lands: Playwright
  classifies from its own report, and no junit report carries its word. A line of its own holds
  each record within the line bound however many jobs failed, where one line holding them all
  would pass it in a run with several thousand failed tests and lose the whole run to every
  reader. A record archive over 2 MiB is never downloaded; it must hold one `.json` file within a
  record's 1 MB, which `verdict.from_job_records` reads, in memory, and the record must be this
  run's and this attempt's, in the artifact its own key names. Anything else fails the collection
  and writes nothing, as an unreadable report does, since a history with fewer records would read
  as reruns that found less. So a job whose record passes 1 MB (several thousand failed tests:
  `run-job` does not yet hold its record within it, and `verdict --records` refuses the same
  record) leaves its run with no history. A run that uploaded no record has no record line.
- **The environment marker** (schema version 2): `environment_failure` is true when the case
  failed or errored with the exact words `ENVIRONMENT, NOT POLICY` in its failure's message or
  text, the suite's way of naming a red the environment caused rather than the code under test
  (the browse proof's page that stayed detached), and false for every other case. Version 2
  adds that field and changes nothing else: the report and the parity check read version 1 too,
  as histories without it, and so does the shard planner.
- **Not yet recorded:** a test line's `quarantined` is #3947's (a job's quarantined failures are
  on its record line), `cache_hits` is #3909's, and `worker` and `position` are #3949's. No API
  reports them, so they are null, never guessed.

`tools/ci/report.py` (`python -m tools.ci report --history <folder>`) reads only that schema
and fails (exit 2) on a file in another schema or a version it does not read, and on a folder
that does not exist; an empty folder is reported as no history. It prints the same table in a terminal
and to the job summary, and `--json` writes the figures.

It reads 90 days of history, about 860 files of about 49 MB each, without holding any of them:
first every file's run line, to find the window, then the test lines of the runs inside it, one
run at a time and one line at a time. A line over 1 MiB, or a file over 256 MiB, fails the
report; a file outside the window is read for its run line alone. Each run's outcomes are folded
into each test's figures before the next run is read, and a test's seconds are kept as each
distinct value with the number of runs that took it, so the percentiles are exact and what a
test takes grows with how many distinct seconds it records, never with its runs. The reader
that held every record took 1.1 GB for 4 main-sized runs.

The figures:

- **the window:** the 90 days up to the newest run. While less than 90 days exist, it states the
  exact window it read, and `window.mature` stays false, which keeps the 90-day replay and
  maturity checks off;
- **flake rates**, from first results: a first failure that a rerun then passed (a later
  attempt that passed, or a `rerun_result` of `flake`; a `repeated failure` is not one), over
  the test's runs, rated only from 10 runs up. Two records of one test in one attempt count once.
  A skip or an expected failure is not a run;
- **what the reruns found**, from each history's job record lines, of each run's lowest attempt
  as for first results: every test the diagnostic rerun classified, with how many job records
  found it a flake and how many a repeated failure, and the jobs that did, most flakes first,
  then most repeated failures, the first 20 in the issue and all of them in `report.json`. It
  counts every runner's word, Playwright's included, and says how many of the window's runs
  carried any records. A history of an older version carries none, and a record line in one, or
  one not in its shape, fails the report;
- **durations:** each test's p50 and p99, the 20 slowest, and the week-over-week trend;
- **the quarantine:** every entry of `tests/quarantine.toml` (`--quarantine` reads another list),
  with its issue, its assignee, its expiry and the days left, soonest first, and its reruns
  (`--reruns`, below): how many of its ten rounds it failed. On its date an entry has expired,
  as the suite reads it, and the report flags it. A missing list is an empty quarantine; an
  entry, or a reruns file, not in its shape fails the report;
- **browse-live's environment quarantine:** each of the newest 5 head commits of main that
  measured the browse proof, newest first, quarantined when a `junit-browse-live` line carries
  `environment_failure`. One head is one observation, so a rerun cannot inflate the rate: of a
  head's runs and their attempts the newest that was not cancelled counts, and when it measured
  no browse-live line, or only version-1 lines, which cannot say, the head is not observed and
  no older run stands in for it. 3 of 5 quarantined is a recurrence: flagged in the issue, and an
  error annotation in the log. These are the rules of the tracker workflow this row replaced,
  except that the tracker also counted pull-request heads, and the history holds main's pushes
  only. Fewer than 5 observed heads give no rate;
- **scheduled runs:** from the newest slots file, each workflow's slots that ran, with the median
  lag, and every missed or pending slot as a line of its own.

It reads the folder's files named `history-<run>-<attempt>.jsonl` (`history-\d+-\d+\.jsonl`) and
`slots-<time>.jsonl` (`slots-[A-Za-z0-9_.:-]+\.jsonl`), and the members so named at the top of
every archive in it, in place: the fetch below keeps each archive as it was downloaded, and a
member is unpacked in memory, line by line, within the same limits, never to disk. A member named
otherwise, under a folder, or whose name its archive holds twice is not read, and an archive that
is not one fails the report.
`--issue-repo` writes the weekly issue: it edits the one open issue titled "Weekly CI health"
that the workflow token's account (`github-actions[bot]`) opened, or opens it once. It looks in
the issues listing, not in search, which lags behind a new issue, so two reports in a row edit
one issue; two such issues (a race) edit the older and name the other in a warning. Anyone's
issue of that title is left alone. The body stays under GitHub's limit, cut with a line naming
the run whose summary and `report.json` hold the rest.

`tools/ci/parity.py` (`python -m tools.ci parity --history <history-run-attempt.jsonl>`) reads
one attempt's history, from the `telemetry-history-<run>-<attempt>` artifact, and compares the
test node ids `python-suite` ran (its `junit-test-shard-*` reports) with those `python-suite-macos` ran
(`junit-test-macos-*`). A skipped case counts as run on its side, since it was collected there.
It names every id only one side ran and exits 1 when there is one, and exits 0 when the two sets
are equal. An id one side ran more than once is named but is no difference. It exits 2 on a file
it can't read: missing, empty, not JSON lines, another schema or a version it does not read, a
line over 1 MiB or a whole over 256 MiB, or no report of one side (a push whose tree was already
tested runs no `python-suite-macos`). It reads only the file it is given, and no workflow runs it yet.

### The weekly report

`.github/workflows/flake-report.yml` runs Mondays at 08:13 UTC, a slot no other workflow takes,
and on dispatch, one run at a time and never cancelled:

- **`rerun`** runs every test the quarantine lists ten times (`python -m tools.ci
  quarantine-rerun`): one pytest process a round over every listed test, each with its JUnit
  report, within 25 minutes. A quarantined test is marked an expected failure, so its failure
  reports as one and counts as a failure; a round that ran nothing (pytest refused its arguments,
  or the suite refused the list) or ran out of time counts each test as not run, never as
  passed. It runs the repository's own tests, so it holds `contents: read` and no write token,
  and hands on only the JSON tally.
- **`report`** holds `contents: read` for its checkout, `actions: read` for the record, and
  `issues: write` for the one weekly issue, which it writes only on `main`. Its token reaches the
  fetch step and the report step alone. It runs whatever the reruns concluded, and says "no
  reruns" beside each entry when they did not run.
- **The fetch** (`tools/ci/fetch.py`, `python -m tools.ci fetch`) lists the collector's runs on
  main in the last 91 days and keeps those that are the collector's own and succeeded; of each
  run's artifacts it takes only the one that run uploaded, on main, in this repository,
  unexpired, named `telemetry-history-<run>-<attempt>` or `telemetry-slots-<run>`, within
  32 MiB as listed and as it arrives. These are the checks the shard planner makes
  (`telemetry.collector_run` and `telemetry.upload_refusal`, one copy of each). A history
  archive is kept only when it holds `history-<run>-<attempt>.jsonl` alone, whose run line names
  that run and attempt, a counted run (a `merge.yml` push to main, or a scheduled or
  dispatched Breadth run on main), and a run its own workflow's listing shows with that attempt. The fetch
  keeps the newest slots archive and every history in the window, one download at a time, in one
  stored archive, `window.zip`, beside `fetch-status.json`, how it was built. Every collector run
  and artifact it skips is in the status's refusals with the check that refused it.
- **Archives are read in place.** Neither the fetch nor the report unpacks anything to disk or
  runs anything an archive holds: `window.zip` holds the collector archives as they arrived, and
  each is read inside it. A member that is absolute, holds `..` or a folder, or is a link is
  refused and named in the log (`telemetry.member_refusal`), and so is a collector archive past
  32 MiB; a window of more than 2,000 members or 6 GiB, or holding a name twice (a member is
  opened by its name), is refused whole. The window being built stops at both caps, keeping the
  manifest's place, and never takes a name it holds.
- **The carried window.** Each history costs two calls of the job token's, which GitHub allows
  1,000 an hour for the whole repository, and 90 days are about 860 histories. So the report job
  uploads `window.zip` alone as `flake-report-window` (stored, since its archives are compressed
  already; kept 15 days, so one missed week is survived), with `fetched.json` in it naming the
  collector run each history came from. The next run reads the run that uploaded the artifact
  through the API, by the id the artifact names, and takes it only when that run is this
  workflow's own scheduled or dispatched run on main, and the artifact holds `window.zip` alone;
  otherwise the window refills from the record within the budget. Every carried history is
  checked again as a fetched one is: its collector run must still be listed as the collector's
  own, and its run line shown from its own workflow's listing. One that fails, or whose
  `fetched.json` entry is not in its shape (no time with its zone, say) is dropped, and fetched
  again while its collector run is listed. One whose day is before the window's and whose
  collector run the listing no longer holds has aged out: it is counted as aged, neither dropped
  nor refused. Only the collector runs the window does not hold are fetched: about 70 a week.
  Which artifact a workflow carries, whose run is trusted to have uploaded it, and which events
  may have started that run is a fixed table in `tools/ci/fetch.py` (`CARRIES`, `--carry`), never
  a name a run passes: the weekly report's `flake-report-window`, from its schedule or a dispatch,
  and the daily flaky tests' `flaky-tests-window` below, from those or a `workflow_run`.
- **Refused before the download.** A history archive's name gives its run and attempt; when no
  counted workflow's listing shows them, it is refused by its name and never downloaded (the
  deleted `ci.yml`'s histories, until they leave the window). The same check runs again on what
  is downloaded.
- **A budget.** Before each history the fetch reads how many calls the token has left
  (`rate_limit`, which costs none) and stops at 200, so the other workflows keep theirs; a count
  it cannot read is a spent budget, and the status says so. It fetches newest first, warns how
  many it left, and the next run fetches the rest.
- **The record.** The issue states the exact window it read, how many of the 90 days and runs
  it holds, whether the carried window was kept or why it was refused, and how many histories
  were carried, dropped on the recheck, fetched, refused and left for the next run, with the
  first 20 refusals (each as code, since it can quote an archive's names).
- **No durations cache.** The shard planner reads the record itself (#4778), so this workflow
  refreshes nothing for it.

### The flaky tests' issues

The verdict passes a pull request run whose only failures are flakes, so a test can flake on
every run and still merge. `.github/workflows/flaky-tests.yml` runs when CI telemetry's scheduled
run finishes green on `main`, daily at 11:23 UTC as the fallback (a slot no other workflow takes),
and on dispatch, on `main` only and one run at a time. It listens to CI telemetry's runs on
`main`, so each of them starts a run whose job skips, with no runner, unless it is the scheduled
one; the one-at-a-time group is the job's, since a skipped run queued in the workflow's group
would cancel the run pending there. It keeps one issue
for each such test (`tools/ci/flaky_issues.py`, `python -m tools.ci flaky-issues`). It is a
workflow of its own so the collector holds no write.

- **The window.** `python -m tools.ci fetch --days 15 --carry flaky-tests` builds the last 14
  days of histories, a day of slack, as the weekly report's fetch does, from the window the
  previous run carried: that run uploads `window.zip` alone as `flaky-tests-window`
  (stored, kept 3 days, and only once its fetch succeeded), and the next run checks every history
  in it again and fetches only the collector runs it does not hold, about 25 a day. Fetched afresh
  every day, the 15 days were about 740 histories, twice the token's hourly calls, and the job ran
  out of its 20 minutes in the fetch. A flake is a failed test a job
  record's rerun classified `flake`: the run's own records, and a tested push's pull request
  run's (`tested_record`, version 6). Each counts once per test, run and attempt.
- **Opening.** A test with 2 or more flakes in 7 days has one issue, titled `Flaky test: <id>`
  (past GitHub's 256 characters, cut, with the id's digest after it) and labelled `flaky-test`.
  Its open issue is edited; or, when it was closed and 2 flakes came after that, the fix did not
  hold and it is reopened; or one is opened. Never two for one test.
- **Closing.** An open issue whose test had no flake in 14 days is closed with a comment, but
  only when the window holds all 14 days: the fetch left no history unread (none left, refused
  or dropped), the oldest history is 14 days old or more and the newest at most 2. A window the
  collector stopped filling closes nothing. A pull request that says `Fixes #N` closes it
  through GitHub.
- **Queue runs.** A merge queue run's flakes count as any run's, so they open, edit and reopen
  issues and keep one open: each only asks a person to look. A close stops people watching, so a
  queue run's history counts toward the 14 days only once its commit is on `main`: `main` is it
  or holds it, as the API's comparison of the two says (`identical` or `ahead`), read only for a
  history that would widen the span `main`'s own histories give. A commit that can't be read is
  not on `main`.
- **Only its own issues.** An issue is the job's when `github-actions[bot]` opened it, it carries
  the label, its title is one the job gives, and it is no pull request. It lists them through the
  issues API, never search. Every other issue is never edited, reopened, closed or counted.
- **No log text.** A body holds the id, in a fence longer than any run of backticks in it, the
  counts, and each flake's day and run link. Nothing else of a history reaches it.
- **Its token.** `contents: read`, `actions: read` for the histories, and `issues: write`, an
  audited write.

### The CodeQL alerts' issues

Under the merge queue a queue commit is judged with its pull request's head's CodeQL analysis,
which sees neither what merged after the head's verdict nor what was queued ahead of it. A
dataflow that only two pull requests bring together (one a source, the other a sink) can reach
`main` with no analysis having seen it. `.github/workflows/codeql-alerts.yml` makes that gap
minutes long: it runs when GitHub's CodeQL analysis of `main` completes (default setup's dynamic
workflow, matched by its run's path, with `branches: [main]` so no candidate's run starts it),
hourly at :11 UTC behind that, and on dispatch, on `main` only and one run at a time. It keeps
one issue for each new alert (`tools/ci/codeql_issues.py`, `python -m tools.ci codeql-issues`).

- **What counts.** Each code-scanning alert open on `refs/heads/main` made on or after
  2026-11-01, the day before main's merges could first be queued. The alerts open before that
  are main's known ones, which no queue brought.
- **One issue an alert.** An alert with no issue has one opened, titled
  `CodeQL alert #<n> on main: <rule>` and labelled `codeql-alert`. An alert open again (fixed or
  dismissed, then found again) has the newest of its closed issues reopened. Two open issues of
  one alert keep the older, and the run warns with the other's number.
- **Closing.** An open issue whose alert is no longer open on `main` is closed, with a comment that
  says whether it was fixed or dismissed (and the dismissal's reason). That happens only when
  every alert was read: a listing past ten pages closes nothing.
- **Only its own issues.** As for the flaky tests: `github-actions[bot]` opened it, it carries the
  label, its title is one the job gives, and it is no pull request. Every other issue is never
  edited, reopened, closed or counted.
- **What a body holds.** The alert's number and link, its rule and severity, the file and line of
  its most recent instance, and that instance's commit with the pull request that merged it
  (`commits/<sha>/pulls`). When a queue merged several at once, the alert may have come with an
  earlier one. Nothing of the alert's message or the code it points at is copied in; each field is
  one line.
- **Its token.** `contents: read`, `security-events: read` for the alerts, and `issues: write`, an
  audited write. No environment and no secret; it checks out `main`'s own tree without keeping
  its credentials, and runs nothing a candidate wrote.

## The selection map

`tools/ci/selection_map.py` (`python -m tools.ci selection-map --data <coverage database>
--commit <sha> --out <file>`) is the first piece of selecting tests by coverage (#3946). It reads
a database that a suite run under `--cov=personalclaw --cov-context=test` wrote, and writes which
test files ran each source file. Nothing selects from it yet.

- **`map`:** each measured source file, repository-relative (`--root` makes an absolute one
  relative), to the sorted test files whose setup, call or teardown ran any line of it.
  pytest-cov names each test's context `<test id>|setup`, `|run` or `|teardown`; a test id
  whose case holds a `|` is read whole.
- **`hubs`:** the source files that more than 40% of the map's test files reach. A change to
  one runs the whole suite, since selection buys nothing for it.
- **`outside_tests`:** the source files whose lines ran only outside any test's context: at
  import, before the first test began, or in a child interpreter. No test file maps to them, so
  the selector is to cover them by the import closure of what a test launches, never by the map.
- **`commit`**, `built_at` and `test_files`, the number of test files the contexts name.
- **Read as data.** The database is opened read-only with `sqlite3`, in coverage's schema 7,
  which a test holds to the installed coverage's, so `tools/ci` stays standard library only.
  Only which file each context touched is read, from the line table and the branch table both.
  A file that is not a coverage database, another schema, and a database with no test context
  (a run without `--cov-context=test`) exit 2 and write nothing.

`[tool.coverage.run]` in `pyproject.toml` records what the map needs, in every coverage run:

- `branch = false`: lines, not branches, so the map holds line coverage;
- `relative_files = true`: paths relative to the checkout, so shards run on different runners
  combine into one map;
- `parallel = true`, and `patch = ["subprocess"]`: every child interpreter a test starts is
  measured too, since pytest-cov 7 no longer patches subprocesses itself. Coverage passes its
  configuration to the child in `COVERAGE_PROCESS_CONFIG`, the child writes its data file beside
  the run's, and pytest-cov combines it at the end. A child's lines carry no test's context, and
  a child started with an environment of its own that drops that variable is not measured.

`make selection-map` runs the suite under coverage with per-test contexts, with its data in
`selection-map/` under the git common dir (`git rev-parse --git-common-dir`), and writes
`selection-map/selection-map.json` there, the one place every worktree of the clone shares.
`SELECTION_MAP_ARGS` is pytest's (by default `-n auto --dist worksteal tests`) and
`SELECTION_MAP_COV` what to measure. The map is written from a red run too, and the exit is then
the suite's.

Not yet: a nightly map build, `tools/ci/select.py` reading the map,
shadow mode, and the recall study.

## The rails a change can break

`python -m tools.ci rails select --paths <path>...` (`tools/ci/rails_select.py`) prints the
rails a change of those paths can break, one per line (`--why` adds the reason for each). A lane
runs them beside its own tests rather than all of `tests/rails` (#3920).

- **The record.** A rails leg of a push to main or of a pull request's run arms
  `tests/rails_reads.py`: a JUnit report named `junit-rails-<leg>.xml`, with
  `GITHUB_EVENT_NAME` `push` and `GITHUB_REF` `refs/heads/main`, or `pull_request` and
  `refs/pull/<number>/merge` (or `PERSONALCLAW_RAILS_READS=1`, for a record made by hand). Since
  the flip a tested push runs no rails, so a main commit's record is most often its pull
  request's. Any other run's leg records nothing. run-job passes the two variables from the
  runner on GitHub (`jobs.RUNNER_PASSED`) and never here. It writes `rails-reads-<leg>.json`
  beside the report, which `merge.yml` uploads with the entry's reports, as
  `reports-rails-<leg>-3-<attempt>`. It charges each read to the rail module
  running. A read is a walk or file asked of the source index, a repository file opened or
  stat'd (a path not there included), a folder listed, a module looked for and not found, or a
  child started. A helper's cache and a module imported once answer only the first rail. So each
  read is also charged to the code that made it, and each import statement run is an edge:
  a rail reads what every module it imports read for any rail. A rail module with a failed test
  is `unrecorded`.
- **The harness.** The run's own setup is the `harness`: conftest, the plugin and guard modules
  it loads from `tests/`, the files they open, `pyproject.toml` and `uv.lock`. Its stats are not
  reads: pytest's collection asks `shard_list` about every file under `tests/`. A fixture the
  harness defines (a conftest fence, a guard's) runs as the harness, setup and teardown, so what
  it reads inside a rail's test is the harness's read, not the rail's. A package module the
  harness imports is no part of it: conftest's registry fences import some two hundred, and each
  selects only the rails that read it. An import-time break in one fails the change's own tests,
  which load the same harness.
- **Only main's record.** With no `--map`, the command walks main's first-parent commits of the
  last day, newest first, and reads the first with a record. A commit's push run is read first,
  and only a member recorded on the run's own commit. Else it reads the pull request merged into
  main as that commit, from this repository: its newest `merge.yml` run of the last day, of its
  branch, made after it was opened and before it merged. The run's own head must have the
  commit's tree, never the pull request's head now, which may have moved since the run. Each
  member must be recorded on a commit with that tree: the merge the run tested, which has the
  commit's tree only when the head held the base it merged onto. The record then counts as the
  main commit's. It takes only a run's own artifacts, by name and size. `--map <file>` reads
  record files instead.
- **What selects a rail:** a changed path it read; for a path added or removed since the record's
  commit, a listing of its folder (or the nearest folder that commit held); and, for every rail,
  a path the harness reads (its own files, never a package module).
- **What is always selected:** `tests/rails/test_ci_contract.py`, a rail that starts a child
  (nothing a child reads is recorded), a rail the record does not hold or left unrecorded, and
  every rail when no commit of the last day has a record or it is older than a day.
- **What a path selects whatever the record says:** `tests/rails/test_ci_job_inputs_tree.py`,
  for a change to code (Python, JavaScript, TypeScript, pytest's and the JS runners' test files
  among them), a TOML file (`tools/ci/catalogue.toml`, `tools/ci/areas.toml`, a
  `pyproject.toml`), an npm or TypeScript config or npm lock, `MANIFEST.in`, `setup.cfg` or
  `uv.lock`, any file at the root, or any path added or removed (every path, without the
  record's commit). Its census lists the
  tracked tree and reads each job's code and configs itself, so its record says little of what
  can break it. Its own reason comes first even with no record, when every rail is chosen, and
  stderr says to keep it in any set taken from the list: on 2026-12-11 a set trimmed by hand
  from such a list left it out, and a new mobile test that read a path outside `mobile-unit`'s
  inputs went red only in CI.
- **A record of a commit this clone does not have** is refused: the command prints no rail,
  exits 2 and names `git fetch origin`, since without that commit's tree no path can be told
  added from changed. `--allow-fallback` selects anyway, every path counted as added or removed,
  and says so. It once printed 14 of 251 rails for a pull request in a clone that had not
  fetched, with the reason on its last stderr line alone. No CI job runs the command.

## Local runs

`python -m tools.ci run-job <id> [--shard i/N]` runs one catalogue job here, and
`python -m tools.ci run <tier> [--changed] [--fail-fast] [--no-reuse] [--admission-wait S]` runs
every job of a tier (`tools/ci/jobs.py`). `make check` is `run change --working-tree` and
`make gate` is `run merge`. A run reuses a job's recorded pass by the rules under "Verdict
reuse", and starts each job once the host has the memory it needs (seam 1, under "The seams").

The change tier holds no Python suite, so `make check` then runs
`python -m tools.ci select --base origin/main --working-tree --run` (`tools/ci/select.py`): the
suite's test files the change can break, nearest first, read from an import graph over `src/`,
`tests/`, `tools/ci/`, `harness/` and `scripts/` with function-level imports and conftest fixtures
in it. A conftest, the harness conftest loads, `pyproject.toml`, `uv.lock`, the catalogue, a module
that does not parse or a dynamic import `tools/ci/select-dynamic.toml` does not list selects the
whole suite; the modules that carry the `security` marker and the whole-tree reader are always in
it, and `tests/rails` never is (the change tier's `rails` job runs it). Past 800 files it runs the
whole suite, the reachable files first. Before a whole-suite run it prints why and how long to
expect: from this machine's own timed runs (`.local/select/runs.json`), or from CI's shard time
before there are any. It runs with `python-suite`'s workers (`auto` read as two, as every local run reads
it) and environment through the same memory admission, and with two workers where the host's
memory cannot be read. A pull request's
`python-suite` still runs every file. `tests/rails/test_select_tree.py` holds the dynamic-import
list to the tree, and holds the selection to the coverage selection map where the clone has one.
Because the package's hub modules import much of it inside functions, a change to most package
modules reaches nearly every test file, and runs the whole suite: the selection is narrow for
changes to tests, `tools/ci`, `scripts`, docs and the web.

- **CI's commands.** A job's toolchain installs run first, as the tier workflows run them, then
  each step, word for word. A step's environment is built from nothing: what a GitHub runner gives
  every step (`CI=true`, which the e2e jobs' Playwright config reads for its JSON report, retries
  and server, and on GitHub `GITHUB_EVENT_NAME` and `GITHUB_REF`, which arm the rails legs'
  record of what each rail read; never `GITHUB_ACTIONS`, which says the run is on GitHub), then
  the workflow's
  (`UV_PYTHON_PREFERENCE`), then the job's, then the step's; of the caller's it gets only
  `PATH`. `{runner_temp}` is the job's own temporary folder, `{shard}` the shard asked for,
  `{base}` `--base`, else on a push to `main` the commit the push replaced (its event's
  `before`, `jobs.pushed_before`), else the merge base with `origin/main`, and `{run_number}` the
  run's `GITHUB_RUN_NUMBER` on GitHub and `0` here, where no numbered run runs, whatever the
  caller set. The `chromium` install
  takes three steps (#5265, `jobs.install_chromium`): Playwright's build without apt within 5
  minutes, a check that Chromium starts within 2, and only when that check fails its system
  libraries from apt within 5 more, named as the apt mirror when they do not finish, then the
  check again. A hung mirror holds the job for that bound,
  never its whole limit.
  Electron's setuid sandbox helper
  (`tools/ci/sandbox_helper.sh`) is made root's 4755 only on a GitHub-hosted Linux runner, which
  a workflow step reads from `GITHUB_ACTIONS` and `RUNNER_ENVIRONMENT` and a step under run-job
  never gets. So run-job reads the runner from its own process environment (`RUNNER_ENVIRONMENT`
  of `github-hosted` and an `ImageOS`, on Linux: `jobs.github_hosted_linux`), and gives the
  commands that run the helper, the `electron` install and a step that runs it, the marker
  `PCLAW_SANDBOX_HELPER_HOST=github-hosted`, and no other command. No catalogue entry may set
  it, and one forged in a local caller's shell never reaches a step.
- **Caches, managed Pythons and the project venv** go under `.local/run-job/cache`, never the
  caller's own: uv's cache and Pythons, the venv `uv sync` installs, npm's cache and the
  Playwright browsers. Off CI (neither `CI` nor `GITHUB_ACTIONS` set), uv's cache for a
  `uv sync` job and the managed Pythons are one folder every local run on the account shares:
  `~/Library/Caches/personalclaw/run-job` on macOS, `$XDG_CACHE_HOME/personalclaw/run-job`
  (else `~/.cache/...`) elsewhere, from the home the user database names, not `HOME`. A machine
  that must keep everything under one folder, the homelab box among them, sets
  `PCLAW_RUN_JOB_CACHE` to a folder of its own, and the suite sets it to a temporary one. The
  venv stays each checkout's own (`uv sync` installs the checkout's own `src`, editable), and uv
  links it from the shared cache, so on APFS a checkout's venv costs about a tenth of the 1.2 GB
  its own copy of the cache did. Only the install writes the shared cache: the commands after it
  run with `UV_NO_SYNC=1` and a uv cache of the job's own scratch folder. Before its first
  `uv sync` job a run holds the cache to `PCLAW_RUN_JOB_CACHE_GB` (6 by default): over it,
  `uv cache prune`, then `uv cache clean` of the packages written to longest ago, each waiting at
  most 10 s for uv's lock and leaving the cache as it is when another run holds it. `npm ci` reinstalls the checkout's own `node_modules`, as it does on CI,
  and `uv venv` replaces a venv an earlier run left in the checkout (`UV_VENV_CLEAR`), where
  CI's checkout is new each run. On GitHub the caches are the setup action's own folders
  (`jobs._cache_env`), so the cache it restored is what the job reads and the cache it saves
  holds what the job wrote: setup-uv's `UV_CACHE_DIR`, `UV_PYTHON_INSTALL_DIR` and `UV_PYTHON`,
  and the npm cache setup-node restores in the runner's own home; and the project venv is uv's
  own, the checkout's `.venv`, as `ci.yml`'s jobs have it, where the exemplar smokes'
  `resolve_py.sh` finds it. setup-uv fails its post step
  on a cache folder nothing wrote to, which every uv job of `merge.yml` run 40053059413 did
  while run-job wrote to the work folder's.
- **The job's time** is its `timeout_min` less a minute, shared by every step, so the loader
  refuses a `timeout_min` under 2. A pytest step still running when it runs out prints
  `possible xdist hang` and lists its group's live processes before the group is stopped.
  Which test it hung on is in `reports/in-flight-<leg>.txt` beside the job's JUnit report
  (`tests/in_flight.py`): the xdist controller rewrites the tests started and not finished, oldest
  first, every 10 s, so after a hang the oldest is the test. It arms nothing in a worker, and a
  run that ends leaves it empty. pr.yml and merge.yml keep it with the entry's `reports/`, on a
  cancel too.
- **Its reports.** Each JUnit report the job declares must exist and be newer than the job's
  start, or the job is red: a pytest that died before writing one is red, not green.
- **One record per job, or per shard.** `verdict.job_record` writes its key, result, head,
  partner revisions, run and attempt (on GitHub `GITHUB_RUN_ID` and `GITHUB_RUN_ATTEMPT`, and a
  value of either that is not a whole number from 1 in ASCII digits, or none, runs nothing;
  locally no run and attempt 1, so a run's verdict reads a local record red), the diagnostic
  rerun (below), which quarantined tests failed (read from the reports' `quarantine_issue`
  property), where a shard plan came from, a local worker count, and each step's argv, exit and
  seconds. The partner revisions are those of the partners the job's own external inputs name.
  `verdict.from_job_records` reads records back and refuses any other shape, NaN and Infinity
  among them. A checkout that was not clean at one head before and after the job leaves no
  record, since the head it would name is not the tree it ran; so does a partner checkout the
  job reads that was not at one head before and after it. The partner checkout (`.ci-apps`) and the e2e jobs' reports (`web/e2e-report.json`,
  `web/blob-report/`, `web/playwright-report/`) are git-ignored, so they leave the checkout clean.
- **What runs here.** A job for the other platform family, in a container, or needing a
  toolchain or a partner checkout (`.ci-apps`) this machine lacks is named and not run. A
  sharded job run here plans its shards with equal weights, since `shards plan` reads CI's
  telemetry through the API; its record says `plan: offline`, and on GitHub that path is never
  taken. `--workers N` replaces the catalogue's count, is written in the record, and is refused
  when `GITHUB_ACTIONS` is set. Off GitHub (`run`, `make check`, `make gate`, and `select --run`)
  a catalogue `auto` is two workers, in every pytest `-n`, in `workers_env` and in the record:
  the owner's machine rule after a local run took 40 GB on 2026-10-22
  (`jobs.LOCAL_AUTO_WORKERS`). On GitHub `auto` is the runner's CPU count and `workers_env` is
  as `ci.yml` set it, so CI's speed and its measured targets are what they were. Admission
  holds every count, `--workers N`'s too.
- **`run`** goes in catalogue order, the change tier's jobs first (so `run merge` starts with
  `static`, though the catalogue lists the suite first for `merge.yml`'s caps), each job after
  the jobs its `after` names, every shard of
  each, and judges each job's records with `verdict.decide` against the head and the partner
  revisions that job reads. It keeps going after a red unless `--fail-fast` is given, and runs
  nothing more after an interrupted job. `--changed` runs the jobs `tools/ci/plan.py` plans for
  the diff from the base (see "Planning a run"). `run-job` always runs the job it is given.
- **Exit codes:** 0 every planned job ran here and passed; 1 a job ran and failed, git asked
  for a credential, or a job made the real home's `.personalclaw`; 2 a job could not run here,
  was interrupted or left no record, or the input could not be read: an unknown job or tier, a
  tier with no job (`weekly` and `release` have none yet), an option given twice or not spelled
  in full (no prefix stands in for an option), or a job env naming a variable the runner owns,
  which the loader refuses too. An account whose entry in the user database names no absolute
  home runs no job here either, and exits 2 before any step.
- **Incomplete, never green.** A run short only of jobs this machine cannot run, each with its
  cause, ends `### Verdict: incomplete`, naming each job and why, and its last line is
  `incomplete: N jobs could not run here` (exit 2). A job that is not green for any other
  reason (red, not run for `--fail-fast`, an interruption or memory, or run with no record)
  keeps the verdict red, and red wins over both.
- **The user namespaces (`userns`).** A job whose toolchain names `userns` runs the sandbox's own
  namespace tests, which GitHub's Ubuntu 24.04 runners would skip: their
  `kernel.apparmor_restrict_unprivileged_userns = 1` withholds the user and mount namespaces the
  launcher needs (#3918). Its install, `tools/ci/allow_userns.sh`, sets that to 0 for the job's
  own run, on a throwaway runner. run-job runs it only on a GitHub-hosted Linux runner
  (`jobs.github_hosted_linux`), and gives it that runner's `GITHUB_ACTIONS` and
  `RUNNER_ENVIRONMENT`, which it refuses to run without. On any other machine, a developer's or
  a self-hosted runner, the job cannot run here (`jobs.USERNS_ELSEWHERE`), so `make gate` names it
  and the run is partial, and nothing of it, its install included, runs. The word is on `main`
  before the job that names it, as `docker` was. A machine of your own keeps the restriction:
  there the sandbox needs an AppArmor profile that allows user namespaces.
  `namespace-sandbox` is the job that names it: the three files with namespace cases, run with
  `PERSONALCLAW_REQUIRE_NAMESPACE_SANDBOX=1`, so a namespace the host still withholds is an error
  there, never a skip (`tests/namespace_sandbox.py`).
- **The security-marked deep tests.** `security-deep` runs them on every pull request's and
  queue run, beside the quick suite: security posture, never reused, and in `every_push`. Its
  first step, `python -m tools.ci tier list security --base {base}`, writes the files it runs
  and prints each with why: every module `tools/ci/security_gaps.py`'s `GAPS` lists (each starts
  a child the import graph cannot follow, so no change can be said to reach it or not), and
  every other security-marked deep module the diff from `{base}` reaches through its import
  closure. In the merge queue `{base}` is the queue's target, main's tip, so an entry's diff holds
  the entries ahead of it. A diff it cannot read, a changed path that maps to no half or reaches
  every test, and any error run every security-marked deep module; a pick that failed never
  runs the listed ones alone. Its pytest run reads that list (`--shard-list`). The job runs in
  two shards on two Linux runners, each picking with `--shard {shard}/2` (`tier.security_shard`):
  every module of the pick runs in exactly one shard, so the two parts add up to the one pick,
  and a shard that reads a newer base in the queue runs fewer modules, never more. Each shard
  holds GAPS modules while GAPS lists at least two, since `--shard-list` refuses an empty list.
- **Electron's sandbox.** Off GitHub, a job whose toolchain names `electron` cannot run on a
  Linux host whose kernel withholds the user namespaces Chromium's sandbox needs: Ubuntu 24.04's
  `kernel.apparmor_restrict_unprivileged_userns = 1` (`tools/ci/sandbox_host.py`). Electron then
  needs its setuid helper, `chrome-sandbox`, root's with mode 4755, and the job's own `npm ci`
  and electron-builder build make a new one each run that is not. The cause names the commands
  that lift the rule, `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0` and a line
  in `/etc/sysctl.d/` to keep it, and the `chown` and `chmod` for the helper only as the way to
  run Electron by hand. On GitHub the rule is never read: the runner gives the helper root's
  4755 (`tools/ci/sandbox_helper.sh`), and the job runs as it always did.
  `PCLAW_USERNS_RULE_FILE` is a test seam, not a setting: it names a file the check reads in the
  kernel's place, so a test that runs `run-job` in a process of its own can plant a host. A
  planted `0` only lets a job run; on a host that withholds the namespaces it then fails red as
  before, never green.
- **`--working-tree`** (both verbs) runs on the checkout as it stands, uncommitted changes
  included, so a check before a commit can pass. The steps, their environment, the time limit
  and the JUnit check are the same; no record is written, since the steps ran on no commit, and
  the exit is the steps' result: 0 when every planned job ran here and passed, 1 on a red, 2
  only for a job that cannot run here or an interrupted one. With `--changed`, the plan reads
  uncommitted changes and untracked files git does not ignore. It is refused on GitHub, where
  the checkout is the commit under test. A working-tree run is no evidence for a commit: `run`
  judges no record, and says so.
- **Off its platform, in a working-tree run only.** A job of another platform family (an
  `ubuntu-` job on a Mac) runs here when every toolchain program it needs is on `PATH`, so a
  check before a commit means something on either platform. Its exit follows its steps, and the
  summary names each job that ran off its platform with the platform CI runs it on, and says a
  local result is never CI's evidence. A missing toolchain program, a container or a missing
  partner checkout is still "cannot run here" (exit 2). The committed-tree mode, which records,
  still refuses a job of another platform family, so an off-platform result never becomes a
  record.
- **Not yet:** nothing reuses a recorded pass, so `run` runs every job; and nothing reads these
  records on GitHub.

Each step runs through `tools/ci/run.py`, which runs one command from an empty environment
(#3920):

- **A folder of its own.** Each job gets a new scratch folder, which only its owner can open, with
  its own home and temporary folder. A folder that already exists is refused, so no earlier job's
  home or record is reused. It is never inside the checkout: a local run's folder is
  (`.local/run-job/<run>`), so its jobs' scratch folders go in a folder of the run's own in the
  system's temporary folder (`jobs.scratch_base`). Inside it, a tree a test plants in its
  temporary folder is one git answers for as the checkout's, whose `.gitignore` names `.local/`,
  and a rail that asks git what the tree holds hears nothing: the licence rail's planted CLA file
  passed there (#3920). On GitHub the run's folder is the runner's temporary folder already.
  That folder is removed when the run ends, so job homes do not pile up there, unless
  `--keep-scratch` keeps it; the receipt's `scratch` names its path and whether it was kept.
- **An environment built from nothing.** The job sees only its `PATH`, the scratch `HOME` and
  `TMPDIR`, a fixed locale (`LANG` and `LC_ALL` are `C.UTF-8`), git's variables, and what the job
  declares. No token, ssh agent or `GIT_DIR` of the caller's reaches it. A declared variable that
  would replace one the runner sets, the locale among them, or any `GIT_CONFIG*` one, is refused.
- **The default PersonalClaw home.** Nothing sets `PERSONALCLAW_HOME`, as on a CI runner, so the
  job's PersonalClaw home is the default one, `~/.personalclaw` under its scratch `HOME`. A job
  may not declare `PERSONALCLAW_HOME` either, so no catalogue entry points a job at a home
  outside its scratch folder.
- **A git of its own.** git reads no system file, and its global file is the scratch one. An empty
  `credential.helper` on git's command line clears every helper a file names, so no helper of the
  caller's or of any file runs. The helper git does run first is a tripwire. It answers nothing,
  records only what git asked for (the action, protocol and host), never the rest of the request,
  and each request it records fails the run, even when a helper the job names on its own git
  command line answers after it. A job that sets git's command-line configuration of its own
  replaces the tripwire: inside a pytest job the suite's conftest does that, and there the suite's
  git guard covers git instead.
- **Exit codes.** 0 is OK. 1 is red: a non-zero exit, a timeout, a credential git asked for, or a
  real home's `.personalclaw` the job made; the last two stay red even when the run is
  interrupted. 2 is partial: a SIGINT or SIGTERM the runner gets from before the job starts until
  its group is gone, and the run is never 0. The runner takes those signals on the main thread
  only, so it refuses to start a job on any other.
- **Stopping a job.** A timeout or a signal sends SIGTERM to the job's whole process group, then
  SIGKILL once every process of the group has exited or 5 seconds have passed, whichever is
  first. A signal the runner gets meanwhile, other than the one that began the stop, cuts the 5
  seconds short. When a job ends on its own, whatever is left of its group gets SIGKILL, so no
  process of the group outlives the run.
- **The real home.** The runner and the suite's real-home and git guards take the real home from
  the account's entry in the user database, never from `$HOME`, so a job's scratch `HOME` can't
  retarget them: a test inside a job that writes the real `~/.personalclaw` by its path is still
  refused. Where `$HOME` names that same folder by another path (a link, another letter case, a
  firmlink), the guards keep `$HOME`'s spelling, and watch what they watched when they took it
  from `$HOME`. A run also fails when the real home's `.personalclaw` was absent as the job
  started and is there as it ends. The runner only asks whether that folder exists; it never
  reads, lists or changes the real home, which may be a live PersonalClaw's. An account with no
  entry in the user database, or whose entry names no absolute path, starts no job.
- **Not guarded yet:** what a job does under a real home's `.personalclaw` that was already there,
  or one it made and removed again; the rest of the real home, the model caches the suite's
  model-root guard forbids among them, since that guard still takes its home from `$HOME`; the
  container or worktree a job runs in; and scheduling. A local result never stands in for
  GitHub's, and no workflow reads what it writes.

## Verdict reuse

`tools/ci/verdict_store.py` holds the rules a local run reuses a job's result by (#3919), and
`python -m tools.ci run <tier>` (so `make gate`) follows them:

- **Before any job runs,** the run reads the checkout once and decides every planned job: a
  `tree` job with a recorded pass of its key, or a `ttl` job with one inside its TTL, is reused
  and not run; every other job runs. Each reused job prints
  `reused <id> from <sha>, <age>, <n> skipped`, and each job that runs `ran <id>: <why>` under its
  result. `<n>` counts the tests the recorded pass skipped, from its JUnit reports: a skipped case
  counts, an expected failure (`xfail`) and a quarantined case do not.
- **The receipt** is `reuse-receipt.json` in the run's folder (`.local/run-job/<run>/`, or
  `--out`): the run's `dirty` field, each planned job's decision, class, key, key inputs, reason,
  source and a TTL job's age, and, for each job that was not reused, whether its pass was recorded
  and why not (its class, a dirty run, red, not run here, a rerun, a quarantined failure, a store
  that cannot be written). When a key cannot be built at all (a checkout or file that cannot be
  read, a probe the fingerprint cannot name, a `{base}` that names no commit) reuse is off: the
  receipt also reads `"off": <why>`, still carries `dirty` and a `run` decision per job, every job
  runs, nothing is recorded, and the run says `reuse is off: <why>` once.
- **A reused job leaves no job record,** so the run's verdict counts it by its receipt
  (`verdict_store.judge_reused`): only a reused decision of a job the store may reuse, from a
  clean run, with a source, on this run's tree and keyed to its own inputs. One for another tree
  or another key reads `missing`. A receipt that reuses a security, live or `never` job, reuses in
  a dirty run or from no source, or names a job the plan does not or twice, is refused, and the
  verdict is red. A green run that reused a job says `### Verdict: green on reuse` and names each
  reused job, since it did not run on this candidate.
- **What is recorded:** each job of a reusable class that ran and passed, every shard of it, from
  the job records it left, with the tests it skipped. A red job, a `never` job, a job that did not
  run here and any job of a dirty run record nothing. A store that cannot be written records
  nothing and stops nothing: the run goes on, and the receipt says why.
- **The key's inputs** as a run reads them: the job as the catalogue was read, the digest of
  every job's entry, each install, and each step as this run runs it (a local `--workers` in its
  pytest worker count) with its folder; the placeholders stay unfilled: `{runner_temp}` is this
  run's own scratch folder, `{shard}` takes each of its values in every run of the job and the
  shard count is keyed, `{base}` is keyed as the full id of the commit it names, and
  `{run_number}`, another value every run, is named only by jobs that are never reused. Then the
  commit's tree, each partner's head, the digests of `uv.lock` and `package-lock.json`, each
  toolchain program and each program an install or step starts from the job's `PATH` or by an
  absolute path (its path and the sha256 of its bytes; nothing is started), the Python it asks
  for, the OS, the architecture, its container, its env, the worker count its steps get (`auto`
  read as two here, as above), and the host's capabilities, read with the environment each
  step gets and a home that is none of the user's. A capability the steps read differently is
  keyed once per step, as `step <n>: <name>`.
- **To force a fresh run,** pass `--no-reuse`: every job runs, no recorded pass is read, and each
  clean pass is still recorded. `make check` (a working-tree run) and `run-job` neither read nor
  write the store.
- **What a gate can reuse:** of the merge tier's jobs only `rails`, `rails-checks`, `web-unit`,
  `desktop-unit`, `mobile-unit` and `web-build` are `tree`. Both suite jobs are security posture, and the others are `never` or
  live, so a second `make gate` on an unchanged tree still runs every one of those.

- **The key** is a sha256 over every input a job's result depends on: the job id, its entry's
  text, the catalogue's version, the exact argv, a digest of the selected tests or shards, the
  commit's tree, each partner repository's commit, each lock file's digest, the toolchain, the OS
  and architecture, the runner or container, the advisory policy, any other declared input, and
  the host capabilities. A change to any one is another key. The OS and architecture must be
  named, so no two platforms share a key; an empty runner means the bare host. An id or digest
  that is not exactly one (the wrong length, uppercase, a newline after it) is refused.
- **The class** is the entry's, read by `catalogue.parse_reuse`. A job whose `security` is not
  `ordinary`, or that is live (`live = true`, or reading a live feed), is read as `never`,
  whatever it declares. The catalogue has no canary marker, so a canary job is `never` only by
  its own entry's class.
- **The store** is `ci-verdicts/` in the clone's common git folder, shared by every worktree of
  the clone; no other clone's store is read. Its git runs with no `GIT_*` variable, so a
  `GIT_DIR`, index or configuration a hook exported neither moves the store nor changes what git
  reports. git still reads the user's own global and system configuration. A local entry never
  reaches GitHub.
- **A pass is recorded** only when it needed no rerun and its quarantined-failure list is present
  and empty, from a checkout that was clean when the run began and is still clean, on the same
  head and tree, when it is recorded, and only when the entry would be read back. Clean means
  `git status --porcelain --untracked-files=all` prints nothing, so an untracked file counts. An
  entry is written to a temporary file, flushed to disk, and then renamed. One that is torn,
  malformed, of another version, or whose inputs do not hash to its name is a miss, never an
  error: the job runs.
- **A dirty run** neither records nor replays: every job runs, and its receipt reads `dirty: true`.
  The receipt's `dirty` and the replay rule come from one reading of the checkout, taken when the
  run began. A job whose inputs name another tree than the checkout's runs.
- **The host's capabilities** (`tools/ci/capabilities.py`) are the key's `capabilities`: each
  tool the suite probes, as `absent` or its resolved path and the sha256 of its bytes; the
  browser the browse proofs would use, found as `tests/browse_chrome.py` finds it, a `~` in its
  roots being the job's home; and each skip switch (`PERSONALCLAW_TEST_CONTAINER_RUNTIME`,
  `PERSONALCLAW_REQUIRE_INSTALL_PROOF`, `PERSONALCLAW_REQUIRE_BROWSE_PROOF`,
  `PERSONALCLAW_REQUIRE_NPM_TREE`, `PERSONALCLAW_TEST_CHROME`) as `unset`, or `set:<value>`, so
  a switch set to the text `unset` is not one left unset. Nothing is started to read them, never
  `--version`. The tools come from the suite itself, never a hand-kept list: every
  `shutil.which` call under `tests/`, read by AST, whatever `PATH` it is given (one a test builds
  may still hold the host's folders), whose tool is a literal, a loop over literals or a constant
  of them, or a helper's parameter every call in its own module gives a literal; every candidate
  a test hands the container runtime's `require`, `available` or `skip_reason`; and the container
  runtime's `PROGRAMS`, which cover its own lookups. A probe the scan cannot name refuses the
  fingerprint, and so does `shutil.which` taken as a value, a helper another module names, and a
  loop over a name bound more than once or over a list or set, so no pass is keyed on a list
  read short; the rail `tests/rails/test_ci_capabilities_tree.py` holds this tree to it.

### A push to main's replay

`tools/ci/main_replay.py` holds what a push to `main` may replay from its pull request's run
(#3919), one job at a time, where `tools/ci/tree_tested.py` answers for the whole run. The push
runs it in shadow (below): it decides, and nothing it decides changes what the push runs.

`python -m tools.ci replay (--plan <ids.json> | --tier <tier>) --controller-revision <sha>
--receipt <file> [--root <main>] [--git-dir <history>] [--image LABEL=IMAGE ...]
[--toolchain NAME=VERSION ...] [--beside-tested true|false]` is the push stage's call. `--tier`
plans every job of that tier of main's catalogue (`--root`); `--git-dir` is a repository holding
main's history, where the merge verdict's controller revision is held to main, `--root` when it
names none. It reads the
run's own environment (`GITHUB_EVENT_NAME`, `GITHUB_REF`, `GITHUB_REPOSITORY`, `GITHUB_SHA`, and
`BEFORE`, the commit the push replaced), with `GH_TOKEN` for the API. It takes the planned job ids
from `main`'s catalogue, and the image each runner label runs now as the push read it. It reads
the source run's record artifacts (`main_replay.source_records`):
- every page of the run's artifacts, against one count;
- of the `ci-record-` ones, each must name that run as its uploader;
- one named for a later attempt, and an expired one, is passed over, so its job runs;
- one named for attempt 1 must have been made while attempt 1 ran, within the archive bound, and
  hold the one record its own name names, of that run and attempt 1, read as the telemetry
  collector reads one (`telemetry.record_bytes`);
- anything else runs every job.
It asks `merge_verdict.verify` about the head. It prints one line per planned key, and writes
`replayed=` (the keys, as JSON) and `replays=` to `GITHUB_OUTPUT`, the lines to the step summary,
and the receipt to `--receipt`. It exits 0 with any answer, "every job runs" included, and 2 for
inputs it cannot take, before anything is read. The CI contract table's row "a pull request's
run never replays" holds every step that runs it, a local action's included: its own `if:` or
its job's must keep it off a `pull_request` and a `pull_request_target` run, whatever the
workflow's triggers are. A guard the row cannot evaluate fails it, never reads as false.

- **Nothing replays,** and every job runs, unless the run is a push to `main` naming the commit
  it replaced (a `pull_request` event replays nothing and reads nothing, so a pull request's own
  evidence never reaches its own verdict); `tree_tested`'s guards hold (one pull request merged
  as the commit, the pushed tree its head's tree, the head containing the previous `main`, the
  first run made after it opened, its base never changed), in a copy of its sequence that this
  module's own tests hold row for row; the `merge.yml` listing holds only runs of `merge.yml`
  and its count says it is whole; the head's first `merge.yml` `pull_request` run has a first
  attempt that completed, concluding `success` or `failure` (a cancelled or timed-out attempt
  is judged by nothing); the controller's merge verdict on the head counts; and every verdict
  file attempt 1 left reads as a job record. Any error reading the API, the verdict files or the
  merge verdict is a full run; inputs the caller gets wrong are refused before anything is read.
- **A job replays** only when its class is `tree` or `ttl` (a security, live or `never` job
  always runs); its job in attempt 1 concluded `success`; exactly one verdict file names it, of
  attempt 1, a pass on the head, reading no partner repository, with an empty quarantined-failure
  list and no rerun; a `ttl` job's attempt 1 started inside its TTL; and every other shard of it
  replays too, so one red shard runs every shard. Only attempt 1 is read, never a later attempt
  or a later run, so a red is never rerun into a green.
- **A record of the merge ref stands for the head.** A `pull_request` run checks out
  `refs/pull/<n>/merge`, so `run-job` records that commit, not the head. A record that names it is
  on the head when the commit has two parents, the second is the head, its tree is the head's (so
  the pushed tree), and the commit the push replaced contains the first. Each commit is looked up
  once per push (`main_replay._MergeRefs`): another tree (a base that moved), a merge of an older
  head, one or three parents, a base the previous `main` lacks, or an answer it cannot read (a
  404, a rate limit, anything that is not a commit) runs every key whose record names it, with
  why.
- **Under main's merge queue** (0.4.0 A1), the source is the pushed commit's own queue run. A
  push whose commit has a `merge.yml` `merge_group` run replays from the first of them, on its
  attempt 1, when exactly one pull request into `main` was merged as that commit, the commit
  contains the previous `main` (a batch's tip holds every entry ahead of it), and the run's branch
  (`gh-readonly-queue/main/pr-<n>-<commit>`) names that pull request. A queue commit is what
  lands, so the squash-tree rule, the merge-ref pairing, the opened-after check and the base
  events are not read: its records must name the pushed commit itself, and the controller's
  merge verdict is asked of it. Once main's rules list a `merge_queue` rule, a push with no queue
  run on its commit (a bypass) replays nothing, and rules it cannot read replay nothing either.
  The receipt's `source_run` names the run's `event`.
- **A later run is not read either way.** Unlike `tree_tested`, which needs every `pull_request`
  run on the head green on attempt 1, a later run's red does not stop the first run's green from
  replaying. What a later run found reaches the push only through the merge verdict, whose newest
  run on the head decides, so a later red verdict stops every replay.
- **The tree is not every input a pass stood on.** Each job record names what the job ran on
  (the catalogue's runner label; the image, `<ImageOS>/<ImageVersion>` on a GitHub-hosted runner
  and a container job's own image) and its toolchain's identities, as a key reads them
  (`job-record/3`; `jobs.runner_of`). A job replays only from a record of the source run itself
  (its `run_id`, so a record another run or a local run wrote is never read as this run's), run
  under the label `main`'s catalogue gives the job, on the image that label runs now (the
  caller's `images`, as the push read them; a container job's image is its catalogue's), never
  an empty one, with the Python `main`'s catalogue names and an identity for every word of its
  toolchain. A moved image, another toolchain, a label the push holds no image for, or a record
  that names neither (a `job-record/2` one, which every other reader still reads) runs the job.
- **A pass that read a partner repository never replays** on a push, whatever its class: the push
  has no partner head to hold the pull request's to. `apps-contract`, which reads the apps
  partner, is `never` today and runs on its class; were it made `tree`, its partner read would
  still keep it running.
- **The receipt** carries the trust receipt's fields (the pushed commit, its tree, the toolchain,
  and the sha256 of the plan, of attempt 1's job list and of each replayed verdict file), the
  source run, the images the push compared, and each job's decision, why, the image a replayed
  pass ran on, and what its record named as the commit it ran on (`record_names`: `head` or
  `merge-ref`, empty when no record got that far).

**The shadow (#3919 (b1)).** On every push to `main`, `merge.yml`'s `changes` job runs `replay`
from main's own `tools/ci` (the copy its plan step fetched), over the whole merge tier, with the
image its own ubuntu-24.04 label runs and `--beside-tested` set to the tree check's answer. A
history of main's commits alone (`git fetch --filter=tree:0`, into a bare repository of its own)
holds the controller revision to main. It prints and summarizes each job's decision beside what
the push did (`main_replay.tally`):
- on a tested push, which runs `[tier.merge] every_push` and carries every other job, each
  carried key the replay would run instead, with why;
- on an untested push, which runs every job, each key the replay would have carried.
It uploads the receipt as `replay-receipt`. The step never fails the job: a replay that cannot
answer is a warning, and the push stands on the tree check's answer either way. No macOS image
is named yet, so a macOS key always reads as run. Two of the shadow's pushes, chosen when no
pull request is in flight, also run the whole tier live: `python -m tools.ci replay-shadow
--receipt <the push's receipt> --records <the live run's records>` (`main_replay.shadow`) reads
each key the receipt replayed against its live record. The push skips nothing until both live
checks agree and the decisions show no replay of a job whose inputs moved (#3919's amendment of
2026-10-26).

`tests/test_ci_main_replay.py` plants the API answers and the verdict files, each written by
`verdict.job_record`, and the quarantined one by `run-job` itself.

## Local tooling and evidence

A maintainer may run private tooling that makes local work faster. This section says, for each
place such tooling meets the repository, what it may decide, which evidence it reads and writes,
and where the repository's own commands and GitHub CI stay the authority (#4586). A contributor
needs none of it: the commands in [CONTRIBUTING.md](../../CONTRIBUTING.md) and GitHub CI produce
every verdict that counts.

Two rules hold for every seam:

- **A local result never stands in for GitHub's.** No local run, private or public, posts a
  check, writes a verdict GitHub reads, or turns a red green. A local receipt names no controller
  (see "Receipts"), so `trust.check_receipt` refuses it as GitHub evidence.
- **The fail-safe is the public path.** An input that is unknown, unreadable, missing, stale or
  edited selects the documented command and the full work, never a shortcut. The public tools
  already fail this way: a path the planner cannot classify plans the whole tier, and a job
  record that cannot be read is refused. A private tool that wraps them may only add work to
  that, never remove it.

### What each step validates

| Step | What runs | Counts as |
|---|---|---|
| Before a commit | `make check`: the change tier, on the working tree as it stands, no record, then the test files the change can break | advice |
| Before opening or updating a pull request | `make gate`: the merge tier, on the committed tree, one record per job | advice |
| The pull request | `pr.yml`'s and `merge.yml`'s runs on the pull request | the gate |
| A push to `main` | `merge.yml`'s push run: `tree-check`, then `every_push` alone on a tested tree, the whole merge tier on any other | the check of what landed |
| A release | a tag on a `main` commit whose own main-push run is green and whose breadth, started by its rehearsal tag, is green ([release runbook](release-runbook.md#tagging)) | the release |

There is no batch step: each change gets its own pull request and its own verdict. Every change
is meant to reach `main` as the squash merge of an up-to-date pull request. `main` refuses a
direct push for everyone ([the ruleset on `main`](#the-ruleset-on-main)); a push that reaches it
some other way finds no pull request merged as that commit, so `tree-check` answers no and every
job runs. Until #3910's required verdict lands, a pull request can still merge with red checks:
the `merge-verdict` check is not posted yet, and its controller App comes with #3910. #3911's
release gate (`release-tag.yml`) refuses any other commit, and reads the breadth its rehearsal
tag started on it ([the release tags](#the-release-tags)).

### The seams

Each entry gives the seam's inputs, its outputs, what it does on failure, its trust boundary, the
identity it names (the tree, the external revisions, the toolchain), its receipt, and the public
path when the private tool is not there.

**1. Memory-aware admission of heavy and short jobs.** Private: it admits jobs across several
clones on one host, which the public runner leaves out.

- **Inputs:** each job's `workers` and `mem_gb` from the catalogue, whether the job is short or
  long, and the free memory of the host and of any container VM.
- **Outputs:** when each job starts. Never which jobs run, their commands or their results.
- **On failure:** a memory reading that is missing, unreadable, or older than the poll interval
  the tool declares, and a tool that crashes, admit nothing beyond what the run does on its own.
- **Trust boundary:** timing only. It never decides, reuses or reports a verdict.
- **Identity:** none of its own; the jobs it schedules record the tree and the partner revisions.
- **Receipt:** it writes none. The run's own job records are the evidence, and admission leaves
  them unchanged; its log of waits and peak memory is diagnostic only.
- **Without it:** the public runner admits by memory within one run (`tools/ci/admission.py`,
  #3920). Off GitHub, `make check` and `make gate` start each job only once the host's free
  memory (`MemAvailable` on Linux; the free, inactive and speculative pages on macOS) holds what
  it needs: its workers times the peak memory of its largest process the last time it ran in
  this clone, else the catalogue's `mem_gb`, else 1 GB a worker. A job just started, by this run
  or another clone's, has not grown to its peak, so the free reading does not show it yet: each
  admitted job enters its need in a ledger the machine shares (`admission-ledger.json` under
  `personalclaw-ci` in the user's cache folder), and admission counts each entry until its job
  ends, its run's process is gone, or it is 120 s old, checking and entering under one lock. A
  job that needs more than the host holds, or is still waiting after `--admission-wait` (30
  minutes), is not run, and the run is partial (exit 2). A memory reading it cannot take admits
  every job, a ledger it cannot use counts nothing, and the run says so. On GitHub every job
  starts at once. It reads no container VM's memory.

**2. Culprit-isolating batch validation.** Retired. It validated several branches together;
with no batch step there is nothing to publish.

**3. The local push gate and exact-pair verdict reuse.** Retired as private tooling: the check
before a push is the repository's own hook and `make gate`, and reuse is the public verdict
store.

- **The hook** (`.githooks/pre-push`, which runs `scripts/run_prepush.sh`, #3920) runs the
  change tier from the catalogue: `run change --pre-push --changed --working-tree --fail-fast
  --workers 2`, with the merge base with `origin/main` as `--base`. `--pre-push` leaves out each
  job whose entry says `prepush = false`, a test suite too slow for a push, whose gate is CI;
  today the hook runs `static` (lint, types, the asset licences and the installer's checks). It
  runs no check command of its own, so a job added to the change tier runs in it with no edit to
  the script. A red run refuses the push; a partial one lets it through, and says so. It refuses
  an outgoing ref that is not this worktree's `HEAD`, checks the working tree, and does not
  refuse a dirty one. Three contract rows hold it: the hook runs no check command (a planted
  `black` line fails); a change-tier job that runs a test suite (pytest over a folder or no path,
  vitest, `playwright test`, `npm run test*`, `make test*`) says `prepush = false`; and the
  render smoke, which the hook no longer runs, still runs in the merge tier (`e2e-shard`'s
  `smoke` project) or a release workflow.
- **Inputs of reuse:** the verdict store's key (see "Verdict reuse"): the job's entry, its exact
  steps, the selection, the commit's tree, each partner repository's commit (the apps partner
  among them), each lock file's digest, the toolchain, the OS and architecture, the container,
  and the host's capabilities. So a pass could be reused only for the exact core and partner
  pair it ran on.
- **Outputs:** a job reused or run, and why. Today nothing consults the store, so `make gate`
  runs every job. A `make gate` that reads the store, writes `reuse-receipt.json` and takes
  `--no-reuse` is #3919's local wiring, in review and not on `main`.
- **On failure:** a dirty checkout replays and records nothing; a key that cannot be built, or an
  entry that is torn, foreign or of another version, runs the job. A live or `security` job
  always runs, and its result is never recorded.
- **Trust boundary:** local only. The store lives in the clone's own git folder, and no entry
  reaches GitHub.
- **Identity:** the key above, which names the tree, the partner revisions and the toolchain.
- **Receipt:** the run's reuse receipt, #3919's: per job its decision, class, key, the key's
  inputs and its source, and the run's `dirty` field.
- **Without it:** `make gate` with every job run; GitHub CI on the pull request is the gate.
- **On GitHub,** a push to `main` decides with `tree-check`, all or nothing. A replay of each
  job its pull request's first run passed is #3919's push-side half, in review: it would read
  only attempt 1 of the head's first `merge.yml` run, run every shard of a job when one shard
  failed, and never replay a pass that read a partner repository, so `apps-contract` would
  always run. Nothing will call it until `merge.yml` writes a verdict file per job (#3915) and
  the controller App posts the merge verdict (#4584).

**4. One command contract for a branch, a pull request and a push.** Public: `make check` before
a commit, `make gate` before opening or updating a pull request, and GitHub CI on the pull
request as the gate (see "Local runs" and the table above). There is no batch command and no
command that pushes to `main`. Private guidance names the same two commands and copies no test
command of its own.

**5. Dependency stores shared across worktrees.** Private: it is machine setup outside the
repository.

- **Inputs:** the exact lock digests (`uv.lock`, `package-lock.json`) and the toolchain.
- **Outputs:** an environment identical to the one `uv sync --locked` and `npm ci` build from
  those locks.
- **On failure:** a store keyed by another lock digest, or one that is missing or unreadable,
  falls back to a cold `uv sync --locked` and `npm ci`. A store is added to and never edited, and
  carries a digest of its own content, checked before each use: a store edited under the right
  key fails that check and is rebuilt.
- **Trust boundary:** it never changes a verdict or a key; the verdict store's key already holds
  the lock digests and the toolchain.
- **Identity:** the lock digests and the toolchain above.
- **Receipt:** the run's reuse receipt (#3919), whose key inputs name the lock digests.
- **Without it:** the documented installs, `uv sync --locked --extra dev` and `npm ci`, which a
  catalogue job's toolchain runs anyway.

## The quarantine

The one way a known failure is waived is an entry of `tests/quarantine.toml` (#3947). The rules
live in `tests/quarantine.py`, which `tests/conftest.py` loads in every session:

- **At most 10 entries,** each an `[[entry]]` table with exactly `nodeid`, `issue` (the number
  of the issue that tracks the fix), `assignee` (the GitHub login of who owns it), `expires` (a
  date at most 30 days out, read in UTC) and `reason` (one line).
- **Never a rail or a `security`-marked test.** An entry for a rail (`tests/rails/`) or a
  security test stops the session. The marker is read from the source, on the module, a class or
  the test, and again on each collected item the list names, so a mark a hook adds is refused too.
- **A list that breaks a rule stops the session, and no test runs:** an eleventh entry, an
  entry expired or more than 30 days out, a missing issue, assignee or reason, a reason of more
  than one line, an unknown field or key, a test listed twice, or an id that names no test pytest
  collects (a renamed test takes its entry with it). The source is read before collection; what
  only collection shows (a mark a hook adds, a parametrized case that is gone) is refused then,
  under xdist too, before any test runs; a run of part of a module (`file::test`, `--lf`) judges
  none of its entries by what it left out. Either way the session ends with exit 4 and the
  reason. On an entry's `expires` date it has expired, and CI goes red with no change to the
  repository: renew it with a reason, or fix the test.
- **A quarantined test still runs.** It is marked `xfail(strict=False)` at collection, so its
  failure is recorded as a quarantined failure, in the terminal summary and as the junit
  property `quarantine_issue`, instead of a red, and a pass stays a pass despite
  `xfail_strict = true`. An open issue alone waives nothing. On a pull request's run the verdict
  waives that failure only when the pull request changes no file the test's run reads ("The
  failed tests the records name", above), so a quarantine never hides a regression the change
  brings.
- **Adding an entry.** `python -m tools.ci quarantine add --nodeid <id> --issue <n> --assignee
  <login> --reason <one line>` appends one entry, expiring 14 days out (`--days`, at most 14 for a
  first entry; a renewal follows a recorded look and edits the entry inside the file's 30). It
  refuses a rail, an id that is no test id, a test listed already and an eleventh entry before it
  writes; then it reads the list again with these rules, and puts it back exactly as it was if
  they refuse it (a security-marked test, an id that names no test as spelt).
- **Nothing else waives a failure.** `tests/waiver_guard.py` reads the list on its own, imports
  nothing from `tests/quarantine.py`, and fails every test pytest waived as an expected failure
  that the list does not name: a source `xfail` mark, strict or not, `pytest.xfail()` in a test
  or a fixture, or a quarantine bug that waives more than it lists. A known gap a test pins is
  asserted as it stands (the miss), so closing the gap reds it, as a strict `xfail` did.

The contract row `the-quarantine-is-capped-assigned-and-expiring` holds each rule the source
shows with a planted entry, and three controls that must pass: ten entries, an entry expiring in
exactly 30 days, and one case of a parametrized test. `tests/test_quarantine.py` holds the
session's half: what collection refuses, how a quarantined test ends, that an empty list changes
no test's outcome, and the guard. It is `security`-marked, so no entry may waive the tests that
prove the list's rules. The file's shape is a contract with the weekly CI health report (#3948),
which reads it for the quarantine's status: a field changes in both together.

**The diagnostic rerun.** When a pytest step of `run-job` exits 1 (tests ran and some failed)
and nothing else went wrong, its failed tests are read from the step's own JUnit report, as XML,
and rerun once, alone, in a fresh process (`-n 0` when the step ran workers; a step that names no
worker count ran in one process already, and its pytest may have no xdist), with the step's
per-test `--timeout` and inside the job's remaining time. It classifies only: the job stays red
whatever the rerun shows. On a pull request's run, the verdict's flake rule may pass a run whose
only failures it classified `flake` (see "The flake rule"); otherwise only an entry here waives a
known failure.

- **Which test a case names:** pytest names a case from its own rootdir, which can be a
  package's (`packages/personalclaw-client-py` has a pytest config of its own), so a case's
  classname is looked up from each folder at or above the paths the step collects, and counts
  only as a `.py` file under one of those paths. A case that names no such file, or two, is not
  rerun, and its record says so. The rerun's own report is read only when every case in it is one
  the step's report failed, named alike.
- **Never rerun:** a rail (`tests/rails/`), and any `security`-marked test, which the rerun
  deselects (`-m "not security"`). A failure there is red at once. A rail starts no process; a
  security-marked test still starts one, which collects its module and deselects it (exit 5),
  so the test itself never runs again.
- **A security-posture job:** the job's result is never rerun or reused, and a security-marked
  test is never rerun; an ordinary failed test inside it gets one diagnostic rerun. The suite
  jobs (`python-suite`, `python-suite-macos`) are such jobs, so their ordinary failures are
  classified, and the job stays red unless the flake rule passes them: it reads the same
  attempt's own rerun, passes ordinary flakes only, and only when every security-marked test in
  the job passed on attempt 1.
- **Recorded three ways:** each failed test as `flake` (it passed alone) or `repeated failure`
  (it failed again), or null with the reason it was not rerun, in the job record's `rerun` field;
  as a `rerun_result` property on its case in the job's report, which the telemetry collector
  reads into the test line's `rerun_result`; and as a `::warning` line. The verdict lists each
  one from the record, and a flake's job still reads red (see "The verdict"); the collector
  carries the record's words into the history's record lines, which the weekly report counts.
- **How it first failed** (`job-record/5`): each rerun test also carries `first_failure`, `timed
  out` or `failed`, from the step's own report. For pytest, a `<failure>` or `<error>` message
  that starts as pytest-timeout's (`Failed: Timeout (>30.0s) from pytest-timeout.`, or `failed on
  setup with "Failed: Timeout ..."` for a fixture), or as xdist's error for a test past its hard
  deadline (`failed on setup with "worker '<gw>' crashed while running <id>`, with `<id>` the
  test's id as Python's `repr` quotes it, a blank line, then `hard deadline:` or `hard deadline,
  from outside:`); for Vitest, one that starts `Test timed out in` or `Hook timed out in`; for
  Playwright, a first run whose status is `timedOut`. A test with several failed cases or messages
  (a failed call and a teardown that timed out) timed out when any of them did. Anything else is
  `failed`, never an open word, since the record is read back before it is written. A test that
  first timed out says so on its `::warning` line. Neither word changes how it stands.
- **The step's own outputs:** the files the step left beside its JUnit report (the real-home
  guard's `reports/real-home-guard.txt` among them) are put back after the rerun, and what the
  rerun wrote there moves to the job's scratch folder, so the job's reports describe the job.
- **Not rerun at all:** a passing job; a step that failed for any other reason (a usage error,
  the job's time running out, a signal, the credential tripwire, a program that is not pytest);
  and a step whose report is missing, older than the job or not XML. Their record's `rerun` is
  null. A test stopped by its own per-test `--timeout` is a failed test, and is rerun.
- **The job's other steps run on:** after the first step whose one fault is failed tests its own
  report names (its rerun had tests to classify), the job is red and its other steps still run,
  inside the same time, so what they leave is there for a later job. A browser leg's idle and
  stateful homes still leave the blobs `e2e` and `ui-quality` merge: before, a flake in a shard's
  first run left a leg with no blob, and both merges went red on their own, which no flake
  explains. Only that step is diagnosed. Any other fault stops the job, and so does a second red
  step: the record holds one rerun, and a job red in two steps is never a flake. The
  `lint_feedback` job is the one exception: none of its tools' faults stops the others (see
  "How a trusted job reads a candidate"), and none of its later red steps is diagnosed.

`tests/test_ci_jobs_rerun.py` plants a suite in a temporary repository and runs it through
`run-job`'s step path: a test that fails then passes, one that fails twice, one that times out
twice, and a security-marked one and a rail that fail, each job red; a package with its own
pytest root, whose failure is rerun as its own test and never as its namesake at the root; a step
stopped for its time, a signal or the tripwire, and a report it cannot trust, each with no rerun;
a rerun stopped at the end of the job's time, one the runner is interrupted in, and one whose
report cannot be read; and a session report beside the JUnit that the rerun leaves as the step
wrote it. The weekly report's flake rate counts the `flake` and not the `repeated failure` from
the report's property, and its "what the reruns found" counts each word from the job record. The
same file runs the results stage's verdict (`verdict --records`) over such a job's record,
uploaded as a GitHub runner's: an unquarantined flaky failure reads red with the flake listed,
and the same failure under a valid entry of the suite's own quarantine reads green with it listed
as quarantined.

**The web runners follow the same contract:** one retry, in a fresh process, with the same time
budget, and red on a first failure the retry passes.

- **Vitest:** under CI, `web/vitest.config.ts` adds a JUnit reporter to Vitest's own default
  reporters (the github-actions annotations on a CI runner stay), writing
  `reports/junit-web-unit.xml`, which `web-unit` declares; locally it sets no reporter, so
  Vitest's defaults stand. Any other job that runs Vitest names its own report on the command
  line, `reports/junit-<job id>.xml` (`--outputFile.junit`): `ui-quality`'s raw-control ratchet
  (`npm run ui:ratchet`) writes `reports/junit-ui-quality.xml`. The CI history names a report
  by its file, so a second job writing `junit-web-unit.xml` had its cases read as `web-unit`'s
  (`tests/rails/test_ci_junit_artifacts_tree.py`). When `web-unit`'s `npm run test:web` step
  exits 1 and nothing else
  went wrong, `run-job` reads the failed tests from that report and reruns them once in a new
  process: `npx vitest run --maxWorkers=1` (and `VITEST_MAX_WORKERS=1`) in `web/`, the failed
  tests' files only, filtered to their full names, each whole (`--testNamePattern=^(?:…)$`, the
  names escaped), so a test that passed in the step, its title's namesake in another suite
  included, does not run again. The rerun has the config's own per-test time budget, inside the
  job's remaining time. A case that names no test file under `web/` is not rerun. The rerun's
  report is read only when every test it ran is one the step's report failed (Vitest reports a
  test of a named file that the filter leaves out as skipped). The classification is recorded in
  the same three places as pytest's, and the files beside the report are put back after the
  rerun. As for pytest, a step that fails for another reason (another exit, the job's time
  running out) and a report that is missing, older than the job or not XML get no rerun, and a
  step that exits 0 with such a report is red; a rerun that exits otherwise than 0 or 1, is
  stopped at the end of the job's time or is interrupted, or whose report is missing or
  unreadable, classifies nothing.
- **Playwright:** under CI `web/playwright.config.ts` keeps `retries: 1` (a new worker process,
  beside the others, the same test timeout) and sets `failOnFlakyTests`, so a test that passes
  only on its retry fails the run. That retry is not a run alone, so it only says which tests to
  rerun. When the `e2e-shard` step (`npx playwright test …`) exits 1, and nothing else went wrong,
  `run-job` reads its JSON report (`PLAYWRIGHT_JSON_OUTPUT_NAME`). Each `flaky` test of the
  `smoke` or `chromium` project, at most two (a step with more reruns none), is rerun in one
  invocation, so the gateway starts once: `npx playwright test --workers=1 --retries=0`, each
  test's `--project` and its `<file>:<line>`, with the step's env and its reports, traces and
  outputs in the job's scratch folder, inside the job's remaining time. The step's own reports
  beside it are put back after it. It is a `flake` when it passed there and a `repeated failure`
  when it failed there. A flaky test of a project that runs only in its chain or its home (the
  stateful passes, the specs with a home of their own) is not rerun, and not classified. An
  `unexpected` test whose retry failed or timed out too is a `repeated failure` with no rerun; one
  that failed with no retry run, or whose retry ended otherwise, is not classified. The rerun's
  report is read only when every test it ran is one it reran, a `setup` test (chromium's
  dependency), or a sibling that passed or was skipped there, and its exit is 0 or 1. Playwright
  runs every test at each named place in each named project, so a test written in a loop runs
  with its variants, and two flakes of two projects run each other's place: those siblings of the
  rerun's own selection are never classified, a sibling that failed there classifies nothing, and
  a place with many variants makes the rerun longer, inside the job's time left. The record's
  `rerun` names the alone rerun's own argv and exit, or no argv when none ran. A report that is
  missing, older than the job (an earlier run's, left when Playwright exits 1 before writing one,
  as on a config that throws at load), or not of the shape Playwright writes classifies nothing,
  and says so.

Three contract rows, one per runner, hold what the tree must not add, each rule with a planted
break, each listed option, plugin and key its own, and a fourth holds the test files themselves:

- `pytest-retries-once-in-a-fresh-process-on-the-same-budget`: no option in `addopts` (the
  root's, or a package's own under `packages/`) or a catalogue step that retries in the same
  process (`--reruns`, `--count`, `--lf`, `--sw` and the like), no retry plugin loaded with `-p`,
  and no retry plugin (`pytest-rerunfailures`, `flaky`, `pytest-repeat`, `pytest-retry`,
  `pytest-flakefinder`) in the dependencies of `pyproject.toml` or a package's own, or in
  `uv.lock`, since an installed one loads itself.
- `vitest-retries-once-in-a-fresh-process-on-the-same-budget`: no `--retry`, `--repeats`,
  `--testTimeout` or `--hookTimeout` in a catalogue step; no `retry` or `repeats` in the config,
  a project's included; the two npm scripts the step runs (the root's `test:web`, the web
  workspace's `test`) held to their text, so an option there cannot change the step's retries or
  budget unseen; and the JUnit report added under CI alone, to Vitest's own reporters, at
  `reports/junit-web-unit.xml`.
- `playwright-retries-once-in-a-fresh-process-on-the-same-budget`: no `--retries`,
  `--repeat-each`, `--timeout` or `--fail-on-flaky-tests` in the step; `retries` one under CI and
  set once (a project's own `retries` is refused); `failOnFlakyTests` set; no `repeatEach`; no
  test timeout of the config's own; and the step's JSON report named.
- `no-test-file-sets-a-retry-of-its-own` (#5852, under #5809's budget): no spec under `web/e2e` sets
  `retries` other than `0` through `test.describe.configure`, or a `repeatEach` there, though
  configure takes none, and no file Vitest's projects take (`src/**/*.{test,spec}.{ts,tsx}`, which the config is held to) passes `retry` or
  `repeats`, a zero included, in a test's or a suite's options object, before or after its function,
  a table's (`each(rows)`, a typed `each<...>(rows)` and a tagged-template `` each`...` ``) or a
  shorthand key's included. Calls are found with comments and the contents of strings, template text
  and regex literals blanked, and only the top-level keys of an object passed straight to the call
  are read, comments before, inside or after a key read past. So a `{ retry: 3 }` a test body hands
  to app code is no retry, and a Playwright `retries: 0 /* none */` is none.
  `configure({ timeout })` and `({ mode })` are left alone. It reads a literal object only: options
  passed by a name or a spread (`configure(o)`, `{ ...o }`), and the test functions under other
  names (an aliased or namespace import, an `.extend()` result), are not read. The reader fails
  closed: a file that ends inside a string, template, comment or regex, or whose brackets don't
  balance, is red as one it cannot read, naming the line where what it cannot close opened, or a
  stray closer's own line, and a scan that reads fewer than 1,500 Vitest files or 60 scripts under
  `web/e2e` is red too. The usual cause in a `.tsx` test is JSX text holding an apostrophe, `//`, a
  URL, an unbalanced bracket (`1)`, `:)`), a backtick or `/*` (`render(<p>Don't wait</p>)`): write
  the character as a string in braces (`{"'"}`) or an entity (`&apos;`), or the text as a string.

`tests/test_ci_jobs_web_rerun.py` runs both web runners through `run-job`'s step path with
stand-in `npm` and `npx` that play a planted suite, the rerun's name filter applied as Vitest
applies it: a Vitest test that fails then passes, one that fails twice and one that times out
twice, in one job, and a job whose only failure is a flake, each red; a passing test of the same
title, and a title of regular expression characters, never rerun with it; each step, report and
rerun fault above; the report folder put back; and for Playwright a flaky test, a repeated failure
and a timeout twice, a job whose only failure is a flake, a retry that did not fail, and a missing,
stale or malformed report. Neither real runner is started by these tests.

## State a test leaves behind

`tests/state_leak_guard.py` (#3949), loaded by `tests/conftest.py` in every process, names the
test that leaves process-global state changed, as itself, instead of the unrelated test on its
worker that turns red later.

- **What it reads.** A non-daemon thread the test started that is still alive after a short
  grace; the working directory; the handlers for `SIGINT`, `SIGTERM`, `SIGUSR1` and `SIGUSR2`; a
  child process the test started that is still running; a socket the test opened that is still
  listening (as the port guard tracks them); and each registry a `_restore_*` fence covers. The
  first five are read when the test's setup begins and again once its teardown has ended, so a
  fixture's own threads and ports, and a `monkeypatch` change, are not the test's. The directory
  and the handlers are given back once read. The environment stays `env_guard`'s.
- **Before the fences.** The fixture `_a_test_leaves_process_state_as_it_found_it` requests every
  fence, so its after-reading of the registries is taken before any fence restores one. Such a
  change is recorded as `fenced` and never fails while its fence stands; the record is what a
  fence's retirement is judged on.
- **Never failing:** a fenced change, a file written, and a worker a `concurrent.futures` pool
  started (asyncio's executor's included), known by the pool's own register of its workers
  rather than by its name, so a pool that names its workers anything is still a pool.
- **Report mode** is the default: every leak goes to `reports/state-leaks.json`, with the test's
  real xdist worker and its position in that worker's order, and the guard's own seconds. The
  terminal summary gives the count, how many of them `--strict-state` would fail and of how many
  kinds (`N strict (M kinds)`), and the cost per test, so every run's log says it.
- **`--strict-state`** fails a leaking test in its teardown, with what it left, unless
  `tests/state_leak_allowlist.toml` names it with the issue that tracks its fix. At most 5
  entries, each exactly `nodeid` and `issue`; a list that breaks a rule stops the session.
- **Where it is strict.** Nowhere yet. The merge verdict is required, so a leaker under strict
  stops every merge until it is allowlisted, and a suite turns strict only once its own logs show
  it clean: the merge tier's Ubuntu suite (`python-suite`, on 3.12) after 5 consecutive merge runs
  show `0 strict` in each of its shards, and the macOS suite after 7 days of its merge runs do.
  `tests/rails/test_ci_catalogue_tree.py` holds the list.

- **Files written** outside the run's temporary folders: each path the test's process opens for
  writing, makes, moves or removes while the test runs, read through an audit hook
  (`sys.addaudithook`), so under xdist no worker's writes are charged to another worker's test;
  a thread of the process is the process's, and a child's writes are the child's. The run may
  write the system's temporary folder (pytest's basetemp is in it), a basetemp the run names, its
  `reports/` and pytest's cache folder, a named downloads folder, the device folder and
  coverage's data files. Recorded as `file written`, never failing, until the suite's own writes
  are known; the real-home guard already fails writes to the real home.

### The randomized-order leg

`tests/random_order.py` adds `--random-order-seed N`: the modules, then the tests within each,
in the order `random.Random(N)` draws, and nothing else, so every xdist worker draws the same
order and a different seed a different one. A module stays whole. Each process writes the tests
it ran, in its order, with its real worker and position, to
`reports/random-order/order-<seed>-<worker>.jsonl`.

`breadth.yml`'s `random-order` leg runs it every night: four shards of the run's plan on
Ubuntu 24.04 and 3.13, each running its share in two orders, seeded `run number × 10 + 1` and
`+ 2` (`${{ github.run_number }}1` and `...2`), so a rerun of the run repeats the same orders.
The leg runs the catalogue's `random-order` entry through run-job, in one step: the entry's two
command steps are the two orders, run-job runs the second whatever the first did, and the shard
is red when either was. The entry runs the suite, so the security-marked modules, and is
security posture. It is never reused
(`NON_REUSABLE`): a green is about tonight's orders alone. Both orders write the shard's ids
(`--shard-ids`), and `shard-union` holds them to `planned-ids-random-order`, the planned suite
collected on the leg's own runner and Python, so the leg runs every test the suite runs; the
file holds the later order's collection, since a seed only reorders what was collected.

Each entry keeps its seeds beside its inputs (`ran --seeds`), never among them: a red order is
the tree's, so a green on the next night's seeds is no changed input. A red stays open, as the
security corpus's does, until one of its inputs changes, and the leg's issue
(`breadth: random-order is red`) names the seeds of its red shards. Each shard uploads, whatever
its result, `random-order-<shard>`: every worker's order file for each seed, the state-leak
report for each seed (`reports/random-order/state-leaks-<seed>.json`, taken before any fence
restored), and the shard's file list. A failing
worker's own sequence is its order file. Under `--dist worksteal` a worker runs a share of the
seed's order and then tests it steals from the tail of another's, so
`pytest -n 0 tests --shard-list <shard.txt> --random-order-seed <seed>`, which reruns the
seed's whole order in one process, runs no one worker's sequence. `--replay-order <file>` runs
one: exactly the tests the file lists, in its order, in one process. The file is a worker's
order file or one node id a line, and a listed test the run did not collect stops it.

### The one-order flake

A test that fails in one of the two orders and passes in the other is a flake or an order
dependence. The entry's `rerun = "replay-order"` tells them apart for the release gate alone:
the shard stays red, and no other reader takes it for a flake.

- **The replay** (`tools/ci/jobs.py`, `diagnose_replay`). When an order's step failed exactly one
  test, run-job replays that test's worker's whole order once, after both orders ran:
  `--replay-order` on its order file, in one xdist worker (`-n 1 --dist load`), with the step's
  other options as they were, inside the job's remaining time. Every test that ran before it in
  that worker runs before it again, a rail and a security-marked test too, and a test that fails
  only in a worker fails there too. The file is the one order file of that seed naming the test,
  exactly once, at positions 1 to n. A case a crashed or replaced worker left, a security-marked
  test, a second order file, a replay that did not finish, or a report that does not name the
  test exactly once is `the replay didn't run`, with why. Its word, `passed replayed in its
  worker's order` or `failed again ...`, goes to `replays/<job>-<shard>.json` in run-job's
  `--out`; the job record's `rerun_result` stays null, so neither the verdict nor the weekly
  report reads it.
- **Breadth's evidence** (`breadth_evidence.one_order_red`). `ran` reads both orders' JUnit
  reports, the replay and the shard's list (`BREADTH_ORDER_REPORTS`, `BREADTH_REPLAY`,
  `BREADTH_SHARD_LIST`). A red shard keeps `one_order_red` beside its red: `accepted` only when one
  seed failed exactly one test, the other collected the same tests and passed it, the replay of
  the red seed passed it, and neither the replay nor the security census (read with `ast`, never
  imported) names it security-marked. A green shard keeps `passed_by_file`: for each test file, a
  digest of its tests that passed under both seeds. A shard whose step was green is green only
  when both reports show their orders ran its tests: each holds a test that ran, passed or failed,
  and both hold the same tests. A collect-only order, one whose tests were all deselected or
  skipped, one that ran a part of the shard, and a report not named or not read are red, with
  `orders_not_run` saying why.
- **The release gate** (`release_tag.breadth_green`) passes over one accepted one-order red at
  most, across every shard and attempt of its run, and only when: no run among the last 10 breadth
  runs before it, nor of the last 14 days, passed over the same test, and a run whose records do
  not read rules none out; the last green breadth among the last 30 ran the test's file at the
  blob the commit holds, with the digest of that file's passing tests the red's other seed has;
  and an open `Flaky test: <id>` issue, filed by the flaky-tests workflow's account or a
  maintainer, owns it. The gate prints the flake beside the run: both seeds, the replay's word,
  the green run and the issue. A carried one-order red is red: a release rests on what its own
  run measured.

### Finding the test that left another failing

`python -m tools.ci bisect-pollution <nodeid> --orders <folder>` (`tools/ci/bisect_pollution.py`)
names the test that left another failing, from a red shard's `random-order-<shard>` artifact. It
reads the failing test's worker's order file (`--seed` and `--worker` pick one when the test ran
in more than one) and replays that worker's tests with `pytest -n 0 --replay-order`:

1. the failing test alone: if it fails there, nothing before it is to blame;
2. every test its worker ran before it, then it: if it passes, the sequence does not repeat the
   failure;
3. half of the tests before it, then it, keeping whichever half still fails it, until one is
   left;
4. that one, then the failing test, when no run has yet shown the pair failing.

So *n* earlier tests take at most `2 + ceil(log2 n)` runs, and one more when the last is
unproven: 512 take at most 12. A failure that needs two earlier tests together shows as the
last pair passing, and is said so. Each run has a `--basetemp` and a JUnit report of its own,
and only the failing test's result moves the search. `--out` writes the finding as JSON.

## The release manifest

`tools/ci/release_manifest.py` (#3911) records every artifact a release built and smoked, in one
manifest, before anything publishes. The release's build writes and verifies it, in
`release-artifacts.yml`'s `manifest` job, on every release tag and every weekly rehearsal; the
release's approval and its publish phase will read it.

- **What it holds.** Each staged file's sha256 and size, by its path in the staged folder; each
  image's per-platform digests and its multi-platform index digest, the sha256 of the index bytes
  the registry stores; the full ref and the commit it was built from; and its own digest, the
  sha256 of every other field in canonical form (sorted keys, no spaces, UTF-8). The attestation
  manifests a BuildKit build adds beside each platform's are covered by the index digest, and are
  not platforms.
- **What built each artifact, as it ran** (#4585's step 7). One build per job that built an
  artifact: the runner image its set-up log reported (`Image` and `Version`) and the one the image
  itself names (`ImageOS` and `ImageVersion`), both kept since the two versions can differ on one
  runner (rehearsal run 40028736768's desktop-linux job); every action the job
  downloaded, nested ones included, with the SHA each resolved to, read from that same log rather
  than from the workflow text; the base images that ran, by digest (an image's from the SLSA
  provenance BuildKit attached to each platform, with the workflow containers the job pulled); the
  Python, uv, Node and npm versions it used (an image's build names none, its bases being its
  toolchain); and the artifacts it built. Each job writes its part as its last step
  (`tools/ci/build_identity.py record`); the manifest job finds that job in its own run by the
  runner's name and reads its set-up log through the API with `actions: read`
  (`build_identity.py collect`). The write refuses a build missing either runner image version, an
  action with no SHA, an image's build with no base digest, a file's build missing a tool, and an
  artifact no job or two jobs claim.
- **What it refuses to stage.** A symlink, a special file, a file or folder it cannot read, an
  empty folder, a hidden name, and a name with a space or a control character, each by name, never
  skipped: a release publishes what the folder holds. An index that is not a multi-platform index,
  that names a platform twice or none, or that spells a platform with anything but lowercase
  strings, is refused too.
- **Reading it back.** Every reader names the approved digest. A manifest whose bytes are not
  canonical, that repeats a key, that does not hash to its own digest, or that is not the approved
  one is refused.
- **`python -m tools.ci release-manifest write --staged <folder> --image NAME=INDEX_FILE ... --ref
  <full ref> --commit <sha> --builds <file> --out <file>`** writes it outside the folder it
  describes, and prints `digest=` to the step's outputs. Inside is decided by the folder's
  identity, not the spelling of the path, so neither a symlink into the folder nor a case variant
  of its name on a disk that ignores case puts the manifest in it.
- **`verify --manifest <file> --digest <approved> --staged <folder> --image NAME=INDEX_FILE ...`**
  names every missing, extra and changed file and image, and exits 1 on any.
- **`compare --manifest <file> --digest <approved> --select <glob> ... --published <file>`** holds
  an already-published target against the manifest before anything is written to it. The target
  is a JSON object of what it lists, each object's name (a file's basename, an image's name) to
  its digest (PyPI's bare hex is read as sha256). An object the selection names and the target
  lacks is created, an identical one is resumed, and a different one, or one the target holds that
  the selection does not name, fails with nothing to create or resume. A moving tag (`:latest`,
  `:X.Y`) names an earlier release on purpose, so the target lists only the digest of the tag that
  names this release.

Every verb exits 2 on input it cannot rely on (a file it cannot read, JSON it cannot parse, a path
it cannot write), with no `-h` and no option given twice, as `verdict` does, and runs as `python3
-I tools/ci/release_manifest.py` from a trusted job's checkout. `tests/test_ci_release_manifest.py`
holds every refusal to a row naming its reason, beside a control that passes.

## Supply chain

The actions, images and tools the workflows and Dockerfiles fetch are named exactly, so a run
tests the same inputs on a day nothing in the repository changed, and every job holds only the
token permissions it uses. The rules live in `tools/ci/supply_chain.py` (with the shell reader
in `tools/ci/shell_installs.py`), the policy they read in `tools/ci/supply-chain.toml`, and
`tests/rails/test_ci_supply_chain_contract.py` holds each rule as a row with planted violations.

### What the check reads, and what it does not

It reads every workflow (`.yml` and `.yaml`), every local action's `action.yml` (its steps
are judged as if they ran in the job that calls it), every Dockerfile or Containerfile in the
tree whatever its spelling, `.github/dependabot.yml`, `.nvmrc`, the root `package.json` and
`package-lock.json`, each image's npm manifest and lock under `deploy/docker/`, the policy, and
every shell script in the tree (`.sh` or `.bash` in any case, or a file with no suffix whose
first line opens a shell, such as a git hook). A workflow or action file that does not parse
fails (`workflow-yaml`), and that rule cannot be waived.

A step's `run:` is read, and so is each repository script it runs as `sh <path>`, under the
step's rules, and each script that script runs the same way, to a depth of four. `sh <path>` is
the one way to run a repository script, so every script a step runs is read: the path is a
repository path (`$GITHUB_WORKSPACE/` in front is the checkout's root, and `./` or `//` in it is
read in normal form), and a wrapper the reader already takes off (`sudo`, `env`, `timeout`, an
assignment, `uv run` and its options) runs the `sh <path>` behind it. Every other way of running
one fails, and none is skipped, in the step's text and in every script it reads: another shell or
a shell option (`bash x.sh`, `sh -e x.sh`, `bash -o pipefail x.sh`), `.` or `source`, a bare path
(`./x.sh`, `tools/ci/x`, `.githooks/pre-push`), a shell fed a script on its standard input (a
pipe, `< x.sh`, a here-string), an interpreter handed code that names one (`python3 -c`, a heredoc
`python3` reads), and a command that names one without running it the check knows of (`cp x.sh`;
`shellcheck`, `chmod`, `git`, `test` and the like only read it). So does a script the tree does
not hold, one named through a variable the check cannot read (`$ROOT/x.sh`), a file outside the
repository (`sh /tmp/x.sh`), a file a download in the same text wrote (`curl -o f …; sh f`), and
a script past the depth or one already being read. A shell that only reads its script (`sh -n`)
runs nothing in it, a heredoc a shell reads is read as its lines, and a system file sourced
(`. /etc/os-release`) is not the repository's.

It does not read, and review holds instead:

- **compose files.** The only images they name are the project's own GHCR images, which
  `clean-machine-walkthroughs.yml`'s `v3-container` pulls at `latest` on purpose: the
  published image is what that job tests.
- **`[build-system] requires`** in a `pyproject.toml`. The root pins its build backend exactly,
  and `tests/test_verify_wheel_contract.py` holds it equal to `uv.lock`;
  `packages/personalclaw-client-py` does not yet.
- **The pre-commit hook and Nix.** No workflow runs the hook. `flake.lock` locks nixpkgs by rev
  and hash, and `nix/pins.toml` pins each wheel by sha256.
- **What an exact pin brings with it.** An exact version names the tool, not its dependencies:
  without a lock or hashes the dependency tree resolves on the day. That is true of
  `pip-audit`'s tree, PyInstaller's hooks, and installs of this project itself (editable, as a
  uv tool, or the client package). Exact top-level pins are the boundary this check
  holds; transitive pins come from a lock (`uv sync --locked`, `npm ci`,
  `pip install --require-hashes -r`).
- **Whether a comment's digests are the image's.** The contract runs offline: it requires the
  comment above an image to name the tag the line pins and each platform's own digest, but
  does not ask a registry whether those digests are that tag's.
- **A download run in a later step.** A download piped into a shell or an interpreter, given
  as `<(curl …)` or as `sh -c "$(curl …)"`, fails; a file downloaded in one command and run in
  another (`curl -o x.sh … && sh x.sh`) is not traced.

### How to pin

- **An action:** a full commit SHA with its exact release as a comment,
  `uses: owner/repo@<40-character sha> # vX.Y.Z`. A bare `# v7` fails. A `docker://` action is
  an image and is pinned as one.
- **A workflow's container or image:** a tag with the digest of its linux/amd64 manifest, and a
  comment above it naming that platform and the index the manifest belongs to:
  `# ubuntu:26.04, the linux/amd64 manifest of index sha256:<index>`. Pinning the index digest
  itself fails, because an index is not any one platform's image.
  The line must hold the whole value: an image behind a trailing comment, a `${{ }}`
  expression or a flow mapping fails, and so does a `services:` image. setup-buildx's BuildKit
  image (`driver-opts: image=`) is judged the same way.
- **A Dockerfile base:** a tag with its index digest on the `FROM` line, and a comment above it
  that names the tag and gives each platform's own manifest digest
  (`#   linux/amd64 sha256:<digest>`), none of them the index. Write the base on the `FROM`
  line: a base named through an `ARG` fails, because Dependabot cannot move it, and a build
  that overrides a base `ARG` with `--build-arg` or `build-args` fails too. `COPY --from=` and
  `RUN --mount=from=` an image are judged as bases. Dockerfiles are read wherever they are in
  the tree, under any spelling (`Dockerfile-dev`, `app.dockerfile`).
- **An image a `run:` step fetches:** `docker run`, `pull` and `create`, and the `FROM` of a
  build fed on stdin, are judged as workflow images. The project's own GHCR images, and an
  image an earlier step of the job builds with `--tag`, are what those jobs test, so they pass.
- **An install a `run:` or `RUN` performs:** an exact version (`tool==X.Y.Z`, `pkg@X.Y.Z`), a
  lock (`npm ci`, `uv sync --locked`, `pip install --require-hashes -r`), or this project
  itself (a path in the checkout, a built wheel, or `personalclaw`). A URL, a VCS reference or
  a `$VAR` is never this project. A version through a variable counts only when the step's,
  job's or workflow's `env:`, or the Dockerfile's `ARG` default, gives it a literal exact value.
  `npm install` in a workflow, `npx` of a package neither pinned nor installed by an `npm ci`
  earlier in the job (from the checkout's root, for the root lock) or in the Dockerfile stage
  (of a lock that stage copied in from the build context before it), `uvx`, `pipx run` and
  `uv run --with` without a version, `uv pip sync` without hashes, and installers of other
  ecosystems (`go install`, `cargo`, `gem`, `pnpm`, `yarn`, `bun`) all fail. The command is
  found wherever the shell would run it: after `if`/`then`/`do`, inside `( )`, `{ }` and
  `$( )`, behind `sudo`, `env`, `timeout`, `xargs` and the like, in `sh -c "…"`, behind a
  Dockerfile `RUN`'s flags, in its exec form and in its heredocs. A `#` comment after a pin is
  not part of it.
- **An image's npm tools:** a `package.json` under `deploy/docker/` (today
  `deploy/docker/agent-clis/`, the gateway image's four agent CLIs) pins each tool exactly, with
  no range, under `dependencies` and no other field (`npm ci` installs optional and peer
  dependencies too). The `package-lock.json` beside it must have been generated from it: the
  same names at the same versions in the manifest, in the lock's root and in the lock's
  `node_modules` entries. Every package that lock holds, direct or deep in the tree, is fetched
  from the npm registry under a sha512 integrity. A Dockerfile stage copies the pair in from
  the build context and runs `npm ci` after the copy, in that stage. No install anywhere else
  (`npm install -g`, `npm i`, `npm add`, a pinned one included, in a workflow or a Dockerfile)
  fetches one of the tools that manifest names. To move a tool, edit its pin and run
  `npm install --package-lock-only` in that folder, or take Dependabot's PR, which does both.
- **A download a shell or an interpreter runs** fails: piped into `sh`, `bash`, `python` and the
  like (through `tee` or `sudo -E` too), or given as `<(curl …)` or `"$(curl …)"`. The one
  allowed is the public installer, `https://personalclaw.dev/install`, piped into `sh` by
  `tools/ci/install_smoke_served.sh` when `breadth.yml`'s install-smoke step that tests the
  served installer runs it itself, and nowhere else: not in that step's own text, not in another
  script it runs, not through another script, not from a copy of the script. The staged
  installer, `deploy/website/install.sh`, is the artifact the staged step tests: when that step
  runs `tools/ci/install_smoke_staged.sh` and that script runs it, its uv bootstrap from Astral's
  installer and its install of this project at a floor are its subject, and every other line of
  it is read as any script is; from any other step, through any other script, or as a copy, it
  is read as any script is. The bootstrap holds only while the file still names Astral's
  installer.
- **A setup action:** a literal exact version or the file that names one, never `check-latest`
  (anything but a literal `false` fails) and never an expression. setup-qemu names its binfmt
  image by digest; setup-buildx names an exact buildx release, and its BuildKit image by digest
  in `driver-opts`. A setup or install action the check does not know fails until its version
  inputs are added to `SETUP_INPUTS` (or `INSTALLS_BUNDLED`, for one whose pinned release
  bundles its tool) in `tools/ci/supply_chain.py`.
- **Node:** every Node that CI or an image runs is on a line `[node_end_of_life]` dates, before
  that date: `.nvmrc`, each setup-node version, and every `node:<tag>` image a workflow, an
  action or a Dockerfile names. A setup-node `node-version-file` other than `.nvmrc` fails, and
  so does an OS package's `nodejs`, whose line is the distribution's. The dates come from the
  Node.js release schedule. Add a line when the repository moves to it, and leave past lines
  in place.

Other OS packages (`apt-get`, `apk`, `brew`) are outside the install rule. They come with the
image the job runs in, which is pinned by digest, or with the runner image, which every job
logs in its Runner identity step.

- **A program a workflow or a local action downloads and runs** is pinned by hand, since
  Dependabot cannot move it: by its exact URL, its SHA-256 and its version, recorded in
  `tools/ci/pinned-downloads.toml` with its provenance and licence. The pin-refresh job (#4585)
  reads that file to say when one is stale. Today it holds one, the setup action's ffmpeg build.
  To move the ffmpeg pin:
  - pick a newer month-end `autobuild-YYYY-MM-DD-HH-MM` release, since only those are kept;
  - take its `linux64-gpl` asset and read that asset's `digest` from
    `gh api repos/FFmpeg-Builds/FFmpeg-Builds/releases/tags/<tag>`;
  - change the URL, the digest, the version and both cache keys together, in the action and in
    the record. The setup-step rails hold them to one another.

### A registry that refuses a pull

A registry can refuse a pull it would serve a minute later: Docker Hub's pull limit,
mirror.gcr.io's per-minute quota, a 502 from its front end. Such a refusal fails a job that
changed nothing near it, so every registry pull CI makes runs through `tools/ci/pull_retry.sh`,
as `sh tools/ci/pull_retry.sh [--stdin] <command>`. It runs the command again only when its
standard error reads as the registry's 429 or 5xx, at most four times in all, after 30, 60 and
120 seconds, and exits at once with the command's own status on any other failure. The command's
standard output passes through untouched, so a `skopeo inspect --raw` read through it is still
the manifest, and `--stdin` keeps a heredoc's Dockerfile for each attempt.

The `pull-retry` rule holds it. In a workflow's or a local action's `run:`, a catalogue job's
command and a repository script, `docker pull`, `docker build`, `docker buildx build` and
`skopeo inspect|copy` from `docker://` run through the helper. A `docker run|create` of an image
the job neither built, loaded nor pulled through it first is a pull of its own. setup-buildx's
BuildKit image is pulled through it by an earlier step, since setup-buildx starts the image the
daemon holds. And the helper runs those pulls and nothing else, never a test: a retried test
would hide a red. An action that pulls inside itself (setup-qemu-action, which runs its own
`docker pull` even after loading its cache, and a build action) is a violation until its pull
moves to a step; the policy waives the five there are today (four in the release's images job
and the smokes, one BuildKit pull the release's job does not yet make first), until 2026-12-30.
A job's `container:` and `services:` are pulled by the runner before any step, outside the rule.

### How a refresh arrives

Dependabot's version updates for Python, npm and actions wait a week after a release before
proposing it (`cooldown: default-days: 7`), so a broken or compromised release has time to be
noticed and pulled first. The wait never delays a security update. The `docker` block keeps
Dependabot's three-day default, because a base-image bump is how the images' OS security fixes
arrive, and images have no separate security-update path.

- **Actions:** Dependabot's `github-actions` ecosystem, weekly. Its PR moves the SHA and the
  comment together.
- **Python dependencies:** Dependabot's `pip` ecosystem, weekly, in one `python-deps` group. A
  PR that moves a `[project]` constraint leaves `uv.lock` stale and fails `uv sync --locked`, so
  re-lock it on the branch (`uv lock`, with the uv CI pins) or close it. Each upper bound
  `pyproject.toml` holds on purpose has an ignore at its own major, and
  `tests/test_dependency_bounds.py` holds the two lists equal. The `uv` ecosystem would rewrite
  the lock with the constraint, but Dependabot's updater runs a uv older than
  `[tool.uv] required-version`, which refuses it.
- **The build backend:** `[build-system] requires` pins setuptools exactly, equal to the
  setuptools `uv.lock` resolves (`tests/test_verify_wheel_contract.py`). Dependabot ignores it,
  since it would move the pin without the lock. Bump both in one commit: edit the pin, then
  `uv lock --upgrade-package setuptools` with the uv CI pins.
- **Dockerfile bases:** Dependabot's `docker` ecosystem for `deploy/docker/`, weekly. It moves
  the `FROM` line. In the same PR, refresh the tag and the platform digests in the comment
  above it by hand, since Dependabot does not read comments, and the contract fails a comment
  that no longer names the tag. Node has a group of its own and no major moves: a Node line
  change also moves `.nvmrc`, `release-image-tooling.yml`'s base (held equal to
  `Dockerfile.web`'s) and `[node_end_of_life]`, so it is a reviewed edit. The contract's plants
  read today's pins from the tree, so a refresh needs no test edit.
- **The gateway image's agent CLIs:** Dependabot's `npm` ecosystem for
  `deploy/docker/agent-clis/`, weekly, in one group, so the adapters and the CLIs they drive
  move together. Its PR moves the exact pins and the lock in one change, and the catalogue's
  `image` entry, whose inputs reach the lock, builds and smokes the image on it: the smoke resolves each of
  the lock's commands in a login shell, and the image build fails on a command whose link does
  not reach an executable. The contract fails a folder under `deploy/docker/` with an npm
  manifest that no Dependabot `npm` entry watches, an entry for one that waits less than seven
  days or moves its packages in anything but one `patterns: ["*"]` group, and a workflow whose
  `paths:`, or a catalogue entry whose inputs, run it on a change of a Dockerfile but not on a
  change of a lock that Dockerfile installs.
- **Workflow containers, QEMU, BuildKit and buildx:** a reviewed edit, by hand. The release's
  QEMU and buildx steps (`release-artifacts.yml`'s `images` job) are also run by
  `release-image-tooling.yml`'s `pin-smoke` job on every pull request that changes
  `release.yml` or `release-artifacts.yml`: a two-platform build of a two-line image on the
  images' own node base, with no permissions, no other action and nothing pushed. The contract
  holds its pins and base equal to the release build's and `Dockerfile.web`'s, and requires it
  to build every platform the release builds. Its `layout-smoke` job runs the release's layout
  path on the same pins: the image built to an OCI layout with the release's attestations, each
  platform loaded from it and run, and the layout copied with the release's own `skopeo copy
  --all --preserve-digests`, to a second layout on the runner that must hold the same index. The
  contract holds it to the same pins, no permission, and copies only to a file on the runner. `image-pins.yml` asks each workflow container's
  registry every Monday, anonymously, what its tag names now (`python -m tools.ci image-pins`
  runs the same check locally). It names each pin whose tag has moved, with the new digest for
  the pin and the new index for its comment, and keeps one "Pinned images to refresh" issue
  open on `main` until the refresh merges. The refresh moves every copy of each old digest in
  the tree, not only the pin: the catalogue, a step that records the image and the rails'
  plants can hold one too (#5273 moved five files for two pins). A pin whose comment names no platform and index, an
  unknown registry, or a tag or platform that is gone fails it too. It holds `contents: read`
  and `issues: write`, and moves no pin itself.
- **Tools named by hand** (`pip-audit` in the audit job, `wheel` in the gateway image,
  `pyinstaller` and its hooks in the desktop builds, and uv's one release): the refresh pull
  request below moves them. `packaging` in `release.yml`'s notes step is named at the version
  `uv.lock` holds, and a test holds the two equal: a Dependabot python-deps PR that moves
  packaging in `uv.lock` is red until that line follows, so the refresh leaves any package
  `uv.lock` holds alone.
- **The pin check:** `action-pins.yml` asks the GitHub API, once per release, which commit
  each pinned tag names, following an annotated tag to its commit. It reads the workflows and
  the local actions. It fails on a SHA that is not its tag's commit, a tag that is gone, and a
  pin with no release comment. It runs weekly, for a tag that moves upstream, where an answer
  the API could not give fails too; and on every pull request that changes a workflow, a local
  action or the check, where such an answer is a warning, so an API blip cannot turn the pull
  request red. It holds `contents: read`, and uses its token for reads only.
- **The refresh pull request:** `pin-refresh.yml`, every Tuesday and by hand on `main`, makes
  the edit the two checks above only report (`python -m tools.ci pin-refresh plan --write`). It
  moves each workflow image whose tag has moved to its new platform digest and index, and each
  action to the newest release on its major line that is at least a week old (Dependabot's
  cooldown), or to its own tag's new commit when that tag has moved. Every copy of an old pin in
  the tree moves with it. It moves each tool a workflow, a local action, a Dockerfile or the
  catalogue installs as `name==X.Y.Z`, for a package `uv.lock` does not hold, and uv's release
  (`[tool.uv] required-version`), to PyPI's newest final release on the same line (the same
  major, or the same minor below 1.0) that is at least a week old. A tool's copies move under
  `.github/`, `deploy/`, `tools/ci/`, `docs/` and `pyproject.toml`, uv's in setup-uv's
  `version:`, the image's `ARG UV_VERSION` and the floor too, and never in `tests/` (the rails
  read those pins from the tree) or the changelog. When something moved, it opens one pull request on a branch of its
  own (`pin-refresh/<run id>`), signed off by the pin-refresh App's bot account, and closes the
  App's older open refresh as superseded; one already open with the same updates is left alone.
  The body names each update's old and new identity and its release notes, and lists any pin it
  could not resolve, which also fails the run and is never written as current. The pull
  request merges like any other: up to date, the normal verdict green.
  - The job's own token holds `contents: read`. Its writes go through a token minted from the
    App (`vars.REFRESH_APP_CLIENT_ID`, its client ID, and `secrets.REFRESH_APP_KEY`), held in the
    `pin-refresh` environment, which only `main` may use. The token asks for contents and
    pull-requests write, and for workflows write only when a workflow file changed: GitHub
    refuses an App's push to `.github/workflows/` without it. It reaches git through the
    environment for the one push, never a command line or the checkout's config.
  - It never force-pushes and pushes no other branch. The App is no bypass actor, and nothing
    here reads or changes a ruleset.
  - Dependabot's weekly action update can propose the same release. Whichever merges first wins,
    and the other closes: Dependabot drops its pull request once main holds the release, and the
    next refresh finds nothing to move.

### Least privilege

- No `write-all`, and every job declares its permissions or inherits declared ones. A job that
  calls another repository's workflow declares them too; a call to a local workflow is exempt,
  because that workflow's own jobs are read here.
- A write is granted on the job that uses it, never at the top of a workflow, where it would
  reach every job added later.
- Every write a job holds, and every checkout that keeps its credentials, is an
  `[[audited_write]]` in the policy: the workflow, the job, the permission, the steps that use
  it and why. A write that is not listed fails, and so does an entry that matches nothing. A
  credential entry names each checkout that keeps its credentials by a `name:` no other checkout
  in the job shares. A local action's checkout may never keep them, since it runs in every job
  that calls it. Every checkout sets `persist-credentials: false` today, so none is listed.
- No workflow-level, job-level or job-container `env:` hands the job token or a secret to every
  step, in any spelling (`secrets.X`, `secrets['X']`, `toJSON(secrets)`, any case); set it on
  the step that calls the API. An `env:` that is an expression fails, since its variables cannot
  be read.

The audited writes today:

| Workflow | Job | Permission | Used by |
|---|---|---|---|
| `pr-feedback.yml` | `lint-help` | `pull-requests: write` | the lint remediation comment |
| `release.yml` | `pypi`, `pypi-client` | `id-token: write` | Trusted Publishing to PyPI |
| `release.yml` | `images` | `packages: write` | pushing the two images to GHCR |
| `release.yml` | `notes` | `contents: write` | creating the GitHub Release |
| `release.yml` | `attest` | `id-token: write`, `attestations: write` | build-provenance attestations |
| `release.yml` | `attest-apk` | `id-token: write`, `attestations: write` | the signed Android APK's build provenance |
| `breadth.yml` | `report` | `issues: write` | one issue per red nightly leg |
| `flake-report.yml` | `report` | `issues: write` | the one "Weekly CI health" issue |
| `flaky-tests.yml` | `flaky-tests` | `issues: write` | one issue per flaky test |
| `codeql-alerts.yml` | `codeql-alerts` | `issues: write` | one issue per new CodeQL alert on main |
| `settings-report.yml` | `report` | `issues: write` | the one "Repository settings drift" issue |

### The dependency audit

`tools/ci/audit.py` audits the graphs core ships, read from its locks and never from a fresh
resolution, so a lock pinned to an older vulnerable release is reported even when a fresh
resolution would be clean:

- **Python:** `uv export --locked` once per shipped graph, with the extras its artifact
  installs (`PYTHON_GRAPHS`: the wheel, the gateway image's `uv export` in
  `deploy/docker/Dockerfile.backend`, the desktop bundle's `uv sync` in `release.yml`),
  audited by `pip-audit --no-deps --disable-pip`. `tests/test_ci_audit.py` reads each graph's
  extras from the file that installs them. The export keeps each pin's environment marker,
  which pip-audit would read for the Linux runner it runs on, so the audit reads it for the
  platforms and Pythons the artifact installs on instead (`TARGETS`: the desktop bundle's
  macOS and Linux legs, the image's two arches, the wheel's POSIX platforms), keeps each pin
  whose marker holds on one of them, without the marker, and drops the rest. A marker on what
  it cannot know of a platform (an OS release or build, an extra) fails the job. The job
  summary names where each graph was read for, and `tests/rails/test_ci_audit_tree.py` holds
  `TARGETS` to the files that build each artifact.
- **npm:** `npm audit --package-lock-only` on the root `package-lock.json`, every workspace
  and build tool included, since build tools run in CI and shape the artifacts, and on each
  image's own lock under `deploy/docker/` (today the gateway image's agent CLIs), from its
  folder with `--prefix`, as a graph of its own: a waiver names that lock as its `file`.
  `tests/rails/test_ci_audit_tree.py` holds every lock under `deploy/docker/` to be one.

It fails on a tool that did not run (no report, or one that cannot be read), on a high or
critical finding no live waiver covers, and on a waiver that is expired, more than 30 days
out, missing a field, or matching no finding. A tool that could not reach its advisory service
(PyPI for pip-audit, the npm registry for npm audit, each by the closed list of what it writes
then) is tried again after 15, 45 and 90 s, three more tries in the whole run. If it still
cannot, the job stays red, under the `infrastructure` title, so the red says it was the network.
The merge verdict does not read it as flake-class: the audit's step runs the head's `tools/ci/`,
which can print the same title (#5848). It is never green when it did not run. pip-audit reports
no severity, so a Python finding gates as a high one would. Every other finding is listed in the
job summary.

It runs as breadth's nightly `audit` leg every night, whatever changed, and in the merge tier
when a change reaches what it audits: the catalogue's `audit` entry is marked
`nightly = "audit-nightly"`, so the plan selects it by its inputs (the locks and manifests, its
code and waivers) rather than holding it in every plan as a live job. A new advisory on a
dependency no pull request touched therefore surfaces on breadth's nightly red, whose issue the
leg opens, and the release gate's breadth check holds a release on that red until it is fixed or
waived. The release half, refusing an unwaived critical, is #3911's.

Waivers are `[[waiver]]` entries in `tools/ci/audit-baseline.toml`, in the form of the
exceptions below. Not audited here: the apps' and the website's locks, which their own
repositories audit, and the images' OS packages, which need a scanner of their own.

### Dependency review

`.github/workflows/dependency-review.yml` runs on `pull_request`, as feedback: it is the head's
own copy, and gates nothing (#3908). It holds `contents: read` and no checkout:
`actions/dependency-review-action` reads the pull request's base and head commits from the event
and asks the dependency-graph API to compare them, and it fails on a dependency the pull request
adds, or moves to, with a known vulnerability. The gate is the one required `merge-verdict`,
which reads the same comparison itself by the same rule (see "The merge controller's poster"),
so a pull request cannot edit what reviews it. The apps and the website run the same workflow.

### Nothing throws an exit status away unseen

The contract row `nothing-throws-an-exit-status-away-unseen` (`tests/ci_masking.py`) finds
every `|| true`, `|| :` and `continue-on-error` in a workflow, a Dockerfile or a script under
`scripts/`, and requires each to be named in its list with a reason. An entry that matches
nothing fails, and a tolerated pytest step must have its outcome read back by a later step of
its job. It reads the spellings the tree uses; `set +e`, `|| echo` and the like are review's
to catch.

### Exceptions

An `[[exception]]` waives exactly one violation of one rule in one file, while a pin cannot hold
yet. It names `file`, `reference` and `scope` exactly as the row prints the violation (for a
workflow step, `<job> <step>: <problem>`; a repeat of the same problem in a file gets ` (2)`),
with an `owner`, a `reason` that says what ends it, and an `expires` date at most 30 days after
the day it is written. Every field but `expires` is a non-empty string. Only the pinning rules
may be waived (`action-sha`, `image-digest`, `run-install`, `setup-floating`, `node-eol`); a
write is audited, never waived, and a file that does not parse is never waived.

An expired exception, one more than 30 days out, one that matches nothing, one that matches
more than one violation, and one missing a field all fail. To renew one, set a new expiry and
say in the reason what has changed. To end one, fix the reference and delete the entry: an
exception left behind after its violation is gone fails as matching nothing.

The day an exception expires, or a Node line reaches its end of life, CI goes red with no
change to the repository. That is the policy: a dated exception is a deadline, and a Node past
its end of life gets no security fixes. Renew or fix before the date.

There are no exceptions today. The contract's exception rows plant their own exception beside a
planted install, so they hold whether or not the policy has one.

## The settings report

`.github/workflows/settings-report.yml` runs `python -m tools.ci settings-report` every Monday at
07:41 UTC, and on a dispatch. It reads the live settings of core, the apps and the website and
compares them with `.github/settings-expected.json` and with each repository's own
`.github/rulesets/*.json` on its default branch. It sends GETs only and writes no setting. Any
difference fails the run, and on `main` it opens or edits the one open issue titled "Repository
settings drift" that the workflow's account opened, one line per difference, and closes it once
a run finds none.

What it reads, for each repository:

| Setting | What it compares | Read with |
|---|---|---|
| each ruleset | target, enforcement, conditions and rules, against the file of the same name; a ruleset with no file, or a file with no ruleset, is drift | the job token |
| bypass use | the week's rule suites whose result is `bypass`; each one fails unless `allowed bypass` names its actor and ref prefix (none does) | `SETTINGS_READ_TOKEN` |
| `classic protection` | the default branch's classic protection, or `null` for none | `SETTINGS_READ_TOKEN` |
| `merge methods` | merge commits, squash and rebase | `SETTINGS_READ_TOKEN`, through GraphQL: the repository answer shows them only to a caller that may push |
| `security` | secret scanning, push protection, Dependabot security updates | `SETTINGS_READ_TOKEN` |
| `dependabot alerts` | on or off | `SETTINGS_READ_TOKEN` |
| `dependency graph` | on (its SBOM answers) or off; dependency review fails on every pull request without it | the job token |
| `codeql default setup` | its state, query suite and languages | `SETTINGS_READ_TOKEN` |
| `actions` | whether Actions run, the allowed actions, `sha_pinning_required` | `SETTINGS_READ_TOKEN` |
| `workflow token` | the default token's permissions, whether Actions may approve pull requests | `SETTINGS_READ_TOKEN` |
| `fork approval` | which outside contributors' runs wait for approval | `SETTINGS_READ_TOKEN` |
| `environments` | every environment: reviewers, self-review, wait timer, and the branches and tags it deploys from | the job token |

GitHub returns a ruleset's bypass list only to a caller with write access to that ruleset, so
the report compares a ruleset's `bypass_actors` only when an answer carries them, and otherwise
checks what a bypass list allows by its use: any bypass in the week fails. The list itself is
read back with the maintainer's own login when a ruleset is applied.

**The credential.** No workflow token can hold administration read. `SETTINGS_READ_TOKEN` is a
fine-grained token the maintainer mints for the three repositories with Administration and
Metadata read and nothing else, and keeps as a secret of the `settings-report` environment, which
only `main` may deploy to, so a branch's copy of the workflow cannot reach it (a repository
secret would reach every branch's runs). The report holds that environment's deployment policy
to `main` alone, and `tests/rails/test_ci_settings_report_tree.py` holds the workflow to its one
job, its schedule and dispatch, and the issue on `main`. A setting the report cannot read,
because the token is missing, expired or short of a permission, fails as `not read`, never as a
pass. Renew the token before it expires.

**Changing a setting.** Change the setting and its value in `.github/settings-expected.json` (or
the ruleset file) together, in a pull request that says why. A setting changed by hand alone is
drift the next Monday.

`tests/test_ci_settings_report.py` holds each row on planted API answers: a secret scanning,
push protection, CodeQL or SHA-pinning setting turned off, a dependency graph turned off, a widened workflow token, a changed
fork policy, a merge method turned back on, an environment opened to every ref or stripped of
its reviewer, an added environment, classic protection put back, a removed required check, a
required check bound to another App, an added bypass actor, a ruleset with no file, a deleted
ruleset, a bypass used in the week, and an answer the API refused, each fails; the unchanged
answers pass.

### The merge queue's read-back

`python -m tools.ci queue-readback` reads what main's merge queue settings are once P5's ruleset
change is made (0.4.0 A1), and prints one line a condition. It sends GETs only, through `gh api`
with the maintainer's own login (a ruleset's bypass list and the repository variables answer no
one else), and changes nothing.

| Line | Passes when |
|---|---|
| a merge queue on main | exactly one `merge_queue` rule is among main's rules |
| ALLGREEN | the queue's grouping is `ALLGREEN`, so each entry's own queue commit must be green |
| SQUASH | the queue's merge method is `SQUASH`: a merge-method queue commit has two parents, so its verdict is always red |
| the queue's sizes | 3 built at once, 1 to 5 merged, a 5-minute wait, a 60-minute check timeout |
| no bypass actor | every ruleset whose rules apply to main, read whole, lists none; a ruleset answered without its list is `not read`, and a `FAIL` names only how many actors there are and their types, since the output goes into a public pull request |
| merge-verdict required on queue commits | `merge-verdict` is a required check and main queues its merges |
| merge-verdict pinned to the controller App | each required `merge-verdict` names `personalclaw-ci-controller`'s integration id, and the `ci-controller` environment's `CONTROLLER_APP_ID` is that App |
| strict off | no required-checks rule asks for a head up to date with main |
| MERGE_QUEUE_LIVE | the repository variable reads `true` |
| the poster answers a queue commit | a queue commit whose `merge_group` run of merge.yml completed at least 15 minutes ago carries a completed `merge-verdict` from the controller App (proof 2) |

The last line waits (`WAIT`) until such a run exists. One more line is a fact and gates nothing:
whether CodeQL's default setup ran on a queue commit (proof 6), `INFO` with the answer. A read
that fails is that line's `FAIL`, never a pass. It exits 0 when every gate passes, 1 when any
fails, and 3 when none fails but the poster's line still waits: read it again after the first
queue run. `tests/test_ci_queue_readback.py` holds each line on planted answers, one condition
broken at a time.
