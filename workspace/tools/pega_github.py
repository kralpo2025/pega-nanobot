#!/usr/bin/env python3
"""GitHub repo review for Pega (Nanobot version).

Fetches facts about a public repo (description, stars, language, file tree,
README, recent commits) via the GitHub REST API — no token needed for
public repos; set GITHUB_TOKEN in the environment for a higher rate limit.
The agent forms the opinion from these facts; this script only gathers them.

Usage:
  python3 tools/pega_github.py owner/repo [--tree-depth 2]
  python3 tools/pega_github.py https://github.com/owner/repo
"""

from __future__ import annotations

import argparse
import json
import os
import re


def _headers() -> dict:
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    return headers


def review(repo: str) -> dict:
    import httpx

    m = re.search(r"github\.com/([^/]+/[^/#?]+)", repo)
    if m:
        repo = m.group(1).rstrip("/")
    owner, name = repo.split("/", 1)
    base = f"https://api.github.com/repos/{owner}/{name}"
    out: dict = {"repo": f"{owner}/{name}"}
    with httpx.Client(timeout=25, headers=_headers(), follow_redirects=True) as client:
        r = client.get(base)
        if r.status_code == 404:
            return {"ok": False, "error": f"repo {owner}/{name} not found"}
        r.raise_for_status()
        info = r.json()
        out.update({
            "ok": True,
            "description": info.get("description"),
            "stars": info.get("stargazers_count"),
            "forks": info.get("forks_count"),
            "language": info.get("language"),
            "open_issues": info.get("open_issues_count"),
            "license": (info.get("license") or {}).get("spdx_id"),
            "created_at": info.get("created_at"),
            "updated_at": info.get("updated_at"),
            "default_branch": info.get("default_branch"),
        })
        tree = client.get(f"{base}/git/trees/{info.get('default_branch') or 'main'}?recursive=1")
        if tree.status_code == 200:
            items = tree.json().get("tree", [])
            out["files_total"] = len(items)
            out["top_level"] = sorted({p["path"].split("/")[0] for p in items})[:40]
            code = [p["path"] for p in items if p["type"] == "blob"
                    and p["path"].endswith((".py", ".ts", ".tsx", ".js", ".go", ".rs", ".kt", ".java"))]
            out["code_files"] = len(code)
            out["code_sample"] = code[:30]
        readme = client.get(f"{base}/readme", headers={"Accept": "application/vnd.github.raw"})
        if readme.status_code == 200:
            out["readme_first_2000"] = readme.text[:2000]
        commits = client.get(f"{base}/commits?per_page=5")
        if commits.status_code == 200:
            out["recent_commits"] = [
                {"sha": c["sha"][:7], "message": (c["commit"].get("message") or "").splitlines()[0][:120],
                 "date": c["commit"]["author"].get("date")}
                for c in commits.json()
            ]
    return out


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("repo")
    args = p.parse_args()
    try:
        result = review(args.repo)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
