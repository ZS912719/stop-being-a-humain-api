"""Consistent local backup sets, including unmerged proposal candidate refs."""

import json
import shutil
from pathlib import Path

from .errors import KnowledgeError
from .knowledge import KnowledgeRepo, digest
from .locking import workstation_lock
from .store import RecordStore


def backup(service, destination):
    service.operator()
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=False)
    with workstation_lock(service.store.location):
        service.store.backup(str(destination / "state.sqlite"))
        for space in service.store.list("space"):
            repo = KnowledgeRepo(space["repository"])
            repo.git("bundle", "create", str(destination / f"{digest(space['id'])}.bundle"), "--all")
        files = {path.name: digest(path.read_bytes()) for path in destination.iterdir()}
        (destination / "manifest.json").write_text(json.dumps({"format": 1, "files": files}, indent=2), encoding="utf-8")
    return {"backup": str(destination), "files": files}


def restore(source, destination):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    if manifest["format"] != 1:
        raise KnowledgeError("Unsupported backup format")
    for name, expected in manifest["files"].items():
        if Path(name).name != name or digest((source / name).read_bytes()) != expected:
            raise KnowledgeError("Backup checksum mismatch or unsafe filename")
    destination.mkdir(parents=True, exist_ok=False)
    shutil.copy2(source / "state.sqlite", destination / "state.sqlite")
    store = RecordStore(destination / "state.sqlite")
    for space in store.list("space"):
        repo = KnowledgeRepo(destination / f"{digest(space['id'])}.git")
        repo.initialize()
        repo.git("fetch", str(source / f"{digest(space['id'])}.bundle"), "+refs/*:refs/*")
        repo.git("fsck", "--full")
        repo.documents(space["accepted_head"])
        space["repository"] = str(repo.path)
        store.put("space", space["id"], space, space["version"])
    return {"state": str(destination / "state.sqlite"), "spaces": len(store.list("space"))}
