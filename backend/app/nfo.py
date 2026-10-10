import os
from pathlib import Path
from xml.etree import ElementTree as ET

from defusedxml.ElementTree import parse


def read_nfo(path: Path) -> dict:
    if not path.exists():
        return {}
    if path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("NFO 超过 4 MB")
    root = parse(path).getroot()
    result = {k: root.findtext(k, "") for k in ["title", "originaltitle", "plot", "year", "season", "episode", "episodenumberend", "aired"]}
    result["ids"] = {n.get("type"): n.text for n in root.findall("uniqueid") if n.get("type") and n.text}
    for provider in ["tmdb", "tvdb", "imdb", "bangumi"]:
        if root.findtext(f"{provider}id"):
            result["ids"][provider] = root.findtext(f"{provider}id")
    return result


def write_nfo(path: Path, kind: str, fields: dict, ids: dict, original: Path | None = None):
    origin = path if path.exists() else original
    root = parse(origin).getroot() if origin and origin.exists() else ET.Element(kind)
    if root.tag != kind:
        raise ValueError(f"NFO 类型不一致：{path.name}")
    for key, value in fields.items():
        if value is None:
            continue
        for node in root.findall(key):
            root.remove(node)
        for entry in value if isinstance(value, list) else [value]:
            ET.SubElement(root, key).text = str(entry)
    for provider, value in ids.items():
        for node in list(root.findall("uniqueid")):
            if node.get("type") == provider:
                root.remove(node)
        ET.SubElement(root, "uniqueid", {"type": provider, "default": "true" if provider == "tmdb" else "false"}).text = str(value)
        for node in root.findall(f"{provider}id"):
            root.remove(node)
        ET.SubElement(root, f"{provider}id").text = str(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    ET.indent(root, space="  ")
    with temp.open("wb") as stream:
        ET.ElementTree(root).write(stream, encoding="utf-8", xml_declaration=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)

