<img src="assets/icon-512.png" width="96" alt="">

# PR Review Gate

A GitHub Action that reviews pull requests with Claude and answers one question first: can this be merged?

**Status:** new. So far it has only reviewed its own pull requests.

## Use it

Choose how the action signs in to Claude:

- **Workload identity (recommended, no stored key):** in the Claude Console, [connect a workload](https://platform.claude.com/keys/workload-identity) of the type GitHub Actions, with the audience `https://api.anthropic.com`. Put the ids of the rule, the organization, the service account and the workspace into the workflow. They are not secrets. The rule must allow pull request events, not only pushes. Match the claims `repository` and `repository_owner_id`, as the wizard does. Billed as API usage.
- **API key**, used only without a federation rule: the secret `ANTHROPIC_API_KEY`.
- **Claude subscription**, likewise: the secret `CLAUDE_CODE_OAUTH_TOKEN`, from `claude setup-token`.

Then copy [`.github/workflows/review.yml`](.github/workflows/review.yml), which signs in with a subscription. For another way, replace `claude_code_oauth_token` with `anthropic_api_key`, or with the four `anthropic_..._id` inputs and the permission `id-token: write`. Adapt or delete `agents`. The workflow names the commit of a release, as in `Anselmoo/pr-review-gate@<commit>  # v1.0.0`: nobody can change it later, and Dependabot can propose the next one. `@v1` is shorter and moves with each release. A federation rule wins over a stored key.

Rules for the reviewer go into `REVIEW.md` at the top of the repository. They are read from the target branch, so a pull request cannot change its own rules.

| Input | Default | Meaning |
|---|---|---|
| `model` | `claude-sonnet-5-6` | Searches for findings |
| `verify_model` | `claude-opus-5-6` | Tries to refute red and orange findings, checks disputes |
| `second_opinion` | `label` | A second, independent search: `never`, `label` (`second-opinion`) or `always` |
| `second_model` | `claude-opus-5-6` | Model for that search |
| `agents` | none | Agents of your repository that review as well, see below |
| `effort` | `high` | `low` to `max` |
| `max_budget_usd` | `2` | Limit for one review over all models, at API prices |
| `show_cost` | `false` | `true` names the cost in the summary comment, for everybody who sees the pull request |
| `skip_authors` | `dependabot[bot],renovate[bot]` | Their pull requests pass without a review |
| `claude_code_version` | the tested one | Another version of Claude Code, such as `latest` |

To make the gate binding, require the status `review-gate` in the branch rules. Drafts and pull requests from forks are not reviewed.

The workflow reviews a pull request once, when it is ready. After more pushes, tick "Run the review again" in the comment. If the gate is binding, GitHub waits for that, because a status belongs to one commit. Pull requests of `skip_authors` pass again after every push. If you change that input, change the names in the condition of the workflow too. To review every push instead, remove the line with `synchronize` from that condition.

### Models

`model`, `verify_model` and `second_model` take any Claude model that Claude Code can use. These are the current ones, with API prices per million tokens:

| Model | Input | Output | Good for |
|---|---|---|---|
| `claude-haiku-5-5` | $0.10 | $0.50 | `model`, for small or many pull requests at the lowest price. Prompts over 100,000 tokens cost five times as much |
| `claude-sonnet-5-6` | $2 | $10 | `model`, the default |
| `claude-opus-5-6` | $4 | $20 | `verify_model` and `second_model`, the default. `model`, if a missed bug is expensive |
| `claude-fable-5-2` | $8 | $40 | `verify_model` or `second_model` for the hardest code. Raise `max_budget_usd` with it |

Keep `verify_model` at least as strong as `model`, because it decides which findings stop a merge. Only the default models have been tried on real reviews so far.

### Version of Claude Code

The action installs the version in [`claude-code/`](claude-code/package.json), with the checksums of its lock file. Dependabot proposes new versions, and CI checks that files of a pull request still cannot steer the new one. A maintainer then publishes a release such as `v1.0.1`. Dependabot proposes it to repositories that name a commit, and the workflow `Release` moves `v1` to it.

`latest` skips that check, and a new version can then change or break your reviews at any time.

### Your own agents as reviewers

If your repository has agents in `.claude/agents`, they can review next to the general search:

```yaml
agents: |
  schema-auditor: crates/*/types.rs, python/*
  accessibility
```

The name is the file name without `.md` or `.agent.md`. After the colon come the paths that make the agent worth asking, where `*` also matches `/`. Without paths it is asked on every pull request.

- Agents are read from the target branch, so a pull request cannot change its own reviewers. A new agent counts after it is merged.
- The action uses the instructions of the agent, not its `tools` or `model`. It can only read and search, so agents that need to run commands are a poor fit.
- Its findings go through the same check by the verify model and follow the same rules for what blocks.
- Each agent is one more model run within `max_budget_usd`. The agents share half of what the general search leaves, so raise the limit if you use several. If an agent is missing or runs out of money, the review goes on and says so under "Not checked".

## What works

- **Findings** carry a trigger, an effect, a proof and a fix. Their id depends on the code, not on the line number, so a finding is recognized after the next push.
- **Rules** decide what blocks. A finding blocks only if a second model confirmed it and it names a concrete trigger and proof.
- **Red flags** say where a person should look, such as a removed check or a change that the description does not mention. They are not defects and do not block. Changed workflows and new packages in `uv.lock`, `poetry.lock`, `Cargo.lock` and `package-lock.json` are recognized by fixed rules, without a model.
- **Comments:** one summary that every review updates, and one comment at the code of each red or orange finding. The dot shows how much a finding matters, the colored badge what it is about.
- **Code previews:** the summary shows the affected code of each open finding, as a diff if there is an exact fix. At the code line, that fix is a suggestion that GitHub can commit. The code comes from git, not from the model.
- **Gate:** the commit status `review-gate`. A run without a result reports `error` and never looks like a finding.
- **Commands** for people with write access: `/override <reason>`, `/dispute <reason>` in reply to a finding, and a checkbox to run the review again. A dispute is checked by the verify model, which can withdraw, change or keep the finding.

## The prompts

What the models are asked is plain Markdown, and nothing is added to it except the values in `{{...}}`:

| Prompt | Used for |
|---|---|
| [`find.md`](src/pr_review_gate/prompts/find.md) | Searching the pull request for problems and red flags |
| [`verify.md`](src/pr_review_gate/prompts/verify.md) | Trying to refute each red and orange finding |
| [`dispute.md`](src/pr_review_gate/prompts/dispute.md) | Checking a finding again after `/dispute` |

The answers have a fixed shape, given in [`findings.json`](src/pr_review_gate/schemas/findings.json) and [`verdicts.json`](src/pr_review_gate/schemas/verdicts.json). Claude Code adds its own system prompt. Each review comment links the prompts of the version that wrote it. To add rules for your repository, use `REVIEW.md`.

## Trust

The model has no shell, no network tools and no GitHub token. It reads a copy of the files without `.git`, and no settings or hooks from the pull request are loaded. A reviewed pull request that changes a workflow, also the one of the review, gets a red flag. Pull requests of `skip_authors` and from forks are not reviewed, so they get none.

This protects against mistakes, not against someone with write access: GitHub runs the workflow as the pull request changes it, so an edited workflow can skip this action and set the status itself. If that matters to you, also require a code owner review for `.github/workflows/`.

Model text is escaped before it is posted. The state of the last review is hidden in the summary comment and is only read from comments of the bot itself. People with write access can edit that comment; they can also override the gate.

## Development

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run ty check
```

There are no runtime dependencies. Tests require 100 % line and branch coverage.
