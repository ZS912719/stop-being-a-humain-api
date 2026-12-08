"""Immutable Markdown documents and Git object operations."""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from agent_knowledge_contracts.digest import sha256_hex

from .errors import KnowledgeError
from .store import encode

RELATIONS = {"supported_by", "derived_from", "depends_on", "supersedes", "contradicts", "applies_to"}
TYPES = {"observation", "interpretation", "decision", "proposal"}


def digest(value):
    return sha256_hex(value if isinstance(value, bytes) else encode(value))


def valid_path(path):
    parts = PurePosixPath(path)
    if not path or any(ord(char) < 32 for char in path) or parts.is_absolute() or any(p.lower() in {"..", ".git"} for p in parts.parts) or "\\" in path or ":" in path or not path.endswith(".md"):
        raise KnowledgeError("Expected a relative Markdown path without traversal")
    return path


def validate(document):
    required = {"id", "type", "body", "scope", "source", "evidence", "limitations", "created_at", "modified_at", "reviewed_at", "relations", "validity"}
    if not required <= document.keys():
        raise KnowledgeError(f"Missing document fields: {sorted(required - document.keys())}")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", document["id"]):
        raise KnowledgeError("Invalid stable ID")
    if document["type"] not in TYPES or not isinstance(document["body"], str) or not document["body"].strip():
        raise KnowledgeError("Invalid knowledge type or empty body")
    scope = document["scope"]
    if not {"team", "project", "visibility", "access", "level", "conditions"} <= scope.keys():
        raise KnowledgeError("Incomplete scope")
    if scope["level"] not in {"user", "team", "project", "task", "agent"} or scope["visibility"] not in {"private", "shared"}:
        raise KnowledgeError("Invalid scope level or visibility")
    if not isinstance(scope["access"], list) or not scope["access"]:
        raise KnowledgeError("Explicit access list required")
    source = document["source"]
    if not {"repository", "branch", "commit", "paths", "implementation_version"} <= source.keys() or not re.fullmatch(r"[0-9a-f]{40,64}", source["commit"]):
        raise KnowledgeError("Source requires repository, branch, immutable commit, paths and implementation version")
    if "uncommitted" in source and not {"base_commit", "paths", "content_digest"} <= source["uncommitted"].keys():
        raise KnowledgeError("Uncommitted source requires base_commit, paths and content_digest")
    if document["validity"] not in {"valid", "needs_review", "invalid"}:
        raise KnowledgeError("Invalid validity state")
    if not isinstance(document["evidence"], list) or not document["evidence"]:
        raise KnowledgeError("At least one evidence reference required")
    for relation in document["relations"]:
        if relation.get("type") not in RELATIONS or relation.get("origin") not in {"human", "program", "model"} or not relation.get("target"):
            raise KnowledgeError("Invalid explicit relation")
        if relation["origin"] == "model" and relation.get("confirmed", False):
            raise KnowledgeError("Model relations must remain unconfirmed; submit human review separately")


def render(document):
    validate(document)
    metadata = {k: v for k, v in document.items() if k != "body"}
    return ("---\n" + json.dumps(metadata, ensure_ascii=False, sort_keys=True, indent=2) + "\n---\n" + document["body"].replace("\r\n", "\n") + "\n").encode("utf-8")


def parse(data):
    text = data.decode("utf-8")
    if not text.startswith("---\n"):
        raise KnowledgeError("Expected JSON front matter in UTF-8 LF Markdown")
    metadata, body = text[4:].split("\n---\n", 1)
    document = dict(json.loads(metadata), body=body.rstrip("\n"))
    validate(document)
    return document


class KnowledgeRepo:
    def __init__(self, path):
        self.path = Path(path).resolve()

    def git(self, *args, data=None, env=None):
        result = subprocess.run(["git", "-c", "core.longpaths=true", "-C", str(self.path), *args], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        if result.returncode:
            raise KnowledgeError(result.stderr.decode("utf-8", errors="replace").strip())
        return result.stdout

    def initialize(self):
        self.path.mkdir(parents=True, exist_ok=False)
        self.git("init", "--bare", "--initial-branch=knowledge")
        tree = self.git("mktree", data=b"").decode().strip()
        commit = self.commit(tree, [], "chore: initialize knowledge space")
        self.git("update-ref", "refs/heads/knowledge", commit)
        return commit

    def check(self):
        if self.git("rev-parse", "--is-bare-repository").strip() != b"true":
            raise KnowledgeError("V1 publishes only into dedicated bare repositories; use a separate editor clone")

    def head(self):
        return self.git("rev-parse", "refs/heads/knowledge").decode().strip()

    def resolve(self, commit):
        if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
            raise KnowledgeError("A full immutable Git commit is required")
        return self.git("rev-parse", "--verify", commit + "^{commit}").decode().strip()

    def documents(self, commit):
        self.resolve(commit)
        names = self.git("ls-tree", "-r", "--name-only", "-z", commit).decode().split("\0")
        result = {}
        for path in filter(None, names):
            valid_path(path)
            mode = self.git("ls-tree", commit, "--", path).split()[0]
            if mode != b"100644":
                raise KnowledgeError("Knowledge trees must contain regular Markdown files only")
            data = self.git("show", f"{commit}:{path}")
            document = parse(data)
            if document["id"] in result:
                raise KnowledgeError("Duplicate stable knowledge ID")
            result[document["id"]] = {"path": path, "document": document, "sha256": digest(data), "bytes": len(data)}
        return result

    def commit(self, tree, parents, message):
        env = dict(os.environ, GIT_AUTHOR_NAME="Knowledge Service", GIT_AUTHOR_EMAIL="knowledge@localhost", GIT_COMMITTER_NAME="Knowledge Service", GIT_COMMITTER_EMAIL="knowledge@localhost")
        args = ["commit-tree", tree]
        for parent in parents:
            args.extend(["-p", parent])
        return self.git(*args, data=message.encode(), env=env).decode().strip()

    def candidate(self, base, changes):
        self.resolve(base)
        with tempfile.TemporaryDirectory() as folder:
            env = dict(os.environ, GIT_INDEX_FILE=str(Path(folder) / "index"))
            self.git("read-tree", base, env=env)
            for change in changes:
                path = valid_path(change["path"])
                if change["action"] == "delete":
                    self.git("update-index", "--index-info", data=f"0 {'0' * 40}\t{path}\n".encode("utf-8"), env=env)
                elif change["action"] == "upsert":
                    blob = self.git("hash-object", "-w", "--stdin", data=render(change["document"])).decode().strip()
                    self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
                else:
                    raise KnowledgeError("Unknown change action")
            tree = self.git("write-tree", env=env).decode().strip()
        commit = self.commit(tree, [base], "docs: apply reviewed knowledge proposal")
        self.documents(commit)
        return commit

    def diff(self, base, candidate):
        return self.git("diff", "--no-ext-diff", base, candidate).decode("utf-8")

    def publish(self, base, candidate):
        self.check()
        self.git("update-ref", "refs/heads/knowledge", candidate, base)

    def contains(self, ancestor, descendant):
        result = subprocess.run(["git", "-c", "core.longpaths=true", "-C", str(self.path), "merge-base", "--is-ancestor", ancestor, descendant], capture_output=True)
        if result.returncode not in (0, 1):
            raise KnowledgeError("Cannot verify Git ancestry")
        return result.returncode == 0
