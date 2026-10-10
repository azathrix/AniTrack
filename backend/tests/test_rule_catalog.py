import pytest
import respx

from app.db import session
from app.models import Downloader, Rule
from app.security import decrypt

INDEX = "https://raw.githubusercontent.com/Predidit/KazumiRules/main/index.json"
RULE_URL = INDEX.replace("index.json", "fixture.json")


def document(name="fixture", version="1"):
    return {"name": name, "version": version, "baseURL": "https://source.test",
        "searchURL": "https://source.test/search?q=@keyword", "searchList": "//article",
        "searchName": "//a", "searchResult": "//a", "chapterRoads": "//section", "chapterResult": "//a"}


@respx.mock
def test_catalog_install_update_and_cache(client):
    index = respx.get(INDEX).respond(200, json=[{"name": "fixture", "version": "1"}, {"name": "old", "deprecated": True}])
    source = respx.get(RULE_URL).respond(200, json=document())
    catalog = client.get("/api/v1/rules/catalog").json()
    assert len(catalog["entries"]) == 1
    assert catalog["entries"][0]["state"] == "available"
    installed = client.post("/api/v1/rules/catalog/install", json={"name": "fixture"})
    assert installed.status_code == 200, installed.text
    identity = installed.json()["id"]
    assert installed.json()["source_url"] == RULE_URL
    assert client.get("/api/v1/rules/catalog").json()["entries"][0]["state"] == "installed"
    assert index.call_count == 1
    client.put(f"/api/v1/rules/{identity}", json={"enabled": False})
    index.respond(200, json=[{"name": "fixture", "version": "2"}])
    source.respond(200, json=document(version="2"))
    assert client.get("/api/v1/rules/catalog?refresh=true").json()["entries"][0]["state"] == "update_available"
    updated = client.post("/api/v1/rules/catalog/install", json={"name": "fixture"}).json()
    assert updated["id"] == identity and updated["enabled"] is False
    assert updated["document"]["version"] == "2"
    assert len(client.get("/api/v1/rules").json()) == 1
    index.respond(503)
    stale = client.get("/api/v1/rules/catalog?refresh=true")
    assert stale.status_code == 200 and stale.json()["warning"]
    assert stale.json()["entries"][0]["state"] == "installed"


@respx.mock
def test_catalog_preserves_custom_rule_and_rejects_wrong_identity(client):
    respx.get(INDEX).respond(200, json=[{"name": "fixture", "version": "1"}])
    source = respx.get(RULE_URL).respond(200, json=document())
    custom = client.post("/api/v1/rules", json={"document": document(version="custom")}).json()
    assert client.get("/api/v1/rules/catalog").json()["entries"][0]["state"] == "name_conflict"
    assert client.post("/api/v1/rules/catalog/install", json={"name": "fixture"}).status_code == 400
    assert client.get("/api/v1/rules").json()[0]["document"]["version"] == "custom"
    renamed = client.put(f"/api/v1/rules/{custom['id']}", json={"document": document("local")})
    assert renamed.json()["name"] == "local"
    assert renamed.json()["id"] == custom["id"]
    source.respond(200, json=document("unexpected"))
    bad = client.post("/api/v1/rules/catalog/install", json={"name": "fixture"})
    assert bad.status_code == 400 and "不一致" in bad.text
    assert len(client.get("/api/v1/rules").json()) == 1


@respx.mock
def test_custom_url_blob_import_and_remote_errors(client):
    route = respx.get("https://raw.githubusercontent.com/example/rules/main/test.json").respond(200, json=document())
    url = "https://github.com/example/rules/blob/main/test.json"
    imported = client.post("/api/v1/rules", json={"source_url": url})
    assert imported.status_code == 200
    assert imported.json()["source_url"] == str(route.calls[0].request.url)
    route.respond(200, text="<html>not a rule</html>")
    assert client.post("/api/v1/rules", json={"source_url": url}).status_code == 400
    route.respond(200, content=b"x" * (4 * 1024 * 1024 + 1))
    too_large = client.post("/api/v1/rules", json={"source_url": url})
    assert too_large.status_code == 400 and "4 MB" in too_large.text
    assert client.get("/api/v1/rules").json()[0]["document"] == document()


@pytest.mark.parametrize("value", [[], {"name": "bad"}, {**document(), "searchList": "[broken"},
    {**document(), "searchMode": "api", "searchApiConfig": []}])
def test_invalid_custom_rules_do_not_save(client, value):
    response = client.post("/api/v1/rules", json={"document": value})
    assert response.status_code == 400
    assert client.get("/api/v1/rules").json() == []


def test_old_invalid_rule_remains_editable(client):
    with session() as db:
        rule = Rule(name="old", document={"name": "old", "baseURL": "https://source.test"})
        db.add(rule)
    response = client.get("/api/v1/rules")
    assert response.status_code == 200
    value = response.json()[0]
    assert "需要修正" in value["capabilities"]["warnings"][0]
    assert client.put(f"/api/v1/rules/{value['id']}", json={"document": document("old")}).status_code == 200


def test_downloader_can_remove_last_mapping_without_losing_credentials(client, environment):
    data = {"name": "mapping-test", "kind": "aria2", "url": "http://nas.test:6800",
        "credentials": {"token": "keep-this"}, "options": {"save_path": "/downloads", "archive_policy": "immediate",
        "path_mappings": [{"remote": "/downloads", "local": str(environment / "media")}]}}
    created = client.post("/api/v1/downloaders", json=data)
    assert created.status_code == 200
    identity = created.json()["id"]
    data["credentials"] = {}
    data["options"]["path_mappings"] = []
    assert client.put(f"/api/v1/downloaders/{identity}", json=data).status_code == 200
    saved = client.get("/api/v1/downloaders").json()[0]
    assert saved["options"]["path_mappings"] == []
    assert saved["options"]["save_path"] == "/downloads"
    assert saved["credentials_configured"]
    with session() as db:
        assert decrypt(db.get(Downloader, identity).credentials) == {"token": "keep-this"}
