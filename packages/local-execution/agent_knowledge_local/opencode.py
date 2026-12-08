"""Build explicit OpenCode stdio configuration without editing host settings or state."""

from pathlib import Path
import re
import sys

import agent_knowledge_contracts

from .errors import KnowledgeError


def _package_roots():
    roots = []
    for candidate in (
        Path(__file__).resolve().parents[1],
        Path(agent_knowledge_contracts.__file__).resolve().parents[1],
        Path(__file__).resolve().parents[3],
    ):
        text = str(candidate)
        if text not in roots and candidate.is_dir():
            roots.append(text)
    return roots


def build_config(state, agent_id, server_name="team-knowledge", config_version=2, module="agent_knowledge"):
    """Return a mergeable MCP fragment for a source checkout, Python install or npm archive."""
    for name, value in (("agent_id", agent_id), ("server_name", server_name)):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", value):
            raise KnowledgeError(f"{name} must be a stable alphanumeric routing name")
    if not isinstance(state, str) or not state.strip() or state.startswith(("postgres://", "postgresql://")):
        raise KnowledgeError("OpenCode configuration requires an explicit local SQLite path")
    if type(config_version) is not int or config_version not in {1, 2}:
        raise KnowledgeError("OpenCode config_version must be 1 or 2")
    if module not in {"agent_knowledge", "agent_knowledge_local"}:
        raise KnowledgeError("Unsupported OpenCode target module")
    location = str(Path(state).resolve())
    roots = _package_roots()
    if module == "agent_knowledge_local":
        bootstrap = (
            "import json,runpy,sys;"
            "sys.path[:0]=json.loads(sys.argv.pop(1));"
            "runpy.run_module('agent_knowledge_local',run_name='__main__')"
        )
        import json as _json
        command = [
            sys.executable,
            "-I",
            "-c",
            bootstrap,
            _json.dumps(roots),
            "--state",
            location,
            "--agent-id",
            agent_id,
            "mcp",
        ]
    else:
        root = str(Path(__file__).resolve().parents[3])
        if not (Path(root) / "agent_knowledge").is_dir():
            root = str(Path(__file__).resolve().parents[1])
        bootstrap = "import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('agent_knowledge',run_name='__main__')"
        command = [
            sys.executable,
            "-I",
            "-c",
            bootstrap,
            root,
            "--state",
            location,
            "--agent-id",
            agent_id,
            "mcp",
        ]
    server = {
        "type": "local",
        "command": command,
        "environment": {"AK_DATABASE_URL": location},
    }
    if config_version == 1:
        server["enabled"] = True
        return {"mcp": {server_name: server}}
    server.update(disabled=False, codemode=False)
    return {"mcp": {"servers": {server_name: server}}}
