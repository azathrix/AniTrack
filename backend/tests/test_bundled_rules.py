import copy

import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import bundled_rules
from app.db import session
from app.main import app
from app.models import Rule

pytestmark = pytest.mark.bundled_rules


@respx.mock
def test_defaults_install_offline_and_preserve_edits_after_restart(client):
    docs = bundled_rules.documents()
    assert len(docs) >= 4
    assert len({d["catalog_id"] for d in docs}) == len(docs)
    rules = client.get("/api/v1/rules").json()
    assert len(rules) == len(docs) and all(r["enabled"] for r in rules)
    catalogue = client.get("/api/v1/rules/catalog?kind=vod&refresh=true").json()
    assert all(e["state"] == "installed" for e in catalogue["entries"])
    first = rules[0]
    edited = {**first["document"], "name": "我的来源", "referer": "https://custom.test/", "baseURL": "https://changed.test/api"}
    assert client.put(f'/api/v1/rules/{first["id"]}', json={"enabled": False, "document": edited}).status_code == 200
    # A real second lifespan must neither duplicate rules nor restore defaults.
    with TestClient(app):
        pass
    after = client.get("/api/v1/rules").json()
    saved = next(r for r in after if r["id"] == first["id"])
    assert len(after) == len(rules)
    assert saved["enabled"] is False and saved["document"] == edited
    assert len(respx.calls) == 0


def test_upgrade_adopts_existing_api_without_replacing_identity(client, monkeypatch):
    doc = {"catalog_id": "vod/legacy", "provider": "maccms", "name": "旧来源", "version": "1", "baseURL": "https://legacy.test/api/"}
    legacy = {"provider": "maccms", "name": "自定义名称", "baseURL": "https://legacy.test/api", "headers": {"Referer": "https://legacy.test/"}}
    old = client.post("/api/v1/rules", json={"document": legacy}).json()
    client.put(f'/api/v1/rules/{old["id"]}', json={"enabled": False})
    monkeypatch.setattr(bundled_rules, "documents", lambda: [doc])
    bundled_rules.install_defaults()
    installed = client.post("/api/v1/rules/catalog/install", json={"kind": "vod", "id": doc["catalog_id"]}).json()
    assert installed["id"] == old["id"] and installed["document"] == legacy
    assert installed["enabled"] is False
    assert client.get("/api/v1/rules/catalog?kind=vod").json()["entries"][0]["state"] == "installed"


def test_new_default_installs_beside_invalid_legacy_rule(client, monkeypatch):
    with session() as db:
        db.add(Rule(name="损坏的旧规则", document={"provider": "maccms", "baseURL": None}))
    new = {"catalog_id": "vod/new", "provider": "maccms", "name": "新增规则", "version": "1", "baseURL": "https://new.test/api"}
    monkeypatch.setattr(bundled_rules, "documents", lambda: [new])
    bundled_rules.install_defaults()
    rules = client.get("/api/v1/rules").json()
    assert any(r["name"] == "新增规则" and r["enabled"] for r in rules)
    assert next(r for r in rules if r["name"] == "损坏的旧规则")["capabilities"]["warnings"]


def test_catalog_install_update_conflict_and_unknown_id(client, monkeypatch):
    docs = copy.deepcopy(bundled_rules.documents())
    first = docs[0]
    with session() as db:
        original = next(r for r in db.scalars(select(Rule)) if r.document["catalog_id"] == first["catalog_id"])
        original.enabled = False
        original.document = {**original.document, "headers": {"X-Custom": "keep"}}
        identity = original.id
    first["version"] = "2"
    monkeypatch.setattr(bundled_rules, "documents", lambda: docs)
    bundled_rules.install_defaults()
    entry = client.get("/api/v1/rules/catalog?kind=vod").json()["entries"][0]
    assert entry["state"] == "update_available"
    response = client.post("/api/v1/rules/catalog/install", json={"kind": "vod", "id": first["catalog_id"]})
    updated = response.json()
    assert updated["id"] == identity and updated["enabled"] is False
    assert updated["document"]["version"] == "2" and updated["document"]["headers"] == {"X-Custom": "keep"}
    new = {**first, "name": "新增", "catalog_id": "vod/new", "baseURL": "https://new.test/api"}
    docs.append(new)
    assert client.get("/api/v1/rules/catalog?kind=vod").json()["entries"][-1]["state"] == "available"
    added = client.post("/api/v1/rules/catalog/install", json={"kind": "vod", "id": "vod/new"}).json()
    assert added["enabled"] and added["document"] == new
    assert client.post("/api/v1/rules/catalog/install", json={"kind": "vod", "id": "vod/new"}).json()["id"] == added["id"]
    docs.append({**new, "catalog_id": "vod/conflict", "baseURL": "https://other.test/api"})
    bundled_rules.install_defaults()  # Name collision is safe even during upgrade.
    assert client.get("/api/v1/rules/catalog?kind=vod").json()["entries"][-1]["state"] == "name_conflict"
    assert client.post("/api/v1/rules/catalog/install", json={"kind": "vod", "id": "vod/conflict"}).status_code == 400
    assert client.post("/api/v1/rules/catalog/install", json={"kind": "vod", "id": "../../private"}).status_code == 400
    assert client.get("/api/v1/rules/catalog?kind=bad").status_code == 422


@respx.mock
def test_unified_import_supports_remote_lists_and_single_rule_files(client):
    respx.get("https://custom.test/rules.json").respond(200, json={"sources": [{"name": "共享规则", "url": "https://custom.test/api"}]})
    imported = client.post("/api/v1/rules", json={"source_url": "https://custom.test/rules.json"}).json()
    assert imported["installed"] == ["共享规则"] and imported["imported"]
    rule = {"provider": "maccms", "name": "本地文件", "baseURL": "https://file.test/api"}
    assert client.post("/api/v1/rules", json={"document": rule}).json()["document"] == rule
