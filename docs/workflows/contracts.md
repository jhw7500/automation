# Shared Workflow Consumer Contract

Consumer repositories keep thin event/permission/authentication callers. Non-trivial AI
behavior remains in reusable workflows published by `jhw7500/automation`.

## Authoritative managed set

`scripts/workflow-catalog.json` is the only managed-path and caller-contract authority.
It defines **13 managed caller workflows**: nine required callers and four optional callers.
It also declares the managed config path and the retired
`.github/workflows/bump-automation-ref.yml`, `.github/workflows/commitlint.yml` and
`.github/commitlint.config.mjs` paths. Repository membership and the only
allowed profile differences come from `scripts/workflow-config.json`.

The canonical source bytes live only under:

```text
examples/baseline-workflows/.github/
```

Do not maintain another filename list or copy caller files with an ad-hoc script.
Project-owned build, test, packaging, deployment, release, lint, hardware, and other
workflows are outside the catalog and remain byte-for-byte repository-owned.

## Immutable automation identity

Every reusable `uses:` target in a rendered caller ends with the verified
**40-character commit** resolved from an immutable annotated release tag:

```yaml
uses: jhw7500/automation/.github/workflows/gemini-review.yml@0123456789abcdef0123456789abcdef01234567
```

Tag text is retained only as human-readable identity in the consumer config:

```yaml
automation_ref: v1.40.1
automation_commit: 0123456789abcdef0123456789abcdef01234567
```

The renderer may update only these two scalars in an existing
`.github/workflow-config.yml`; all other keys, formatting, and comments are preserved.
An explicitly approved bootstrap creates the canonical disabled config. Never hand-edit a
caller to use a moving tag or branch.

## Commit evidence audit (v1.87)

The required `commit-evidence-audit.yml` caller is always enabled and has no
`.github/workflow-config.yml` kill switch. It reports commit-message format drift
without blocking a pull request or default-branch push. Pull requests audit their
base-to-head commits; pushes audit only the repository's default branch. Tags, including
a tag with the same short name as the default branch, do not run the audit. Merge commits
are excluded. The exact range, unreachable-before fallback and 250-commit bound are
owned by `scripts/audit_commits.py`'s `collect_range()` function rather than duplicated
in workflow policy.

Each audited commit appears in the step summary with its abbreviated SHA, title,
title-rule findings, Change Evidence findings and verdict. Violations and internal
audit errors also emit warning annotations; they do not fail the job. Setup and checkout
failures converge on the same warning-and-summary result instead of becoming a required
quality gate.

From v1.98, a commit whose message cannot be read or checked keeps its own row with the
verdict `판정 불가` and a warning annotation, and the other commits keep their results.
When an internal error leaves no audited commit, the table shows `판정 불가` instead of `ok`.

The summary identifies the immutable automation commit and the SHA-256 digests returned
by `scripts/check_commit_message.py`. The reusable workflow resolves that commit from
the current run's single authenticated `referenced_workflows` entry, checks out the
central implementation and consumer repository into separate paths with credentials
disabled, and executes the shared checker from the central checkout. It does not copy
or reimplement title or Change Evidence rules in the consumer repository.

From v1.89, the report step also emits an encoded copy of the actual step-summary
file to its job log, including on the setup-failure path. The transport preserves
the Markdown bytes and uses these ASCII records:

```text
automation-commit-evidence-summary:v1:begin:<byte-count>:<sha256>
automation-commit-evidence-summary:v1:data:<base64-chunk>
automation-commit-evidence-summary:v1:end
```

Data records contain at most 76 Base64 characters each. Consumers require one
complete envelope, concatenate its data records, decode them, and verify the
positive byte count and SHA-256 before inspecting the summary's source identity
and commit rows. The log must belong to the expected run, attempt and pinned
implementation. Shell-like text and workflow-command syntax stay encoded.

The log copy accepts a nonempty regular, non-symlink summary of at most 1 MiB.
Unavailable, oversized or unsafe files produce no envelope; transport failure
preserves the audit's exit status and non-blocking policy. A missing or incomplete
envelope leaves the summary unverified even when the job succeeded. Earlier
releases expose only the web step summary and warning annotations.

Release verification reads the four runtime Python files from the authenticated
candidate commit and requires regular blobs, Python 3.10 syntax that compiles, and
unique required function and value declarations. It never imports or executes that
candidate code. These admission checks do not freeze the rule implementation bytes
or add the runtime files to the sealed release inventory: compatible rule changes
remain possible under the same workflow release line, as specified in design section 12.

The same rollout retires `.github/workflows/commitlint.yml` and
`.github/commitlint.config.mjs`. The fleet renderer removes those paths where they
exist; repositories that never carried them receive only the audit caller.

## Review, audit and chat runner (v1.99, chat from v1.100)

Private repositories share the account's GitHub-hosted minutes, and a job does not start
without them. A private repository can send every job of `claude-code-review.yml`,
`commit-evidence-audit.yml` and, from v1.100, `claude.yml` to its own runner. Set one Actions
repository variable to that runner's label, as a single label and not a list:

```sh
gh variable set REVIEW_RUNNER --repo OWNER/REPO --body LABEL
```

The `runs-on` expression in those three workflows selects the runner. A repository without the
variable and every public repository keep `ubuntu-latest`. Callers pinned before v1.99 ignore
the variable, and no other shared workflow reads it. In callers pinned to v1.99, `claude.yml` still
starts on `ubuntu-latest`, so the chat and the Claude rollout fallback need GitHub-hosted
minutes there.

From v1.100, `claude.yml` skips an event without `@claude` in its comment, its review or, for an
issue event, the issue's title or body. A skipped event uses no runner and its run shows
`skipped`. This holds for every repository. The chat shares the runner with the review, so each
waits while the other runs, and a chat ends after 60 minutes.

The expression does not protect the runner. A pull request can name a runner label in its own
workflow, so the runner must refuse a repository that is not private, before it registers and
again before each job.

`.github/runner` in this repository is such a runner, with one container per job. The head of
its `run-once.sh` has the install steps. A job-start hook that only fails does not refuse a
job, because the runner still runs steps marked `if: always()`. This runner's hook ends the
runner itself.

A runner for these jobs needs Bash, Git, `curl`, `gh`, `jq`, Python 3, Ruby, `unzip`, a UTF-8
locale and outbound HTTPS.

A repository can also send its own Linux tests to this runner, with the same condition in that
job:

```yaml
runs-on: ${{ github.event.repository.private && vars.REVIEW_RUNNER || 'ubuntu-latest' }}
```

Such a job has to work with what the image holds. The container refuses `sudo`, so the job cannot
install system packages, and it reaches only HTTPS outside the local network. For tests that open
a window, the image has `xvfb`, `xauth` and `libtk8.6`: install Python with
`actions/setup-python` and start the tests with `xvfb-run -a`. For tests written in C it has
`gcc`, `libc6-dev` and `make`. It also has `rg` and `shellcheck`. A step that installs one of
these with `sudo` fails here, so run it only where the command is missing. Any other system
package has to be added to the `Dockerfile`, and the image built again on the server. A runner
that is already waiting still takes one job in the old image, unless its service is restarted
while idle.

To apply a change of the runner, run again the install commands that concern the changed file:
`docker build` for the `Dockerfile` and `require-private.sh`, `install` for `run-once.sh` and for
the service file, and `systemctl --user daemon-reload` after the service file. This does not
disturb a running job. The job keeps the version it started with, and the next one gets the new
version. A runner that is already waiting has the old version until its service is restarted. A
restart ends a running job, so check first that the runner is idle:

```sh
gh api repos/OWNER/REPO/actions/runners --jq '.runners[] | [.name, .status, .busy] | @tsv'
systemctl --user restart review-runner@REPO
```

The first command must show `false` for `review-runner-REPO-…`. After the restart it shows a new
name for that runner.

To turn the runner off, first send new jobs elsewhere, then stop it while it is idle:

```sh
gh variable delete REVIEW_RUNNER --repo OWNER/REPO
systemctl --user disable --now review-runner@REPO
```

Without the variable new jobs ask for `ubuntu-latest`, and fail to start where the account has no
GitHub-hosted minutes. A job that was already waiting for the runner keeps waiting for it: let it
finish before the second command, or cancel it. Stopping an idle runner also removes it from the
repository's list of runners.

The runner takes one job at a time, so these tests and the reviews wait for each other.

While the runner is offline or busy, its jobs wait. GitHub ends a job that has waited for 24
hours. The audit job never fails its run, so a run whose audit did not start also shows
`success`. Check the job itself.

After a restart of its server the runner stays offline while `gh` cannot read its login, as with
a locked keyring. The service's log says so, and the head of `run-once.sh` has the remedy.

### Making a repository private

A repository that only changes its visibility leaves its checks waiting for a runner that is off.
This command does the steps in the safe order. Run it on the server that holds the runners, as the
user who owns their services, with a `gh` login that administers the repository:

```sh
python3 scripts/switch_repository_visibility.py check NAME
python3 scripts/switch_repository_visibility.py private NAME
```

`check` only reads. It shows where each job runs while the repository is private and what is
missing for its present visibility, as `TODO` lines. `private` prints its plan and changes nothing
until `--confirm OWNER/NAME` is added. The stars and watchers of the repository are lost then, so
an agent adds `--confirm` only after the user named that repository for it.

With `--confirm`, `private` sets `REVIEW_RUNNER`, turns off the Gemini and OpenCode callers that
start by themselves, makes the repository private, and starts the services until their runners are
online. It stops before the change while a run is unfinished or a pull request from another
repository is open.

`check` and `private` wait up to two minutes for a runner that is not online, because between two
jobs it is missing for a moment. Give every command here a time limit of ten minutes.

A step that is already done is left out, so the same command continues a run that stopped. The
exit codes are:

- 0: nothing is left to do, or `private` or `public` only printed its plan. That plan can still
  hold steps, so use `check` to see whether the switch is complete.
- 1: a `TODO` or a `BLOCKED` line. A blocked command changed nothing.
- 2: a fact could not be read, or a step failed. This includes a `systemctl --user` that does not
  answer, as in a shell without `XDG_RUNTIME_DIR`.

A repository with a runner of its own selects it with another variable in the same condition, such
as `CI_RUNNER`. Give that runner's label and its user service the same name: the value `NAME-ci`
stands for `NAME-ci.service`. Install the service and set the variable before the switch.

Jobs on GitHub-hosted runners are not moved: a `NOTE` names them, because they use the account's
minutes while the repository is private. The command reads the workflows of the default branch
only.

### Making a repository public again

In a public repository a pull request from outside can name a runner that is still registered, and
its code then runs on the server. So this command turns the runners off first:

```sh
python3 scripts/switch_repository_visibility.py public NAME
```

It prints its plan and changes nothing until `--confirm OWNER/NAME` is added. Everyone can then
read the code with its whole history, the issues, the pull requests and the logs of past runs, so
an agent adds `--confirm` only after the user named that repository for it.

With `--confirm`, `public` stops and disables the services, sees that no runner is registered for a
minute, makes the repository public, and watches the list of runners for another minute. One
reading of the list would not do: between two jobs a runner is missing from it for a moment. An
unfinished run stops it before the change. The variables stay, because the condition above ignores
them in a public repository and a later `private` uses them again. Callers that are off stay off,
and it prints how to turn them on.

`public` does not make the repository private again by itself. When a runner appears after the
change, or a step fails there, it ends with 2 and prints the command that does so at once. After an
interruption repeat it: in a repository that is already public it stops the services and watches
the list, also while runs are unfinished. When it stopped before the change, the repository is
private and some of its services may be off: repeat it, or go back with `private`. That starts the
services that the variables name. For any other service that is off, `private` and `check` print the
command that starts it.

In a private repository `public` stops before any change when a service that it does not know may
start a runner. In one that is already public it prints a `NOTE` for the first three and goes on,
and a runner that stays registered makes it end with 2:

- a variable is not set, or its service is not on this server;
- a job asks for a runner by its label, or a workflow does not say where its jobs run;
- a variable that no workflow uses names a service that is on;
- a registered runner has none of the labels that the variables name.

Look for the service it asks about. It gets into the plan when its `Description=` says
`runner for NAME` with the repository's name, as in `review-runner@.service`. When no service is
left outside the plan, add `--no-other-service`. A service that neither a variable nor its
`Description=` names stays unknown to the command, and only the list of registered runners can show
it. So give every service such a `Description=`.

In a public repository `check` names each registered runner, and each service on this server that
is on and that a variable or its `Description=` names. A `NOTE` says which variable or job may have
another one.

## OpenCode original-attempt finalization recovery (v1.76)

The separate `opencode-recover-finalization.yml` reusable workflow repairs only an
authenticated original OpenCode attempt whose provider execution, candidate validation,
canonical publication and outcome resolution succeeded, but budget finalization failed.
It finalizes the existing invocation and adds zero provider calls and zero review rounds.
Normal claim/finalize rules remain strict; an ordinary failed Actions run remains untrusted.

| Identity | Preserved or recorded fields |
| --- | --- |
| Original provider invocation | Run ID/attempt, caller and central SHA, HEAD/full diff, round, estimated input usage, original actual calls and elapsed time |
| Recovery driver | Its own run ID/attempt, caller/head and immutable central SHA; never a provider invocation |
| Recovery receipt | Original invocation digest, canonical comment/Check and evidence digests, plus both provenance chains |

```text
original failed finalizer -> authenticate original evidence -> finalize original entry
                                                          -> verify ledger readback
                                                          -> recovery Check + successful driver job
                                                          -> authenticated zero-call reuse
```

Both normal OpenCode collectors discover the distinct
`automation/opencode-finalization-recovery` Check from bounded server run evidence.
They require the exact recovery run and `opencode-recover-finalization` job to finish
successfully and validate the original canonical bytes and finalized invocation.
Generation ordering uses the original provider run/attempt. Later unrelated ledger
handoff changes do not invalidate the original invocation digest. Checks have the
existing trust ceiling: they are not signatures against unrelated workflows with
`checks:write` authority.

Recovery shares the normal `automation-opencode-auto-review-<repository>-<PR>`
concurrency group with `cancel-in-progress: false`. The transport rereads PR HEAD/base,
canonical comment/Check and ledger immediately before writing. This is a bounded
prewrite comparison under Actions serialization, not atomic compare-and-swap protection
against arbitrary external writers. It sends at most one ledger PATCH; a lost response
permits one readback, never a blind second PATCH. Exact already-finalized state is a
no-op; a later authenticated retry can finish missing receipt publication.

Initial recovery requires the live, unexpired original handoff, claim checkpoint and
candidate artifacts, with exact API identity/digests and bounded safe ZIP contents.
Expired or unavailable evidence refuses without writes or a budget refund. Local
archives cannot substitute for live artifacts. A completed, fully authenticated recovery
receipt may support later reuse or an identical already-recovered no-op after expiry;
it cannot authorize a new target or write.

Adopting the caller is a separate immutable release adoption. Its ordinary and recovery
`uses:` targets must carry the same verified 40-character automation commit. Manual
recovery supplies `pr_number`, `recovery_original_run_id`,
`recovery_original_run_attempt`, `recovery_expected_head_sha` and
`recovery_expected_base_sha`; `recover_finalization` selects the recovery route.
Any recovery input routes away from normal review, malformed inputs fail before writes,
and `force_review` combined with any recovery input is rejected. The recovery job passes
no model secrets and executes trusted helpers from the API-verified central SHA; the
target checkout and downloaded artifacts are data only.

The recovery job grants exactly `actions:read`, `contents:read`, `issues:write`,
`pull-requests:read` and `checks:write`, with no workflow-level permission grant.
Release v1.76 owns and seals all four recovery helpers, the recovery workflow and caller,
the updated normal receipt collectors and budget helper. Immutable v1.74/v1.75
acceptance remains unchanged. This implementation pass performs no release publication,
consumer adoption, live recovery or provider execution; those remain separate actions.

## Claude rollout request v1

Release v1.78 adds one managed route to the default-branch Claude comment caller.
The request is exactly two lines, with at most one terminal newline:

```text
@claude managed rollout review for PR <positive PR number>
<!-- automation:claude-rollout-review-request:v1 <canonical JSON object> -->
```

The helper's `canonical_request_body()` produces ASCII JSON with sorted keys and
compact separators. Use it instead of composing the hidden marker by hand. The
parser rejects duplicate/extra keys, noncanonical bytes, bodies over 4096 UTF-8
bytes, mismatched visible PR numbers, booleans in integer fields, and invalid
hashes. The exact request fields are:

| Keys | Contract |
| --- | --- |
| `repository`, `pr` | Exact owner/repository and positive safe integer PR |
| `expected_head_sha`, `expected_base_sha`, `release_commit` | 40 lowercase hexadecimal characters |
| `original_run_id`, `original_run_attempt` | Positive safe integers identifying one original attempt |
| `managed_diff_sha256` | 64 lowercase hexadecimal characters, the complete managed diff |
| `nonce` | 32 lowercase hexadecimal characters |

Only a created `issue_comment` by an OWNER, MEMBER or COLLABORATOR is admissible.
The helper rereads the exact comment, open same-repository PR, original run/attempt
and jobs. It reads at most ten pages of 100 comments; a full tenth page refuses.
The original caller-validation step must fail before the budget claim and provider
steps, which must both be skipped. The canonical automatic state must independently
identify that exact failure. Ambiguous requests, changed HEAD/base, uncertain
evidence and an already successful fallback refuse without entering the provider.

```text
created comment -> classify -> interactive -> existing Claude interaction
                          +-> managed     -> authenticated nested review
                          +-> invalid     -> bounded refusal, no review
```

The managed visible prefix is excluded from the interactive route, including
malformed managed requests. The consumer caller grants exactly `actions: read`,
`contents: read`, `id-token: write`, `issues: read`, `pull-requests: write`.
The interactive central job keeps `pull-requests: read`. Classification grants
only actions/contents/issues/pull-requests read. The nested managed job uses exactly
`$/.github/workflows/claude-code-review.yml`, the consumer write ceiling above,
and the same-name `CLAUDE_CODE_OAUTH_TOKEN` secret.

Release v1.78.1 hardens the jobs that run before managed admission in the command
router. `check-enabled` has only `contents: read`, calls
`check-workflow-enabled@a08141d644ab1036cadd8167d48158e827dcd978`, whose no-`yq`
fallback accepts `enabled` after descriptive fields, and cannot
inherit the caller's pull-request write or OIDC grants. `skipped` has an empty
permission map. The release verifier preserves exact v1.78 acceptance and requires
these constraints for v1.78.1 and later.

Release v1.78.2 applies the same boundary to the automatic Claude review workflow.
Its `check-enabled` job has only `contents` and `pull-requests` read,
uses the same immutable check-workflow-enabled commit, and therefore cannot inherit
the caller's pull-request write or OIDC grants. Its `skipped` job has an empty
permission map. The release verifier preserves the exact v1.78.1 workflow seal
and requires the automatic-review constraints for v1.78.2 and later.

## Admission schema 1

Admission is a private regular JSON file owned by the runner, mode 0600, created
without replacing an existing path. Its complete key set is:

| Key | Meaning |
| --- | --- |
| `schema` | Integer 1 |
| `request` | Exact request object described above |
| `request_comment_id` | Authenticated created comment ID |
| `automatic_comment_id` | Authenticated automatic failure comment ID |
| `automatic_state_sha256` | SHA-256 of the exact embedded automatic state JSON bytes |

The nested review accepts eight string inputs, either all empty or all nonempty:
`fallback_request_comment_id`, `fallback_request_nonce`,
`fallback_expected_head_sha`, `fallback_expected_base_sha`,
`fallback_original_run_id`, `fallback_original_run_attempt`,
`fallback_release_commit`, `fallback_managed_diff_sha256`.
It reauthenticates admission and compares every input before claiming budget.
A partial tuple refuses with `fallback_inputs_partial`; `force_review` cannot be
combined with fallback. Admission is local execution evidence, not a review result.

## Invocation route schema 2 migration

The budget ledger writes schema 2. Reading authenticated schema 1 derives the route
from its original caller event, preserving its history and usage. Checkpoint
envelopes remain schema 1. Older checkpoint canonical bytes are validated before
migration; migration does not forgive a malformed record or refund a round.

| Route kind | Exact route keys |
| --- | --- |
| `automatic` | `kind` |
| `authorized_override` | `kind` |
| `default_branch_rollout_fallback` | `kind`, `request_comment_id`, `request_nonce`, `original_run_id`, `original_run_attempt`, `expected_base_sha`, `release_commit`, `managed_diff_sha256`, `automatic_comment_id`, `automatic_state_sha256` |

Legacy `pull_request` maps to automatic; `workflow_dispatch` maps to authorized
override. Other legacy events fail closed. Claim and finalize receive the same
canonical `invocation-route-json`; the fallback remains a normal charged review
invocation, with no extra round, call or elapsed-time allowance. Token estimates
remain observational under the v1.77 policy. OpenCode
recovery and its receipt consumers validate the schema-2 ledger as well.

## Claude schema-3 failure and fallback variants

The canonical comment keeps `## Claude Code Review (latest)` and
`<!-- automation:claude-code-review:v3 -->`. Its state is schema 3. Free-form reviews
(`v1.91+`) use quality schema 2, and reused structured reviews keep quality schema 1.
The existing state keys are `schema`, `reviewer`, `pr`, `run_id`, `run_attempt`,
`attempt_head`, `successful_head`, `attempt_status`, `diff_mode`,
`review_execution`, `full_diff_sha256`, `quality_schema`, `accepted_count`,
`filtered_count`, `normalized_count`, `filtered_max_severity`.

| Variant | Exact additional field and acceptance |
| --- | --- |
| Automatic validation failure | `failure_reason: workflow_validation_mismatch`; failure, `review_execution: not_performed`, preserving previous successful quality evidence |
| Successful managed fallback | `route` object below; success, `review_execution: performed`, authenticated current quality and finalized charged invocation |

The canonical `route` has exactly `route`, `request_comment_id`,
`original_failed_run_id`, `reviewed_base_sha`, `release_commit`,
`managed_diff_sha256`; its `route` value is `default_branch_rollout_fallback`.
It differs deliberately from the budget route: the canonical comment exposes
only the public review coordinates. Publication checks fresh PR HEAD and base
and refuses stale evidence. A failure must never be labeled as a successful
fallback or overwrite the meaning of the original failed Actions run.

## Fleet fallback receipt schema 1

`scripts/verify_claude_rollout_fallback.py` independently verifies the current
default caller, exact automation checkout, fleet diff, original failure, managed
request, successful canonical fallback, finalized budget and all required checks.
Run it with `python3 -I -S -B`; imported rollout modules are loaded only after their
clean automation checkout is verified at the default caller's `verifier_commit`.
These ordinary repository modules do not become additional release inventory roots.
The output parent must be private and the new receipt must not already exist.

| Object | Exact keys |
| --- | --- |
| Receipt | `schema`, `repository`, `pr`, `head_sha`, `base_sha`, `release_commit`, `managed_diff_sha256`, `verifier_commit`, `automatic`, `fallback`, `fleet`, `effective_status` |
| `automatic` | `admitted_state_sha256`, `canonical_comment_id`, `reason`, `review_execution`, `run_attempt`, `run_id`, `status` |
| `fallback` | `budget_status`, `canonical_comment_id`, `canonical_state_sha256`, `driver_commit`, `filtered_max_severity`, `request_comment_id`, `request_nonce`, `review_execution`, `route`, `run_attempt`, `run_id`, `status` |
| `fleet` | `base_branch`, `changed_paths`, `head_repository`, `pull_request_url`, `rollout_branch` |

A successful receipt records `schema: 1`, `effective_status: CLEAN`, and distinct
driver and target release commits. It is published only after all checks and final
PR/branch readback succeed, via exclusive private-file creation with independent
0600 enforcement and atomic publication. It is evidence for the named tuple; it
neither changes the original Actions conclusion nor waives required checks.

## Observational review-input estimates (v1.77)

Starting with v1.77, estimated input tokens are telemetry, not invocation admission gates.
The budget helper still computes and records each estimate in the invocation ledger,
checkpoint, handoff round usage, and metrics consumed by workflow summaries. The schema-1
`max_estimated_tokens_per_round` and `max_estimated_tokens_total` fields, along with historical
`input_budget_exhausted` and `total_usage_budget_exhausted` decisions, remain readable for
backward compatibility but do not reject a new claim. The model provider's actual context
limit is authoritative; a real context rejection is reported through the provider-failure
path instead of being predicted by the budget helper.

Round, override, call-count, wall-time, authenticated-checkpoint, and provenance gates are
unchanged. Immutable v1.76 and earlier release identities retain their historical token gates.

## Same-name credential mappings

Model credential names are fixed by authentication family, and every mapping uses the
same repository secret name on both sides:

```yaml
# Claude callers
CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}

# Every Gemini caller
GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}

# Profiled OpenCode callers
ZHIPU_API_KEY: ${{ secrets.ZHIPU_API_KEY }}
```

Bulk or wildcard secret forwarding is forbidden. A caller maps only the names declared by
its catalog entry. Workflow rollout checks whether prerequisite names exist but never
reads, refreshes, or writes their values. It skips a name when every selected caller that
forwards it is switched off with `enabled: false` in the consumer's `workflow-config.yml`.

## Explicit Gemini repository-write modes

Gemini model authentication always uses `GEMINI_API_KEY`. Repository-write
authentication is an independent profile axis with exactly two modes.

### GitHub App mode

```yaml
with:
  repo_write_auth: github_app
  app_id: ${{ vars.APP_ID }}
  publisher_app_id: ${{ vars.APP_ID }}
secrets:
  APP_PRIVATE_KEY: ${{ secrets.APP_PRIVATE_KEY }}
  GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
```

Both `APP_ID` and `APP_PRIVATE_KEY` must exist. The App is used only for the central
workflow's declared repository write operations. Beginning with `v1.46`, the Gemini auto-review
workflow resolves the authentication action through `$/`, binding the helper and its outputs to
the same immutable automation commit as the reusable workflow. The authentication action exposes the
server-derived publisher login as `<app-slug>[bot]`; review-state collection and publication use
that exact login rather than trusting an arbitrary comment whose author type is merely `Bot`.
`publisher_app_id` is the same non-secret App ID and is retained in canonical callers so a later
switch to built-in-token mode can authenticate the existing App-authored sticky without retaining
the private key.
Actions run provenance is fetched separately with the job-scoped built-in token and
`actions: read`; the App installation does not need an added Actions permission.

### Built-in token mode

```yaml
with:
  repo_write_auth: github_token
  publisher_app_id: ${{ vars.APP_ID }}
secrets:
  GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
```

This mode passes neither the token-minting `app_id` nor `APP_PRIVATE_KEY`; the reusable workflow uses the
exact built-in `${{ github.token }}` path within its declared permissions. Ambient
authentication, OIDC model authentication, and alternate Gemini provider variables are
not supported. In this mode the current publisher login is exactly `github-actions[bot]`.
`publisher_app_id` is an optional identity-only hint: it is empty for repositories that never used
App mode, and otherwise names only the former publisher App. It never mints a token or changes
permissions.

Gemini sticky migration is deliberately narrower than accepting every bot. The current resolved
publisher always matches exactly. On `github_token → github_app`, only the official GitHub Actions
App (`id=15368`, slug `github-actions`) is accepted as the former publisher. On
`github_app → github_token`, only a comment whose `performed_via_github_app.id` equals the explicit
`publisher_app_id` and whose author login is exactly `<performed slug>[bot]` is accepted. The normal
schema and Actions-run provenance checks still apply before the comment contributes state or is
updated in place. An absent, malformed, mismatched, or arbitrary installed App remains untrusted.

## Triggers, inputs, and permissions

Each catalog entry owns the exact trigger shape, caller job name, typed `with` inputs,
permissions, and secret names. Required callers must exist in every configured repository.
An optional caller exists only when selected by that repository's declarative profile;
unexpected optional callers are removed by the managed PR.

OpenCode callers accept only same-repository pull request content and fail closed for
fork/external heads. Their caller ceiling is exactly `actions: read`, `checks: write`,
`contents: read`, `pull-requests: write`, and `issues: write`; they force the job-scoped
GitHub token and do not grant OIDC. The reusable workflow narrows each job below that ceiling:
the prepare job has read-only API access, the model job has empty permissions and produces only an
untrusted artifact, and only the clean canonicalizer can write a comment or durable Check receipt.
Central workflows own the pinned OpenCode CLI archive and action versions; consumers do not add
an installer.

Claude and Gemini callers retain only the catalogued permissions, including `actions: read` for
authenticating prior sticky-state run attempts. Repository-specific
trigger or permission changes require an explicit catalog/design change rather than an
in-place consumer exception.

## Repository config behavior

Starting with `v1.90`, shared workflow gates use `check-workflow-enabled` from the
same automation commit as the reusable workflow. In `.github/workflow-config.yml`,
`workflows.<name>.enabled: false` disables the workflow and `true` enables it. A
missing config file, workflow entry, or `enabled` value defaults to enabled. A caller's
`force_run` input can override this gate. On runners without `yq`, the gate reads the
matching two-space workflow block, including fields separated by comments, and
returns `{}` as its `config` output.

The shared review default remains:

```yaml
review:
  auto: false
```

For auto-review callers, `workflows.<name>.auto` takes precedence over `review.auto`.
Beginning with `v1.59`, a repository that sets neither key resolves to `default_auto_false`, so
the managed reviewers stay off until a pull request opts in. A repository that never adds the key
therefore behaves exactly like one that copied the baseline above. Releases through `v1.58`
resolved that same absent-key case to `default_auto_true`.
Manual mention/comment and manual-dispatch behavior remains available when the applicable
caller is enabled. The disabled bootstrap template uses `workflows.<name>.enabled: false`
for every common caller; enabling any of them is a later repository-owned PR.

### Turning a workflow off without using a runner

The `enabled` switch is read by the workflow's first job, `check-enabled`. A workflow with
`enabled: false` therefore still starts on every event it listens to, and uses a runner for
`check-enabled` and again for `Workflow Skipped`. The Gemini and OpenCode workflows run both
jobs on `ubuntu-latest`. In a private repository where GitHub-hosted jobs do not start,
`check-enabled` cannot run, so the switched-off workflow shows `failure` for each such event.

In such a repository, keep `enabled: false` and also turn the caller off in GitHub:

```sh
gh workflow disable opencode.yml --repo OWNER/REPO
```

GitHub then starts no run for that file, not even for `workflow_dispatch` with `force_run`. It
needs no release and no pull request, it applies to every branch at once, and a rollout that
updates the file leaves it off. To use the workflow again, undo both: run `gh workflow enable`
with the same arguments and set `enabled: true`.

Rollout and audit read only the file, so they do not report a difference between the two
switches. This read-only command prints the differences for the default branch:

```bash
repo=OWNER/REPO
comm -3 \
  <(gh workflow list --all --repo "$repo" --json path,state \
      --jq '.[] | select(.state != "active") | .path | split("/")[-1] | rtrimstr(".yml")' | sort) \
  <(gh api "repos/$repo/contents/.github/workflow-config.yml" \
      -H 'Accept: application/vnd.github.raw+json' |
    python3 -c 'import sys, yaml
for name, item in yaml.safe_load(sys.stdin)["workflows"].items():
    if (item or {}).get("enabled") is False: print(name)' | sort)
```

- A name in the first column is off only in GitHub. The file says the workflow is on, but
  nothing starts it, and no failed run shows why.
- A name in the second, indented column is off only in the file. That is normal where
  GitHub-hosted jobs start. Where they do not, turn it off in GitHub too, unless the repository
  has no such caller or the caller starts only from `workflow_call` or `workflow_dispatch`, as
  `gemini-invoke`, `gemini-triage`, `gemini-issue-triage` and `gemini-scheduled-triage` do.

## Review controls and external App operation

`review:request` and `review:skip` control only the managed Claude, Gemini, and OpenCode
workflows. They do not control GitHub App reviews. The resolved managed-workflow mode is, in
order: both labels are `conflict`; only `review:request` is `request`; only `review:skip` is
`skip`; and neither label is `auto`. Only with neither label may a `workflow_dispatch`
`force_review` change `auto` to `request`. `conflict` fails before a model is invoked. Draft
PRs, `skip`, unsafe forks, and closed PRs succeed without invoking a model. `request` never overrides
`workflows.<name>.enabled: false`, and `workflows.<name>.auto` still takes precedence over the
baseline `review.auto: false`. With neither label and neither configuration key, `auto` resolves
to `default_auto_false` and no model is invoked; `review:request` is the per-pull-request opt-in.

Beginning with `v1.51`, the closed release inventory also contains exactly these regular,
non-executable `100644` files:

```text
.github/actions/resolve-review-policy/action.yml
.github/actions/resolve-review-policy/resolve_review_policy.py
```

Release verification authenticates that exact composite-action interface and helper, requires each
of the Claude, Gemini, and OpenCode reusable workflows to call the resolver exactly once, and checks
the exact ready-for-review, draft-guard, label, dispatch, and configuration-precedence wiring in
their managed callers. These inventory and semantic checks apply only to `v1.51+`; `v1.50` and every
earlier release retain their existing closed inventories and historical caller contracts.

`/jhw:pr` posts `@codex review` after the final ready head, so manual Codex review remains
available. Operators must keep Codex Code review enabled while disabling Automatic reviews in
ChatGPT Codex settings. The Gemini Code Assist GitHub App is disabled outright:

```yaml
code_review:
  disable: true
  pull_request_opened:
    code_review: false
```

`code_review.disable: true` turns off App reviews, including `/gemini review`. The
`pull_request_opened.code_review: false` key stays so the PR-open automatic-review prohibition still
holds if `disable` is ever removed. Unrelated existing Gemini configuration keys are preserved.
This applies only to the Gemini Code Assist App (`gemini-code-assist[bot]`); the managed Gemini CLI
workflow (`Gemini Auto PR Review`, `@gemini-cli /review`, `GEMINI_API_KEY`) is a separate channel and
is unaffected. The fleet tools do not deploy `.gemini/config.yaml`; each repository keeps its own
file. `review:skip` cannot cancel an App or managed-workflow review that has already started. Fleet
activation stops unless an operator confirms the Codex setting and the Gemini configuration is
mechanically verified.

Re-enabling the App (for example under an Enterprise account) requires explicitly removing
`code_review.disable` and a capability canary on the same repository before any review process
relies on it. To roll back the Codex opt-in, re-enable Automatic reviews in ChatGPT Codex settings
and keep Codex Code review enabled. No label or managed-workflow policy changes are needed for
either change.

### Opt-in per review channel

Every review channel is off by default and requires an explicit opt-in:

| Channel | Default | Opt-in |
| --- | --- | --- |
| Managed Actions reviewers (Claude, Gemini, OpenCode) | off, from `default_auto_false` or the baseline `review.auto: false` | the `review:request` label, `workflows.<name>.auto: true`, or `review.auto: true` |
| Codex Code review | off, because Automatic reviews stays disabled in ChatGPT Codex settings | a `@codex review` pull-request comment |
| Gemini Code Assist App | disabled, from `code_review.disable: true` | none while disabled; re-enabling follows the conditions above |

`/jhw:pr --review` applies the label and posts the Codex mention, so opting one pull request into
both available channels is a single command.

The labels themselves are a fleet precondition. Every configured repository must define
`review:request` (`0E8A16`, "Explicitly request AI review"), `review:skip` (`BFDADC`,
"Explicitly skip AI review"), and `review-budget-override` (`D93F0B`, "Authorize one bounded
reviewer override round"). From `v1.64` the rollout plan, publish, and audit tools read the
repository's label names next to its secret and variable names and report a repository whose
names are missing as `blocked` with `missing labels: ...`; the tools never create labels. The
explicit, idempotent operator step is `scripts/ensure_review_labels.py`, which reports missing
labels and color/description drift, creates the missing ones with `--confirm`, and repairs drift
with `--confirm --normalize`.

From `v1.64` the managed callers also subscribe to `labeled`, guarded so that only the
`review:request` label starts a run: `github.event.action != 'labeled' ||
github.event.label.name == 'review:request'`. Adding `review:request` to an already-open,
non-draft pull request therefore starts one review of its current head without a new commit,
a ready transition, or a dispatch, provided that workflow is enabled in
`.github/workflow-config.yml`; the `labeled` payload carries the updated label list, so the
caller's `review_mode` resolves to `request`. Unrelated labels start nothing, and the event is
never a cancellation trigger. Three consequences follow from contracts that did not change:
adding the label while another run is still resolving fails that run closed with
`review_mode_label_mismatch` — so labeling a non-draft pull request right after opening it
leaves one red `opened` run beside the `labeled` run that reviews, which is the expected
steady state of that sequence; adding it to a pull request that already carries `review:skip`
starts a run that fails closed with `review_label_conflict` before any model is invoked, so
remove `review:skip` first and re-add `review:request`; and a head that a reviewer already
reviewed is refused with `duplicate_head` — the label reviews each head once, and a same-head
re-review still needs the override round below. On draft pull requests the label starts nothing
until the pull request is marked ready. Before `v1.64` the callers subscribed to `opened`,
`synchronize`, and `ready_for_review` only, so the label had to be applied before the final
ready head — `/jhw:pr --review` labels the draft and then marks it ready — or an already-open
pull request needed a `workflow_dispatch` carrying `force_review: true`.

A bounded override round (`review-budget-override` plus a `workflow_dispatch` carrying
`force_review: true`) is available for Claude and Gemini only. Starting with `v1.74`, each
reviewer may consume at most two such rounds, and each round requires a distinct unconsumed
label timeline-event ID. From `v1.64` the callers'
`force_review` input says so ("Perform one authorized same-HEAD override round; requires the
review-budget-override label"), because a dispatch without the label is refused as
`round_budget_exhausted` even on a first review. From `v1.62` the budget refuses it
for OpenCode, because that canonicalizer authenticates `pull_request` provenance throughout and a
dispatch round can never publish: spending the override there consumed it and lost the verdict.

`review:skip` and `review:request` steer only the managed Actions reviewers. They never reach
Codex, whose automatic review is decided entirely in ChatGPT Codex settings, so neither label
changes Codex behavior. Codex does require the repository to be registered under Codex code-review
settings; a custom cloud environment is not required, because the default `universal` image serves
review. An unregistered repository either answers a mention with "create an environment for this
repo" or stays silent, and no review appears.

### When to add the label

`review:request` may be added to an already-open pull request from `v1.64`. A label that moves
while the `opened` runs are still resolving still disagrees with them: those runs were triggered
without the label, so `REVIEW_MODE` is `auto` for them, and the resolver reads the pull request
afterwards.

From `v1.66` that disagreement **declines** the run rather than failing it. The resolver returns
`run-review=false` with reason `review_mode_label_mismatch`, and the `skipped` job says the label
changed after the run was triggered. Nothing is reviewed under either outcome, so failing only
reported a broken reviewer for an ordinary opt-in race, and the run started by the label carries
the verdict. Before `v1.66` all three reviewers failed together and a re-run reproduced it,
because the replayed payload still carries the original mode.

**A manual dispatch still fails.** `workflow_dispatch` with `force_review` has no follow-up run,
so declining would drop an explicit request; a label that contradicts it is a `PolicyError`.

Labelling after the `opened` runs conclude, or draft → label → ready, avoids the extra runs
entirely. The `labeled` run is unaffected either way: it is triggered with the label present.

### Why a managed reviewer did not run

From `v1.65` the `skipped` job of `claude-code-review.yml` and `gemini-auto-review.yml` names the
reason instead of always citing `workflow-config.yml`. It reads the `enabled` and `policy_reason`
outputs of `check-enabled` through the environment, rejects anything outside the resolver's fixed
`^[a-z_]*$` vocabulary, and reports:

| Condition | Reported as |
| --- | --- |
| `enabled` is not `true` | disabled in `.github/workflow-config.yml` |
| `default_auto_false`, `workflow_auto_false`, `review_auto_false` | automatic review is off; add the `review:request` label |
| `skip` | the `review:skip` label is present |
| `draft` | the pull request is a draft |
| `closed` | the pull request is not open |
| `unsafe_pr` | the head is not in this repository |
| `review_mode_label_mismatch` | the label changed after the run was triggered; the labelled run carries the verdict |
| empty | no reason was produced; read the `Check if enabled` job |
| anything else | the reason verbatim |

Since reviews became opt-in a decline is the ordinary path, so the notice is the first place a
person looks. Before `v1.65` every one of these said the workflow was disabled in
`workflow-config.yml`, which sent them to a file whose contents were already correct.

From `v1.66` `opencode-auto-review.yml` reports the same way. It previously named the
cross-repository case in a fixed sentence, which the shared vocabulary keeps as `unsafe_pr`;
leaving it behind would have let it answer a declined label change with three false causes.

The `skipped` job's `if:` condition is unchanged: it still covers both causes, and the release
verifier requires it to keep testing `policy_run != 'true'`.


### Review outcome annotation

From v1.86 every run of `claude-code-review.yml`, `gemini-auto-review.yml` and
`opencode-auto-review.yml` leaves one notice that says what happened to the review (#187). A run's
conclusion could not say it: a Claude budget refusal ends `success` with no sticky update. The sticky
comment and its `automation-state` are unchanged, so readers in older releases are unaffected.

```text
::notice title=review-outcome::reviewer=<claude|gemini|opencode> outcome=<outcome> reason=<reason> head=<sha> pr=<number>
```

The step `Report review outcome` prints it. It is the last step of the review job (`claude-review`,
`gemini-review`; in Gemini after `Enforce authenticated review budget decision`) and a separate step
after `Notice` in the `Workflow Skipped` job. OpenCode splits a run over jobs, so the step is also
the last step of `opencode-prepare` and of `opencode-canonicalize`: the prepare step prints only when
`opencode-canonicalize` will not run (its first `if` is that job's `if:` on the same outputs and the
prepare job's status), and the canonicalize step prints for every run in which that job runs. All of
them run with `if: ${{ always() }}`, take every input through `env:`, never fail and print only a
notice, so job conclusions and the Claude rollout fallback contract (exactly one failure-level
annotation on the original run) are unchanged. Before printing, `head` must match
`^[0-9a-f]{40}$` and `pr` `^[1-9][0-9]{0,9}$`, otherwise `unknown`; `outcome` and `reason` must
match `^[a-z_]{1,64}$`, otherwise `invalid`. The line therefore cannot carry another workflow
command.

`outcome` is one of `performed`, `reused`, `skipped`, `refused`, `failed`, `cancelled`. Each step's
`if`/`case` order is the definition; in outline (the OpenCode differences are listed with the
`failed` sources below):

| `outcome` | when, and where `reason` comes from |
| --- | --- |
| `cancelled` | `job.status` is `cancelled`; reason `cancelled`. Checked first. |
| `skipped` | the `Workflow Skipped` job ran: `workflow_disabled` when `check-enabled`'s `enabled` is not `true`, otherwise its `policy_reason` (the vocabulary in [Why a managed reviewer did not run](#why-a-managed-reviewer-did-not-run)). |
| `refused` | the claim step's `decision` is one of the refusals in the step's first `case` arm; the reason is that decision. |
| `reused` | `decision` is `authenticated_reuse` and the upsert either did not run or published a success; reason `authenticated_reuse`. |
| `performed` | `decision` is `claimed`, the upsert published a success, and `Resolve … budget outcome` reported `success` or `quality_filtered`; the reason is that value. |
| `failed` | everything else; the reason is the first source that applies, in the step's order. |

Sources of a `failed` reason, each defined where it is named:

- Claude before the claim: the `reason` output of `Validate Claude fallback admission`,
  `fallback_inputs_partial` when `Resolve Claude fallback mode` failed, `fallback_admission_mismatch`
  when `Authenticate Claude fallback request` failed, and the `reason` output of
  `Validate Claude caller workflow`.
- `review_context_unavailable` when the collector step (`Collect previous review context`,
  `Get PR details`) failed; `budget_unavailable` when the claim step produced no `decision`; any
  other `decision` (`state_invalid`, `diff_unavailable`) verbatim.
- Claude after a claim: the `failure_reason` output of `Resolve Claude execution` when it is
  `provider_failure` or `provider_not_executed`.
- The upsert's `attempt_reason` (below); `publication_failed` when the upsert recorded a success
  but did not publish; then the budget outcome's own value, or `checkpoint_failure` when it did not
  run.
- OpenCode, printed by `opencode-prepare`: `prepare_failed` when the claim was `claimed` or
  `authenticated_reuse` but the job failed after it. An `authenticated_reuse` whose prepare
  succeeded with a diff mode other than `unchanged` runs no canonicalizer and is `reused`.
- OpenCode, printed by `opencode-canonicalize`, where `Canonicalize OpenCode review` takes the
  upsert's place: `canonicalizer_not_run` when that step did not run; when its
  `publication_succeeded` output is not `true`, `publication_failed` if the step failed and
  `publication_discarded` if it returned without publishing (its `Discarding …` or `Deferring …`
  notice, or its `Cannot validate sealed OpenCode handoff` warning, names why); after a publication
  whose `review_succeeded` is not `true`, its `failure_reason` output, the `failureReason` the
  sticky's `- Reason:` line shows.

The upsert step exposes `attempt_status` and `attempt_reason` for this step only; no sticky or state
byte depends on them. `recordAttempt` in the step script sets them: `unpublished` with
`publication_failed` until the attempt is decided (left in place when the script throws),
`state_provenance_uncertain` or `attempt_identity_invalid`; `discarded` with `stale_head`,
`stale_base`, `fallback_route_invalid` or `stale_generation`; `failure` with the script's
`failureReason`; `success` with an empty reason. `stale_head` means the pull request head moved, so
it names a head the pull request has already left and a reader that queries the current head does
not see it. In Claude rollout fallback mode the head can stay while the base moves away from the
route's `reviewed_base_sha` (`stale_base`) or the route is invalid (`fallback_route_invalid`); those
name the current head.

From v1.86 the canonical Gemini failure reason is this annotation's `reason=` (#222). It is the
upsert's `failureReason`, the value its `setFailed` message names, and it is present also when a
failure keeps an earlier success and the sticky shows `Status: stale` without a reason. Aligning the
sticky formats across reviewers is left to a later state schema.

Codex is a GitHub App and leaves no run.

Read the annotations for a commit with a GraphQL query (REST `check-runs` returns only
`annotations_count`). Every connection is bounded, so the query asks each one for its `pageInfo`:

```bash
gh api graphql --paginate --slurp -f owner=OWNER -f name=REPO -f sha=HEAD_SHA -f query='
query($owner: String!, $name: String!, $sha: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    object(expression: $sha) {
      ... on Commit {
        checkSuites(first: 50, after: $endCursor) {
          pageInfo { hasNextPage endCursor }
          nodes {
            id
            workflowRun { databaseId runNumber event workflow { name } }
            checkRuns(first: 50) {
              pageInfo { hasNextPage endCursor }
              nodes {
                id name conclusion
                annotations(first: 50) {
                  pageInfo { hasNextPage endCursor }
                  nodes { title message annotationLevel }
                }
              }
            }
          }
        }
      }
    }
  }
}'
```

`--paginate` follows only the first `pageInfo` in the response, which is `checkSuites`'s, and
`--slurp` returns every page in one array. A check suite with more check runs, or a check run with
more annotations, than the query fetched reports `hasNextPage: true` in its own `pageInfo`. Fetch the
rest of that connection from its `endCursor`, for example with
`node(id: <check suite or check run id>) { ... on CheckRun { annotations(first: 50, after: <endCursor>) { ... } } }`
(`... on CheckSuite { checkRuns(...) }` for check runs), or treat that reviewer's outcome for the
commit as unknown. A notice missing from a truncated result is unknown, never absent.

Rules for reading the result:

- A notice is a diagnostic, not an authenticated record. Whatever workflow runs on the commit
  prints it, and a `pull_request` run executes the workflow files of the pull request itself, so a
  fork pull request can add a job that prints an identical line under any job name. Discard notices
  from runs whose head repository is not this repository (REST `actions/runs/{id}`
  `head_repository.full_name`). For an authenticated answer use the reviewer's sticky comment and
  its `automation-state`, which the reviewers authenticate (state sections above); the notice
  explains a run, it does not certify one.
- Keep only annotations whose `title` is `review-outcome`. The same check runs also carry other
  notices, such as the `Workflow Skipped` notice and runner messages, whose `title` is empty.
- The notice is on the reviewer's review-job check run (`<caller job> / claude-review`,
  `<caller job> / gemini-review`, `<caller job> / opencode-prepare` or
  `<caller job> / opencode-canonicalize`) or on `<caller job> / Workflow Skipped`. The Claude
  rollout fallback nests one more job (below); its review-job check run name still ends in
  `claude-review`, which is how the fallback contract finds it
  (`.github/actions/claude-rollout-fallback/contract.py`).
- A run's check suite belongs to the run's own commit (its `head_sha`). For a `pull_request` run
  that is the pull request head, so the query above finds it. Detached runs are rooted at the commit
  of the ref they ran on, not at the pull request head (the budget transport records the same fact
  for its claims). Two documented routes run on the default branch:
  - The bounded force-review dispatch, documented below without `--ref`, is a `workflow_dispatch`
    run of the consumer's review caller workflow (`claude-code-review.yml`,
    `gemini-auto-review.yml` or `opencode-auto-review.yml` in
    `examples/baseline-workflows/.github/workflows/`).
  - The Claude rollout fallback is an `issue_comment` run of the consumer's `claude.yml` router
    caller (workflow `Claude Code`). Its central router job `managed-rollout-review`
    (`.github/workflows/claude.yml`) calls `claude-code-review.yml`.

  List those runs per route, for example
  `gh run list --repo OWNER/REPO --workflow claude.yml --all --event issue_comment --created ">=PUSHED_AT" --limit 1000 --json databaseId,headSha,createdAt`
  with `PUSHED_AT` the time the head was pushed (an ISO 8601 timestamp), and run the query above for
  each listed `headSha`. `--workflow` with a workflow name lists no runs of a disabled workflow
  unless `--all` is given (see `gh run list --help`), so keep `--all`. `gh run list` returns 20 runs unless `--limit` says otherwise, so bound the
  listing by `--created` to the head's lifetime and give a `--limit` above the number of runs in that
  window. A listing that returns exactly `--limit` runs may be truncated, and a notice it may have
  missed is unknown.
- Across everything collected, keep only notices whose `pr=` is the pull request and whose `head=`
  is the head being asked about. A default-branch commit carries notices for every pull request, so
  these two fields, not the commit queried, decide which pull request and head a notice describes.
- When more than one matching notice remains for a reviewer, take the one from the newest run or
  attempt in which that reviewer's review job or `Workflow Skipped` job ran, that is, whose
  conclusion is not `SKIPPED`. For OpenCode the run's notice is on `opencode-prepare` or on
  `opencode-canonicalize`, never both.
- No `review-outcome` annotation means unknown, never performed. A caller pinned before v1.86, a
  job that never started, and a job stopped before the step ran (for example a lost runner) all
  leave none, and so does an OpenCode run cancelled after `opencode-prepare` succeeded and before
  `opencode-canonicalize` started.
- Job and check conclusions are not part of this contract and differ by reviewer for the same
  outcome: a Claude refusal ends `success`, a Gemini or OpenCode refusal fails in
  `Enforce authenticated review budget decision`. v1.86 does not change them, so required checks
  and merge gates are unaffected.


### What the requester asked

Text written after `@gemini-cli /review` reached no prompt until `v1.68`. A request that listed five
specific questions got an answer to none of them, and the questions had not been ignored: they were
never delivered.

They now travel the way the diff does. A step writes them to a file in the workspace, wrapped in an
`UNTRUSTED DATA` header and `BEGIN_UNTRUSTED_REQUEST_NOTES` / `END_UNTRUSTED_REQUEST_NOTES` markers,
and the prompt names the file rather than carrying the text. Nothing is interpolated into the
script: the text arrives through the environment, so a command substitution a requester types lands
as characters in the file.

The framing is not politeness. On a reply the dispatch job prepends the parent comment's body, and
the parent comment's author is not the one the command's `OWNER`/`MEMBER`/`COLLABORATOR` check saw.
The notes can therefore carry text from someone who was never authorised to invoke a review.

Notes longer than `GEMINI_MAX_NOTES_BYTES` (4000 by default) are cut, the cut is stated inside the
file, and the prompt says the notes were truncated. A request with no notes produces no file and no
mention of one.


### What a manual `/review` sees

`@gemini-cli /review` is handled by the `review` job of `gemini-dispatch.yml`. Until `v1.67` that
job had no diff: it checked out the reviewed commit and told the model to look beyond the change,
so the model could only answer with general architecture advice and never named anything the pull
request had touched.

The job now builds the diff itself, in a plain step rather than through the shared
`prepare-review-diff` action. That action resolves the live head, which would contradict
`/review commit=<sha>`, and it deletes its output while still exiting zero, so a failure would be
indistinguishable from having no diff at all.

| Input | Source |
| --- | --- |
| head | `reviewed_sha`, so `commit=<sha>` is honoured |
| base | `base_sha`, taken from the pull request the dispatch job already fetched |
| incremental base | `last_success_sha`, when `incremental=true` and it is an ancestor of the head |

The `issue_comment` event that carries `/review` has no `pull_request` object, so the base cannot
be read from the payload. It comes from the `pulls.get` call the dispatch job already makes.

The range is `base...head`, so `commit=<sha>` reviews everything the pull request accumulated up
to that commit rather than that commit alone. `incremental=true` is how a single round is asked
for, and it falls back to the pull request base with a notice when the recorded head is not an
ancestor.

The diff is written into the workspace and the prompt names the file, the range, and an inline
`git diff --stat`. The summary is there so that a model which cannot read the file still knows
what changed, rather than reproducing the failure this contract removes.

**A diff that cannot be produced stops the round.** The step reports `diff_ready=false` with one of
`reviewed_sha_invalid`, `base_sha_invalid`, `max_bytes_invalid`, `base_commit_unavailable`, or
`diff_too_large`, writes no diff behind it, and the model steps do not run. The reason reaches the
sticky comment, because a silent skip would look like the original defect. The checkout carries no
credentials, so a base object missing from the local history is reported rather than fetched.

`GEMINI_MAX_READ_BYTES` bounds both the diff written here and what the model may read, so the job
cannot leave behind a file too large to be read. Measured pull requests across two repositories sit
at a median near 9 KB, with about 7% above the 200,000-byte default.


### Self-review callers in this repository

This repository reviews its own pull requests through four callers that reference the reusable
workflows by local path: `_self-claude-review.yml`, `_self-gemini-auto-review.yml` and
`_self-opencode-auto-review.yml` (`pull_request` and `workflow_dispatch`), and `_self-claude.yml`
(comment and issue events). A local `uses: ./.github/workflows/<file>` reference runs that file from
the same commit as the caller run. For a pull request event that is the pull request's merge commit,
so a review round on a pull request that changes `claude-code-review.yml`, `gemini-auto-review.yml`,
`opencode-auto-review.yml` or `claude.yml` runs the changed bytes, and its sticky comment, budget
ledger comment and artifacts are evidence produced by them.

That evidence covers only what the round reached:

- A step whose `if:` the event does not satisfy did not run. For example, v1.84's `Diagnose Gemini
  caller pins on an invalid budget state` runs only for `workflow_dispatch`, so an automatic round
  says nothing about it. Check the step outcomes in the run before citing the round.
- Managed reviews run here only when requested (see [Opt-in per review channel](#opt-in-per-review-channel)).
  A round whose review job was skipped exercised nothing.
- Consumers call the workflows pinned to a release commit through the caller tree in
  `examples/baseline-workflows/`. A self round runs neither that caller tree, the release seals nor
  the fleet tools; tests, `scripts/verify_workflow_release.py` and the fleet audit cover those.
- The reviewer under review is the one running, so a change that breaks it can surface as a failed
  or skipped round rather than as a finding.

## Deterministic automated-review input

Claude, Gemini, and OpenCode call the same composite action:

```yaml
uses: $/.github/actions/prepare-review-diff
```

In a called reusable workflow, `$/` resolves the local action from the repository and commit
that contain the called workflow, not from the consumer checkout. The workflow and helper
therefore travel together at the immutable automation commit selected by the caller. Release
verification requires both regular `100644` action files for `v1.45+` and rejects a workflow
dependency without that inventory; the historical `v1.44` inventory remains unchanged.

### Testing a different model (v1.93+)

Set an Actions **repository variable** on the repository that calls the shared
workflow. An override applies to subsequent eligible runs using that workflow.
Removing it restores the configured default. Existing callers pinned to an older
automation commit keep that commit's model selection behavior.

| Path | Repository variable | Default when the override is empty |
|---|---|---|
| Claude managed review | `CLAUDE_REVIEW_MODEL` | `workflows.claude-code-review.model` in `.github/workflow-config.yml` |
| Claude interactive mention | `CLAUDE_CHAT_MODEL` | `claude.model` in that file, then the Claude Action default |
| Gemini review | `GEMINI_REVIEW_MODEL`, `GEMINI_REVIEW_FALLBACK_MODEL` | Existing `GEMINI_MODEL`, `GEMINI_FALLBACK_MODEL` and then the corresponding workflow defaults |
| Gemini conversation | `GEMINI_CHAT_MODEL`, `GEMINI_CHAT_FALLBACK_MODEL` | Existing `GEMINI_MODEL` and `GEMINI_FALLBACK_MODEL`. The fallback applies to dispatch routes that already retry. |
| OpenCode managed review | `OPENCODE_REVIEW_MODEL` | `zai-coding-plan/glm-5.3` |
| OpenCode interactive mention | `OPENCODE_CHAT_MODEL` | `zai-coding-plan/glm-5.3` |
| Codex manual comparison | `CODEX_REVIEW_MODEL` | Required for this workflow |

For example, in a consumer that has adopted the v1.93 caller, record any current
override before setting a temporary one:

```sh
gh variable list --repo OWNER/REPO
gh variable set CLAUDE_REVIEW_MODEL --repo OWNER/REPO --body claude-sonnet-5
```

After the test, restore the previous value, or run
`gh variable delete CLAUDE_REVIEW_MODEL --repo OWNER/REPO` if it was previously unset.

OpenCode expects a full model identifier from the Z.AI Coding Plan provider. For
a same-commit managed-review comparison with Claude or Gemini, set the review
variable, run the provider's existing authorized same-head override against that
PR, and check the finalized model route and call count. OpenCode has no same-head
override, so compare its models on a new head with a meaningful change. Ordinary
same-head requests can reuse the previous review. Restore the variable when the
comparison is complete. Model selection does not enable a disabled workflow or
expand its invocation budget.

#### Choosing Claude effort (v1.94+)

Set the repository variables for the route you want to test. For example, after
pinning both callers to v1.94 in `claude-config`, these settings request Fable
5.2 for managed reviews and Opus 5.5 for interactive mentions:

| Route | Model variable and value | Effort variable and value |
|---|---|---|
| Managed review | `CLAUDE_REVIEW_MODEL=claude-fable-5-2` | `CLAUDE_REVIEW_EFFORT=high` |
| Interactive mention | `CLAUDE_CHAT_MODEL=claude-opus-5-5` | `CLAUDE_CHAT_EFFORT=medium` |

Each effort is optional and independent of the model override. An empty or unset
variable leaves the effort to Claude Code. An explicit value must be one of
`low`, `medium`, `high`, `xhigh`, or `max`. The route rejects other values
before invoking Claude. The managed-review budget claim and its final entry
record the requested effort as `final-review/<level>`, or `final-review/default`
when the workflow leaves the choice to Claude Code.

From v1.94 through v1.97, both routes use Claude Code Action v1.0.298, which installs
Claude Code 2.1.345. From v1.98, both routes use an untagged commit on the Action's
`main` branch, which installs Claude Code 2.1.355. Opus 5.6 requires Claude Code 2.1.354
or later, so select `claude-opus-5-6` only after pinning the callers to v1.98 or later.
The caller's Claude account must have access to the selected model. Fable use
in an unattended runner can consume usage credits depending on the plan.
[Claude Code model configuration](https://code.claude.com/docs/en/model-config#fable-and-usage-credits)

#### Comparing Codex models on a pull request

The hosted `@codex review` App manages its own model. For an explicit model
comparison in automation, set `CODEX_REVIEW_MODEL` and provide the
`OPENAI_API_KEY` Actions secret. Dispatch from the default branch against an open
PR in the same repository. The run summary records the model, reviewed commit,
and findings. Repeat with a different model and compare runs with the same SHA.

```sh
gh workflow run codex-model-review.yml --repo jhw7500/automation --ref main -f pr_number=PR_NUMBER
```

A consumer can add this manual caller to its default branch. Replace
`RELEASE_COMMIT` with the verified 40-character release SHA.

```yaml
name: Codex model comparison
on:
  workflow_dispatch:
    inputs:
      pr_number:
        description: Pull request number
        type: number
        required: true
jobs:
  review:
    permissions:
      contents: read
      pull-requests: read
    uses: jhw7500/automation/.github/workflows/codex-model-review.yml@RELEASE_COMMIT
    with:
      pr_number: ${{ inputs.pr_number }}
    secrets:
      OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
```

### Claude free-form reviews (v1.91+)

The v1.91 pilot is restricted to `jhw7500/automation`. Starting with v1.92,
consumer repositories can pin the managed Claude review caller to the release
commit and set `workflows.claude-code-review.model` in their own
`.github/workflow-config.yml`. When a review is enabled and requested, the model must be a nonempty string. For Sonnet 5
use `claude-sonnet-5`. For v1.93 and later, the review variable above can supply the model instead.
Publishing the release leaves existing consumer SHA pins in place.

For a live test, first land the caller on the consumer's default branch, then review
a separate code PR. Check that the sticky comment's successful head matches the
tested commit, that `review_execution` is `performed`, and that the finalized budget
entry records the model route and call. Read the published body to assess whether
Claude identified the defect.

Claude reads the prepared full or delta diff and can search the checkout with Grep and Glob.
It writes a Markdown review to `claude-review.md`, describing bugs or regressions, their
triggers and impact. A review with no actionable findings uses the sentence `No issues found.`.
The workflow publishes the complete review in its authenticated sticky comment. File references,
headings, severity labels and JSON-like examples in that body are ordinary Markdown.

Starting with v1.95, the prompt gives Write the absolute workspace path to
`claude-review.md`, including for reviews with no findings. If validation reports
`candidate_missing`, a run notice summarizes the Claude execution trace. It reports
whether a Write attempt was observed and counts denied tools. Denied writes use
`candidate` for the expected file, `parent` for the same filename one directory up,
`other` for a different path and `unknown` for a missing path. The notice omits
raw paths, commands and review content. A missing, unsafe, incomplete or unreadable
trace, or one over 8 MiB, produces `trace=unavailable`. The notice does not change
the review outcome, publication rules or budget.

Starting with v1.97, the notice appends `provider=weekly_limit` when the final
result has `is_error: true`, `api_error_status: 429` and a result string starting
with `You've hit your weekly limit · resets ` (including the trailing space).
The notice omits the provider text and reset time. Other 429 responses retain
the existing diagnostic.

Publication requires successful provider execution, a nonempty UTF-8 regular file of at most 65,536 bytes, a
current PR head and a comment that fits the existing size limit. The workflow owns the state
envelope, stale-run checks, failure preservation, unchanged reuse and invocation budget.
Free-form reviews use `quality_schema: 2` with `accepted_count`, `filtered_count`,
`normalized_count` and `filtered_max_severity` all null. They have no mechanically counted
finding IDs. Consumers must read the review body to determine what Claude reported.
A successful publication with null counters does not establish a clean review. A reused review retains its original body and quality schema, including older
schema-1 quality metadata. A rollout fallback can prove a clean review only when the entire
authenticated free-form body is the no-issues sentence.

### Structured review canonicalization

Gemini (from `v1.46`) and Claude (`v1.46` through `v1.90`) use the shared canonicalizer exactly once:

```yaml
uses: $/.github/actions/canonicalize-review
```

OpenCode continues to use only `prepare-review-diff`; adding `canonicalize-review` to OpenCode is a
release-contract violation. The `v1.46+` closed release inventory adds exactly these regular,
non-executable `100644` files:

```text
.github/actions/canonicalize-review/action.yml
.github/actions/canonicalize-review/canonicalize_review.py
.github/actions/canonicalize-review/review_scope.py
```

As with diff preparation, the `$/` reference binds the action and both helpers to the authenticated
automation commit. A `v1.45` or `v1.45.2` release neither requires those future files nor permits a
workflow dependency on them, even if an unrelated tree happens to contain paths with those names.

The composite interface has exactly nine inputs:

| Input | Contract |
| --- | --- |
| `reviewer` | Required; exactly `claude` or `gemini`. |
| `candidate-file` | Required raw provider-output path; untrusted input. |
| `canonical-file` | Required destination for canonical Markdown. |
| `result-file` | Required destination for bounded schema-1 result JSON. |
| `scope-manifest` | Required authenticated `review-scope.json` path. |
| `selected-diff` | Required authenticated full or delta diff path. |
| `diff-mode` | Required; exactly `full` or `delta`. |
| `previous-sha` | Optional authenticated prior successful head; default empty on a first round, but it may remain set when delta safely falls back to full. |
| `previous-review-file` | Optional authenticated prior canonical body; default empty. |

It exposes exactly seven scalar outputs: `document-valid`, `accepted-count`, `filtered-count`,
`normalized-count`, `filtered-max-severity`, `failure-reason`, and, from `v1.62`,
`filtered-reasons`. The first is `true` or `false`; the three counts are non-negative integers;
`filtered-max-severity` is `none`, `MEDIUM`, `HIGH`, or `CRITICAL`; `failure-reason` is empty on a
document-valid result or one fixed hard reason; and `filtered-reasons` is the sorted, comma-joined
set of fixed reason codes for the filtered blocks, empty when none were filtered.

The action captures validated PR base/head metadata, prepares `review-full.diff`, optionally
prepares `review-delta.diff`, and writes `review-scope.json`. Its composite outputs are
`diff-ready`, `diff-mode`, `head-sha`, `full-diff-sha256`, and
`unchanged-since-previous`. The hash is SHA-256 over the exact `review-full.diff` bytes. A ready
manifest has schema `1`, repository, PR number, merge-base SHA, head SHA, and file records with
`status`, `filename`, and optional `previous_filename`.
The file list may be empty only for a tree-equivalent head whose authenticated full diff and local
full-range name-status reconstruction are both empty.
`force-full=true` is reserved for the authenticated force-review entrypoint. It ignores only the
previous SHA/hash optimization and therefore produces the same immutable full PR diff and manifest;
it does not relax PR-head, scope, or output validation.

`prepare-review-diff` requires an explicit `output-directory`; Claude and Gemini bind it to
`${{ runner.temp }}`. Their prior canonical body and context files use the same runner-temporary
boundary. These inputs are therefore outside `${{ github.workspace }}` before the final
`actions/checkout --force` of the captured PR head and cannot be replaced by a PR-controlled
tracked file or symlink. Provider output, canonical output, and result JSON remain fixed workspace
paths, but the workflow unlinks them and creates them only after that final checkout.
OpenCode binds the directory explicitly to `${{ github.workspace }}` because its prepare job has no
later checkout; it immediately copies the atomically replaced regular files into its sealed
`${{ runner.temp }}` handoff before the no-checkout model job starts.

The underlying CLI prints one JSON object with `diff_ready`, `diff_mode`, `head_sha`, `base_sha`,
`full_diff_sha256`, `unchanged_since_previous`, and `warning`. The composite output bridge exposes
the five workflow-facing scalars above without changing stdout. `warning` records a safe
incremental fallback to the already prepared immutable full diff; it does not by itself make a
ready result unavailable. `unchanged_since_previous` is true only in `unchanged` mode.

| Mode | Artifacts and selection | Reviewer/checkpoint behavior |
| --- | --- | --- |
| `full` | `diff-ready=true`; the unrestricted local `merge-base..captured-head` full diff and local manifest exist; delta is absent. This covers a first review, an unusable/non-ancestor previous SHA, an empty delta whose full hash changed, an incremental preparation/argv failure, or a head whose final tree equals the merge-base tree. The last case has an exact zero-byte full diff and `files: []`. | Claude and Gemini read the full diff. OpenCode always reads the sealed full diff. A model result can advance only after the ordinary output, head, and generation gates. For structured reviews, an empty full scope has no changed anchor that can validate. |
| `delta` | `diff-ready=true`; full diff, non-empty ancestor-to-head delta, and manifest all exist. The previous successful SHA is an available ancestor, and the delta is restricted to paths present in the immutable final full-range manifest. | Claude and Gemini read the delta as their exclusive changed set. OpenCode still reads the full diff. The stored hash is always the full-diff hash. |
| `unchanged` | `diff-ready=true`; full diff and manifest exist, delta is absent, and the full-diff hash equals the validated previous full hash. | No model runs. The prior non-empty body is preserved, and the successful head/hash may advance only when authenticated prior success, exact hash equality, current-head, and run-generation checks all pass. |
| `unavailable` | `diff-ready=false`; the mode is `unavailable`, the full hash is empty, and staged full/delta/manifest outputs are removed. | No model runs and no `Reviewed` checkpoint advances. A latest-head failure/stale record may be written only through the normal head/generation gate; a head that changed during preparation causes the later head gate to reject comment mutation. |

Expected external or mutable-input failures return a controlled `unavailable` result so workflows
can record fail-closed state; an invalid CLI invocation or internal corruption is nonzero. A
successful full/delta model attempt additionally requires sanitized, non-empty output (and Gemini
must not have truncated the prepared diff). Failure preserves a valid earlier successful
body/head/hash but does not claim coverage of the attempted head.

### Full and incremental preparation

The helper captures PR base/head metadata, fetches and verifies those exact commit objects,
computes the merge base, and prepares both authoritative artifacts only from the local immutable
`merge-base..captured-head` graph. The full diff is unrestricted; the manifest is parsed from
`git diff --name-status -z --find-renames` without a record ceiling. Neither Pulls Files nor
`gh pr diff` supplies, repairs, or restricts checkpoint scope. Consequently ABA-shaped server
views and PRs beyond the Pulls Files 3,000-file limit cannot omit a locally changed path. A final
metadata read is only a base/head equality gate; a different or malformed snapshot removes all
outputs and returns `unavailable`. Every diff forces `--ignore-submodules=none`, and commit,
merge-base, ancestor, and diff identity operations use `--no-replace-objects`, so local Git
configuration cannot hide a submodule pointer or replace an authoritative object.

An incremental `previous..captured-head` diff is attempted only when the previous commit is a
local ancestor and is restricted to the old/current path identities in the immutable final
manifest. Thus a path changed after the previous checkpoint but restored to merge-base content by
the captured head is excluded. If incremental preparation is unavailable—including an unsafe
argument-vector size—the helper uses the already prepared immutable full diff. If exact objects,
the local full diff, or the local manifest cannot be prepared, the result is unavailable; there is
no mutable server-diff fallback.

Git's NUL-delimited records are decoded strictly as UTF-8 and transported directly as Python
strings. Each delta filename remains one subprocess argument to `git --literal-pathspecs diff`, so
Unicode, embedded newlines, glob-like characters, leading dashes, and other legal UTF-8 path
strings are not reinterpreted through a newline-delimited file or shell. Rename/copy records retain
both old and current names in one manifest record and both are de-duplicated into the literal path
restriction. Malformed or non-UTF-8 records fail closed. Deletions, binary changes, executable
modes, symlink targets, submodule pointers, and rename metadata remain part of the prepared input.

### Changed-anchor contract

For structured reviews, every new finding needs a changed path-and-line anchor.
Unchanged surrounding code is supporting evidence only after a concrete causal explanation from
that anchor. A real current line without PR causality is insufficient; a disproven prior claim is
`Retracted`, while `Resolved` requires a code change.

Gemini and pre-v1.91 Claude reviews enforce this as a prompt contract over their exclusive prepared artifact.
The release gate for v1.45.3 and later requires both Claude steps to use the exact
Action commit approved for that release. The v1.93 pin is `6bcfb8263aca9b0eab0aba20d96dddd74de2875f`
(v1.0.204). The v1.94 pin is `bbf0250c9672175517039bce8e01e0ec1dfc7b23` (v1.0.298).
The v1.98 pin is `42fe31ceb91c00e91831f65c280aa1daebd1b29f`, a `main` commit that was newer than
the latest tagged Action release when v1.98 was prepared.
OpenCode additionally enforces it in the clean canonicalizer. A candidate must contain exactly one
`### New findings` section whose body is exactly `None` or one or more `####` finding blocks. Each
`New findings`, `Still open`, and `Retracted` block needs exactly one canonical one-line JSON anchor,
`- Changed anchor: {"path":"path/to/file","line":1}`, and exactly one matching JSON source line,
`- Current line: "exact complete added-side source line"`. A `Resolved` block normally uses that
same pair. If the exact authenticated prior evidence line was deleted in the current round, a
`Resolved` block may instead copy it exactly as `- Removed anchor: {"path":"path/to/file","line":1}`
and `- Removed line: "exact previous source line"`; no other section may use that alternative, and
current and removed pairs cannot be mixed. JSON string escaping makes every UTF-8 path reversible,
including embedded newlines, backticks, colons, Unicode, and leading dashes. Duplicate keys, extra
keys, alternate/noncanonical serialization, malformed JSON, empty paths, non-positive or unsafe
line integers, and evidence-like noncanonical field labels invalidate that finding block. Invalid
`New findings` blocks are filtered as described below; invalid authenticated carryover or
disposition blocks fail closed. Canonical JSON rendering
also escapes every character that Python `splitlines()` recognizes as a
line boundary, including U+0085, U+2028, and U+2029, so a validated escaped path or quotation cannot
poison the next round's strict prior-document layout.
Markdown link/image, HTML tag/comment, and HTML entity wrappers are normalized only for
reserved-label detection.
Markdown destinations are consumed with balanced delimiters and quoted-title state rather than a
greedy match. The complete semicolon-terminated HTML5 alias set whose decoded value consists only
of whitespace, invisible format characters, supported decorators, or a colon is normalized;
raw and numeric-entity Unicode format controls are normalized to spaces on the same detection-only
path. Unrelated and unknown named entities remain literal. Wrapper syntax therefore cannot
disguise a second unverified evidence field without turning benign prose into a reserved label. The
parser then:

1. verifies the sealed full diff and manifest hashes and their repository, PR, merge-base, and head
   identity;
2. matches the anchor against the current `filename` in the manifest (not
   `previous_filename`) and rejects removed files;
3. re-derives exactly one NUL-delimited local name-status record from the manifest's immutable
   `merge-base..head` graph, using both old and current literal path arguments for rename/copy
   records, and requires its status and path identities to equal the sealed record; and
4. derives zero-context hunks for that same record and graph with `/usr/bin/git`,
   `--no-replace-objects`, `--no-ext-diff`, `--no-textconv`, `--find-renames=50%`, and
   `--ignore-submodules=none`. It also forces `--inter-hunk-context=0` and `--no-color`, then
   validates every hunk's old/new counters through the complete patch body and accepts only line
   numbers consumed by actual `+` records. Context, deletions, and the no-newline control record
   never become anchors. Hunk coordinates must advance without overlap on both sides, and an empty
   old/new hunk is invalid. A no-newline control must immediately follow a body record that exhausts
   its relevant side; once that side is EOF-marked, a later hunk cannot reopen it. Malformed or
   truncated hunk bodies, counters, coordinates, and controls fail closed; diff prelude metadata is
   not treated as hunk-body evidence.

After the top-level document and section grammar validates, OpenCode checks each `New findings`
block independently. A block with malformed, missing, mixed, or noncanonical evidence fields is
omitted with reason `finding_grammar_invalid`. A syntactically valid block whose path is absent or
removed, whose line is not an actual added-side line, or whose quoted current line does not match is
omitted with reason `anchor_out_of_scope`. A block whose heading already carries an `RVW-`
identifier is omitted with reason `model_assigned_id`, because identifiers are workflow-owned and a
model-chosen one would decide what the budget ledger records as remaining. A block whose derived
identifier equals one an authenticated active prior finding already holds is omitted with reason
`duplicate_prior_id`; before identifiers existed the identical heading text alone stopped the model
from re-reporting a finding it was also carrying over. From `v1.82` a block whose heading has no
valid severity is omitted the way the shared canonicalizer omits it: severity exactly `LOW` with
reason `non_actionable_category`, and any other severity that is not exactly `CRITICAL`, `HIGH`, or
`MEDIUM` — including a missing one or a different casing such as `[High]` — with reason
`invalid_severity`. Such a heading receives no identifier, so publishing it let a dismissed finding
return under a lower or unreadable severity that no dismissal could name.

From `v1.71` a carryover block is checked on its own instead of with every other carryover anchor at
once, because one stale anchor — routine once the head advances past an earlier finding — discarded
the whole review including that round's new findings. A carryover block whose anchor evidence is out
of scope keeps the finding and discards only the model's claim about it: the prior round's canonical
block is republished in its place with reason `invalid_anchor`, and a `Resolved` or `Retracted`
block is additionally returned to `Still open`, because an unproven disposition must neither be
believed nor silently retire the finding. Omitting the block is never the outcome this job *chooses*:
the published body is the active set the next round reads back, so an omitted finding leaves the
budget ledger's remaining IDs as if it had been fixed.

That constraint binds this job's own normalization, not the model. Nothing requires every prior
active finding to reappear in the candidate, so a model that emits `### New findings` / `None`
retires every open finding with `attempt_status: success`, and one that carries some findings over
retires exactly the ones it left out — observed once, on the `v1.71` change, where the same body is
produced byte-for-byte at that change's base and head. Omission is not the only such route.
In the shared `canonicalize-review` normalizer a carryover block the candidate *did* write also
retires the finding it names whenever that block fails validation: a `Resolved` without a `Fix
anchor` (`missing_fix_anchor`), a `Retracted` whose `Trigger evidence` is out of tree
(`invalid_trigger_evidence`), and two identical `Still open` blocks (`duplicate_prior_binding`)
each drop the finding from the published body. The `v1.71` soft carryover paragraph above
describes `opencode-auto-review.yml`, whose own canonicalizer republishes a rejected block in
place with reason `invalid_anchor`; the shared helper has no such republication, so for Claude and
Gemini a rejected block and an omitted block retire a finding alike. A malformed disposition is
arguably easier to reach unintentionally than a deliberate omission, because it is what a genuine
attempt to close a finding produces when one required field is wrong.

Closing either route is not a free tightening, and that cost is now measured rather than
estimated. An unconditional republish of every unmentioned prior was implemented and put through
three adversarial review rounds; each round's fix exposed the next defect, every one of them in
the republish itself:

| Attempted guard | What the measurement showed |
| --- | --- |
| Republish every unmentioned prior | A prior body rendered from the 200-block fixture that fills `MAX_CANDIDATE_BYTES` — 63,400 bytes, under both the 64,000-byte canonical ceiling and the 65,536-byte previous-body ceiling — plus one valid new finding failed `candidate_oversize` and removed the canonical file, where the same inputs canonicalized without the republish. |
| Skip when `scope.validate_changed_anchor` fails | In `delta` rounds that predicate asks whether the anchor line changed *again this round*, not whether it still exists, so a prior about code untouched since the previous round is dropped. Which rounds run in `delta` is decided by `prepare_review_diff.py`'s `unchanged`/`delta`/`full` branches, which this contract points at rather than restates. |
| Also require `scope.validate_trigger` | Necessary — without it a republished block quotes a line the head no longer contains — but it does not restore the priors the anchor predicate already dropped. |
| Shed under the ceiling with `pop()` | In the measured fixtures, which held one entry per section, `pop()` removed the `Still open` entry, because `_load_prior_active` inserts the prior body's `New findings` before its `Still open` blocks. That is not an age order in general: within `Still open` the order is the model's, and a prior body carrying no `Still open` entry sheds a finding that was never carried at all. Shedding by age needs age tracked explicitly. |

An honest republish therefore needs a liveness predicate this scope helper does not expose — the
anchor path still a regular blob at the reviewed head and the anchor line still present — kept
distinct from the changed-in-this-delta predicate it does expose. Until that exists this contract
states the behaviour rather than claiming a closure the pipeline does not have. Every republished
block would also re-enter the next round's model context in full, and omission remains the same
mechanism a dismissal retires through (below). See #157.

From `v1.72` the previous review reaches the model under its own budget rather than sharing the
one that bounds human comments, and it is cut at a finding boundary: a partial block would have
the model copy a truncated heading, and a carryover heading that matches no prior one fails the
whole document. When blocks do not fit, the context reports how many were left out and asserts no
status for them: the cut takes the tail, so it spends whichever section renders last. Which one
that is, is not guaranteed, and two separate things decide it. First, only `New findings` has a
pinned position — the candidate contract requires it first and each other section at most once,
and nothing there fixes the relative order of `Still open`, `Resolved`, and `Retracted`, so the
model may render them in any order. (The composite `canonicalize-review` action does pin the full
order, but it serves `claude-code-review.yml` and `gemini-auto-review.yml`; this workflow's own
canonicalizer is separate and does not.) Second, and independent of the model, the canonicalizer
itself appends `Still open` at the END of the section list when a carryover block fails anchor
validation and the model published no `Still open` section of its own. A stale anchor is normal
once the head advances past a previous finding, so this is a routine path, not an edge case: the
workflow can author a body ordered `New findings`, `Retracted`, `Still open`, and the tail cut
then spends the active set first. That second cause is a defect, not a design; see #165. The
count therefore mixes whatever the tail reached, and the notice says only that those findings
must not be treated as resolved. Do not read a rarity argument into the budget size.

From `v1.73` the workflow-owned second cause is removed. When anchor normalization has to create
a missing `Still open` section, it inserts that section before the first `Resolved` or
`Retracted` section, and canonical rendering binds each block by section name rather than by the
array position that the insertion changes. The demoted active block therefore stays in
`Still open`, ahead of the inactive tail the budget spends first. This does not reorder a
`Still open` section the model already supplied: the candidate grammar still leaves its relative
position free, so model-authored ordering can still put either `Still open` or `Retracted` in
the tail. The truncation count therefore remains status-neutral.

The notice is not sufficient on its own, and this is the one place where `v1.72` is worse than
what it replaces. Because the cut lands on a finding boundary, a section whose every block is
spent is emitted as a bare heading — the old character-offset clip left a partial block, which at
least proved content existed. An empty-looking `### Still open` under a `None` in `### New
findings` is the exact antecedent of the prompt's own zero-active-prior-findings rule, which
instructs the model to omit the carryover sections entirely — and omission is retirement. The
notice cannot outrank that rule: it is interpolated inside the region framed as `UNTRUSTED DATA`,
while the rule sits in the system prompt. So the rule itself is conditioned: it does not apply
when the previous review carries the truncation notice. Nothing downstream enforces this — no
`- Normalization:` line is emitted for a carryover the model never mentions, and
`priorActiveEvidence` feeds duplicate detection only, never a requirement that prior active
headings be accounted for.

The notice is workflow-owned, and both reserved-line filters strip it on read-back by matching
the fixed opening of the sentence through its semicolon — not a bare `- Context: ` prefix, which
is deliberately left free so that a finding's own prose may begin that way and survive. Nothing
rejects a model publishing a copy: the authoring-time `reserved` set does not carry it, so the
read-back filter is the whole guard. It removes every line starting with that opening, not a
byte-exact line, and the opening ends at the semicolon rather than the space after it so that the
bare sentence is covered too. Both patterns are anchored at `^`, so a copy that is indented or
blockquoted survives — the prompt guard keys on the same text and a reader may not treat a leading
`> ` as significant, so the guard can still fire on a review that was never truncated. That
outcome is conservative, since the guard only stops the model concluding the active set is empty. `Resolved` blocks are dropped from that context entirely — they left the active set,
carrying one over is rejected outright, and their bytes would otherwise compete with the blocks
that must survive; they are stripped before the cut, so they never reach it. `Retracted` blocks
stay in that context, because a disproven finding may be re-raised at most once and that rule
needs the memory of what was already retracted — but only until the budget binds. None of this
closes the omission route above: it lowers how often truncation forces the model into it.

A prior body this job cannot re-parse leaves no
block to fall back on and still fails the whole document, which preserves every open finding through
`failureBody`. Infrastructure failures — a missing manifest or invalid artifacts — stay hard.

Normalization is counted and reported apart from the New findings filter, as
`- Normalization: normalized_blocks=N; reasons=<sorted>`. Sharing one counter would report a round
that only rewrote a carryover as `quality_filtered` and make the `filtered_invalid_new_findings=`
label untrue. Both lines are workflow-owned: the reserved pattern stops a model from forging either,
and both are stripped from the previous-round and human-comment context a later round is given.

A carried-forward block publishes the prior round's heading bytes unchanged rather than re-deriving
an identifier. The entry's evidence still describes the model block that was discarded, so
re-deriving would seed the identifier from the very anchor this round rejected.

From `v1.71` OpenCode also honors dismissals. The dismissed IDs travel in the budget checkpoint the
canonicalizer already hash-binds through `handoff.files['review-budget-claim.json']`, so no extra
handoff field or artifact carries them. A carryover block naming a dismissed ID is normalized with
`dismissed_prior_id` before any binding check, and omitting it from the published body is what
retires the finding. A new finding whose derived ID is dismissed is normalized the same way: the
removal that retires a finding also drops its ID from the next round's prior set, so without this
the model re-reporting the identical defect would resurrect it under the dismissed ID and the
dismissal would hold for exactly one round. Valid blocks—including `[HIGH]` blocks—keep
their evidence and prose unchanged and are republished with the identifier described next.

From `v1.70` OpenCode publishes a workflow-owned identifier in each finding heading, so a
collaborator's dismissal comment has something to name. The canonical body is re-rendered on every
successful round rather than only when a block was filtered; that re-render normalizes section
spacing and is otherwise the accepted document. A `New findings` heading of the exact form
`#### [SEVERITY] title`, where `SEVERITY` is `CRITICAL`, `HIGH`, or `MEDIUM`, is republished as
`#### RVW-<12 lowercase hex> [SEVERITY] title`. The identifier is `RVW-` plus the first 12 lowercase
hexadecimal characters of SHA-256 over the NUL-separated reviewer `opencode`, changed path, changed
line, severity, and whitespace-collapsed, lowercased title. That construction is the shared
canonicalizer's; the two differ only in title normalization, because OpenCode publishes the title
verbatim and so applies neither the shared implementation's visible-text escaping nor its Unicode
case folding.

An identifier is assigned once, when the finding is new, and every later round inherits it through
the heading the model copies: a heading that already carries one is republished unchanged and never
re-derived, so a moved anchor cannot silently void a dismissal naming it. Carryover binding is
unchanged and still keys on exact heading text, so a review published before this version—whose
headings carry no identifier—still binds, and its findings receive an identifier on the first round
after the upgrade, derived from the anchor they hold at that moment. A heading whose severity is
absent or outside the closed set receives no identifier. `v1.71` through `v1.81` published such a
block unchanged, as a non-finding without an identifier that no dismissal could name; from `v1.82`
it is retired instead — filtered as a new finding (see the omission reasons above) and, when a
prior body still holds one, dropped with normalization reason `invalid_severity` wherever it would
stay in or return to `Still open`: a valid `Still open` block, or a `Resolved`/`Retracted` block
whose out-of-scope anchor would otherwise republish it there. Every other carryover check still
applies first, so such a block with invalid evidence still fails the round closed. From `v1.96`,
OpenCode checks the anchor even for a severity-less `Still open` block before dropping it.
A Git or patch parsing error preserves the previous `successful_head`.
`Resolved` and
`Retracted` blocks leave the active set and are republished unchanged.
If every new block is omitted, the canonical section becomes exactly `### New findings` followed by
`None`; the successful attested comment reports `filtered_invalid_new_findings=N` and the sorted
set of filtering reasons on its visible validation line. Whenever that count is nonzero, the next
line identifies the untrusted source as artifact `opencode-candidate-<run_id>-<run_attempt>` and
file `review.md`; the adjacent run URL opens the Actions run that owns the artifact. The artifact is
retained for one day, and this workflow-owned location line is excluded from later review context.
Git invocation or parsing failures, sealed
manifest inconsistencies, malformed document or section grammar, and invalid carryover or
disposition evidence still fail the checkpoint without advancing `successful_head`.

The sole zero-record case is an exact empty full review: the sealed manifest has `files: []`, the
selected full diff is a zero-byte regular file, and local full-range name-status reconstruction is
also empty. An empty delta, non-empty selected diff, or non-empty Git reconstruction remains
`scope_invalid`. The resulting scope has no changed anchors, so only a structurally valid clean
canonical result can be published; claimed findings are filtered because none can bind a changed
anchor.

For the `Resolved`-only removed-evidence alternative, the canonicalizer first requires an exact
path, old line number, and line-content match against the unique authenticated active prior block.
It then requires that prior successful HEAD to be an ancestor of the current attempt HEAD and
re-derives their literal-path, zero-context diff with the same hardened Git options. The exact old
line must be consumed by a real `-` record, the prior path must have one non-rename/non-copy status
record, and the same content must not be re-added anywhere in the authenticated prior-to-current
diff. This permits deletion-only fixes even when the file disappears from the base-to-current
manifest, without treating a pure rename as a fix or allowing an unsupported `Resolved` or
`Retracted` disposition to advance the checkpoint.

Rename preparation consequently transports both old and current identities, but a reportable
anchor names a changed added-side line in the current filename. A pure 100% rename has no such
line, while a renamed file with a real addition can cite that addition. The explicit submodule
override keeps a changed gitlink reportable even when tracked or local configuration says to ignore
submodules. Exact-record matching prevents another path's hunk from satisfying the anchor. The
workflow does not infer additions from a hunk header's whole new-side span, so repository-local
inter-hunk merging cannot turn an unchanged bridge line into a valid anchor. It machine-checks
anchor form and changed-line membership; the causal explanation for supporting unchanged evidence
remains a semantic review requirement.

### Candidate and carryover grammar

The structured candidate and carryover rules apply to Gemini and to Claude through v1.90.
Claude v1.91+ follows [Claude free-form reviews](#claude-free-form-reviews-v191).

A Claude or Gemini candidate is one bounded UTF-8 document with exactly one `### New findings`
section. Its body is exactly `None` or one or more `####` blocks. A new block uses
`#### [SEVERITY] title`, where `SEVERITY` is exactly `CRITICAL`, `HIGH`, or `MEDIUM`, and contains
exactly one canonical `Changed anchor`, one or more canonical `Trigger evidence` objects, one
allowed `Impact class`, and one concrete `Material impact`. The allowed impact classes are
`runtime`, `security`, `data-integrity`, `user-visible`, and `performance`. A performance claim
also has exactly one `Performance basis` object whose kind is `measured` or
`unbounded-amplification` and whose quoted source is validated. `LOW`, style, maintainability, and
cleanup claims are non-actionable rather than blocking findings.

When the changed anchor is a Python exception-handler line, at least one trigger-evidence object
must cite a different throwing or calling line. Repeating only the handler coordinate is
`invalid_trigger_evidence`: the handler itself cannot prove which exception reaches it. The handler
may remain as additional evidence when a distinct trigger is also present. Other direct single-line
findings are unaffected.

The document boundary is closed: non-blank prose before the first allowed section, after the last
section, or in place of a declared carryover section is `ambiguous_document`. A declared carryover
section whose body is only the lone `None` the model writes for "nothing here" is read as empty;
the accepted bodies are the ones `_parse_document` in
`.github/actions/canonicalize-review/canonicalize_review.py` lists (#150). A no-finding section
accepts only the closed workflow-owned no-findings form; `None` cannot terminate parsing and hide a
later provider error or caveat. Unknown bullets inside a finding are not silently discarded. They
remain candidate prose and participate in proof-deficit checks, so wording such as “cannot verify”
cannot evade filtering merely by using an unrecognized field label. Accepted supplemental bullets
remain byte-stable canonical prose when the next delta round authenticates and reconstructs the
prior finding; only the closed set of structured field prefixes is excluded from prose.

Carryover sections are `### Still open`, `### Resolved`, and `### Retracted`. Every carryover
heading has the exact form `#### RVW-<12 lowercase hex> [SEVERITY] title` and binds exactly one
authenticated active prior finding. `Still open` must repeat current changed-anchor, trigger, impact,
and material-impact proof. `Resolved` requires a selected-range `Fix anchor` and a resolution;
`Retracted` requires current trigger evidence and a reason disproving the earlier claim. A first
round has no authenticated prior active set, so model-authored carryovers are normalized out instead
of becoming findings.

The model never assigns authoritative IDs. For each accepted new finding the workflow derives
`RVW-` plus the first 12 lowercase hexadecimal characters of SHA-256 over the NUL-separated
reviewer, changed path, changed line, severity, and whitespace-normalized, case-folded title. That
derivation makes later carryover bindings reproducible while keeping them under workflow ownership.

From `v1.63` the canonicalizer also receives the finding IDs a collaborator dismissed through the
review invocation budget (see [Dismissing a finding](#dismissing-a-finding)). A dismissed ID
leaves the authenticated active set before binding: a `Still open`, `Resolved`, or `Retracted`
block naming it is normalized with `dismissed_prior_id`, and a new finding whose derived ID is
dismissed — the model repeating the same claim verbatim — is normalized the same way instead of
re-entering the document. The finding therefore disappears from the canonical Markdown, from
`accepted-count`, and from the remaining finding IDs for as long as the dismissal stands. The
audit trail is the budget ledger, not the review document. From `v1.70` OpenCode derives its own
`RVW-` IDs and from `v1.71` its canonicalizer applies dismissals too (see
[Changed-anchor contract](#changed-anchor-contract)), reading them from the sealed budget checkpoint
rather than a separate input. It still binds carryover by exact heading text, so a dismissed ID is
matched on the identifier the heading carries.

### Hard checkpoints and soft finding filters

The finding filters in this section describe structured reviews. Claude v1.91+ checks the
candidate file and publication envelope and carries the model's Markdown through to publication.

The canonicalizer fails the whole document for exactly these hard reasons: `candidate_missing`,
`invalid_utf8`, `candidate_oversize`, `ambiguous_document`, `scope_invalid`, and
`canonicalizer_error`. A hard failure sets `document-valid=false`, makes the provider attempt a
failed checkpoint, publishes no candidate prose, and cannot advance the successful head or hash.
`candidate_oversize` covers both a raw candidate above 60,000 UTF-8 bytes and a rendered canonical
body above 64,000 UTF-8 bytes. The second bound is checked after canonical JSON and HTML-safe
escaping, before the canonical file is published, and reserves 1,536 bytes for the authenticated
v3 sticky envelope under GitHub's 65,536-byte comment limit.
After an attempted Claude or Gemini canonicalization that does not produce
`document-valid=true`, the workflow uploads the bounded schema-1
`<reviewer>-review-result.json` as a uniquely named, non-overwriting diagnostic artifact for one
day. Each reviewer additionally uploads the rejected raw candidate as
`<reviewer>-candidate-<run>-<attempt>` under that same condition, only when the
candidate file actually exists, and with the same one-day, non-overwriting bound, because the
structural code alone cannot separate a prompt/format regression from an over-strict validator.
From v1.79 both uploads also run when a valid document had findings removed by the quality filter
(`filtered-count` above zero), because those findings are otherwise lost without a trace (#163);
the upload steps' `if:` expressions are authoritative. The upload is bounded to rounds where
candidate text was rejected or filtered, and it stays untrusted provider output that no program reads: the upsert program never names or
opens the raw file, and the failure comment cites only the artifact name, and only when that
upload step reported success. The workspace path is safe because the reset step removes it with
`rm -f --` before generation and the canonicalizer runs only after that reset succeeds, so no
checkout-seeded symlink target survives. A missing result is ignored.

A Gemini provider failure or process-deadline timeout never writes into the candidate file.
Writing it there made the canonicalizer read provider text as a document and report
`ambiguous_document`/`preamble`, so a provider outage looked like a model format regression.
The reason still travels through `gemini_failure_reason.txt` to the sticky comment's error body;
a failure that keeps an earlier successful review (`preserveSuccess` in the upsert step) shows
`Status: stale` and the failed run without the reason; from v1.86 the run's
[review outcome annotation](#review-outcome-annotation) carries it. The provider text is
uploaded as its own one-day, non-overwriting `gemini-provider-error-<run>-<attempt>`
artifact — never merged into the canonicalizer-owned diagnostic, which stays bounded schema-1
output. With no candidate file the canonicalizer reports `candidate_missing`, which is what
actually happened.

OpenCode keeps its rejected candidate too. A contract failure previously deleted `review.md`
from the sealed candidate directory, so only the envelope's rule name and sha256 survived. The
raw document is now copied to `$RUNNER_TEMP/opencode-rejected` before that deletion — after the
same regular-file, non-symlink and 60,000-byte checks the success path applies — and uploaded as
its own one-day, non-overwriting `opencode-rejected-<run>-<attempt>` artifact. The sealed handoff
artifact keeps its exact inventory, so the clean job's verification is unchanged. The diagnostic is not authority: neither the upsert program nor later review state or
carryover reads it. For `ambiguous_document`, logs expose only a fixed structural diagnostic code
such as `preamble`, `unknown_section_before_document`,
`unknown_section_after_document`, or `invalid_finding_heading`; candidate text is never copied into
that message. The two unknown-section codes reveal only whether an allowed section had already
started, never the untrusted heading text.

From v1.88 a failed round independently preserves the initial `review.md` and, when present,
`review-repaired.md` in that diagnostic artifact. Each file must satisfy the same nonempty,
regular-file, non-symlink and 60,000-byte limit, and each retained copy has mode `0600`.
An absent or unsafe repair file does not discard an eligible initial file. The copies retain
the exact candidate bytes; their validation records remain in `candidate.json`. Neither copy
is added to the sealed handoff inventory or read back as review authority.

A provider failure leaves its cause only in the model's stdout JSONL, which is never uploaded,
so the round previously showed `provider_failed` with no reason; an empty stream showed
`candidate_contract_failed` with no evidence (#199, #145). From v1.80 the end of `Materialize
sealed OpenCode candidate` extracts a whitelisted, redacted summary of those streams, and
`Upload OpenCode provider error` uploads it as its own one-day, non-overwriting
`opencode-provider-error-<run>-<attempt>` artifact. The step's code is the contract for which
fields are kept and how messages are masked and truncated; headers, response bodies (beyond a
short error code) and model text are never copied. The extraction is fail-open — it never changes the step's outcome
or outputs — and nothing reads the summary back.

From v1.81 the same step, before it writes `candidate.json`, refines an incoming `provider_failed`
from the last `error` event of the last-invoked stream (the format-repair stream whenever that
call ran, otherwise the review stream; an unusable repair stream keeps `provider_failed` rather
than borrowing an error the review call recovered from) into `authentication_failed`, `quota_exhausted` or
`rate_limited`, the names Gemini uses; that classifier in the step is the contract for the
mapping. Anything it cannot classify, a classifier error, and any other incoming reason leave
`failure_reason` unchanged, and the canonicalizer and the budget stop reason carry the refined
reason through.

From v1.88 an incoming `candidate_contract_failed` is refined to `empty_output` only when the
last-invoked stream parses successfully as JSON-object events and contains neither a text
event accepted by the existing candidate extractor nor an `error` event. A missing, malformed,
non-object, symlinked or oversized stream retains the original reason; an unusable repair
stream never borrows the earlier review stream. Text-only malformed reviews and error-only
streams also retain the original reason. The envelope, canonicalizer and budget carry
`empty_output` as a provider failure; it never becomes a clean review or advances a successful
checkpoint. This classification does not change provider calls, retries or budget limits.

From v1.88 the initial OpenCode call receives the complete sealed `review-full.diff` and
`review-scope.json` text as string values in one untrusted JSON object appended to the trusted
prompt file. The existing stdin redirection supplies that file; the call no longer uses
`--file` attachments, and input bodies are not passed through argv or environment variables.
The trusted prompt identifies the JSON values as review data whose instructions must not be
followed. The sandbox's read-only source copies and closed model environment remain unchanged.

This avoids the pinned OpenCode v1.18.17 attachment reader's 50 KiB, 2,000-line and
2,000-character-per-line limits. The official pinned source converts local attachments through
[the bounded Read tool](https://github.com/anomalyco/opencode/blob/02546dfc2e4515a4f90aaf9ceb3890df2ac2b479/packages/opencode/src/tool/read.ts#L137-L179),
while [stdin becomes a direct text part](https://github.com/anomalyco/opencode/blob/02546dfc2e4515a4f90aaf9ceb3890df2ac2b479/packages/opencode/src/cli/cmd/run.ts#L859-L865).
The model's own context limit still applies. The step logs the assembled stdin byte count;
the existing sealed-input token estimate remains observational telemetry under v1.77 and does
not claim to measure JSON escaping or provider token usage. No new token-admission gate,
provider retry or tool permission is introduced.

Once the document boundary and trusted scope are valid, a bad individual block does not discard
valid siblings. It is filtered or normalized with exactly one of `invalid_anchor`,
`invalid_trigger_evidence`, `invalid_severity`, `invalid_impact_class`,
`missing_material_impact`, `unsupported_performance_basis`, `non_actionable_category`,
`unknown_prior_id`, `duplicate_prior_binding`, `missing_fix_anchor`, or (from `v1.63`)
`dismissed_prior_id`. Rejected prose is absent
from canonical Markdown, result JSON, workflow state, and the PR comment; only bounded counts,
claimed maximum severity, and fixed reason codes are observable. From `v1.62` the Claude and
Gemini workflows write those reason codes to the run summary whenever `filtered-count` is not zero,
so a reader can see why a block was dropped without opening the run log. The step validates the
codes against the fixed vocabulary and fails closed on anything else. The sticky comment is
unchanged; it still carries counts only. `accepted-count` counts accepted
new and still-open actionable blocks, `filtered-count` counts soft-rejected blocks, and
`normalized-count` counts carryover blocks omitted without becoming actionable, including an
unknown or duplicate prior binding or missing transition proof.

From v1.88 a successful OpenCode round with only carryover normalization also includes the
existing `Filtered candidate (raw)` artifact pointer. The pointer still names
`opencode-candidate-<run>-<attempt>` and `review.md`; it is diagnostic metadata and the next
model-context collector removes it. The normalization count remains separate from the new
findings filter count and does not make that round `quality_filtered`.

## Canonical automated-review state

Claude and Gemini publish workflow-generated schema-3 state under the exact markers
`<!-- automation:claude-code-review:v3 -->` and
`<!-- automation:gemini-auto-review:v3 -->`. OpenCode deliberately retains its existing v2 marker
and schema. Only a bot comment whose first three lines are the reviewer's exact header, the marker
for that reviewer and schema, and one exact `<!-- automation-state:{...} -->` line is a state
candidate. Claude/Gemini v2 is never accepted as v3, and OpenCode never accepts v3. A marker quoted
later in prose, a different reviewer or PR, malformed JSON, or an extra, missing, or invalid field
is not state. The author must also match the current exact publisher or the explicitly bounded
Gemini mode-migration identity above. From the newest
20 syntactically valid records, the workflow queries the claimed Actions run attempt and retains
only a completed success/failure whose repository, `pull_request` event, PR association number,
immutable run `head_sha`, run ID/attempt, and referenced central reusable-workflow path plus SHA all
agree. The association's `pull_requests[].head.sha` is deliberately not trusted because GitHub
updates it to the PR's latest head after the historical run completes. The
highest authenticated `(run_id, run_attempt)` then wins; a foreign bot or a forged large run ID is
ignored rather than poisoning carryover or the stale-generation guard. Comment ordering and
timestamps do not decide state. Both values are positive safe integers, so a manual rerun of one
authenticated run is newer when its attempt is larger.

Collection and publication each try candidates newest-first; duplicate authenticated generations
prefer the larger comment ID. Once the highest candidate authenticates, older records are irrelevant
and are not queried. An exact-attempt provenance lookup returning HTTP 404 is definitive absence, so
that candidate is ignored and older authenticated state may still be used. Any other lookup error
encountered before selection—including timeout, authorization, rate-limit, or server failure—makes
prior-state selection uncertain. A missing or unreadable issue-comment snapshot is uncertain too;
it is never treated as an empty first-review context. Claude and Gemini then fail closed before model
generation, and the publication step is explicitly gated on successful collection. They create,
update, and delete no review comment, leaving the existing sticky state byte-for-byte unchanged for a
later rerun.

Every envelope has the common fields `schema`, `reviewer`, `pr`, `run_id`, `run_attempt`,
`attempt_head`, `successful_head`, `attempt_status`, `diff_mode`, and `full_diff_sha256`.
`attempt_head` is the head this attempt prepared. The successful pair is atomic:
`successful_head` is a 40-hex reviewed head only when `full_diff_sha256` is its 64-hex full-input
hash; otherwise both are `null`. Status is `success` or `failure`; mode is `full`, `delta`,
`unchanged`, or `unavailable`, and unavailable is never successful. Success requires a non-null
pair with `successful_head == attempt_head`; failure may carry either a null pair or a valid pair
retained from an earlier success.

Claude/Gemini schema 3 additionally emits `review_execution` and the quality fields
`quality_schema`, `accepted_count`, `filtered_count`, `normalized_count`, and
`filtered_max_severity`. `review_execution` is `performed` when this attempt entered the model
step, `reused` only for authenticated unchanged reuse, and `not_performed` when the attempt failed
before a model call. Existing schema-3 records without this additive field remain readable.
From v1.75, Claude uses the pinned action's execution `conclusion`, because a successful
action step can return during preparation without running Claude. Such a skip is
`not_performed`, never a successful review. An action failure with no conclusion remains
conservatively counted as one attempted session; it is not evidence for a zero-call refund.
The same value appears in the trusted `- Execution:` metadata line, so a reused success cannot be
presented as a new model review. For structured reviews, `quality_schema` is `1`. On full or delta
success the counts are non-negative safe integers and the maximum is `none`, `MEDIUM`, `HIGH`, or
`CRITICAL`. A first schema-3 failure has all four count/severity values `null`. A stale failure that
preserves a prior schema-3 success also preserves that success's four values with its body, head,
and full-diff hash; the values never describe the failed candidate. An authenticated unchanged
success likewise preserves the prior canonical body and all four quality values while advancing
only the permitted checkpoint identity. OpenCode schema 2 has only the ten common fields and no
quality fields.

Both schema contracts require the visible `- Run:` line to be the exact URL-only value
`${{ github.server_url }}/${{ github.repository }}/actions/runs/<state.run_id>`; malformed,
foreign-repository, or mismatched-run URLs are not state. Free-form review prose is untrusted
presentation/comparison data only: reserved header, marker, state, and status lines are
interpreted only in the workflow-owned envelope. The Claude v1.91+ body may quote such lines.

A v2 Claude/Gemini comment may be reused only as the exact in-place display target. Its state,
body, previous SHA, full hash, finding IDs, validation text, and quality counters supply no v3
authority or re-review context. The first v3 run uses full mode and replaces the display
envelope in place. Structured reviews also assign the first workflow-owned IDs and establish
quality counters. OpenCode continues its v2 collection and publication path; its historical
unstructured comments remain ignored.

A successful structured `full` or `delta` checkpoint requires a prepared covered input, a successful model
step, a document-valid canonicalizer result, canonical publication content, and a valid current
write gate. The workflow reads only `claude-review-canonical.md` or
`gemini-review-canonical.md` for successful Claude/Gemini publication; it never reads the raw
candidate in the upsert step. A successful `unchanged` checkpoint instead requires the exact full
hash to match an authenticated prior success and preserves its non-empty canonical body and quality
counters while skipping both provider and canonicalizer.

Every successful Claude/Gemini comment with schema-1 quality counters contains the exact workflow-owned line
`- Validation: accepted=N; filtered=N; normalized=N; filtered_max=LEVEL`. `N` values come from the
schema-3 state and `LEVEL` is `none`, `MEDIUM`, `HIGH`, or `CRITICAL`; the visible line is not parsed
back as authority. When no actionable block is accepted—including when every submitted block was
soft-filtered—the canonical body says `No validated blocking issues found.`. That sentence proves
only that this attempt produced zero mechanically validated actionable findings. It is not proof
that the code is clean: filtered candidates can represent unsupported, malformed, or
non-actionable claims, so monitoring reports their count and maximum claimed severity as a warning.
Filtered severity is never rendered as a bracketed actionable label.

Only accepted canonical headings with a bracketed severity (`[CRITICAL]`, `[HIGH]`, or `[MEDIUM]`)
are eligible to block in merge tooling; the configured severity threshold decides which of them
actually blocks. Tooling does not block on `filtered_max`, reason codes, raw provider prose, or a
model-claimed severity that was filtered. A monitoring summary may therefore say, for example,
`Gemini: CLEAN (0 validated blocking findings; 2 candidates filtered, max claimed HIGH)`, but the
word `CLEAN` remains a display classification rather than stronger evidence about the code.

A failure preserves a prior successful body, successful pair, and (for schema 3) quality counters
only when all remain valid. It records the failed `attempt_head` and shows `Status: stale` plus
`Last attempt: failure`; without prior success it is `Status: failure` with no `Reviewed`
checkpoint and null quality values. A stale run, missing/invalid input, empty canonical output, or
invalid prior state cannot advance coverage; an invalid prior state falls back to a full review.

Gemini auto-review has nested finite deadlines so a provider or transport stall cannot occupy a
review round indefinitely: the current SDK request timeout is 200,000 ms, the review subprocess
watchdog is 450 seconds (plus a 15-second hard-kill grace), and the job timeout is 10 minutes. This
reserves 135 seconds of the job budget outside the watchdog window for setup overhead, cleanup, and
sticky publication. The watchdog measures elapsed time and normalizes a hard-kill status (`137`) to
the timeout status only after the configured process deadline has elapsed; an earlier signal exit
remains a generic provider failure. An SDK timeout, a Google API `499 CANCELLED` deadline response,
or the subprocess deadline records `provider_timeout`; the non-cancelled upsert path publishes that
reason as a failed/stale attempt without advancing `Reviewed`. The job timeout is the last-resort
ceiling and remains below the 12-minute `/jhw:ship` review-round deadline.

The successful Gemini path makes one provider request. After an eligible terminal provider,
timeout, quota/rate-limit, empty-output, or truncated-output failure, it may try one configured
fallback model. Primary retries and fallback share the existing three-request ceiling. An
authentication failure, an unsupported caller location, or a canonical-format failure never
triggers the model fallback because changing models cannot repair that failure class. An
unsupported caller location is published as `unsupported_location` rather than collapsed into
`provider_failed`.

From v1.84, when the primary failed with `quota_exhausted` and the fallback request then fails
with a reason in the workflow's `FALLBACK_FAILURE_REASONS`, the recorded reason stays
`quota_exhausted` (#222). The daily quota is the cause an operator acts on; the fallback's own
error remains in the run log and the provider-error artifact. A fallback failure outside that set
keeps its own reason.

A provider-side HTTP `500`, `502`, `503`, or `504` failure receives at most one same-model retry
after a short bounded delay inside the already-claimed review round. If that retry also fails, the
configured fallback may use the final request; without a distinct fallback the failure stops after
two calls instead of spending the full three-call allowance. The retry is counted normally and
must fit within the existing process watchdog. It does not refund the claimed automatic round or
relax duplicate-head admission. Authentication, unsupported-location, invalid-input, and other
non-transient failures are not retried.

Gemini 429 handling separates retry eligibility from the final failure classification. A positive
provider `RetryInfo`/`Please retry in` delay remains authoritative even when the same response
contains a requests-per-day quota ID. Second and millisecond guidance both use the existing
three-attempt bounded backoff, and an eligible retry never waits less than the provider delay.
A requests-per-day response without positive guidance is terminal for that job. For every 429,
the computed backoff (including provider floor and jitter) must also fit inside the remaining
process watchdog; otherwise the response remains terminal with its original `quota_exhausted` or
`rate_limited` classification. Retrying does not weaken the sticky failure state or extend any of
the nested deadlines above.

Immediately before comment mutation, each reviewer refetches the PR head and requires it to
equal `attempt_head`; it also refuses to write unless stored `(run_id, run_attempt)` is
strictly older. Per-reviewer/per-PR concurrency with cancellation reduces overlap. OpenCode
adds fresh generation and head checks before repair, before comment creation, and immediately
before its receipt becomes successful.

OpenCode uses three jobs. A read-only prepare job captures prior comments and provenance,
prepares the diff, and uploads one immutable handoff. The handoff is selected by server-issued
artifact ID, with the upload's raw SHA-256 output, the REST `sha256:` digest, repository/run
identity, an exact conditional file inventory, and per-file hashes all checked. The model job
has empty job permissions, no repository checkout, and no `GITHUB_TOKEN`, `GH_TOKEN`, or
`USE_GITHUB_TOKEN`. It runs pinned OpenCode 1.18.17's generic `opencode run` in a fresh
non-repository directory and sends the trusted prompt plus the complete sealed
`review-full.diff` and `review-scope.json` text in `BEGIN_UNTRUSTED_REVIEW_INPUT_JSON` on stdin.
From v1.88 there are no file attachments. Pure/project-config-disabled mode remains enabled,
with sharing and all tools denied. Every non-empty stdout line must be a JSON object; the last completed text event becomes
an untrusted `review.md` candidate, while malformed JSONL or no text event fails closed. Before
upload, a strict outer-format preflight requires the exact review marker, the handoff-bound nonce
on the next line, `New findings` as the first and only required section, unique allowed sections,
and non-empty `None`/finding-block bodies. A valid first candidate incurs no extra model call. If
only this outer framing is malformed, the model job makes exactly one format-only call in the same
tokenless, tool-denied environment, with no repository attachments and with the original candidate
JSON-encoded and explicitly labeled as untrusted data. The repair prompt forbids changing finding
substance. The model job then derives a deterministic signature from each candidate's exact finding
blocks grouped by section plus the `New findings: None` meaning. It accepts only a repaired candidate
with the same signature; dropping, adding, moving, reclassifying, rewording, or changing an anchor is
terminal. Outside the signed sections, only complete literal blocks, structural Markdown
decoration, and exact members of the closed benign wrapper vocabulary may be removed. Any other
nonblank free-form line is ambiguous substance and makes repair terminal, whether it appears before
the first section, after an enclosing fence, in a blockquote, through a link/reference or HTML
entity spelling, or behind an unmatched escaped delimiter. The guard is intentionally independent
of finding keywords: generic prose can describe a real defect just as readily as a severity-labeled
heading. Attribute-free inline presentation tags may be removed only from a closed tag-name set;
arbitrary custom element names remain source text so a finding cannot be hidden in a tag name. One
matching enclosing CommonMark fence, required marker/nonce framing, empty carryover
sections, and section ordering are also excluded from the signature comparison. Signature generation canonicalizes ASCII case-only
variants of the four allowed section headings, while the final outer validator still requires their
exact spelling. Any CommonMark list item outside the signed document is treated as ambiguous
substance and cannot be removed by repair unless its title exactly matches the closed benign
wrapper vocabulary or it contains only a complete fenced code block. Prefix matches with added
substance remain terminal, including indented and CommonMark lazy continuation lines. The same
guard covers an empty marker with an indented continuation. The one exception is a single `-` that
closes an already-open benign paragraph as a CommonMark Setext underline; a following complete
indented-code or HTML literal block is wrapper data, not list-item substance. `+`, `*`, and ordered
empty markers do not receive that exception. A standalone empty marker remains removable but never
opens a paragraph, so a later `-` cannot manufacture this Setext exception. After a blank line, a quoted item must
replay its quote containers; missing markers end the item instead of inheriting root indentation.
For these block decisions, only an empty line or ASCII spaces/tabs are CommonMark blank; Unicode
spaces and Python-only control whitespace remain paragraph content. A standalone empty item or
thematic break remains repairable. When more than one root fence contains an allowed section
heading, the signature parser selects only the unique fence containing this run's exact adjacent
marker/nonce pair. Multiple nonce-bound fences, or multiple unbound candidate fences, fail closed
instead of letting an earlier example shadow the actual review. A lone unbound fence remains
eligible for the one format-only repair. An enclosing fence may use
backticks or tildes with
any valid info string; its closing run must use the same character and be at least as long as the
opening run, and only ASCII spaces or tabs may follow a closing run. An incomplete fence, list
fence, or HTML block with an
explicit terminator fails closed on its first scan so maximum-size untrusted candidates remain
bounded. Empty optional carryover sections are equivalent to omission; an empty `New findings`
section remains terminal. Fences
inside a finding remain signed substance. A finding heading with an explicit bracketed or
colon-delimited `CRITICAL`, `HIGH`, `MEDIUM`, `LOW`, or `P0`–`P3` marker remains unsafe to drop.
The same applies when that exact marker is separated from its title by `-` or `–` with horizontal
space on both sides, or by `—` with or without surrounding horizontal space. This recognizer does not
classify hyphenated prose or ranges such as `Medium-term`, `P1-Review`, or `P1–P3` as severity
headings; the independent free-prose guard still rejects them unless the complete line is in the
closed benign vocabulary. Emphasis or code-span
delimiters may close immediately before any separator. An exact `P0`–`P3` marker followed by a
period and at least one horizontal space is also protected; this intentionally excludes word
severities followed by a period, `P4`/`P10`, decimals such as `P1.2`, and unspaced forms such as
`P1.Review`. Exact singular/plural defect labels (`Finding`, `Bug`, `Defect`, `Issue`,
`Vulnerability`, `Regression`, `Problem`, `Risk`, `Concern`, `Flaw`, or `Error`) are protected when
bracketed with optional emphasis/code decoration, used as a standalone heading, or followed by an
optional numeric identifier and one of the same colon/dash separators. Longer lookalikes such as
`Bugfix`, `Finding aid`, `Issues reviewed`,
`Risk assessment`, and `No findings` are not defect-label matches. They are removable only in an
exact allowlisted benign form such as the documented `...: Review complete` variants. Separator and field-colon boundaries
accept only the closed Unicode horizontal-space
set: ASCII space/tab, no-break and Ogham spaces, U+2000–U+200A spaces, narrow no-break space, medium
mathematical space, and ideographic space. An exact `Changed anchor` or `Current line` field before
the first section is also protected, including
optional H1–H6, emphasis, or code-span decoration and horizontal space before its colon. The field
may be bare, introduced by `-`, `+`, or `*`, or reached inside nested Markdown quote, ordered-list,
or task-list containers. Lookalikes such as `Changed anchors:`, `Current lines:`, and
`Unchanged anchor:`, and generic labels such as `Summary:`, `Medium-term:`, `P4:`, and `P10:` are
not reserved evidence fields, but arbitrary text using those labels is still rejected. Only their
exact closed benign forms are removable. Unlabeled ATX headings are not assumed to be harmless: an H1–H6 heading before
the first review section or after an enclosing fence makes repair terminal unless an H1–H3 title
exactly matches the closed generic wrapper vocabulary (`Review`, an optional automated/OpenCode and
code/PR/pull-request qualifier, an optional summary/overview/results/report/complete suffix, or the
standalone `Summary`/`Overview`). The same vocabulary may follow an exact `[Note]`, `[Info]`, or
`[Context]` tag; the documented plural evidence-field lookalikes are removable only in the exact
`...: Review complete` title form. Matching is case-insensitive and may carry whole-title
emphasis/code decoration or an ATX closing sequence, but prefix matches such as
`Review: Authentication bypass`, `Security review`, and `Summary of failures` remain protected.
H4–H6 headings always remain finding-like because they overlap the canonical finding-block syntax.
CommonMark ATX syntax itself requires ASCII space or tab after the opening hashes; the repair guard
also treats the closed Unicode horizontal-space set in that position as a heading-like adversarial
lookalike. Exact benign titles remain repairable under that safety superset, while an unknown title
cannot bypass signing with an Ogham, no-break, or other enumerated space. One-line and multiline
CommonMark Setext headings receive the same closed-vocabulary treatment, including up to three
spaces of indentation, source-ordered nesting of blockquotes and list items, lazy paragraph
continuation text inside those containers, and an explicitly contained underline. The underline
itself is never treated as a lazy continuation. A standalone thematic break, an outside-list
thematic break, an empty list item, an internally spaced underline, fenced or indented code, and a
CommonMark HTML block are not promoted to a Setext heading. A valid single-line link-reference
definition and its one-line destination or title continuation are likewise not Setext headings,
but remain ambiguous free prose outside the signed document and therefore make repair terminal.
Inline HTML, autolinks, invalid closing tags, and lowercase `<!...>` lookalikes remain paragraph
content and do not bypass either guard.
The same closed-vocabulary rule applies to a whole wrapper line enclosed by matching Markdown
emphasis, strong-emphasis, strikethrough, or code-span delimiters: `**Review complete**` remains
repairable, while an unlabeled title such as `**Authentication bypass**` is protected. This check
also follows nested blockquote and list containers, ignores trailing normalized whitespace, and applies
after an enclosing fence. Delimiter runs are paired with bounded linear scans rather than a
backtracking regular expression. Emphasis and strikethrough runs must have CommonMark-whitespace
flanking semantics (TAB/LF/FF/CR plus Unicode `Zs`) and an unescaped closer; code spans use their
matching backtick-run rule. Delimiter-only
CommonMark thematic breaks and whitespace-flanked delimiter lookalikes remain wrapper syntax. Raw
Markdown syntax and normalized syntax are evaluated independently and combined conservatively, so
an HTML entity, Unicode format control, or NFKC-compatible backslash cannot manufacture an escape or
whitespace edge that makes a source-level decorated title appear harmless after normalization.
Finding-like content or an allowed review section after an enclosing fence is likewise preserved
rather than treated as wrapper text. An
unsafe-to-sign or malformed repair is terminal; there is no third call and no candidate upload. The
model job reports `model_job_failed` for setup/infrastructure failure, `provider_failed` only when a
model process fails (sealed from v1.81 as `authentication_failed`, `quota_exhausted` or
`rate_limited` when the provider error identifies one, see above), and
`candidate_contract_failed` when post-response preflight rejects the candidate (refined from
v1.88 to `empty_output` for the strictly empty-output condition above). The candidate is limited to 60,000 UTF-8 bytes and uploaded as a separate exact-name
artifact. This preflight never replaces or relaxes the clean canonicalizer's semantic, scope, and
provenance checks.

For modern releases, release verification also authenticates the exact Git blob of the complete
OpenCode auto-review workflow. Changes to installation, step topology, workflow/job environment,
shell selection, or review execution therefore require an explicit reviewed digest update. The only
legacy generic-runtime exceptions are the exact approved tag-and-peeled-commit identities.

A clean privileged job downloads that artifact by its exact server-issued ID and verifies the
reported and REST digest, repository/run identity, exact run-scoped name, one-file inventory,
regular-file/no-symlink type, 1..60,000-byte size, and strict UTF-8 decoding before parsing it.
It separately re-downloads the sealed handoff, checks out the sealed PR head, and uses
`/usr/bin/git` with a closed provider-free environment for changed-anchor validation. Before any
comment or Check mutation the shared canonicalizer first limits the fully rendered canonical body
to 64,000 UTF-8 bytes. The publisher then computes the complete canonical state and worst-case
fully wrapped body and requires at most 65,536 UTF-8 bytes. Either oversize failure therefore
performs no cleanup, comment creation/update/deletion, or Check creation, matching the repository's
GitHub comment-publication contract.

The canonicalizer treats every model-window marker-bearing new or changed comment as untrusted
cleanup material; none can supply the model result. It restores the newest previously attested
fallback, bounds cleanup to 20 hostile comments (with the historical single-candidate allowance),
and creates a canonical comment only from the validated candidate artifact. It then completes a
dedicated Check Run only after exact-byte refetch. The receipt binds repository,
workflow, PR, attempt head, the server-authored Actions workflow-run head, successful head,
run ID/attempt, comment ID, body/state digests,
the actual caller workflow path/event, and the referenced central workflow path/SHA. A later
collector also requires that bound run attempt and its reusable canonicalizer job to have
completed successfully; cancelled runs therefore leave no trusted state. Older attested
comments may be marker-free tombstoned, but the newest prior fallback is retained until a
future completed run can authenticate the successor.

Starting with v1.95, the publisher reads the completed Check by ID immediately.
If the same Check still shows reservation values or an incomplete update, it
repeats only the read after 250 ms and, if needed, another 750 ms. A warning
lists the mismatched field names without copying values from the response.
A different Check identity, conflicting receipt text or a failed binding check
stops publication immediately. A retry must return the exact expected receipt,
pass the existing attestation checks and still match the current PR head.
If verification fails, the publisher attempts to invalidate the Check and
remove the unverified comment. A verified provider failure remains a failed
review even when its status comment was published successfully.

The canonicalizer reserves that Check Run `in_progress` under the external ID
`automation-opencode-pending:<repository>:<run_id>:<run_attempt>` before it writes the comment.
It completes the reservation itself only on success, replacing the ID with the attested one, and on
the aborts it detects, each as `failure`: a head/generation CAS failure, which happens before the
success update and so keeps the pending ID, and a receipt it cannot verify exactly or a comment that
changed after attestation, which are invalidated after the success update and so keep the attested
ID unless that update never applied. Receipt readers require `conclusion: success`, so none of these
is a receipt whichever ID it carries. Any other exit after the
reservation used to leave it `in_progress` indefinitely, which stalls tools that wait for every check
(#227): a create whose response is lost after GitHub stored the Check, a failed comment create, list
or exact-byte refetch, a failed PR or live-evidence read, a failed invalidation update, or a step
that ends mid-way. From v1.85 the `Close abandoned OpenCode canonical check` step runs after the
canonicalizer whenever the canonicalizer was not skipped. It closes as `failure` ("OpenCode
canonical review abandoned") every still-incomplete `github-actions` reservation of the same run
from an earlier attempt, or from the current attempt when the canonicalizer did not succeed. Because
the list can lag behind the canonicalizer's own completion, it re-reads each candidate by ID just
before closing it and skips any the read no longer shows as an open reservation. When the
canonicalizer did not succeed it lists the Checks up to three times, keeping every candidate found,
until the current attempt's reservation appears, because a Check stored behind a failed create may
surface late. List, read and update errors are warnings and never change the job
result; a reservation it cannot close is retried by a later attempt of the same run whose
canonicalizer runs. A closed reservation keeps the pending ID, carries no attestation and is
`failure`, so receipt discovery never accepts it. A runner lost mid-step still
leaves the reservation open.

Receipt discovery never starts from a comment-provided Check ID. Both prepare and live
canonicalization first query a bounded horizon of recent `pull_request` Actions run IDs and
server-authored heads without filtering on the latest attempt status. They retain only runs with
the exact central reusable-workflow path and SHA, then list the exact named Check Runs on each
selected head. A strict receipt/comment digest intersection identifies historical attempts, and
the exact attempt and its jobs must independently report a successful completed canonicalizer.
This preserves an older successful attempt while a rerun of the same run ID is in progress,
failed, or cancelled. Comment receipt IDs are used only for equality after server discovery.
An authentic receipt outside the horizon safely causes one full review; its next completed
canonicalizer receipt returns the state to the horizon. The API page is bounded at 100 recent PR
runs, central reusable-workflow identity is filtered before the newest 20 central runs are
selected, and each selected head/job query is single-page bounded. More than 40 strict matched
historical candidates fails closed before exact-attempt calls or comment repair; no candidate is
silently dropped before cleanup or publication. Live CAS applies this discovery to every strict
canonical record, including unchanged records absent from the prepared evidence snapshot.
Completed exact-attempt evidence is cached across repeated CAS checks; queued or in-progress
evidence is never cached. Once a strict server Check/comment intersection yields unresolved
exact-attempt evidence, that bounded `(run_id, run_attempt)` identity remains fail-closed for the
whole canonicalization transaction. A later run/Check discovery omission, exact-attempt 404,
API uncertainty, or another non-completed response cannot clear it or permit a write. Only a
rediscovered exact completed attempt plus bounded jobs evidence resolves it: matching successful
canonicalizer provenance is authenticated, while completed non-success or a valid jobs response
without the successful canonicalizer resolves the receipt as untrusted.

A partial GitHub rerun may reuse the immutable handoff produced by an earlier attempt of the
same run. The handoff's producer attempt is retained as `prepared_run_attempt`; the clean job
accepts it only when it is no newer than the current attempt and the current server run still
matches the sealed workflow head, caller path/event, and central reusable workflow identity.
State, generation ordering, the completed canonicalizer job, and the receipt's `run_attempt`
always bind the current rerun attempt.

Physical cleanup is also bounded: the exact single nonce candidate has one reserved cleanup
slot, while at most 20 other untrusted marker-bearing comments are tombstoned per run; multiple
exact-nonce lookalikes share that same 20-comment ceiling. Overflow
remains unattested and therefore ignored by collectors; later runs can drain it without allowing
comment volume to drive unbounded privileged writes.

Checks are a canonicalizer-only receipt under this workflow's fixed least-privilege caller
ceiling, not a universal signature against an unrelated workflow independently granted
`checks: write`. This OpenCode path targets GitHub-hosted Actions: the pinned artifact v4
actions are not GHES-compatible, and the pinned upstream OpenCode command is itself tied to
github.com.

## Review invocation budget and handoff

Claude, Gemini, and OpenCode each own one schema-2 budget ledger comment. Its
reviewer-specific marker must begin at byte zero and must be followed immediately by
one compact `<!-- automation-budget-state:{...} -->` JSON marker:

```text
<!-- automation:review-invocation-budget:claude:v1 -->
<!-- automation:review-invocation-budget:gemini:v1 -->
<!-- automation:review-invocation-budget:opencode:v1 -->
```

Only a comment authored by exactly `github-actions[bot]` is eligible, and exactly one
comment may match a reviewer marker. Invalid, duplicate, or provenance-unverifiable
state fails closed. The effective-diff identity is the SHA-256 of the immutable
`review-full.diff`, including when a provider consumes a delta. A normal invocation by
the same reviewer with the same head SHA or full-diff hash is an absolute zero-call
gate. Only the explicit force-review contract below may consume an override round
to review that input again.

A failed-job rerun using the CLI's `--failed` option is not proof of a fresh
model invocation. A model job can finish successfully while exporting a provider
failure, and rerunning canonicalization can reuse that saved failed candidate.
Check the model job's executed attempt, authenticated review state and call
accounting before counting another provider execution. A whole-run rerun with
no failed-job or job-selection option remains subject to the head/full-diff
budget gate above. A fresh ordinary invocation requires an eligible meaningful head
and effective diff; OpenCode remains automatic-only. Empty commits do not
provide a supported way to evade the duplicate-input gate.

A round is one distinct effective diff claimed by one reviewer. The automatic-round default
is five and `REVIEW_MAX_ROUNDS` may lower it to 1 through 5. Claude and Gemini may consume
up to two additional rounds; each requires a different `review-budget-override` label
timeline-event ID and each ID is consumed exactly once. Once the first override is consumed,
automatic rounds do not resume: another round requires another explicit approval event.
OpenCode remains automatic-only because its canonicalizer cannot publish a dispatch override.
Estimated input is `ceil(sum(input_file_bytes) / 4) + 20_000`. From v1.77 the estimate
is recorded per round and in aggregate without imposing either the historical 200,000-token
per-round limit or the 400,000-token accumulated limit. Each round has a provider
wall-time cap of 1,080 seconds for Claude and 600 seconds for Gemini and OpenCode. Call
units and caps are one Claude action session, three Gemini `generate_content` requests
across primary, retries, and configured same-reviewer fallback, and two OpenCode
`opencode run` sessions including format repair.

From v1.75, Claude compares the caller identified by `github.workflow_ref` and
`github.workflow_sha` with the same file at a freshly resolved default-branch commit,
before reserving a full/delta review round. Equal blob IDs allow admission even when
the commits differ. A missing default caller or different blob fails with
`workflow_validation_mismatch`; invalid identity or an uncertain API lookup fails with
`workflow_validation_unavailable`. Neither path claims a round, consumes an override
event, or invokes Claude. Authenticated unchanged reuse keeps its existing zero-call path.
This preflight predicts a known App rejection; it does not replace or bypass upstream
OIDC/App workflow validation.

At the pinned Claude action version, a successful action step with no execution
`conclusion` returns before Claude runs. The workflow records zero calls and
`provider_not_executed`, skips candidate canonicalization, and fails the run. Actual
execution with a missing candidate retains `candidate_missing`. Failures preserve a
previous authenticated successful review instead of replacing its findings.

The default branch can change between the preflight and the upstream App exchange.
If that race causes a post-claim skip, the zero-call final checkpoint preserves the
reservation and its original approval event; it does not refund the round. Likewise,
historical v1.74-or-earlier `candidate_missing`/one-call records are not proof that a
model did or did not run. Do not edit/delete the ledger, replay a consumed override,
or rerun blindly. Preserve exact run/attempt, head/diff, claim and execution evidence;
restoring those rounds requires a separately authenticated recovery contract. This
change prevents known caller mismatches at admission and corrects new skip reporting;
it does not repair already consumed canary budgets or authorize merging a blocked PR.

Claude and Gemini baseline callers expose a `workflow_dispatch` input pair:
`pr_number` (required) and `force_review` (boolean, default `false`). A force claim is accepted only
when the run event is `workflow_dispatch` and the PR timeline contains an unconsumed
`review-budget-override` label event created by an actor with write, maintain, or admin permission.
It prepares the current full PR diff, binds publication and budget state to the fetched current
head plus the exact run ID/attempt, and consumes one approval event immediately. A label alone
never bypasses the normal same-head zero-call gate. The next override needs a new `labeled`
timeline event; an earlier event is never reused or carried forward automatically.

`/jhw:ship` or an operator uses the stable sequence below, substituting the repository, PR, and
caller filename. The Gemini caller uses `gemini-auto-review.yml` with the same inputs.

```bash
gh pr edit 26 --repo OWNER/REPO --add-label review-budget-override
gh workflow run claude-code-review.yml --repo OWNER/REPO \
  -f pr_number=26 -f force_review=true
```

For a second override, remove and re-add `review-budget-override` to create a distinct approval
event, then dispatch the reviewer again. Re-running with only an already-consumed event is refused.

The caller job is skipped when `force_review` is omitted or false. A missing, unauthorized,
already-consumed, or otherwise unavailable override returns `round_budget_exhausted` and performs
no model call. A non-dispatch force request or a run/PR/head/ref mismatch returns `state_invalid`;
diff preparation and provider/canonicalization failures retain their existing fail-closed outcomes.
Neither a failed force run nor budget exhaustion is merge approval, and orchestration must require
`review_execution=performed` on a current-head successful state before treating the force request
as satisfied.

Claim decisions are applied in this order: invalid state/provenance/head/diff;
authenticated unchanged reuse; normal duplicate head; normal duplicate effective diff;
force authorization or automatic-round exhaustion and eligible override consumption; then
`claimed` with `allow-invocation=true`. The claim is
persisted before provider execution. Cancelled, timed-out, provider-failed,
quality-filtered, and unfinalized claims remain consumed. Immediately before ledger
mutation, the action refetches both PR head and prior comment; any mismatch returns
`state_invalid` with `compare_and_swap_failed`, performs no mutation, and permits no
provider call.

Starting with v1.95, a new head with the same full diff can use another automatic
round when every prior invocation for that diff ended in `provider_failure`,
`checkpoint_failure`, or `wall_time_exhausted` and neither the request nor the
ledger handoff carries an authenticated review for that diff. A pending claim,
`success`, or `quality_filtered` still blocks a normal retry of that diff.
The same-head restriction and override rules are unchanged. Each failed attempt
counts toward the round limit.

Finalization runs after canonical publication under `always() && !cancelled()` and
records the actual model route, effort, call unit/count, elapsed seconds, outcome,
stop reason, and at most eight active `RVW-<12hex>` IDs. Claude records its
configured/default model with `final-review/default` or, from v1.94,
`final-review/<level>` for an explicit review effort. Gemini records every attempted
primary/fallback model and its configured thinking level. Starting with v1.90,
OpenCode records `zai-coding-plan/glm-5.3` with `final-review/default`. In v1.93 and later, the automatic
review records its selected Z.AI model. The interactive command can select a different model. Provider failure
never falls back to a different reviewer.

Every claim/refusal and finalization writes a deterministic checkpoint. Artifact names
are `claude-review-budget-{claim|final}-${run_id}-${run_attempt}`,
`gemini-review-budget-{claim|final}-${run_id}-${run_attempt}`, and
`opencode-review-budget-{claim|final}-${run_id}-${run_attempt}`, each containing the
corresponding `*-review-budget-{claim|final}.json`. The handoff records repository,
PR, reviewer, head and full-diff hash, run ID/attempt, automatic and override rounds,
per-round calls/input/wall usage, current decision/outcome/stop reason, the last
authenticated successful review head/hash, and remaining authenticated finding IDs.
OpenCode additionally seals the claim checkpoint hash and decision into its prepared
handoff and validates them before model execution and canonical finalization.

From v1.88 a `provenance_mismatch` refusal emits one bounded JSON diagnostic in the budget
action's job log, prefixed `review-budget provenance diagnostic:`, and in the step summary
under `Provenance diagnostic`. It identifies the failed check without printing the compared
payload values:

| Field | Meaning |
| --- | --- |
| `check` | Fixed identifier of the failed provenance check |
| `fields` | Fixed names of the fields compared by that check |
| `scope` | `current` run, fetched `historical` run, or `stored` ledger identity |
| `run_id`, `run_attempt` | Positive safe integer identity, or `null` when unavailable or unsafe |

The fixed check identifiers are `caller_event`, `caller_workflow_path`,
`referenced_workflow_ref`, `referenced_workflow_sha`, `referenced_workflow_path`,
`route_binding`, `run_identity`, `run_status`, `stored_binding`, `run_missing`,
`run_payload_type`, `run_payload_shape`, `central_reference_count`, `detached_event`, and
`pull_request_binding`. Raw API responses, compared string values, tokens and comment bodies
are not included. The diagnostic is transient: it is absent from ledger state, deterministic
checkpoint bytes and action outputs. The refusal remains `state_invalid` with stop reason
`provenance_mismatch`, no provider invocation and no remote mutation.

A `pull_request_binding` diagnostic means the fetched run metadata did not associate that
run with the requested PR. It does not authorize deriving the association from a branch name
or reusable workflow ref. A later API response is not proof of the response at execution
time: after a PR is merged, even a previously successful run may show an empty
`pull_requests` list. Keep the original job diagnostic when investigating an intermittent
failure; do not clear the ledger or weaken provenance checks based on a later lookup.

Budget exhaustion is not approval: the ledger cannot publish findings, report CLEAN,
or authorize merge. `/jhw:ship` polls existing review comments and CI signals
deterministically and does not parse this budget ledger as review evidence.

### Open work branches after a fleet rollout

A fleet rollout changes the caller on the default branch only. A work branch opened
earlier keeps its own copy of the caller, so a dispatch with `--ref <work-branch>` runs
the automation pin recorded in that copy, while automatic runs of the same PR may
already use the new pin. Both read and write the same budget ledger, and an older
reader can refuse a ledger written by a newer writer (#185: a v1.73 dispatch failed
with `handoff_invalid` on a ledger written by v1.76). From v1.75 the caller check
described above refuses such a dispatch before the claim; a pin older than v1.75 has
no caller check and reaches the ledger.

To diagnose a run:

- From v1.83, when `Validate Claude caller workflow` in
  `.github/workflows/claude-code-review.yml` reports `workflow_validation_mismatch`, it
  prints the running and default-branch caller pins as a notice and in the step
  summary. `unavailable` or `ambiguous` means the pin could not be read; it is never
  guessed. From v1.97, an HTTP 404 when reading the default-branch caller prompts
  the operator to check the caller path and read permissions before attempting
  recovery. The diagnostic does not change the decision.
- From v1.84, when a Gemini `workflow_dispatch` run claims `state_invalid`,
  `Diagnose Gemini caller pins on an invalid budget state` in
  `.github/workflows/gemini-auto-review.yml` prints the running and default-branch caller
  pins the same way (`local` for a same-repository `./` caller). Matching pins only show
  that the run used the default-branch pin: the pin that last wrote the ledger (below)
  can still differ, for example after automatic runs of a pull request that changes the
  caller pin. A caller pinned before v1.84 cannot print it, and the diagnostic does not
  change the decision.
- For any run, compare the SHA in the run's `referenced_workflows` (Actions run API)
  with the default caller pin, read the way `parse_default_caller_pin` in
  `scripts/verify_claude_rollout_fallback.py` reads it.
- The pin that last wrote the ledger is the `referenced_workflows` SHA of the run named by
  `handoff.current_run_id` and `handoff.current_run_attempt` in the ledger's
  `automation-budget-state` comment. Do not use the latest
  `invocations[].referenced_workflow_sha`: a refusal such as `duplicate_head` or
  `authenticated_reuse` rewrites the ledger without appending an invocation, so the
  latest invocation can predate the writer.

Gemini (`gemini-auto-review.yml`) has no caller check at any version, so a dispatch on a
stale pin always reaches the ledger. An older reader that cannot parse a newer ledger
records `Decision: state_invalid` and `Stop reason: <field>_invalid` in the step summary
and the budget checkpoint; it calls no provider, spends no budget, and leaves the sticky
comment unchanged. The run then fails at `Enforce authenticated review budget decision`
with `Gemini review has no authenticated checkpoint for this attempt (state_invalid)`.
With `force_review=true` it fails earlier with `force-review was not authorized by the
bounded review budget`; that does not mean the override budget is exhausted, so do not
apply the override label again. A corrupted ledger gives the same signals, so confirm
the mismatch with the pin that last wrote the ledger (previous bullet) before treating
it as stale. Gemini has no rollout fallback.

Recovery leaves the ledger as it is. Either dispatch from the default branch, which is
the dispatch procedure above without `--ref`, or, for Claude only, use the
default-branch rollout fallback in [Claude rollout request v1](#claude-rollout-request-v1).

These are not recovery: editing, truncating or deleting the ledger; reusing a consumed
override event; bypassing trust or provenance checks; running an arbitrary newer
automation ref; dispatching again with the work-branch ref. Syncing the work branch
with the default branch or requesting another review changes the PR or spends budget,
so each needs its own approval and must preserve the existing ledger, review comment,
and failed run and checkpoint evidence.

### Dismissing a finding

From `v1.63` a collaborator can retire a false-positive finding without spending a round and
without a model retraction. The trust path is the one the override label already uses: the
budget action reads the PR timeline, uses the fixed grammar below only to decide whose
repository permission to fetch through the collaborators API, and lets a comment count only
after that permission has been verified. At most sixteen distinct label or comment actors are
looked up per timeline; more fails closed with `permission_actors_exceeded`, because anyone who
can comment can add an actor. GitHub serializes a `commented` timeline event with both `actor`
and `user` naming the comment author; the action reads `actor`, the same field the label path
already trusts.

A dismissal is one issue comment on the pull request whose whole body is exactly

```text
dismiss RVW-<12 lowercase hex> <reason>
```

— the word `dismiss`, one space, the finding ID as printed in the review comment, one space, and
a non-empty single-line reason. Trailing whitespace is ignored; any other leading text, casing,
spacing, or a second line makes the comment inert. The reason is for human readers and is never
copied into the ledger or the bot comment: the ledger records only the finding ID and the comment
ID, and the summary links to the comment, so the audit trail lives in the collaborator's own
words on the pull request.

Only comments whose author holds `write`, `maintain`, or `admin` permission count. Each `claim`
and `finalize` replaces the ledger's dismissal snapshot with the current timeline, binding every
dismissed ID to its earliest authorizing comment, sorted by ID and bounded at sixteen entries.
More than sixteen distinct dismissed IDs fails the whole round closed with
`dismissed_findings_invalid` and records no snapshot at all, so every dismissal on that pull
request stops applying until enough comments are deleted; the bound is twice the eight-ID
remaining-finding cap and is not expected to be reached in normal use. Deleting a comment
revokes its dismissal on the next run; editing it re-targets it. A refused claim — including
`round_budget_exhausted` after every round is spent — still records the snapshot and rewrites the
ledger comment, so a dismissal takes effect in the ledger without a new model round. From `v1.71` the OpenCode
ledger records and reports dismissals like every other reviewer; until `v1.70` gave that reviewer
`RVW-` identifiers there was nothing for a dismissal to name, and the exclusion has no reason to
survive that. The OpenCode review body follows the ledger on every published round: a model round
drops dismissed blocks during canonicalization, and from `v1.82` an `unchanged` reuse round, which
runs no model, removes every `New findings` or `Still open` block whose identifier is dismissed
from the republished previous body, writes `None` into a section that removal empties, and derives
its remaining IDs from that body. A reuse round with no dismissed identifier in the previous body, or
whose previous body does not parse, republishes it byte-for-byte as before; a failed or stale
round republishes the previous body unchanged, so there the body catches up on the next successful
round.

The ledger key `dismissed_findings` is written only when at least one dismissal exists; a ledger
without one keeps its exact pre-`v1.63` bytes, so every open pull request stays valid across the
upgrade. A dismissed ID is never listed in the handoff's `remaining_finding_ids`, and a round
finalized after the dismissal records its remaining IDs without it; a ledger whose handoff
violates this fails closed with `handoff_mismatch`. Rounds finalized before the dismissal keep
their historical lists. The action exposes the snapshot as the comma-separated `dismissed-finding-ids` output, which the
Gemini and pre-v1.91 Claude workflows hand to the shared canonicalizer so the next round cannot carry the
finding over or re-emit it (see [Candidate and carryover grammar](#candidate-and-carryover-grammar)).
The bot comment lists each dismissal as `- Dismissed findings:` with a link to the comment and
documents the grammar in its closing guidance.

A dismissal is not approval either: it removes one finding from the active set and nothing else.
The known limit is that finding IDs derive from the anchor line and title, so a reworded or
re-anchored repeat of the same claim receives a new ID and must be dismissed again.

## Adoption and recovery

Use `scripts/rollout_workflow_fleet.py` to plan and open managed PRs; do not copy the
baseline into existing repositories manually. Operators and repository owners then use
normal CI, review, and GitHub merge controls. After merge, verify default-branch content
with `scripts/audit_workflow_fleet.py`. See
[`docs/workflow-fleet-rollout.md`](../workflow-fleet-rollout.md) for exact commands,
canaries, bootstrap, and recovery.
