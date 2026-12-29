#!/usr/bin/env python3
"""Provider-agnostic REST & CLI adapters for Jira (Cloud v3 / Server v2), GitLab, and GitHub."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request

from .config import WatcherConfig, find_repo_root


class ProviderError(RuntimeError):
    """Raised when an upstream API or CLI call fails."""


def _http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict | list | None = None,
    timeout: int = 20,
) -> object:
    req_headers = {"Accept": "application/json", "User-Agent": "android-agentic-sdlc-watcher/1.0"}
    if headers:
        req_headers.update(headers)
    body_bytes: bytes | None = None
    if payload is not None:
        body_bytes = json.dumps(payload).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body_bytes, headers=req_headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:400]
        except Exception:
            pass
        raise ProviderError(f"HTTP {exc.code} {method} {url}: {err_body}") from exc
    except urllib.error.URLError as exc:
        raise ProviderError(f"Network error {method} {url}: {exc.reason}") from exc


def extract_adf_text(node: object) -> str:
    """Recursively flatten Atlassian Document Format (ADF) JSON or plain text into clean string."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(extract_adf_text(item) for item in node)
    if not isinstance(node, dict):
        return str(node)

    ntype = node.get("type", "")
    if ntype == "text":
        return str(node.get("text") or "")
    if ntype == "hardBreak":
        return "\n"
    if ntype == "inlineCard":
        attrs = node.get("attrs") or {}
        return str(attrs.get("url") or "")

    children_text = extract_adf_text(node.get("content") or [])
    if ntype in ("paragraph", "heading", "blockquote", "codeBlock", "listItem", "bulletList", "orderedList"):
        return children_text.rstrip("\n") + "\n"
    return children_text


def text_to_adf(text: str) -> dict:
    """Wrap plain text paragraphs into minimal Jira Cloud v3 ADF payload."""
    paragraphs = []
    for para in (text or "").split("\n\n"):
        clean = para.strip("\n")
        if not clean:
            continue
        paragraphs.append(
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": clean}],
            }
        )
    if not paragraphs:
        paragraphs.append({"type": "paragraph", "content": [{"type": "text", "text": ""}]})
    return {"type": "doc", "version": 1, "content": paragraphs}


class JiraClient:
    """Adapter supporting both Jira Cloud (REST v3, Basic Auth) and Jira Server/DC (REST v2, Bearer PAT)."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        email: str = "",
        api_version: str = "auto",
        http_fn=_http_json,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.email = email.strip()
        self._http = http_fn
        if api_version in ("2", "3"):
            self.api_version = api_version
        else:
            is_cloud = ".atlassian.net" in self.base_url.lower() or bool(self.email)
            self.api_version = "3" if is_cloud else "2"

    @classmethod
    def from_config(cls, cfg: WatcherConfig) -> JiraClient | None:
        base_url = os.environ.get(cfg.jira.base_url_env, "").strip()
        token = os.environ.get(cfg.jira.token_env, "").strip()
        email = os.environ.get(cfg.jira.email_env, "").strip()
        if not base_url or not token:
            return None
        return cls(base_url, token, email=email, api_version=cfg.jira.api_version)

    def _headers(self) -> dict[str, str]:
        if self.email:
            raw = f"{self.email}:{self.token}".encode("utf-8")
            b64 = base64.b64encode(raw).decode("ascii")
            return {"Authorization": f"Basic {b64}"}
        return {"Authorization": f"Bearer {self.token}"}

    def _normalize_issue(self, raw: dict) -> dict:
        key = str(raw.get("key") or "")
        fields = raw.get("fields") if isinstance(raw.get("fields"), dict) else {}
        desc = extract_adf_text(fields.get("description")).strip()
        itype = (fields.get("issuetype") or {}).get("name") or "Task"
        status = (fields.get("status") or {}).get("name") or ""
        priority = (fields.get("priority") or {}).get("name") or ""
        reporter_obj = fields.get("reporter") or {}
        assignee_obj = fields.get("assignee") or {}
        return {
            "key": key,
            "summary": str(fields.get("summary") or "").strip(),
            "description": desc,
            "issue_type": str(itype),
            "status": str(status),
            "priority": str(priority),
            "updated": str(fields.get("updated") or ""),
            "reporter": str(reporter_obj.get("displayName") or reporter_obj.get("emailAddress") or ""),
            "assignee": str(assignee_obj.get("displayName") or assignee_obj.get("emailAddress") or ""),
            "url": f"{self.base_url}/browse/{key}" if key else self.base_url,
        }

    def fetch_assigned_issues(self, jql: str, max_results: int = 20) -> list[dict]:
        fields = "summary,description,issuetype,status,priority,updated,reporter,assignee"
        params = urllib.parse.urlencode({"jql": jql, "maxResults": max_results, "fields": fields})
        primary_path = (
            f"/rest/api/3/search/jql?{params}"
            if self.api_version == "3"
            else f"/rest/api/2/search?{params}"
        )
        try:
            res = self._http("GET", f"{self.base_url}{primary_path}", headers=self._headers())
        except ProviderError:
            if self.api_version == "3":
                fallback = f"/rest/api/3/search?{params}"
                res = self._http("GET", f"{self.base_url}{fallback}", headers=self._headers())
            else:
                raise
        issues = res.get("issues") if isinstance(res, dict) else []
        return [self._normalize_issue(item) for item in (issues or []) if isinstance(item, dict)]

    def get_issue(self, key: str) -> dict:
        url = f"{self.base_url}/rest/api/{self.api_version}/issue/{urllib.parse.quote(key.strip())}"
        res = self._http("GET", url, headers=self._headers())
        return self._normalize_issue(res if isinstance(res, dict) else {})

    def add_comment(self, key: str, body: str) -> dict:
        url = f"{self.base_url}/rest/api/{self.api_version}/issue/{urllib.parse.quote(key.strip())}/comment"
        payload = {"body": text_to_adf(body) if self.api_version == "3" else body}
        res = self._http("POST", url, headers=self._headers(), payload=payload)
        return res if isinstance(res, dict) else {}

    def reassign_issue(self, key: str, assignee: str) -> None:
        url = f"{self.base_url}/rest/api/{self.api_version}/issue/{urllib.parse.quote(key.strip())}/assignee"
        payload = {"accountId": assignee} if self.api_version == "3" else {"name": assignee}
        self._http("PUT", url, headers=self._headers(), payload=payload)


REMOTE_SSH_RE = re.compile(r"^(?:ssh://)?git@(?P<host>[^:/]+)[:/](?P<path>.+?)(?:\.git)?$")
REMOTE_HTTP_RE = re.compile(r"^https?://(?:[^@/]+@)?(?P<host>[^/]+)/(?P<path>.+?)(?:\.git)?$")


def parse_git_remote(remote_url: str, provider_hint: str = "auto") -> dict | None:
    """Extract provider ('gitlab' | 'github'), host, and project path from a git remote URL."""
    raw = (remote_url or "").strip()
    if not raw:
        return None
    m = REMOTE_SSH_RE.match(raw) or REMOTE_HTTP_RE.match(raw)
    if not m:
        return None
    host = m.group("host").strip().lower()
    proj_path = m.group("path").strip().strip("/")
    if proj_path.endswith(".git"):
        proj_path = proj_path[:-4]

    if provider_hint in ("gitlab", "github"):
        provider = provider_hint
    elif "github" in host:
        provider = "github"
    else:
        provider = "gitlab"

    parts = proj_path.split("/")
    owner = "/".join(parts[:-1]) if len(parts) >= 2 else ""
    repo = parts[-1] if parts else ""
    return {
        "provider": provider,
        "host": host,
        "project_path": proj_path,
        "owner": owner,
        "repo": repo,
    }


def detect_git_remote(repo_root: Path, provider_hint: str = "auto") -> dict | None:
    res = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return None
    return parse_git_remote(res.stdout.strip(), provider_hint=provider_hint)


class GitLabClient:
    """GitLab Merge Request & Discussion adapter (REST API v4 + `glab api` fallback)."""

    def __init__(
        self,
        host: str,
        project_path: str,
        *,
        token: str = "",
        base_url: str = "",
        http_fn=_http_json,
    ) -> None:
        self.host = host
        self.project_path = project_path
        self.encoded_project = urllib.parse.quote(project_path, safe="")
        self.api_root = (base_url.rstrip("/") if base_url else f"https://{host}") + "/api/v4"
        self.token = token.strip()
        self._http = http_fn

    def _request(self, method: str, endpoint: str, payload: dict | None = None) -> object:
        ep = endpoint if endpoint.startswith("/") else f"/{endpoint}"
        if self.token:
            return self._http(
                method,
                f"{self.api_root}{ep}",
                headers={"PRIVATE-TOKEN": self.token},
                payload=payload,
            )
        glab = shutil.which("glab")
        if not glab:
            raise ProviderError("Missing GITLAB_TOKEN and `glab` CLI is not installed.")
        cmd = [glab, "api", ep.lstrip("/"), "-X", method.upper(), "--hostname", self.host]
        stdin_text = None
        if payload is not None:
            cmd.extend(["--input", "-"])
            stdin_text = json.dumps(payload)
        res = subprocess.run(cmd, input=stdin_text, capture_output=True, text=True)
        if res.returncode != 0:
            raise ProviderError(f"glab api failed ({res.returncode}): {res.stderr.strip()}")
        out = res.stdout.strip()
        return json.loads(out) if out else {}

    def get_current_user(self) -> str:
        res = self._request("GET", "/user")
        return str((res or {}).get("username") or "") if isinstance(res, dict) else ""

    def list_my_open_mrs(self) -> list[dict]:
        ep = f"/projects/{self.encoded_project}/merge_requests?state=opened&scope=created_by_me&per_page=30"
        res = self._request("GET", ep)
        if not isinstance(res, list):
            return []
        mrs = []
        for item in res:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "")
            is_draft = bool(item.get("draft") or item.get("work_in_progress") or title.lower().startswith("draft:"))
            mrs.append(
                {
                    "mr_id": str(item.get("iid") or ""),
                    "title": title,
                    "source_branch": str(item.get("source_branch") or ""),
                    "target_branch": str(item.get("target_branch") or ""),
                    "draft": is_draft,
                    "url": str(item.get("web_url") or ""),
                    "author": str((item.get("author") or {}).get("username") or ""),
                    "updated_at": str(item.get("updated_at") or ""),
                }
            )
        return mrs

    def fetch_discussions(self, mr_id: str) -> list[dict]:
        ep = f"/projects/{self.encoded_project}/merge_requests/{urllib.parse.quote(str(mr_id))}/discussions?per_page=100"
        res = self._request("GET", ep)
        if not isinstance(res, list):
            return []
        threads = []
        for disc in res:
            if not isinstance(disc, dict):
                continue
            raw_notes = [n for n in (disc.get("notes") or []) if isinstance(n, dict)]
            resolvable_notes = [n for n in raw_notes if n.get("resolvable")]
            is_resolved = bool(resolvable_notes) and all(bool(n.get("resolved")) for n in resolvable_notes)
            first_pos = next((n.get("position") for n in raw_notes if isinstance(n.get("position"), dict)), {}) or {}
            file_path = str(first_pos.get("new_path") or first_pos.get("old_path") or "")
            line_no = first_pos.get("new_line") or first_pos.get("old_line")
            notes = [
                {
                    "id": str(n.get("id") or ""),
                    "author": str((n.get("author") or {}).get("username") or ""),
                    "author_email": "",
                    "body": str(n.get("body") or ""),
                    "updated_at": str(n.get("updated_at") or n.get("created_at") or ""),
                    "system": bool(n.get("system", False)),
                }
                for n in raw_notes
            ]
            threads.append(
                {
                    "discussion_id": str(disc.get("id") or ""),
                    "resolved": is_resolved,
                    "is_blocking": bool(resolvable_notes) and not is_resolved,
                    "review_state": "",
                    "file_path": file_path,
                    "line": int(line_no) if isinstance(line_no, int) else None,
                    "notes": notes,
                }
            )
        return threads

    def create_mr(
        self,
        *,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
        draft: bool = True,
    ) -> dict:
        clean_title = title.strip()
        if draft and not clean_title.lower().startswith("draft:"):
            clean_title = f"Draft: {clean_title}"
        payload = {
            "source_branch": source_branch,
            "target_branch": target_branch,
            "title": clean_title,
            "description": description,
        }
        res = self._request("POST", f"/projects/{self.encoded_project}/merge_requests", payload=payload)
        d = res if isinstance(res, dict) else {}
        return {
            "mr_id": str(d.get("iid") or ""),
            "title": str(d.get("title") or clean_title),
            "url": str(d.get("web_url") or ""),
            "draft": draft,
            "source_branch": source_branch,
            "target_branch": target_branch,
        }

    def reply_to_discussion(self, mr_id: str, discussion_id: str, body: str) -> dict:
        ep = (
            f"/projects/{self.encoded_project}/merge_requests/"
            f"{urllib.parse.quote(str(mr_id))}/discussions/{urllib.parse.quote(str(discussion_id))}/notes"
        )
        res = self._request("POST", ep, payload={"body": body})
        return res if isinstance(res, dict) else {}


class GitHubClient:
    """GitHub Pull Request & Review Thread adapter (REST API v3 + `gh api` fallback)."""

    def __init__(
        self,
        host: str,
        owner: str,
        repo: str,
        *,
        token: str = "",
        api_url: str = "",
        http_fn=_http_json,
    ) -> None:
        self.host = host
        self.owner = owner
        self.repo = repo
        if api_url:
            self.api_root = api_url.rstrip("/")
        elif host == "github.com":
            self.api_root = "https://api.github.com"
        else:
            self.api_root = f"https://{host}/api/v3"
        self.token = token.strip()
        self._http = http_fn

    def _request(self, method: str, endpoint: str, payload: dict | None = None) -> object:
        ep = endpoint if endpoint.startswith("/") else f"/{endpoint}"
        if self.token:
            return self._http(
                method,
                f"{self.api_root}{ep}",
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Accept": "application/vnd.github+json",
                },
                payload=payload,
            )
        gh = shutil.which("gh")
        if not gh:
            raise ProviderError("Missing GITHUB_TOKEN and `gh` CLI is not installed.")
        cmd = [gh, "api", ep, "-X", method.upper()]
        if self.host != "github.com":
            cmd.extend(["--hostname", self.host])
        stdin_text = None
        if payload is not None:
            cmd.extend(["--input", "-"])
            stdin_text = json.dumps(payload)
        res = subprocess.run(cmd, input=stdin_text, capture_output=True, text=True)
        if res.returncode != 0:
            raise ProviderError(f"gh api failed ({res.returncode}): {res.stderr.strip()}")
        out = res.stdout.strip()
        return json.loads(out) if out else {}

    def get_current_user(self) -> str:
        res = self._request("GET", "/user")
        return str((res or {}).get("login") or "") if isinstance(res, dict) else ""

    def list_my_open_mrs(self, current_user: str = "") -> list[dict]:
        me = (current_user or self.get_current_user()).strip().lower()
        ep = f"/repos/{self.owner}/{self.repo}/pulls?state=open&per_page=30"
        res = self._request("GET", ep)
        if not isinstance(res, list):
            return []
        prs = []
        for item in res:
            if not isinstance(item, dict):
                continue
            author = str((item.get("user") or {}).get("login") or "")
            if me and author.lower() != me:
                continue
            prs.append(
                {
                    "mr_id": str(item.get("number") or ""),
                    "title": str(item.get("title") or ""),
                    "source_branch": str((item.get("head") or {}).get("ref") or ""),
                    "target_branch": str((item.get("base") or {}).get("ref") or ""),
                    "draft": bool(item.get("draft", False)),
                    "url": str(item.get("html_url") or ""),
                    "author": author,
                    "updated_at": str(item.get("updated_at") or ""),
                }
            )
        return prs

    def fetch_discussions(self, mr_id: str) -> list[dict]:
        num = urllib.parse.quote(str(mr_id))
        reviews = self._request("GET", f"/repos/{self.owner}/{self.repo}/pulls/{num}/reviews?per_page=100")
        review_states: dict[str, str] = {}
        threads: list[dict] = []

        if isinstance(reviews, list):
            for rv in reviews:
                if not isinstance(rv, dict):
                    continue
                author = str((rv.get("user") or {}).get("login") or "")
                state = str(rv.get("state") or "").upper()
                if author and state in ("CHANGES_REQUESTED", "APPROVED", "COMMENTED"):
                    review_states[author] = state
                body = str(rv.get("body") or "").strip()
                if body:
                    rv_id = str(rv.get("id") or "")
                    threads.append(
                        {
                            "discussion_id": f"rv-{rv_id}",
                            "resolved": False,
                            "is_blocking": state == "CHANGES_REQUESTED",
                            "review_state": state,
                            "file_path": "",
                            "line": None,
                            "notes": [
                                {
                                    "id": rv_id,
                                    "author": author,
                                    "author_email": "",
                                    "body": body,
                                    "updated_at": str(rv.get("submitted_at") or ""),
                                    "system": False,
                                }
                            ],
                        }
                    )

        # Inline review comments grouped by root comment ID
        r_comments = self._request("GET", f"/repos/{self.owner}/{self.repo}/pulls/{num}/comments?per_page=100")
        grouped: dict[str, dict] = {}
        if isinstance(r_comments, list):
            for c in r_comments:
                if not isinstance(c, dict):
                    continue
                cid = str(c.get("id") or "")
                root_id = str(c.get("in_reply_to_id") or cid)
                author = str((c.get("user") or {}).get("login") or "")
                grp = grouped.setdefault(
                    root_id,
                    {
                        "discussion_id": f"rc-{root_id}",
                        "resolved": False,
                        "is_blocking": review_states.get(author) == "CHANGES_REQUESTED",
                        "review_state": review_states.get(author, ""),
                        "file_path": str(c.get("path") or ""),
                        "line": c.get("line") or c.get("original_line"),
                        "notes": [],
                    },
                )
                grp["notes"].append(
                    {
                        "id": cid,
                        "author": author,
                        "author_email": "",
                        "body": str(c.get("body") or ""),
                        "updated_at": str(c.get("updated_at") or c.get("created_at") or ""),
                        "system": False,
                    }
                )
        threads.extend(grouped.values())

        # Top-level issue comments on the PR
        i_comments = self._request("GET", f"/repos/{self.owner}/{self.repo}/issues/{num}/comments?per_page=100")
        if isinstance(i_comments, list):
            for ic in i_comments:
                if not isinstance(ic, dict):
                    continue
                icid = str(ic.get("id") or "")
                author = str((ic.get("user") or {}).get("login") or "")
                threads.append(
                    {
                        "discussion_id": f"ic-{icid}",
                        "resolved": False,
                        "is_blocking": False,
                        "review_state": review_states.get(author, ""),
                        "file_path": "",
                        "line": None,
                        "notes": [
                            {
                                "id": icid,
                                "author": author,
                                "author_email": "",
                                "body": str(ic.get("body") or ""),
                                "updated_at": str(ic.get("updated_at") or ic.get("created_at") or ""),
                                "system": False,
                            }
                        ],
                    }
                )
        return threads

    def create_mr(
        self,
        *,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
        draft: bool = True,
    ) -> dict:
        payload = {
            "head": source_branch,
            "base": target_branch,
            "title": title.strip(),
            "body": description,
            "draft": bool(draft),
        }
        res = self._request("POST", f"/repos/{self.owner}/{self.repo}/pulls", payload=payload)
        d = res if isinstance(res, dict) else {}
        return {
            "mr_id": str(d.get("number") or ""),
            "title": str(d.get("title") or title.strip()),
            "url": str(d.get("html_url") or ""),
            "draft": bool(d.get("draft", draft)),
            "source_branch": source_branch,
            "target_branch": target_branch,
        }

    def reply_to_discussion(self, mr_id: str, discussion_id: str, body: str) -> dict:
        num = urllib.parse.quote(str(mr_id))
        disc = str(discussion_id)
        if disc.startswith("rc-"):
            comment_id = urllib.parse.quote(disc[3:])
            ep = f"/repos/{self.owner}/{self.repo}/pulls/{num}/comments/{comment_id}/replies"
            res = self._request("POST", ep, payload={"body": body})
        else:
            ep = f"/repos/{self.owner}/{self.repo}/issues/{num}/comments"
            res = self._request("POST", ep, payload={"body": body})
        return res if isinstance(res, dict) else {}


def build_git_host_client(
    cfg: WatcherConfig,
    repo_root: Path | None = None,
) -> GitLabClient | GitHubClient | None:
    """Auto-detect GitLab vs GitHub from `origin` remote and instantiate the matching client."""
    root = find_repo_root(repo_root or cfg.repo_root)
    remote = detect_git_remote(root, provider_hint=cfg.git_host.provider)
    if not remote:
        return None
    if remote["provider"] == "github":
        token = os.environ.get(cfg.git_host.github_token_env, "").strip()
        api_url = os.environ.get(cfg.git_host.github_api_url_env, "").strip()
        return GitHubClient(
            remote["host"],
            remote["owner"],
            remote["repo"],
            token=token,
            api_url=api_url,
        )
    token = os.environ.get(cfg.git_host.gitlab_token_env, "").strip()
    base_url = os.environ.get(cfg.git_host.gitlab_url_env, "").strip()
    return GitLabClient(
        remote["host"],
        remote["project_path"],
        token=token,
        base_url=base_url,
    )
