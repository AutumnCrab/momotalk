"""Registered UI roster is authoritative; orphan prompt files are never auto-registered."""
import json
import re
from pathlib import Path
from momotalk.paths import get_base_dir

DEFAULT_GROUPS = {'abydos': ['shiroko', 'hoshino', 'serika', 'ayane', 'nonomi', 'kuroko'], 'problem_solver68': ['aru', 'mutsuki', 'kayoko', 'haruka'], 'game_development': ['momoi', 'midori', 'yuzu', 'aris', 'kei'], 'prefect_team': ['hina', 'ako', 'iori', 'chinatsu']}

def valid_key(key):
    return isinstance(key, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key) is not None


def roster(project=None):
    path = Path(project or get_base_dir()) / "data" / "dialogues.json"
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    chars = data.get("characters", {})
    if not isinstance(chars, dict):
        raise ValueError("dialogues.characters must be an object")
    return chars


def registered_keys(project=None):
    return list(roster(project))


def display_names(project=None):
    return {k: v.get("name", k) for k, v in roster(project).items()}


def groups(project=None):
    path = Path(project or get_base_dir()) / "data" / "student_groups.json"
    if not path.exists():
        return {k: list(v) for k, v in DEFAULT_GROUPS.items()}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    result = data.get("groups", {})
    if not isinstance(result, dict) or any(not isinstance(v, list) for v in result.values()):
        raise ValueError("student_groups.groups must contain lists")
    return result


def group_peers(key, project=None):
    registered = set(registered_keys(project))
    peers = []
    for members in groups(project).values():
        if key in members:
            peers.extend(k for k in members if k != key and k in registered)
    return list(dict.fromkeys(peers))
