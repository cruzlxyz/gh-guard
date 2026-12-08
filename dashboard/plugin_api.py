"""Dashboard backend for GH Guard.

Mounted by Hermes at /api/plugins/gh-guard. Thin wrapper over the agent
tools in ../tools.py so the Desktop pane and the agent share one scoring
engine and one auth fallback (token -> gh CLI -> public).
"""
import importlib.util
import json
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException

_TOOLS_PATH = Path(__file__).resolve().parents[1] / "tools.py"
_spec = importlib.util.spec_from_file_location("_gh_guard_tools_backend", _TOOLS_PATH)
if _spec is None or _spec.loader is None:
    raise ImportError("GH Guard tools unavailable")
_TOOLS = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_TOOLS)

router = APIRouter()

_HANDLERS = {
    "issues": _TOOLS._find_duplicate_issues,
    "prs": _TOOLS._find_duplicate_prs,
    "suggest": _TOOLS._suggest_pr_issues,
}
_ALLOWED = {
    "repo", "query", "body", "state", "limit", "candidate_limit", "deep",
    "issue_number", "pr_number", "head_ref", "labels", "include_assigned",
    "exclude_numbers",
}


@router.get("/status")
def status():
    try:
        return {
            "backend": _TOOLS._backend(),
            "token_configured": bool(_TOOLS._token()),
            "gh_available": _TOOLS._has_gh(),
        }
    except Exception:
        return {"backend": "unknown", "token_configured": False, "gh_available": False}


def _normalize_repo(value):
    v = str(value or "").strip()
    for prefix in ("https://github.com/", "http://github.com/", "https://www.github.com/", "github.com/"):
        if v.lower().startswith(prefix):
            v = v[len(prefix):]
            break
    v = v.split("?")[0].split("#")[0].rstrip("/")
    if v.endswith(".git"):
        v = v[:-4]
    parts = [p for p in v.split("/") if p]
    return f"{parts[0]}/{parts[1]}" if len(parts) >= 2 else v


@router.post("/check")
def check(payload: dict = Body(...)):
    mode = str(payload.get("mode") or "prs")
    handler = _HANDLERS.get(mode)
    if handler is None:
        raise HTTPException(400, f"unknown mode: {mode}")
    args = {k: payload[k] for k in _ALLOWED if k in payload and payload[k] is not None}
    if args.get("repo"):
        args["repo"] = _normalize_repo(args["repo"])
    _TOOLS._arm_deadline()
    try:
        return json.loads(handler(args))
    except Exception as exc:  # handlers already return structured JSON errors
        raise HTTPException(400, str(exc)) from exc


def _get_or_none(path, params=None):
    try:
        return _TOOLS._github_get(path, params= params), None
    except Exception as exc:
        code = getattr(exc, "code", None) or exc.__class__.__name__
        msg = getattr(exc, "message", None) or str(exc)
        return None, {"code": code, "message": str(msg)[:300]}


def _user(item):
    return ((item or {}).get("user") or {}).get("login")


def _excerpt(text, limit=400):
    ex = getattr(_TOOLS, "_excerpt", None)
    if callable(ex):
        return ex(text, limit)
    s = " ".join(str(text or "").split()).strip()
    return (s[:limit] + "…") if len(s) > limit else (s or None)


@router.post("/review")
def review(payload: dict = Body(...)):
    repo = _normalize_repo(payload.get("repo") or "")
    kind = str(payload.get("kind") or "issue").lower()
    try:
        number = int(payload.get("number"))
    except Exception:
        raise HTTPException(400, "number is required")
    if kind not in ("issue", "pr") or "/" not in repo:
        raise HTTPException(400, "kind must be issue or pr, and repo must look like owner/repo")
    _parts = repo.split("/")
    if len(_parts) != 2 or any(not p or not p.strip(".") for p in _parts):
        raise HTTPException(400, "repo must look like owner/repo")
    _TOOLS._arm_deadline()

    base = f"/repos/{repo}"
    detail_path = f"{base}/pulls/{number}" if kind == "pr" else f"{base}/issues/{number}"
    detail, derr = _get_or_none(detail_path)
    if derr:
        return {"repo": repo, "kind": kind, "number": number, "error": derr}

    detail = detail if isinstance(detail, dict) else {}
    out_detail = {
        "title": detail.get("title"),
        "url": detail.get("html_url"),
        "state": detail.get("state"),
        "author": _user(detail),
        "created_at": detail.get("created_at"),
        "updated_at": detail.get("updated_at"),
        "labels": sorted(_TOOLS._labels(detail)) if hasattr(_TOOLS, "_labels") else [],
        "body_excerpt": _excerpt(detail.get("body"), 2000),
        "body_md": (((detail.get("body") or "")[:3000] + ("…" if len(detail.get("body") or "") > 3000 else "")) or None),
        "comments_count": detail.get("comments"),
    }
    if kind == "pr":
        out_detail.update({
            "draft": bool(detail.get("draft")),
            "merged": bool(detail.get("merged")),
            "mergeable": detail.get("mergeable"),
            "mergeable_state": detail.get("mergeable_state"),
            "additions": detail.get("additions"),
            "deletions": detail.get("deletions"),
            "changed_files_count": detail.get("changed_files"),
            "commits": detail.get("commits"),
            "base_ref": (detail.get("base") or {}).get("ref"),
            "head_ref": (detail.get("head") or {}).get("ref"),
            "head_repo": ((detail.get("head") or {}).get("repo") or {}).get("full_name"),
            "requested_reviewers": [
                (_user(r) or r.get("login")) for r in (detail.get("requested_reviewers") or []) if isinstance(r, dict)
            ],
        })
    else:
        pr_ref = detail.get("pull_request") or {}
        out_detail["is_pull_request"] = bool(pr_ref)

    sections = {}

    comments, cerr = _get_or_none(f"{base}/issues/{number}/comments", {"per_page": 20})
    if cerr:
        sections["comments"] = {"status": "failed", "error": cerr, "items": []}
    else:
        items = []
        for cm in (comments or [])[:10]:
            if isinstance(cm, dict):
                items.append({
                    "user": _user(cm),
                    "created_at": cm.get("created_at"),
                    "url": cm.get("html_url"),
                    "excerpt": _excerpt(cm.get("body"), 400),
                })
        sections["comments"] = {"status": "ok", "total": len(comments or []), "items": items}

    timeline, terr = _get_or_none(f"{base}/issues/{number}/timeline", {"per_page": 50})
    if terr:
        sections["timeline"] = {"status": "failed", "error": terr, "items": []}
    else:
        keep = {"cross-referenced", "connected", "disconnected", "closed", "reopened",
                "labeled", "unlabeled", "referenced", "merged", "converted_to_discussion"}
        items = []
        for ev in (timeline or []):
            if not isinstance(ev, dict):
                continue
            evname = ev.get("event")
            if evname not in keep:
                continue
            src = ((ev.get("source") or {}).get("issue") or {})
            items.append({
                "event": evname,
                "created_at": ev.get("created_at"),
                "actor": ((ev.get("actor") or {}).get("login")),
                "label": (ev.get("label") or {}).get("name"),
                "source_number": src.get("number"),
                "source_title": src.get("title"),
                "source_url": src.get("html_url"),
            })
            if len(items) >= 15:
                break
        sections["timeline"] = {"status": "ok", "items": items}

    if kind == "pr":
        files, ferr = _get_or_none(f"{base}/pulls/{number}/files", {"per_page": 30})
        if ferr:
            sections["files"] = {"status": "failed", "error": ferr, "items": []}
        else:
            items = []
            for f in (files or [])[:30]:
                if isinstance(f, dict):
                    items.append({
                        "filename": f.get("filename"),
                        "status": f.get("status"),
                        "additions": f.get("additions"),
                        "deletions": f.get("deletions"),
                    })
            sections["files"] = {"status": "ok", "total": len(files or []), "items": items}

        commits, cerr2 = _get_or_none(f"{base}/pulls/{number}/commits", {"per_page": 20})
        if cerr2:
            sections["commits"] = {"status": "failed", "error": cerr2, "items": []}
        else:
            items = []
            for cm in (commits or [])[:20]:
                if isinstance(cm, dict):
                    msg = ((cm.get("commit") or {}).get("message") or "").splitlines()[0] if (cm.get("commit") or {}).get("message") else ""
                    items.append({
                        "sha": str(cm.get("sha") or "")[:7],
                        "message": msg,
                        "author": (((cm.get("commit") or {}).get("author") or {}).get("username")
                                   or ((cm.get("commit") or {}).get("author") or {}).get("name")),
                    })
            sections["commits"] = {"status": "ok", "total": len(commits or []), "items": items}

        reviews, rerr = _get_or_none(f"{base}/pulls/{number}/reviews", {"per_page": 20})
        if rerr:
            sections["reviews"] = {"status": "failed", "error": rerr, "items": []}
        else:
            items = []
            for rv in (reviews or [])[:10]:
                if isinstance(rv, dict):
                    items.append({
                        "user": _user(rv),
                        "state": rv.get("state"),
                        "submitted_at": rv.get("submitted_at"),
                        "url": rv.get("html_url"),
                        "excerpt": _excerpt(rv.get("body"), 400),
                    })
            sections["reviews"] = {"status": "ok", "total": len(reviews or []), "items": items}

    linked = sorted({it["source_number"] for it in sections.get("timeline", {}).get("items", [])
                     if it.get("source_number") and it.get("event") in ("cross-referenced", "connected")})
    return {
        "repo": repo,
        "kind": kind,
        "number": number,
        "detail": out_detail,
        "linked_issues": linked,
        "sections": sections,
    }
