"""Synthetic contracts through the real private app and GraphEngine storage."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from test_async_graph_concurrency import _load_graph_engine


@pytest.fixture
def lane(tmp_path, monkeypatch):
    graph = tmp_path / "graph"
    module = _load_graph_engine(monkeypatch, graph)
    import private_api as api
    tokens = {name: secrets.token_urlsafe(32) for name in ("a", "b", "publisher", "other")}
    credentials = [
        {"token_sha256": hashlib.sha256(token.encode()).hexdigest(),
         "namespace": "other" if name == "other" else "site",
         "role": "publisher" if name == "publisher" else "tenant",
         "tenant_id": None if name == "publisher" else ("a" if name == "other" else name)}
        for name, token in tokens.items()
    ]
    engine = module.GraphEngine()
    app = api.create_app(engine=engine, credentials=credentials)
    with TestClient(app) as client:
        yield api, module, engine, graph, client, credentials, tokens
    engine.close()


def headers(tokens, name="a"):
    return {"Authorization": "Bearer " + tokens[name]}


def event(request_id="create", expected_revision=0, summary="合成网关报修：无法读取状态；等待核验。"):
    return {"request_id": request_id, "expected_revision": expected_revision,
            "summary": summary, "evidence_refs": ["synthetic:gateway:1"]}


def method(content="建站方法：先确认目标，再按客户约束核验页面。", **overrides):
    return {"request_id": "publish", "expected_revision": 0, "content": content,
            "sha256": hashlib.sha256(content.encode()).hexdigest(), "visible_to": ["a"], **overrides}


def test_similar_records_tenant_identity_replay_cas_and_reopen(lane, monkeypatch):
    api, module, engine, graph, client, credentials, tokens = lane
    a, b = headers(tokens), headers(tokens, "b")
    first = client.put("/v1/events/repair-01", json=event(), headers=a)
    second = client.put("/v1/events/repair-02", json=event(), headers=a)
    assert first.status_code == second.status_code == 200
    assert first.json()["record_id"] != second.json()["record_id"]
    assert client.get("/v1/events/repair-01", headers=b).status_code == 404
    assert client.get("/v1/events/repair-01", headers=headers(tokens, "other")).status_code == 404
    # Same external number is a distinct record in a different authenticated tenant.
    assert client.put("/v1/events/repair-01", json=event(summary="租户B的独立摘要"), headers=b).status_code == 200
    assert client.get("/v1/events/repair-01", headers=a).json()["data"]["summary"] == event()["summary"]
    assert client.get("/v1/events/repair-01", headers=b).json()["data"]["summary"] == "租户B的独立摘要"
    assert len(engine.nodes) == 3
    changed = client.put("/v1/events/repair-01", json=event("update", 1, "合成问题已修复，待业务验收"), headers=a)
    assert changed.status_code == 200 and changed.json()["revision"] == 2
    assert client.put("/v1/events/repair-01", json=event("stale", 1), headers=a).status_code == 409
    assert client.put("/v1/events/repair-01", json=event(summary="同请求ID不同内容"), headers=a).status_code == 409
    # The original receipt survives an intervening update, not merely immediate replay.
    before = {p.name: p.read_bytes() for p in (graph / "nodes").glob("*.json")}
    replay = client.put("/v1/events/repair-01", json=event(), headers=a)
    assert replay.json() == first.json()
    assert before == {p.name: p.read_bytes() for p in (graph / "nodes").glob("*.json")}
    engine.close()
    reopened = module.GraphEngine()
    try:
        with TestClient(api.create_app(engine=reopened, credentials=credentials)) as again:
            assert again.put("/v1/events/repair-01", json=event(), headers=a).json() == first.json()
            assert again.get("/v1/events/repair-01", headers=a).json()["revision"] == 2
            assert again.get("/v1/events/repair-02", headers=a).json()["revision"] == 1
            assert again.get("/v1/events/repair-02", headers=b).status_code == 404
    finally:
        reopened.close()


def test_replay_conflict_is_atomic_under_concurrent_writers(lane):
    _, _, engine, _, client, _, tokens = lane
    a = headers(tokens)
    assert client.put("/v1/events/concurrent", json=event(), headers=a).status_code == 200
    def update(i):
        return client.put("/v1/events/concurrent", json=event(f"writer-{i}", 1, f"writer {i}"), headers=a)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(update, [1, 2]))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert client.get("/v1/events/concurrent", headers=a).json()["revision"] == 2
    assert len(engine.nodes) == 1


def test_concurrent_identical_create_and_post_commit_error_replay(lane, monkeypatch):
    _, _, engine, graph, client, _, tokens = lane
    a = headers(tokens)
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: client.put("/v1/events/replay", json=event(), headers=a), range(2)))
    assert all(r.status_code == 200 for r in replies)
    assert replies[0].json() == replies[1].json()
    real_update = engine._update_single_embedding
    def fail_after_file_commit(_node_id):
        raise OSError("synthetic cache failure after authoritative file commit")
    monkeypatch.setattr(engine, "_update_single_embedding", fail_after_file_commit)
    assert client.put("/v1/events/post-commit", json=event(), headers=a).status_code == 503
    monkeypatch.setattr(engine, "_update_single_embedding", real_update)
    replay = client.put("/v1/events/post-commit", json=event(), headers=a)
    assert replay.status_code == 200 and replay.json()["revision"] == 1
    assert len(engine.nodes) == len(list((graph / "nodes").glob("*.json"))) == 2


def test_failed_native_save_does_not_publish_new_memory_or_replay(lane, monkeypatch):
    _, _, engine, graph, client, _, tokens = lane
    a = headers(tokens)
    original = client.put("/v1/events/save-error", json=event(), headers=a).json()
    before = {p.name: p.read_bytes() for p in (graph / "nodes").glob("*.json")}
    real_save = engine._save_node
    def fail(_node):
        raise OSError("synthetic disk error")
    monkeypatch.setattr(engine, "_save_node", fail)
    assert client.put("/v1/events/save-error", json=event("update", 1, "should not persist"), headers=a).status_code == 503
    assert client.get("/v1/events/save-error", headers=a).json()["revision"] == original["revision"]
    assert before == {p.name: p.read_bytes() for p in (graph / "nodes").glob("*.json")}
    monkeypatch.setattr(engine, "_save_node", real_save)
    retry = client.put("/v1/events/save-error", json=event("update", 1, "should not persist"), headers=a)
    assert retry.status_code == 200 and retry.json()["revision"] == 2


def test_method_versions_integrity_grants_withdrawal_and_cold_restore(lane, tmp_path, monkeypatch):
    api, _, engine, graph, client, credentials, tokens = lane
    a, b, pub = headers(tokens), headers(tokens, "b"), headers(tokens, "publisher")
    v1 = "/v1/methods/site-design/versions/v1"
    v2 = "/v1/methods/site-design/versions/v2"
    assert client.put(v1, json=method(sha256="0" * 64), headers=pub).status_code == 422
    assert client.put(v1, json=method(), headers=a).status_code == 403
    first = client.put(v1, json=method(), headers=pub)
    assert first.status_code == 200
    assert client.get(v1, headers=a).json()["data"] == {"content": method()["content"]}
    assert client.get(v1, headers=b).status_code == 404
    assert client.get(v1, headers=headers(tokens, "other")).status_code == 404
    immutable = method("另一个方法不得覆盖原版本", request_id="edit", expected_revision=1)
    assert client.put(v1, json=immutable, headers=pub).status_code == 409
    assert client.put(v2, json=method("第二版：增加无障碍和交互验收。", visible_to=["a", "b"]), headers=pub).status_code == 200
    # Per-version grants can change; old authorization must not be cached.
    assert client.put(v1, json=method(request_id="revoke-a", expected_revision=1, visible_to=["b"]), headers=pub).status_code == 200
    assert client.get(v1, headers=a).status_code == 404
    assert client.get(v1, headers=b).status_code == 200
    assert client.put(v1, json=method(request_id="stale-acl", expected_revision=1), headers=pub).status_code == 409
    withdrawal = {"request_id": "withdraw", "expected_revision": 2}
    assert client.post(v1 + "/withdraw", json=withdrawal, headers=pub).status_code == 200
    assert client.get(v1, headers=b).status_code == 404
    assert client.get(v2, headers=b).status_code == 200
    assert client.put(v1, json=method(request_id="revive", expected_revision=3), headers=pub).status_code == 409
    # Replaying the old publish receipt never restores access or state.
    assert client.put(v1, json=method(), headers=pub).json() == first.json()
    assert client.get(v1, headers=b).status_code == 404
    engine.close()
    restored = tmp_path / "empty-restored"
    assert not restored.exists()
    shutil.copytree(graph, restored)
    module = _load_graph_engine(monkeypatch, restored)
    reopened = module.GraphEngine()
    try:
        with TestClient(api.create_app(engine=reopened, credentials=credentials)) as again:
            assert again.get(v1, headers=b).status_code == 404
            actual = again.get(v2, headers=b).json()
            assert actual["sha256"] == hashlib.sha256(actual["data"]["content"].encode()).hexdigest()
            assert again.post(v1 + "/withdraw", json=withdrawal, headers=pub).json()["revision"] == 3
            assert again.get(v1, headers=pub).json()["withdrawn"] is True
    finally:
        reopened.close()


def test_auth_spoofing_and_closed_legacy_exports(lane):
    _, _, _, _, client, _, tokens = lane
    assert client.get("/api/health/live").json() == {"status": "live"}
    assert client.get("/v1/events/one").status_code == 401
    assert client.get("/v1/events/one", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/v1/events/one", headers=[("Authorization", "Bearer " + tokens["a"]), ("Authorization", "Bearer " + tokens["b"])]).status_code == 401
    assert client.put("/v1/events/one", json=event(), headers=headers(tokens)).status_code == 200
    spoof = {**headers(tokens, "b"), "X-Tenant-Id": "a", "X-Namespace": "site", "X-Role": "publisher"}
    assert client.get("/v1/events/one?tenant_id=a", headers=spoof).status_code == 404
    bad = {**event(), "tenant_id": "a"}
    r = client.put("/v1/events/one", json=bad, headers=headers(tokens, "b"))
    assert r.status_code == 422 and r.json() == {"detail": "invalid_request"}
    assert client.get("/v1/events/one", headers=headers(tokens, "publisher")).status_code == 403
    for path in ("/api/nodes", "/api/graph", "/api/route", "/api/activity", "/api/audit/export",
                 "/api/handoff/pending", "/api/errors", "/api/stats", "/api/outbox", "/backup", "/logs",
                 "/docs", "/redoc", "/openapi.json"):
        assert client.get(path, headers=headers(tokens)).status_code == 404, path
        assert client.post(path, json={}, headers=headers(tokens)).status_code == 404, path
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers=headers(tokens)):
            pytest.fail("private API must have no graph websocket")
    assert client.get("/v1/events/one", headers=headers(tokens)).headers["Cache-Control"] == "no-store"


def test_integrity_and_capacity_fail_closed(lane, monkeypatch):
    api, _, engine, graph, client, _, tokens = lane
    a = headers(tokens)
    monkeypatch.setattr(api, "MAX_RECORD_BYTES", 1)
    assert client.put("/v1/events/capacity", json=event(), headers=a).status_code == 413
    assert len(engine.nodes) == 0
    monkeypatch.setattr(api, "MAX_RECORD_BYTES", 256 * 1024)
    assert client.put("/v1/events/integrity", json=event(), headers=a).status_code == 200
    node = next(iter(engine.nodes.values()))
    node.content.extra["private_record"]["data"]["summary"] = "corrupted fixture"
    assert client.get("/v1/events/integrity", headers=a).status_code == 503
    assert client.put("/v1/events/integrity", json=event(), headers=a).status_code == 503


def test_native_update_save_failure_retains_full_original_node(lane, monkeypatch):
    _, module, engine, graph, _, _, _ = lane
    original = engine.create_node(module.NodeCreate(id="DOC-failure-control", name="original", cluster="test",
        content=module.NodeContent(extra={"nested": {"value": 1}})))
    path = graph / "nodes" / "DOC-failure-control.json"
    before = path.read_bytes()
    def fail(_node):
        raise OSError("synthetic write failure")
    monkeypatch.setattr(engine, "_save_node", fail)
    with pytest.raises(OSError):
        engine.update_node(original.id, module.NodeUpdate(name="changed", content=module.NodeContent(extra={"nested": {"value": 2}}), expected_updated_at=original.updated_at))
    assert engine.get_node(original.id) == original
    assert path.read_bytes() == before


def test_factory_requires_explicit_configuration_and_closes_native_owner(lane, tmp_path, monkeypatch):
    api, module, engine, _, _, credentials, _ = lane
    engine.close()
    monkeypatch.delenv("THREECAN_PRIVATE_CREDENTIALS_FILE", raising=False)
    with pytest.raises(ValueError, match="private_credentials_file_required"):
        api.create_app()
    for invalid in ([], [credentials[0], credentials[0]], [{**credentials[0], "tenant_id": None}]):
        with pytest.raises(ValueError):
            api.create_app(credentials=invalid)
    monkeypatch.delenv("THREECAN_GRAPH_DIR", raising=False)
    with pytest.raises(ValueError, match="private_graph_dir_required"):
        with TestClient(api.create_app(credentials=credentials)):
            pass
    graph = tmp_path / "factory-graph"
    native = _load_graph_engine(monkeypatch, graph)
    monkeypatch.setitem(sys.modules, "graph_engine", native)
    config = tmp_path / "synthetic-credential-digests.json"
    config.write_text(json.dumps(credentials), encoding="utf-8")
    monkeypatch.setenv("THREECAN_PRIVATE_CREDENTIALS_FILE", str(config))
    app = api.create_app()
    with TestClient(app) as client:
        assert client.get("/api/health/live").status_code == 200
        assert app.state.engine._closed is False
    assert app.state.engine._closed is True
    reopened = native.GraphEngine()
    reopened.close()


def test_fresh_process_reads_committed_record_and_original_receipt(lane, tmp_path):
    api, _, engine, graph, client, credentials, tokens = lane
    a = headers(tokens)
    first = client.put("/v1/events/restart", json=event(), headers=a).json()
    assert client.put("/v1/events/restart", json=event("update", 1, "updated before exit"), headers=a).status_code == 200
    engine.close()
    config = tmp_path / "fresh-process-credentials.json"
    config.write_text(json.dumps(credentials), encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(Path(api.__file__).parent),
           "THREECAN_GRAPH_DIR": str(graph), "THREECAN_PRIVATE_CREDENTIALS_FILE": str(config),
           "THREECAN_EMBEDDING_BACKEND": "hashing", "THREECAN_RERANKER_MODE": "off",
           "THREECAN_RERANKER_WARMUP": "off", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
    script = '''
import json,sys
from fastapi.testclient import TestClient
from private_api import create_app
data=json.load(sys.stdin)
app=create_app()
with TestClient(app) as c:
    current=c.get('/v1/events/restart',headers=data['headers'])
    replay=c.put('/v1/events/restart',headers=data['headers'],json=data['event'])
    assert current.status_code==replay.status_code==200
    assert current.json()['revision']==2
    assert replay.json()==data['receipt']
assert app.state.engine._closed
print('FRESH_PROCESS_READ_REPLAY_AND_CLOSE_OK')
'''
    run = subprocess.run([sys.executable, "-B", "-c", script], input=json.dumps({"headers": a, "event": event(), "receipt": first}),
                         text=True, encoding="utf-8", capture_output=True, timeout=30, env=env)
    assert run.returncode == 0, run.stderr
    assert "FRESH_PROCESS_READ_REPLAY_AND_CLOSE_OK" in run.stdout
