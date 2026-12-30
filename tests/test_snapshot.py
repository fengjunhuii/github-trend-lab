"""snapshot 不可用仓跳过逻辑单测：404/403封锁/451 跳过，其余 403 仍致命。

背景（2026-12-16/12-21 事故）：池内仓库被官方封锁后 get_repo 抛异常杀死整次日报。
"""

from types import SimpleNamespace

import httpx
import pytest

from collector import snapshot
from collector.snapshot import collect_snapshots

CFG = SimpleNamespace(snapshot=SimpleNamespace(engine="rest", graphql_switch_threshold=3500))

BLOCK_BODY = {
    "message": "Repository access blocked",
    "block": {"reason": "tos", "created_at": "2026-12-21T20:42:05Z"},
}


def _status_error(status: int, body: dict | None = None) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "https://api.github.com/repos/o/r")
    resp = httpx.Response(status, request=req, json=body if body is not None else {})
    return httpx.HTTPStatusError(f"Client error '{status}'", request=req, response=resp)


def _repo(repo_id: int, name: str | None = None) -> dict:
    return {
        "id": repo_id,
        "full_name": name or f"o/r{repo_id}",
        "stargazers_count": 100,
        "forks_count": 1,
        "open_issues_count": 0,
        "owner": {"type": "User"},
        "description": None,
        "language": None,
        "topics": [],
        "created_at": "2026-01-01T00:00:00Z",
        "pushed_at": "2026-01-02T00:00:00Z",
    }


class FakeClient:
    """对齐 GitHubClient.get_repo 签名；按名字抛预设错误。"""

    def __init__(self, errors: dict[str, httpx.HTTPStatusError], repos: dict[str, dict]):
        self._errors = errors
        self._repos = repos
        self.core_used = 0
        self.search_used = 0

    def get_repo(self, name: str) -> dict:
        if name in self._errors:
            raise self._errors[name]
        return self._repos[name]


def _patch_storage(monkeypatch, captured: dict) -> None:
    monkeypatch.setattr(snapshot.storage, "latest_snapshot_before", lambda day: None)
    monkeypatch.setattr(
        snapshot.storage, "write_snapshots", lambda day, rows: captured.update(rows=rows)
    )
    monkeypatch.setattr(snapshot.storage, "save_pool", lambda pool: None)


def test_unavailable_repos_skipped(monkeypatch):
    errors = {
        "gone/404": _status_error(404),
        "banned/tos": _status_error(403, BLOCK_BODY),
        "legal/dmca": _status_error(451),
    }
    client = FakeClient(errors, {"ok/a": _repo(1, "ok/a")})
    pool = {
        "repos": [
            {"full_name": "gone/404", "repo_id": 10},
            {"full_name": "banned/tos", "repo_id": 11},
            {"full_name": "ok/a", "repo_id": None},
            {"full_name": "legal/dmca", "repo_id": 12},
        ]
    }
    captured: dict = {}
    _patch_storage(monkeypatch, captured)

    rows = collect_snapshots(client, CFG, pool=pool)

    assert [r["full_name"] for r in rows] == ["ok/a"]
    assert captured["rows"] == rows


def test_permission_403_still_raises(monkeypatch):
    """非封锁 403（权限等）不吞：保持 fail-fast。"""
    client = FakeClient({"o/r": _status_error(403, {"message": "Forbidden"})}, {})
    pool = {"repos": [{"full_name": "o/r", "repo_id": 1}]}
    captured: dict = {}
    _patch_storage(monkeypatch, captured)

    with pytest.raises(httpx.HTTPStatusError):
        collect_snapshots(client, CFG, pool=pool)
