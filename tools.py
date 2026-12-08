"""GH Guard — read-only GitHub duplicate checks and PR-issue suggestions.

Tools:
  - gh_find_duplicate_issues
  - gh_find_duplicate_prs
  - gh_suggest_pr_issues

Auth fallback (per call, chosen once): GITHUB_TOKEN/GH_TOKEN via REST,
else the `gh` CLI, else unauthenticated public REST. A present-but-bad
token surfaces as an auth error instead of silently switching identity.
All tools are read-only GETs.
"""
from __future__ import annotations

import contextvars
import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from difflib import SequenceMatcher

try:  # Catalog rule: resolve secrets via Hermes secret scope when available.
    from agent.secret_scope import get_secret  # type: ignore
except Exception:  # pragma: no cover - capability probe / isolated imports
    get_secret = None  # type: ignore

_API = "https://api.github.com"
_TIMEOUT = 30
_AGGREGATE_BUDGET_S = 100
_MAX_INPUT_CHARS = 20000
_MAX_QUERY_CHARS = 1000
_MAX_RESPONSE_BYTES = 5_000_000
_DEADLINE_CTX: contextvars.ContextVar = contextvars.ContextVar("gh_guard_deadline", default=None)


def _arm_deadline(seconds: int = _AGGREGATE_BUDGET_S) -> None:
    _DEADLINE_CTX.set(time.monotonic() + seconds)


def _call_timeout() -> int:
    deadline = _DEADLINE_CTX.get()
    if deadline is None:
        return _TIMEOUT
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise GitHubError("timeout", "aggregate deadline exceeded")
    return max(1, min(_TIMEOUT, int(remaining) or 1))
_REPO_RE = re.compile(r"^[\w.\-]+/[\w.\-]+$")
_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_+#.\-]*")
_ISSUE_REF_RE = re.compile(r"#(\d+)")
_STOPWORDS = {
    "a", "an", "the", "and", "or", "to", "of", "in", "on", "for", "with",
    "is", "are", "it", "this", "that", "when",
}


class GitHubError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _secret(name: str) -> str | None:
    if get_secret is None:
        return None
    value = get_secret(name)
    return str(value) if value else None


def _token() -> str | None:
    return _secret("GITHUB_TOKEN") or _secret("GH_TOKEN")


def _has_gh() -> bool:
    return shutil.which("gh") is not None


def _backend() -> str:
    if _token():
        return "token"
    if _has_gh():
        return "gh"
    return "public"


class _StripAuthOnCrossHostRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            try:
                same_host = (new.host or "").lower() == (req.host or "").lower()
            except Exception:
                same_host = False
            if not same_host:
                new.headers.pop("Authorization", None)
        return new


def _github_get(path: str, params: dict | None = None):
    """GET a GitHub REST path via token/public REST or the gh CLI."""
    call_timeout = _call_timeout()
    qs = urllib.parse.urlencode(params or {}, doseq=True)
    full = f"{path}?{qs}" if qs else path
    backend = _backend()

    if backend == "gh":
        try:
            proc = subprocess.run(
                ["gh", "api", full],
                capture_output=True, text=True, timeout=call_timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitHubError("timeout", f"gh api timed out: {exc}") from exc
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout or "gh api failed").strip()[-500:]
            low = msg.lower()
            if "429" in low or "rate limit" in low or "rate_limit" in low:
                raise GitHubError("rate_limited", msg or "GitHub rate limit reached")
            if "401" in low or "unauthorized" in low or "authentication" in low:
                raise GitHubError("auth_failed", msg or "GitHub authentication failed")
            if "404" in low or "not found" in low:
                raise GitHubError("not_found", msg or "GitHub resource not found")
            raise GitHubError("github_error", msg or "GitHub API error")
        if len(proc.stdout or "") > _MAX_RESPONSE_BYTES:
            raise GitHubError("response_too_large", "GitHub response exceeded size cap")
        try:
            return json.loads(proc.stdout or "null")
        except json.JSONDecodeError as exc:
            raise GitHubError("bad_response", "GitHub CLI returned invalid JSON") from exc

    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "hermes-gh-guard",
    }
    token = _token() if backend == "token" else None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{_API}{full}", headers=headers, method="GET")
    opener = urllib.request.build_opener(_StripAuthOnCrossHostRedirect())
    try:
        with opener.open(req, timeout=call_timeout) as resp:
            raw = resp.read(_MAX_RESPONSE_BYTES + 1)
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise GitHubError("response_too_large", "GitHub response exceeded size cap")
            return json.loads(raw.decode("utf-8", "ignore") or "null")
    except GitHubError:
        raise
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "ignore")[-500:]
        except Exception:
            pass
        if exc.code == 429 or (exc.code == 403 and "rate limit" in body.lower()):
            raise GitHubError("rate_limited", body or "GitHub rate limit reached") from exc
        if exc.code in (401, 403) and backend == "token":
            raise GitHubError("auth_failed", body or f"GitHub auth failed (HTTP {exc.code})") from exc
        if exc.code == 404:
            raise GitHubError("not_found", body or "GitHub resource not found") from exc
        raise GitHubError("github_error", body or f"GitHub API error (HTTP {exc.code})") from exc
    except Exception as exc:
        raise GitHubError("network_error", str(exc)[:500]) from exc


# --------------------------------------------------------------------------
# Text / scoring helpers
# --------------------------------------------------------------------------

def _tokens(text: str | None) -> set[str]:
    if not text:
        return set()
    return {t for t in _TOKEN_RE.findall(text.lower()) if t not in _STOPWORDS and len(t) > 1}


def _counter(text: str | None) -> Counter:
    return Counter(t for t in _TOKEN_RE.findall((text or "")[:_MAX_INPUT_CHARS].lower()) if t not in _STOPWORDS and len(t) > 1)


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _cosine(a: Counter, b: Counter) -> float:
    if not a or not b:
        return 0.0
    dot = sum(a[k] * b.get(k, 0) for k in a)
    na = sum(v * v for v in a.values()) ** 0.5
    nb = sum(v * v for v in b.values()) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


_TITLE_PREFIX_RE = re.compile(r"^\s*(\[[^\]]+\]\s*[:\-]?\s*)+")
_TITLE_GENERIC = {"bug", "feature", "enhancement", "question", "feat", "fix", "chore", "docs"}


def _title_tokens(text: str | None) -> set[str]:
    cleaned = _TITLE_PREFIX_RE.sub("", text or "")
    return {t for t in _tokens(cleaned) if t not in _TITLE_GENERIC}


def _weighted_jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0

    def w(t: str) -> float:
        return min(2.0, 1.0 + max(0, len(t) - 4) * 0.15)

    inter = sum(w(t) for t in (a & b))
    union = sum(w(t) for t in (a | b))
    return inter / union if union else 0.0


def _title_similarity(a: str | None, b: str | None) -> float:
    ta, tb = _title_tokens(a), _title_tokens(b)
    if not ta or not tb:
        return 0.0
    sa = " ".join(sorted(ta))
    sb = " ".join(sorted(tb))
    overlap = len(ta & tb) / min(len(ta), len(tb))
    sim = 0.45 * _weighted_jaccard(ta, tb) + 0.35 * overlap + 0.20 * SequenceMatcher(None, sa, sb).ratio()
    # Short multi-word queries that fully appear in a title (e.g. "Gemini Live")
    # are strong topic signals even when the candidate title is much longer.
    if 2 <= len(ta) <= 6 and ta.issubset(tb):
        sim = max(sim, 0.85)
    return sim


def _labels(item: dict) -> set[str]:
    return {str(x.get("name", "")).lower() for x in (item.get("labels") or []) if isinstance(x, dict)}


def _match_label(score: float, exact_strong: bool = False) -> str:
    if score >= 0.95 and exact_strong:
        return "exact"
    if score >= 0.85:
        return "likely"
    if score >= 0.50:
        return "possible"
    return "unlikely"


def _note_for(match: str, number: int, kind: str) -> str:
    noun = "PR" if kind == "pr" else "issue"
    if match == "exact":
        return f"This looks like exactly the same as #{number}. To avoid a duplicate, continue there — a new {noun} is rarely needed."
    if match == "likely":
        return f"This is very likely the same topic as #{number}. Continuing there usually helps everyone more."
    if match == "possible":
        return f"#{number} is related, but the focus may be different. Take a quick look before creating a new {noun}."
    return f"Nothing strongly similar found yet; #{number} only looks loosely related."


def _excerpt(text: object, limit: int = 240) -> str | None:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s:
        return None
    return s[:limit] + ("…" if len(s) > limit else "")


def _explain_candidate(
    match: str,
    kind: str,
    shared_title: list[str],
    shared_body: list[str],
    linked_overlap: set[int],
    files_overlap: float,
    files_sample: list[str],
) -> str:
    noun = "PR" if kind == "pr" else "issue"
    bits: list[str] = []
    if shared_title:
        bits.append(f"the title mentions {', '.join(shared_title[:5])} too")
    if shared_body:
        bits.append(f"the body shares many of the same words ({', '.join(shared_body[:5])})")
    if linked_overlap:
        bits.append(f"both link to issue #{sorted(linked_overlap)[0]}")
    if files_overlap >= 0.34 and files_sample:
        bits.append(f"changed files overlap in {', '.join(files_sample[:4])}")
    signal = "; ".join(bits) if bits else "it only matched the search keywords, with no strong content overlap"
    if match in ("exact", "likely"):
        return (
            f"This {noun} really does look like the same topic — {signal}. "
            "To avoid a duplicate, continue here instead."
        )
    if match == "possible":
        return f"Somewhat related — {signal}. The focus may differ, so check the contents briefly before creating a new one."
    return f"Only loosely related — {signal}. Probably not a duplicate."


def _recommendation(candidates: list[dict], kind: str, incomplete: bool = False) -> dict:
    if not candidates:
        if incomplete:
            return {
                "action": "review_manually",
                "message": "This search came back incomplete/unverified, so I can't safely say it's clear to proceed. Please check again in a moment.",
                "next_steps": ["Narrow the keywords or try again shortly"],
            }
        return {
            "action": "safe_to_proceed",
            "message": "Nothing meaningfully similar found. You're clear to proceed — just include enough context.",
            "next_steps": [],
        }
    best = candidates[0]
    match = best.get("match")
    if best.get("deep_status") in ("failed", "partial"):
        return {
            "action": "review_manually",
            "message": (
                f"The strongest candidate is #{best['number']}, but its check was incomplete. "
                "Please review that candidate before deciding to create a new one."
            ),
            "next_steps": [
                f"Open and check #{best['number']} first",
                "If it really is different, say so explicitly in the title/body",
            ],
        }
    if incomplete and match in ("possible", "unlikely"):
        return {
            "action": "review_manually",
            "message": "This search came back incomplete/truncated, so I can't safely say it's clear to proceed. Take a quick look or narrow the keywords.",
            "next_steps": ["Narrow the keywords or try again shortly"],
        }
    if match in ("exact", "likely"):
        return {
            "action": "do_not_create",
            "message": (
                f"This looks like it already exists in #{best['number']}. "
                "Please don't create a new one yet — continue there, or narrow the focus if it's genuinely different."
            ),
            "next_steps": [
                f"Open and check #{best['number']} first",
                "If the case really is different, state the difference explicitly in the title/body",
                "Or consider other open issues via gh_suggest_pr_issues",
            ],
            "fallback_tool": "gh_suggest_pr_issues",
        }
    if match == "possible":
        return {
            "action": "review_manually",
            "message": (
                f"There's something similar in #{best['number']}, but the focus may differ. "
                "Take a quick look before deciding to create a new one."
            ),
            "next_steps": [
                f"Compare #{best['number']} with your concept",
                "If it's different, spell out the difference in the title/body",
            ],
        }
    return {
        "action": "safe_to_proceed",
        "message": "Nothing meaningfully similar found. You're clear to proceed — just include enough context.",
        "next_steps": [],
    }


def _validate_repo(repo: object) -> str:
    repo = str(repo or "").strip()
    if not _REPO_RE.match(repo):
        raise GitHubError("invalid_input", "repo must look like 'owner/repo'")
    if any(not part or not part.strip(".") for part in repo.split("/")):
        raise GitHubError("invalid_input", "repo must look like 'owner/repo'")
    return repo


def _clamp_limit(value: object, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)  # type: ignore[arg-type]
    except Exception:
        n = default
    return max(lo, min(hi, n))


def _literal_search_terms(query: str) -> str:
    terms: list[str] = []
    for m in re.finditer(r'"([^"]*)"|\S+', query or ""):
        tok = (m.group(1) if m.group(1) is not None else m.group(0)).strip().strip('"').lstrip("-").replace('"', "")
        if tok:
            terms.append(f'"{tok}"')
    return " ".join(terms)


def _search_query(repo: str, kind: str, query: str, state: str) -> str:
    is_kind = "is:pr" if kind == "pr" else "is:issue"
    lit = _literal_search_terms((query or "")[:_MAX_QUERY_CHARS])
    q = f"repo:{repo} {is_kind} {lit}".strip()
    if state == "open":
        q += " is:open"
    elif state == "closed":
        q += " is:closed"
    return q


def _linked_issues(texts: list[str | None]) -> set[int]:
    out: set[int] = set()
    for t in texts:
        for m in _ISSUE_REF_RE.findall(t or ""):
            try:
                out.add(int(m))
            except ValueError:
                pass
    return out


def _timeline_linked_numbers(repo: str, number: int) -> set[int]:
    """Cross-referenced issue/PR numbers from the timeline (best-effort)."""
    try:
        events = _github_get(f"/repos/{repo}/issues/{number}/timeline", {"per_page": 100})
    except Exception:
        return set()
    out: set[int] = set()
    if not isinstance(events, list):
        return out
    for ev in events:
        if not isinstance(ev, dict):
            continue
        src = ((ev.get("source") or {}).get("issue") or {})
        n = src.get("number")
        if isinstance(n, int):
            out.add(n)
    return out


def _timeline_refs(repo: str, number: int) -> tuple[set[int], set[int], bool]:
    """Return (all cross-referenced numbers, open PR numbers, checked) from the timeline.

    `checked` is False when the timeline could not be verified (request failure,
    non-list payload, or a full first page that may be truncated).
    """
    try:
        events = _github_get(f"/repos/{repo}/issues/{number}/timeline", {"per_page": 100})
    except Exception:
        return set(), set(), False
    all_nums: set[int] = set()
    open_prs: set[int] = set()
    if not isinstance(events, list):
        return all_nums, open_prs, False
    checked = len(events) < 100
    for ev in events:
        if not isinstance(ev, dict):
            continue
        src = ((ev.get("source") or {}).get("issue") or {})
        n = src.get("number")
        if isinstance(n, int):
            all_nums.add(n)
            if src.get("pull_request") and src.get("state") == "open":
                open_prs.add(n)
    return all_nums, open_prs, checked


def _issue_score(ref: dict, cand: dict) -> tuple[float, list[str]]:
    title_sim = _title_similarity(ref.get("_title"), cand.get("title"))
    body_sim = _cosine(ref.get("_body_counter", Counter()), _counter(cand.get("body")))
    label_sim = _jaccard(ref.get("_labels", set()), _labels(cand))
    has_body = bool(ref.get("_body_counter")) and bool(cand.get("body"))
    if has_body:
        score = 0.55 * title_sim + 0.35 * body_sim + 0.10 * label_sim
    else:
        score = 0.82 * title_sim + 0.18 * label_sim
    reasons: list[str] = []
    if title_sim >= 0.5:
        reasons.append("title_overlap")
    elif title_sim >= 0.25:
        reasons.append("weak_title_overlap")
    if has_body and body_sim >= 0.35:
        reasons.append("body_overlap")
    elif has_body and body_sim >= 0.15:
        reasons.append("weak_body_overlap")
    if label_sim >= 0.34:
        reasons.append("label_overlap")
    elif label_sim > 0:
        reasons.append("weak_label_overlap")
    return max(0.0, min(1.0, score)), reasons


def _error_result(exc: GitHubError) -> str:
    return json.dumps({"error": exc.code, "message": exc.message}, ensure_ascii=False)


# --------------------------------------------------------------------------
# Tool handlers
# --------------------------------------------------------------------------

def _find_duplicates(kind: str, args: dict) -> str:
    _arm_deadline()
    repo = _validate_repo(args.get("repo"))
    owner, name = repo.split("/", 1)
    query = str(args.get("query") or "")[:_MAX_QUERY_CHARS].strip()
    ref_number = args.get("issue_number" if kind == "issue" else "pr_number")
    state = str(args.get("state") or "all").lower()
    if state not in ("all", "open", "closed"):
        raise GitHubError("invalid_input", "state must be all, open, or closed")
    limit = _clamp_limit(args.get("limit"), 10, 1, 20)
    candidate_limit = _clamp_limit(args.get("candidate_limit"), 50, 1, 50)
    deep = args.get("deep", True) is not False

    ref_path_kind = "issues" if kind == "issue" else "pulls"
    ref: dict = {}
    ref_number_int: int | None = None
    if ref_number is not None:
        try:
            ref_number_int = int(ref_number)
        except Exception as exc:
            raise GitHubError("invalid_input", "issue_number/pr_number must be an integer") from exc
        ref = _github_get(f"/repos/{repo}/{ref_path_kind}/{ref_number_int}")
        ref.setdefault("title", ref.get("title"))
    elif query:
        ref = {"title": query, "body": str(args.get("body") or "")[:_MAX_INPUT_CHARS], "labels": []}
    else:
        raise GitHubError("invalid_input", "provide query or issue_number/pr_number")
    ref["_title"] = ref.get("title") or query
    ref["_body_counter"] = _counter(ref.get("body"))
    ref["_labels"] = _labels(ref) if ref.get("labels") else set()

    search_text = query
    if not search_text:
        # Number mode: a long verbatim title makes Search API too narrow
        # (AND semantics). Query with the most salient terms instead.
        counter = _counter(f"{ref.get('title') or ''} {(ref.get('body') or '')[:2000]}")
        terms = [t for t, _ in counter.most_common(12) if len(t) > 2]
        search_text = " ".join(terms[:8]) or str(ref.get("title") or "")
    if not search_text.strip():
        raise GitHubError("invalid_input", "query/title is empty")
    q = _search_query(repo, kind, search_text, state)
    result = _github_get(
        "/search/issues",
        {"q": q, "per_page": candidate_limit, "page": 1},
    )
    pool_verified = isinstance(result, dict) and isinstance(result.get("items"), list)
    items = (result.get("items") or []) if pool_verified else []
    _total_raw = result.get("total_count") if isinstance(result, dict) else None
    total = _total_raw if isinstance(_total_raw, int) else len(items)
    truncated = bool(total and total > len(items))
    search_incomplete = bool(isinstance(result, dict) and result.get("incomplete_results"))

    # Pre-score from search snippets.
    scored: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if ref_number_int is not None and item.get("number") == ref_number_int:
            continue
        score, reasons = _issue_score(ref, item)
        scored.append({"item": item, "score": score, "reasons": reasons})
    scored.sort(key=lambda x: x["score"], reverse=True)

    # Deep scan: verify top candidates against full content (default on).
    ref_linked = _linked_issues([ref.get("body"), ref.get("title")])
    deep_n = min(20, len(scored))
    ref_files: set[str] = set()
    ref_files_ok = True
    if kind == "pr" and deep and pr_ref_files_needed(ref):
        try:
            if ref_number_int:
                ref_files, ref_files_ok = _pr_files_detail(repo, ref_number_int)
        except Exception:
            ref_files, ref_files_ok = set(), False

    candidates: list[dict] = []
    for entry in scored[:max(limit, deep_n)]:
        item = entry["item"]
        score = entry["score"]
        reasons = list(entry["reasons"])
        cand = dict(item)
        files_overlap = 0.0
        cand_files: set[str] = set()
        files_sample: list[str] = []
        deep_status = "skipped" if not deep else "pending"
        linked_overlap: set[int] = set()
        if deep and entry in scored[:deep_n]:
            try:
                if kind == "issue":
                    full = _github_get(f"/repos/{repo}/issues/{item.get('number')}")
                    if isinstance(full, dict) and full.get("body"):
                        cand["body"] = full["body"]
                    score, reasons = _issue_score(ref, cand)
                    if "body_overlap" not in reasons and _cosine(ref["_body_counter"], _counter(cand.get("body"))) >= 0.35:
                        reasons.append("body_overlap")
                else:
                    full = _github_get(f"/repos/{repo}/pulls/{item.get('number')}")
                    if isinstance(full, dict):
                        if full.get("body"):
                            cand["body"] = full["body"]
                        cand["_pr_full"] = full
                    cand_files, cand_files_ok = _pr_files_detail(repo, item.get("number"))
                    files_sample = sorted(cand_files)[:8]
                    if not cand_files_ok or not ref_files_ok:
                        deep_status = "partial"
                        if "files_unverified" not in reasons:
                            reasons.append("files_unverified")
                    if cand_files and ref_files:
                        files_overlap = _jaccard(ref_files, cand_files)
                    cand_linked = _linked_issues([cand.get("body"), cand.get("title")])
                    linked_overlap = ref_linked & cand_linked
                    # Recompute with PR weights once files/linked are known.
                    title_sim = _title_similarity(ref.get("_title"), cand.get("title"))
                    body_sim = _cosine(ref.get("_body_counter", Counter()), _counter(cand.get("body")))
                    label_sim = _jaccard(ref.get("_labels", set()), _labels(cand))
                    linked_bonus = 1.0 if linked_overlap else 0.0
                    known = 0.35 + 0.20 + 0.05
                    if cand_files and ref_files:
                        known += 0.25
                    if linked_overlap:
                        known += 0.15
                    if known > 0:
                        score = (
                            0.35 * title_sim
                            + 0.20 * body_sim
                            + (0.25 * files_overlap if cand_files and ref_files else 0.0)
                            + (0.15 * linked_bonus if linked_overlap else 0.0)
                            + 0.05 * label_sim
                        ) / known if known else score
                        if known < 0.85:
                            score = min(score, 0.84)
                    if files_overlap >= 0.34 and "file_overlap" not in reasons:
                        reasons.append("file_overlap")
                    if linked_overlap and "same_linked_issue" not in reasons:
                        reasons.append("same_linked_issue")
                    # Short query phrases fully present in the title are a strong
                    # topic signal (e.g. "Gemini Live") even when body/files are thin.
                    _qt = _title_tokens(ref.get("_title"))
                    if 2 <= len(_qt) <= 6 and _qt.issubset(_title_tokens(cand.get("title"))):
                        if title_sim >= 0.85:
                            score = max(score, 0.70)
                            if "exact_phrase_in_title" not in reasons:
                                reasons.append("exact_phrase_in_title")
                if deep_status == "pending":
                    deep_status = "ok"
            except Exception:
                deep_status = "failed"
                if "deep_unverified" not in reasons:
                    reasons.append("deep_unverified")

        if deep_status == "pending":
            deep_status = "skipped"
        title_norm_equal = _title_tokens(ref.get("_title")) == _title_tokens(cand.get("title")) and bool(_title_tokens(ref.get("_title")))
        exact_strong = bool(
            title_norm_equal
            or _title_similarity(ref.get("_title"), cand.get("title")) >= 0.95
            or linked_overlap
            or files_overlap >= 0.5
        )
        match = _match_label(score, exact_strong)
        shared_title = sorted(_title_tokens(ref.get("_title")) & _title_tokens(cand.get("title")))
        _ref_body_tokens = _tokens(ref.get("body"))
        _cand_body_tokens = _tokens(cand.get("body"))
        shared_body = sorted(
            _ref_body_tokens & _cand_body_tokens,
            key=lambda t: (-ref.get("_body_counter", Counter()).get(t, 0), t),
        )[:8]
        explanation = _explain_candidate(match, kind, shared_title, shared_body, linked_overlap, files_overlap, files_sample)
        out_cand = {
            "number": cand.get("number"),
            "title": cand.get("title"),
            "url": cand.get("html_url"),
            "state": cand.get("state"),
            "score": round(float(score), 3),
            "match": match,
            "verdict": {
                "exact": "likely_duplicate",
                "likely": "likely_duplicate",
                "possible": "possibly_related",
                "unlikely": "probably_not_duplicate",
            }[match],
            "labels": sorted(_labels(cand)),
            "reasons": reasons,
            "shared_terms": shared_title[:8],
            "explanation": explanation,
            "body_excerpt": _excerpt(cand.get("body")),
            "deep_status": deep_status,
            "deep_checked": deep_status == "ok",
            "note": _note_for(match, int(cand.get("number") or 0), kind),
            "created_at": cand.get("created_at"),
            "updated_at": cand.get("updated_at"),
        }
        if kind == "pr":
            full = cand.get("_pr_full") or {}
            if not isinstance(full, dict):
                full = {}
            out_cand["author"] = (full.get("user") or {}).get("login")
            out_cand["draft"] = bool(full.get("draft"))
            out_cand["mergeable"] = full.get("mergeable")
            out_cand["mergeable_state"] = full.get("mergeable_state")
            out_cand["additions"] = full.get("additions")
            out_cand["deletions"] = full.get("deletions")
            out_cand["changed_files_count"] = full.get("changed_files")
            out_cand["base_ref"] = (full.get("base") or {}).get("ref")
            out_cand["head_ref"] = (full.get("head") or {}).get("ref")
            out_cand["head_repo"] = ((full.get("head") or {}).get("repo") or {}).get("full_name")
            out_cand["requested_reviewers"] = [
                (r.get("login") if isinstance(r, dict) else None)
                for r in (full.get("requested_reviewers") or [])
            ]
            out_cand["merged"] = bool(full.get("merged"))
            out_cand["linked_issues"] = sorted(linked_overlap)
            out_cand["files_sample"] = files_sample
            out_cand["files_overlap"] = round(float(files_overlap), 3)
        candidates.append(out_cand)

    candidates.sort(key=lambda c: c.get("score", 0), reverse=True)
    _checked = list(candidates)
    candidates = _checked[:limit]
    _deep_failed = sum(1 for c in _checked if c.get("deep_status") == "failed")
    _deep_partial = sum(1 for c in _checked if c.get("deep_status") == "partial")
    _deep_skipped = sum(1 for c in _checked if c.get("deep_status") == "skipped")
    _incomplete = (
        (not pool_verified)
        or truncated
        or search_incomplete
        or _deep_failed > 0
        or _deep_partial > 0
        or _deep_skipped > 0
        or not deep
    )
    payload = {
        "repo": repo,
        "kind": kind,
        "query": search_text,
        "state": state,
        "scanned": len(items),
        "total_candidates": total,
        "truncated": truncated,
        "verification": {
            "pool_verified": pool_verified,
            "truncated": truncated,
            "search_incomplete": search_incomplete,
            "deep_failed_count": _deep_failed,
            "deep_partial_count": _deep_partial,
            "deep_skipped_count": _deep_skipped,
            "incomplete": _incomplete,
        },
        "candidates": candidates,
        "recommendation": _recommendation(candidates, kind, incomplete=_incomplete),
    }
    return json.dumps(payload, ensure_ascii=False)


def pr_ref_files_needed(ref: dict) -> bool:
    return bool(ref)


def _pr_files_detail(repo: str, number: object) -> tuple[set[str], bool]:
    """Return (filenames, ok). ok=False means the lookup failed (not 'no files')."""
    if number is None:
        return set(), False
    try:
        files = _github_get(f"/repos/{repo}/pulls/{int(number)}/files", {"per_page": 100})
    except Exception:
        return set(), False
    if not isinstance(files, list):
        return set(), False
    return {str(f.get("filename")) for f in files if isinstance(f, dict) and f.get("filename")}, len(files) < 100


def _pr_files(repo: str, number: object) -> set[str]:
    files, _ok = _pr_files_detail(repo, number)
    return files


def _find_duplicate_issues(args: dict, **_kw) -> str:
    try:
        return _find_duplicates("issue", args)
    except GitHubError as exc:
        return _error_result(exc)


def _find_duplicate_prs(args: dict, **_kw) -> str:
    try:
        return _find_duplicates("pr", args)
    except GitHubError as exc:
        return _error_result(exc)


def _suggest_pr_issues(args: dict, **_kw) -> str:
    _arm_deadline()
    try:
        repo = _validate_repo(args.get("repo"))
        query = str(args.get("query") or "")[:_MAX_QUERY_CHARS].strip()
        limit = _clamp_limit(args.get("limit"), 10, 1, 20)
        include_assigned = bool(args.get("include_assigned", False))
        exclude_numbers = set()
        for n in args.get("exclude_numbers") or []:
            try:
                exclude_numbers.add(int(n))
            except Exception:
                pass
        wanted_labels = {str(x).lower() for x in (args.get("labels") or []) if str(x).strip()}

        if query:
            q = _search_query(repo, "issue", query, "open")
            result = _github_get("/search/issues", {"q": q, "per_page": 50, "page": 1})
            pool = (result.get("items") or []) if isinstance(result, dict) else []
        else:
            pool_raw = _github_get(
                f"/repos/{repo}/issues",
                {"state": "open", "per_page": 50, "page": 1, "sort": "updated", "direction": "desc"},
            )
            pool = [i for i in (pool_raw or []) if isinstance(i, dict) and "pull_request" not in i]

        scored: list[dict] = []
        for item in pool:
            if not isinstance(item, dict) or "pull_request" in item:
                continue
            num = item.get("number")
            if num in exclude_numbers:
                continue
            if item.get("locked"):
                continue
            assignees = item.get("assignees") or ([item.get("assignee")] if item.get("assignee") else [])
            if assignees and not include_assigned:
                continue
            labels = _labels(item)
            if wanted_labels and not (labels & wanted_labels):
                continue
            if "duplicate" in labels:
                continue
            body = item.get("body") or ""
            score = 0.0
            reasons: list[str] = []
            if "good first issue" in labels:
                score += 35
                reasons.append("good_first_issue")
            if "help wanted" in labels:
                score += 25
                reasons.append("help_wanted")
            if "bug" in labels or "type/bug" in labels:
                score += 10
                reasons.append("bug")
            if "enhancement" in labels or "type/feature" in labels:
                score += 5
                reasons.append("enhancement")
            if any(x.startswith(("comp/", "area/")) for x in labels):
                score += 5
                reasons.append("narrow_component")
            if "p3" in labels:
                score += 5
                reasons.append("low_priority")
            low = body.lower()
            if any(k in low for k in ("reproduce", "steps to reproduce", "expected", "actual", "stack trace", "error")):
                score += 20
                reasons.append("has_repro")
            blen = len(body)
            if 200 <= blen <= 4000:
                score += 10
                reasons.append("clear_scope")
            comments = item.get("comments") or 0
            if 1 <= comments <= 15:
                score += 10
                reasons.append("discussed")
            elif comments > 30:
                score -= 5
                reasons.append("busy_thread")
            if query:
                q_tokens = _tokens(query)
                title_tokens = _tokens(item.get("title"))
                if q_tokens and q_tokens.issubset(title_tokens):
                    score += 30
                    reasons.append("matches_context_title")
                elif q_tokens & title_tokens:
                    score += 15
                    reasons.append("matches_context")
                if q_tokens and (q_tokens & _tokens(body)):
                    score += 10
                    reasons.append("matches_context_body")
            # Fractional tie-breakers: recency + discussion depth, so strong
            # candidates don't all collapse to the same integer score.
            score += min(int(comments or 0), 20) * 0.1
            try:
                dt = datetime.fromisoformat(str(item.get("updated_at") or "").replace("Z", "+00:00"))
                age_days = (datetime.now(timezone.utc) - dt).days
                if age_days <= 30:
                    score += 3
                    reasons.append("recent")
                elif age_days <= 90:
                    score += 1
                    reasons.append("fairly_recent")
            except Exception:
                pass
            scored.append({"item": item, "score": score, "reasons": reasons})

        # Stable multi-key sort: score, then discussion depth, preserving recency as tie-break.
        scored.sort(key=lambda x: str(x["item"].get("updated_at") or ""), reverse=True)
        scored.sort(key=lambda x: (x["score"], x["item"].get("comments") or 0), reverse=True)

        # Exclude issues that already have a linked open PR (deep check, top pool only).
        checked = scored[:20]
        final: list[dict] = []
        excluded_open_pr_count = 0
        unchecked_count = 0
        for entry in checked:
            item = entry["item"]
            linked, open_prs, timeline_checked = _timeline_refs(repo, int(item.get("number")))
            if open_prs:
                excluded_open_pr_count += 1
                continue  # already being worked on via an open PR
            reasons = list(entry["reasons"])
            if not timeline_checked:
                unchecked_count += 1
                reasons.append("timeline_unchecked")
                entry = dict(entry, timeline_checked=False)
            else:
                entry = dict(entry, timeline_checked=True)
            if linked:
                reasons.append("linked_refs_present")
                entry = dict(entry, score=max(0, entry["score"] - 5))
            final.append({**entry, "reasons": reasons})
            if len(final) >= limit:
                break
        final.sort(key=lambda x: str(x["item"].get("updated_at") or ""), reverse=True)
        final.sort(key=lambda x: (x["score"], x["item"].get("comments") or 0), reverse=True)
        final = final[:limit]

        candidates = []
        for entry in final:
            item = entry["item"]
            body = item.get("body") or ""
            clen = len(body)
            title_low = (item.get("title") or "").lower()
            hard_words = ("rfc", "design", "architecture", "refactor", "deadlock", "race condition", "security")
            if clen > 3500 or (item.get("comments") or 0) > 15 or any(w in title_low for w in hard_words) or "type/security" in _labels(item):
                effort = "large"
            elif clen < 1500 and (("bug" in _labels(item) or "type/bug" in _labels(item)) or "good first issue" in _labels(item)) and (item.get("comments") or 0) <= 10:
                effort = "small"
            else:
                effort = "medium"
            fit = "ready" if entry["score"] >= 55 else ("likely" if entry["score"] >= 30 else "unsure")
            if not entry.get("timeline_checked", True):
                fit = "unsure"
            candidates.append({
                "number": item.get("number"),
                "title": item.get("title"),
                "url": item.get("html_url"),
                "labels": sorted(_labels(item)),
                "fit": fit,
                "effort": effort,
                "score": int(round(max(0, min(100, entry["score"])))),
                "reasons": entry["reasons"],
                "timeline_checked": bool(entry.get("timeline_checked", True)),
                "comments": item.get("comments"),
                "updated_at": item.get("updated_at"),
            })

        return json.dumps({
            "repo": repo,
            "context": query or None,
            "pool_size": len(scored),
            "excluded_open_pr_count": excluded_open_pr_count,
            "unchecked_count": unchecked_count,
            "candidates": candidates,
            "note": "Read-only suggestions. Pick one, then check for duplicates before opening a PR.",
        }, ensure_ascii=False)
    except GitHubError as exc:
        return _error_result(exc)


# --------------------------------------------------------------------------
# Schemas + registration
# --------------------------------------------------------------------------

_FIND_COMMON_PROPS = {
    "repo": {"type": "string", "description": "Repository as owner/repo."},
    "query": {"type": "string", "description": "Free-form keywords or a draft title/body to check against existing items."},
    "state": {"type": "string", "enum": ["all", "open", "closed"], "default": "all", "description": "Which states to scan. Default all (open + closed)."},
    "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 20, "description": "Max candidates to return."},
    "candidate_limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 50, "description": "Max candidates to score internally."},
    "deep": {"type": "boolean", "default": True, "description": "Deep-scan top candidates (default true)."},
}

ISSUES_SCHEMA = {
    "name": "gh_find_duplicate_issues",
    "description": (
        "Find likely duplicate GitHub issues in one repo from free-form keywords or an existing issue number. "
        "Deep-scans top candidates by default. Returns ranked candidates with score, match "
        "(exact/likely/possible/unlikely), human-friendly reasons, and an honest recommendation. "
        "When the best match is exact/likely, advise the user not to create a new issue and consider "
        "gh_suggest_pr_issues for alternatives. Read-only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            **_FIND_COMMON_PROPS,
            "issue_number": {"type": "integer", "description": "Existing issue number to compare against (alternative to query)."},
            "body": {"type": "string", "description": "Optional draft body to improve matching."},
        },
        "required": ["repo"],
    },
}

PRS_SCHEMA = {
    "name": "gh_find_duplicate_prs",
    "description": (
        "Find likely duplicate GitHub PRs in one repo from free-form keywords or an existing PR number. "
        "Scans the repo context (open + closed by default), deep-scans the strongest candidates (files, linked issues) by default, "
        "and returns a ranked review list with PR-view fields. Returns ranked candidates with score, "
        "match (exact/likely/possible/unlikely), reasons, and an honest recommendation. When the best match "
        "is exact/likely, advise the user not to open a new PR and next call gh_suggest_pr_issues with the same "
        "context for alternatives, then summarize both. Read-only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            **_FIND_COMMON_PROPS,
            "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 20, "description": "Max strongest candidates to return for review."},
            "candidate_limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 50, "description": "Max PR candidates to score internally."},
            "pr_number": {"type": "integer", "description": "Existing PR number to compare against (alternative to query)."},
            "head_ref": {"type": "string", "description": "Optional head branch name to help matching."},
            "body": {"type": "string", "description": "Optional draft body to improve matching."},
        },
        "required": ["repo"],
    },
}

SUGGEST_SCHEMA = {
    "name": "gh_suggest_pr_issues",
    "description": (
        "Suggest open GitHub issues that are good candidates to turn into a PR. With a query/context, "
        "returns matching actionable issues; without one, returns the top suitable issues (default 10). "
        "Read-only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "repo": {"type": "string", "description": "Repository as owner/repo."},
            "query": {"type": "string", "description": "Optional free-form context/keywords. Omit for general suggestions."},
            "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 20},
            "labels": {"type": "array", "items": {"type": "string"}, "description": "Optional label filter."},
            "include_assigned": {"type": "boolean", "default": False, "description": "Include already-assigned issues."},
            "exclude_numbers": {"type": "array", "items": {"type": "integer"}, "description": "Issue numbers to exclude (e.g. a duplicate best match)."},
        },
        "required": ["repo"],
    },
}


def _always_available() -> bool:
    return True


TOOLS = (
    (ISSUES_SCHEMA, _find_duplicate_issues),
    (PRS_SCHEMA, _find_duplicate_prs),
    (SUGGEST_SCHEMA, _suggest_pr_issues),
)


def register_tools(ctx) -> None:
    for schema, handler in TOOLS:
        ctx.register_tool(
            name=schema["name"],
            toolset="gh_guard",
            schema=schema,
            handler=handler,
            check_fn=_always_available,
            emoji="🛡️",
        )
