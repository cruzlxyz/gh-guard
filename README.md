# GH Guard

![GH Guard](docs/banner.jpg)

**Pre-submit GitHub checks for Hermes.** Before you open a new issue or pull request, GH Guard
searches the target repo, deep-checks the strongest candidates, and tells you honestly whether
something similar already exists — or suggests an open issue worth turning into a PR.

> Read-only by design: no comments, no closes, no merges, no writes of any kind.
> When evidence is incomplete, it says so (`review_manually`) instead of guessing.

## At a glance

| | |
|---|---|
| **Version** | 0.1.4 |
| **Requires Hermes** | `>=0.22.0` |
| **License** | [MIT](LICENSE) |
| **Writes to GitHub** | None — read-only GETs only |
| **Authentication** | Optional `GITHUB_TOKEN`, else `gh` CLI login, else public REST |
| **Telemetry** | None |

## Tools

| Tool | Purpose | Key inputs |
|---|---|---|
| `gh_find_duplicate_issues` | Find existing issues resembling a draft | `repo`, `query` or `issue_number` |
| `gh_find_duplicate_prs` | Find existing PRs resembling a planned PR | `repo`, `query` or `pr_number`, optional `head_ref` |
| `gh_suggest_pr_issues` | Suggest open issues worth turning into a PR | `repo`, optional `query` / `labels` |

### `gh_find_duplicate_issues`

Finds open **or** closed issues in one repo that look like a free-form query (or an existing
issue). Returns ranked candidates with number, title, URL, state, `score` (0.00–1.00),
`match`, `verdict`, labels, reasons, a human-friendly `note`, and a top-level `recommendation`.

**Use it for:** checking a draft issue before creating it, or auditing an existing issue.

### `gh_find_duplicate_prs`

Same idea for pull requests, additionally comparing **linked issues** and **changed files**.
Candidates include `merged` status, author, draft/mergeable state, `+/-` line counts, and
the head/base branches.

**Use it for:** checking a planned PR before opening it, or auditing an existing PR.

### `gh_suggest_pr_issues`

Suggests open issues that are good candidates to turn into a PR. With `query`, suggestions stay
in that context; without one, it returns the top suitable issues overall. Issues already having
an open PR (or labeled `duplicate`) are excluded.

**Use it for:** *"I want to contribute — what should I work on?"*

## How matching works

Every candidate gets a `match` label, a plain-English `explanation` of *why* it scored that way
(shared title words, body overlap, linked issues, file overlap), and a `note` written like a
helpful reviewer — not a scanner alarm.

| `match` | Meaning | Recommendation |
|---|---|---|
| `exact` | Almost certainly the same work | `do_not_create` — continue on the existing one |
| `likely` | Probably the same topic | `do_not_create` — prefer contributing there |
| `possible` | Related, maybe a different angle | `review_manually` — check, then differentiate |
| `unlikely` | No strong match | `safe_to_proceed` — only when verification is complete |

**Deep scan is on by default.** Top candidates are re-fetched in full (body, timeline, PR files)
before scoring is finalized. If anything about verification is incomplete — truncated pool,
GitHub `incomplete_results`, failed/partial/skipped deep checks — the recommendation
**downgrades to `review_manually`** instead of claiming it's safe.

## Desktop UI

GH Guard ships a Desktop page (sidebar → **GH Guard**) with the same engine:

- Paste any GitHub repo link or `owner/repo`, pick **Issues / PRs / Suggest**, add keywords
- Matching words are highlighted in results; clicking a card expands an inline review panel
  (body rendered as Markdown, files, commits, reviews, comments, timeline — compactly capped)
- All fields start empty on every open; nothing is pre-filled

## Authentication

Chosen once per call, in order:

| Priority | Method | Notes |
|---|---|---|
| 1 | `GITHUB_TOKEN` / `GH_TOKEN` via REST | Read only through Hermes' secret scope; `Authorization: Bearer` header, never logged |
| 2 | `gh` CLI | If installed and logged in (`gh api …`, no shell) |
| 3 | Public REST | Unauthenticated, lower rate limits |

A present-but-invalid token surfaces as an auth error instead of silently switching identity.
Authorization headers are **never forwarded to cross-host redirects**.

## Privacy & disclosure

- **Network:** `api.github.com` only, read-only GETs. No telemetry or usage reporting.
- **Shell:** Only the `gh` fallback above; no shell, no other subprocesses.
- **Secrets:** Token read via Hermes' secret scope — never from `.env` files, `auth.json`,
  or environment fallbacks inside the plugin.
- **Data:** No writes to GitHub; nothing stored beyond Hermes' own runtime state.

## Limits & safety budgets

| Budget | Value |
|---|---|
| Returned candidates | 10 default, max 20 |
| Scored pool | 50 (`candidate_limit`) |
| Deep-checked candidates | top 20 (`max(limit, deep_n)` before slicing) |
| Aggregate deadline per check | 100 s (per-request timeout 30 s) |
| Input caps | query 1,000 chars · body 20,000 chars |
| Response cap | 5 MB per upstream response |
| Search scope | User query terms are quoted literally — embedded `repo:`/`is:` qualifiers can't escape the chosen repo |

GitHub's Search API quota (30 req/min authenticated) is usually the tightest limit — keep queries
focused.

## Endpoints used

`GET /search/issues` · `/repos/{owner}/{repo}/issues/{n}` · `/timeline` · `/comments` ·
`/repos/{owner}/{repo}/pulls/{n}` · `/files` · `/commits` · `/reviews`

## Install locally

```bash
hermes plugins enable gh-guard
# restart the gateway from your own shell, then verify: hermes tools list
```

Or from the Hermes plugin catalog once listed:

```bash
hermes plugins install gh-guard
```

## Development

```bash
hermes plugins validate ~/.hermes/plugins/gh-guard   # official admission gate
```

## License

[MIT](LICENSE) © 2026 cruzlxyz
