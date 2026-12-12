"""Offline rule catalogue shipped with the application."""
import json
from importlib.resources import files

from sqlalchemy import select

from .db import get_setting, session, set_setting
from .models import Rule
from .resources import validate_rule
from .vod import api_url

SEED_KEY = "bundled_rules_installed"


def documents():
    result = []
    for path in sorted(files("app").joinpath("builtin_rules").iterdir(), key=lambda p: p.name):
        if path.name.endswith(".json"):
            document = json.loads(path.read_text(encoding="utf-8"))
            validate_rule(document)
            result.append(document)
    return result


def matching_rule(rules, document):
    for rule in rules:
        if isinstance(rule.document, dict) and rule.document.get("catalog_id") == document["catalog_id"]:
            return rule
    for rule in rules:
        if isinstance(rule.document, dict) and rule.document.get("provider") == "maccms" and isinstance(rule.document.get("baseURL"), str):
            try:
                if api_url(rule.document.get("baseURL", "")) == api_url(document["baseURL"]):
                    return rule
            except ValueError:
                continue  # An invalid user rule remains editable in Settings.
    return None


def install(db, document, update=False):
    rules = list(db.scalars(select(Rule)))
    rule = matching_rule(rules, document)
    if rule:
        if update and rule.document.get("catalog_id") == document["catalog_id"]:
            # Keep local name, headers, and enabled state. Only explicit catalogue
            # updates replace shipped fields, and never change the stable Rule ID.
            rule.document = {**rule.document, **document, "name": rule.name}
        return rule
    if any(rule.name == document["name"] for rule in rules):
        raise ValueError("已有同名自定义规则，请先编辑或改名")
    rule = Rule(name=document["name"], document=document)
    db.add(rule)
    db.flush()
    return rule


def install_defaults():
    with session() as db:
        seen = set(get_setting(db, SEED_KEY).get("seen", []))
        for document in documents():
            identity = document["catalog_id"]
            if identity in seen:
                continue
            # A name collision must not overwrite user rules or block startup.
            rules = list(db.scalars(select(Rule)))
            if matching_rule(rules, document) or not any(r.name == document["name"] for r in rules):
                install(db, document)
            seen.add(identity)
        set_setting(db, SEED_KEY, {"seen": sorted(seen)})


def catalog():
    with session() as db:
        rules = list(db.scalars(select(Rule)))
    entries = []
    for document in documents():
        rule = matching_rule(rules, document)
        state = "available"
        if rule:
            state = "update_available" if (rule.document.get("catalog_id") == document["catalog_id"]
                and rule.document.get("version") != document["version"]) else "installed"
        elif any(r.name == document["name"] for r in rules):
            state = "name_conflict"
        entries.append({"id": document["catalog_id"], "name": document["name"], "version": document["version"],
            "base_url": document["baseURL"], "state": state, "installed_id": rule.id if rule else None,
            "installed_version": str(rule.document.get("version", "")) if rule else None})
    return {"entries": entries, "repository_url": "", "warning": ""}


def install_entry(identity):
    document = next((d for d in documents() if d["catalog_id"] == identity), None)
    if document is None:
        raise ValueError("该规则不在本地仓库中")
    with session() as db:
        return install(db, document, update=True)
