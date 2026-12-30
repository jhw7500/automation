# GitHub Actions Configuration

This directory contains GitHub Actions workflows for automated code review and quality assurance using Claude Code, Gemini, and OpenCode.

Repository change records use the model-independent
[`Change Evidence Contract v1`](../docs/change-evidence-contract-v1.md). The bundled
Issue form and pull request template share the same headings as the dependency-free
validator and reusable composite action.

## Workflows

### Claude Code Workflows

#### 1. `claude.yml` - Interactive Claude Code Assistant
Triggers when `@claude` is mentioned in:
- Issue comments
- Pull request review comments
- Issue descriptions
- Pull request reviews

**Required Secret:**
- `CLAUDE_CODE_OAUTH_TOKEN` - the token that `claude setup-token` prints

**Usage:**
```
@claude Please review this code
@claude Explain the changes in this PR
@claude Fix the bug described in this issue
```

#### 2. `claude-code-review.yml` - Managed PR Review
Reviews a pull request when a review is requested. It is off by default; see
[Requesting a managed review](#requesting-a-managed-review).

**Required Secret:**
- `CLAUDE_CODE_OAUTH_TOKEN`

**Features:**
- Code quality analysis
- Bug detection
- Performance considerations
- Security concerns
- Test coverage assessment

### Gemini Workflows

#### 1. `gemini-auto-review.yml` - Managed PR Review
Reviews a pull request when a review is requested, as Claude Code Review does. In this repository
the workflow itself is off (`enabled: false` in `workflow-config.yml`, with the reason beside it).

**Required Secret:**
- `GEMINI_API_KEY` - API key from Google AI Studio

**Features:**
- Overall code assessment
- Critical issue detection (security, bugs, breaking changes)
- Code quality suggestions
- Performance considerations
- Uses the Gemini model set by the `GEMINI_MODEL` repo/org variable (default: `gemini-3.7-flash`)
- Tries `GEMINI_FALLBACK_MODEL` once after a retryable provider failure (default: `gemini-3.6-flash`)
- Shares the existing three-request ceiling across primary retries and fallback
- Bounds each provider call at 200 seconds, with a 7.5-minute process watchdog and 10-minute job ceiling

#### 2. `gemini-dispatch.yml` - Gemini Request Dispatcher
Central dispatcher for routing Gemini-related requests (requires `@gemini-cli` mention).

#### 3. `gemini-invoke.yml` - Direct Gemini Invocation
Handles direct Gemini CLI invocations for code analysis.

#### 4. `gemini-review.yml` - Gemini PR Review
Provides Gemini-powered code reviews on pull requests (called by dispatch).

#### 5. `gemini-triage.yml` - Issue Triage
Automatically triages and categorizes issues using Gemini.

#### 6. `gemini-scheduled-triage.yml` - Repository Issue Triage
Triages the issues of the repository. Despite its name it has no schedule: the caller starts only
from `workflow_dispatch`.

**Required Secret:**
- `GEMINI_API_KEY` - API key from Google AI Studio

A repository that writes with a GitHub App also needs the variable `APP_ID` and the secret
`APP_PRIVATE_KEY`; see
[Authentication contracts](../examples/baseline-workflows/README.md#authentication-contracts).

### Requesting a managed review

The Claude, Gemini and OpenCode reviews of a pull request are off by default. Opening or updating
a pull request starts their workflows, but no model runs until one of these asks for it:

- the `review:request` label on the pull request. It reviews the current commit, and each commit
  pushed while the label stays;
- `workflows.<name>.auto: true` or `review.auto: true` in the repository's
  `.github/workflow-config.yml`. It reviews every pull request.

A draft is not reviewed until it is marked ready. `enabled: false` wins over the label, and
`review:skip` stops the reviews of one pull request. The exact order, the review budget and the
separate Codex review are in
[Review controls](../docs/workflows/contracts.md#review-controls-and-external-app-operation).

### Automatic Review Input

Claude, Gemini, and OpenCode automatic reviews use the shared
`$/.github/actions/prepare-review-diff` action. It prepares a PR-scoped full diff, a safe
incremental diff when available, and a scope manifest from the same immutable automation commit
as the reusable workflow. The authoritative full diff and manifest come only from the exact local
`merge-base..captured-head` object graph—never Pulls Files or a numbered server diff—so ABA views
and the 3,000-file API ceiling cannot narrow review scope. Missing authoritative input skips the
model and cannot advance the review checkpoint. Claude and Gemini consume the selected
full/incremental artifact. OpenCode consumes the sealed full diff through a tokenless generic run,
performs at most one tokenless format-only retry when its exact marker/nonce/section framing is
malformed, rejects any repair that changes the section-grouped finding bytes, returns an
exact-ID/digest untrusted artifact to the clean canonicalizer, and machine-validates canonical
one-line JSON changed anchors plus authenticated carryover identity.

See [`docs/workflows/contracts.md`](../docs/workflows/contracts.md#deterministic-automated-review-input)
for exact modes, state transitions, unusual-path handling, and fail-closed behavior.

## Setup Instructions

### 1. Claude Code Setup

1. On your own computer run `claude setup-token`. It needs a Claude subscription.
2. Copy the token that it prints
3. Add the token as a repository secret:
   - Go to repository **Settings** → **Secrets and variables** → **Actions**
   - Click **New repository secret**
   - Name: `CLAUDE_CODE_OAUTH_TOKEN`
   - Value: (paste your token)

### 2. Gemini Review Setup

For PR reviews with Gemini:

1. Get a Gemini API key:
   - Visit https://aistudio.google.com/app/apikey
   - Create a new API key or use existing one

2. Add the API key as a repository secret:
   - Go to repository **Settings** → **Secrets and variables** → **Actions**
   - Click **New repository secret**
   - Name: `GEMINI_API_KEY`
   - Value: (paste your API key)

The other Gemini workflows use the same secret. Vertex AI is not supported.

### 3. Verify Setup

After adding secrets, add the `review:request` label to a test PR, or mention `@claude` in an
issue. A new PR without the label is not reviewed.

## Workflow Permissions

Permissions are catalogued per caller; there is no universal permission set. The automatic
review caller ceilings are:

- Claude: `contents: read`, `pull-requests: write`, `issues: read`, `id-token: write`.
- Gemini: `contents: read`, `pull-requests: write`, `issues: write`.
- OpenCode: `actions: read`, `checks: write`, `contents: read`, `pull-requests: write`,
  `issues: write`; no OIDC. Its reusable workflow narrows permissions by job so only the clean
  canonicalizer can write comments or the durable Check receipt; the model job has empty
  permissions, no checkout, and no GitHub token.

Interactive and triage workflows have their own catalogued permissions. See
[`docs/workflows/contracts.md`](../docs/workflows/contracts.md#triggers-inputs-and-permissions)
for the authoritative caller contract.

## Disabling Workflows

To disable a workflow:
1. Go to **Actions** tab in your repository
2. Select the workflow you want to disable
3. Click the **⋯** menu
4. Select **Disable workflow**

Or set `workflows.<name>.enabled: false` in `.github/workflow-config.yml`. A private repository
where GitHub-hosted jobs do not start needs both; see
[Turning a workflow off](../docs/workflows/contracts.md#turning-a-workflow-off-without-using-a-runner).

## Customization

The fleet tools write the shared caller files of a consumer repository. Do not edit, rename or
delete them there: the fleet audit reports the difference as `drift`. Change the caller in
`examples/baseline-workflows/` or the shared workflow in `.github/workflows/` of this repository.
Consumers get either change only with a new release; [`AGENTS.md`](../AGENTS.md) lists what has to
change with it.

### Adjusting Claude Prompts

Edit the `prompt` parameter in this repository's `claude-code-review.yml`:

```yaml
prompt: |
  Please review this pull request focusing on:
  - Your custom criteria here
  - Additional focus areas
```

### Changing the Claude model and effort

Set Actions variables in the repository that runs the workflow. With v1.93 or
later, `CLAUDE_REVIEW_MODEL` selects the managed review model and
`CLAUDE_CHAT_MODEL` selects the interactive mention model. Without an override,
managed review reads `workflows.claude-code-review.model` in
`.github/workflow-config.yml`. Interactive mentions read `claude.model` and use
the Action default if it is empty.

With v1.94 or later, `CLAUDE_REVIEW_EFFORT` and `CLAUDE_CHAT_EFFORT` set each
route's effort independently. See the [consumer contract and Fable/Opus example](../docs/workflows/contracts.md#choosing-claude-effort-v194).

### Changing Gemini Model

The automatic review model is read from the `GEMINI_MODEL`
repository/organization Actions **variable** (not a secret). If unset, it
defaults to the stable `gemini-3.7-flash` model. A separate
`GEMINI_FALLBACK_MODEL` variable defaults to stable `gemini-3.6-flash` and is
tried once after an eligible provider, timeout, quota/rate-limit, empty-output,
or truncated-output failure. Authentication, unsupported-location, and
canonical-format failures do not trigger fallback because changing models
cannot repair them. Equal primary/fallback values never duplicate a call. No
workflow file edit is required. Primary retries and fallback share a maximum
of three provider requests, so enabling fallback does not multiply the
previous request ceiling.

### Filtering Claude Reviews by Author

The `claude-review` job in this repository's `claude-code-review.yml` already has an `if` that checks
the workflow switch and the review policy. Keep both checks and add the author condition with `&&`.
The event check keeps reviews that a person dispatches or requests in a comment, because those runs
carry no pull request author:

```yaml
if: |
  needs.check-enabled.outputs.enabled == 'true' &&
  needs.check-enabled.outputs.policy_run == 'true' &&
  (github.event_name != 'pull_request' ||
   github.event.pull_request.user.login == 'external-contributor' ||
   github.event.pull_request.author_association == 'FIRST_TIME_CONTRIBUTOR')
```

### Adjusting Gemini Configuration

Edit the respective `gemini-*.yml` files of this repository to modify:
- Trigger conditions
- API endpoints
- Analysis parameters
- Output formats

## Troubleshooting

### Claude workflows are skipped
- Verify `CLAUDE_CODE_OAUTH_TOKEN` is set correctly
- Check if the trigger condition matches (e.g., `@claude` mention)
- Review workflow run logs in the **Actions** tab

### Gemini workflows fail
- Verify `GEMINI_API_KEY` is valid and not expired
- Check API quota limits at https://aistudio.google.com
- A quota response with positive provider retry guidance (seconds or milliseconds) receives bounded backoff; a final `Reason: quota_exhausted` means all allowed attempts failed or guidance was absent
- Every 429 retry is skipped when its computed backoff cannot fit inside the remaining process watchdog, preserving `quota_exhausted` or `rate_limited` instead of timing out during sleep
- A sticky `Reason: provider_timeout` means the provider request exceeded its finite review deadline; inspect the linked run before rerunning
- A sticky `Reason: unsupported_location` is a caller-location policy failure; changing the Gemini model or retrying the same runner does not repair it
- A `Prior review provenance lookup is uncertain` or `Failed to fetch the prior review comment snapshot` Actions-log error means prior state could not be selected safely; model generation and sticky publication were skipped, so rerun after the API or token condition recovers
- After changing Gemini `repo_write_auth`, keep the repository's non-secret `APP_ID` variable so the canonical caller can pass `publisher_app_id`; this authenticates and reuses the former App-authored sticky without retaining `APP_PRIVATE_KEY` in token mode

### Review workflows report `candidate_oversize`
- Raw provider output is limited to 60,000 UTF-8 bytes, the escaped canonical body to 64,000 bytes, and the complete sticky comment to 65,536 bytes
- The canonicalizer writes no review body when post-render escaping crosses the 64,000-byte ceiling; reduce the number or size of findings instead of rerunning identical input

### Workflows don't trigger
- Check branch protection rules
- Verify workflow file syntax (YAML formatting)
- Ensure required permissions are granted

## Cost Considerations

- **Claude Code**: Usage is metered through your Anthropic account
- **Gemini**: Free tier available, check https://ai.google.dev/pricing for limits
- Review usage regularly to avoid unexpected costs

## Security Notes

- Never commit secrets directly to workflow files
- Use repository secrets for all sensitive data
- Regularly rotate API keys and tokens
- Review workflow logs for sensitive data exposure
- Limit workflow permissions to minimum required

## Support

- **Claude Code**: https://code.claude.com/docs
- **Gemini**: https://ai.google.dev/docs
- **GitHub Actions**: https://docs.github.com/actions

## Version History

- **2026-01-14**: Initial workflow setup with Claude and Gemini integration
