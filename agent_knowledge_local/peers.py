"""Peer configuration validation and CLI invocation templates for agy and codex."""

from dataclasses import dataclass
import json
from pathlib import Path
import re

from .errors import ValidationError

SUPPORTED_KINDS = frozenset({"agy", "codex"})
_PEER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_MCP_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_ENV_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LAUNCHER_SUFFIXES = frozenset({".cmd", ".bat", ".ps1"})
_CREDENTIAL_FLAG_RE = re.compile(r"^--?(api[-_]?key|token|password|secret)(=|$)", re.I)

_FORBIDDEN_SWITCHES = frozenset(
    {
        "--resume",
        "--continue",
        "-c",
        "-r",
        "--conversation",
        "--session-id",
        "--fork-session",
        "--remote",
        "--remote-agent",
        "--remote-control",
        "--cloud",
        "--bg",
        "--background",
        "--dangerously-skip-permissions",
        "--dangerously-bypass-approvals-and-sandbox",
        "--dangerously-bypass-hook-trust",
        "--allow-dangerously-skip-permissions",
        "--approve-for-me",
        "--trust",
        "--worktree",
    }
)
_CODEX_FORBIDDEN_TOKENS = frozenset({"resume", "fork", "review", "exec"})
_CODEX_RESERVED_FLAGS = frozenset({"--sandbox", "-s", "--ephemeral", "--config", "--json", "-o", "--output-last-message"})
_AGY_FORBIDDEN_TOKENS = frozenset(
    {"acp", "remote-control", "install", "update", "mcp", "plugin", "plugins", "mic-serve"}
)
_AGY_READ_ONLY_FORBIDDEN_FLAGS = frozenset({"--settings"})


@dataclass(frozen=True)
class PeerConfig:
    """Validated peer definition scoped to agy or codex."""

    peer_id: str
    kind: str
    role: str
    description: str
    command: tuple[str, ...]
    args: tuple[str, ...] = ()
    read_only_args: tuple[str, ...] = ()
    write_args: tuple[str, ...] = ()
    disable_mcp_servers: tuple[str, ...] = ()
    environment: dict[str, str] | None = None
    allow_direct_read_only: bool = True
    default_timeout_seconds: int = 120
    cwd: str | None = None

    def public_summary(self):
        """Return the frozen list_peers() metadata surface without local internals."""
        return {
            "peer_id": self.peer_id,
            "kind": self.kind,
            "role": self.role,
            "description": self.description,
            "allow_direct_read_only": self.allow_direct_read_only,
            "default_timeout_seconds": self.default_timeout_seconds,
        }


def _require_nonempty_str(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{label} must be a non-empty string")
    return value.strip()


def _validate_argv_list(values, label, *, allow_empty=True):
    if not isinstance(values, list):
        raise ValidationError(f"{label} must be a list of strings")
    if not allow_empty and not values:
        raise ValidationError(f"{label} must not be empty")
    for item in values:
        if not isinstance(item, str) or not item or "\x00" in item:
            raise ValidationError(f"{label} must contain non-empty strings without NUL bytes")
        if _CREDENTIAL_FLAG_RE.search(item):
            raise ValidationError(f"{label} must not pass secrets or tokens on argv")
    return tuple(values)


def _validate_peer_args(kind, args, label, *, is_read_only_context):
    for index, arg in enumerate(args):
        flag = arg.split("=", 1)[0]
        if arg == "--" or flag in _FORBIDDEN_SWITCHES:
            raise ValidationError(f"{label} contains forbidden switch '{flag}'")
        if kind == "codex":
            if arg in _CODEX_FORBIDDEN_TOKENS or flag in _CODEX_RESERVED_FLAGS:
                raise ValidationError(f"{label} contains unsupported codex token '{arg}'")
        else:
            if arg in _AGY_FORBIDDEN_TOKENS:
                raise ValidationError(f"{label} contains unsupported agy subcommand '{arg}'")
            if is_read_only_context:
                if flag in _AGY_READ_ONLY_FORBIDDEN_FLAGS:
                    raise ValidationError(f"{label} cannot pass '{flag}' in read_only mode")
                if arg in {"--mode=auto", "--mode=accept-edits"}:
                    raise ValidationError(f"{label} cannot enable '{arg}' in read_only mode")
                if arg == "--mode" and args[index + 1 : index + 2] in (("auto",), ("accept-edits",)):
                    raise ValidationError(f"{label} cannot set --mode {args[index + 1]} in read_only mode")


def validate_peer_entry(peer_id, raw):
    """Validate and normalize one peer entry from peers.json."""
    if not isinstance(peer_id, str) or not _PEER_ID_RE.fullmatch(peer_id):
        raise ValidationError(f"Invalid peer_id '{peer_id}'")
    if not isinstance(raw, dict):
        raise ValidationError(f"Peer '{peer_id}' configuration must be a JSON object")

    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in SUPPORTED_KINDS:
        raise ValidationError(f"Peer '{peer_id}' has unsupported kind '{kind}'; expected 'agy' or 'codex'")

    role = _require_nonempty_str(raw.get("role", kind), f"peers.{peer_id}.role")
    description = _require_nonempty_str(
        raw.get("description", f"Local {kind} CLI peer"),
        f"peers.{peer_id}.description",
    )

    raw_command = raw.get("command", [kind])
    command = _validate_argv_list(raw_command, f"peers.{peer_id}.command", allow_empty=False)
    if Path(command[0]).suffix.lower() in _LAUNCHER_SUFFIXES:
        raise ValidationError(
            f"peers.{peer_id}.command[0] must target the native executable/entry point, not a .cmd/.bat/.ps1 launcher"
        )

    args = _validate_argv_list(raw.get("args", []), f"peers.{peer_id}.args")
    read_only_args = _validate_argv_list(raw.get("read_only_args", []), f"peers.{peer_id}.read_only_args")
    write_args = _validate_argv_list(raw.get("write_args", []), f"peers.{peer_id}.write_args")
    _validate_peer_args(kind, args, f"peers.{peer_id}.args", is_read_only_context=True)
    _validate_peer_args(kind, read_only_args, f"peers.{peer_id}.read_only_args", is_read_only_context=True)
    _validate_peer_args(kind, write_args, f"peers.{peer_id}.write_args", is_read_only_context=False)

    disable_mcp = raw.get("disable_mcp_servers", [])
    if not isinstance(disable_mcp, list) or any(
        not isinstance(name, str) or not _MCP_NAME_RE.fullmatch(name) for name in disable_mcp
    ):
        raise ValidationError(f"peers.{peer_id}.disable_mcp_servers must be a list of valid MCP server names")

    environment = raw.get("environment", {})
    if not isinstance(environment, dict) or any(
        not isinstance(k, str)
        or not isinstance(v, str)
        or not _ENV_VAR_RE.fullmatch(k)
        or not _ENV_VAR_RE.fullmatch(v)
        for k, v in environment.items()
    ):
        raise ValidationError(f"peers.{peer_id}.environment must map env var names to source env var names")

    allow_direct_read_only = raw.get("allow_direct_read_only", True)
    if type(allow_direct_read_only) is not bool:
        raise ValidationError(f"peers.{peer_id}.allow_direct_read_only must be a boolean")

    timeout = raw.get("default_timeout_seconds", 120)
    if type(timeout) is not int or timeout < 1 or timeout > 3600:
        raise ValidationError(f"peers.{peer_id}.default_timeout_seconds must be an integer between 1 and 3600")

    cwd = raw.get("cwd")
    if cwd is not None:
        if not isinstance(cwd, str) or not cwd.strip():
            raise ValidationError(f"peers.{peer_id}.cwd must be a non-empty string when provided")
        cwd_path = Path(cwd)
        if not cwd_path.is_dir():
            raise ValidationError(f"peers.{peer_id}.cwd directory does not exist: {cwd}")
        cwd = str(cwd_path.resolve())

    return PeerConfig(
        peer_id=peer_id,
        kind=kind,
        role=role,
        description=description,
        command=command,
        args=args,
        read_only_args=read_only_args,
        write_args=write_args,
        disable_mcp_servers=tuple(disable_mcp),
        environment=dict(environment),
        allow_direct_read_only=allow_direct_read_only,
        default_timeout_seconds=timeout,
        cwd=cwd,
    )


def load_peers(path):
    """Load and validate peers.json into an ordered mapping of peer_id -> PeerConfig."""
    config_path = Path(path)
    if not config_path.is_file():
        raise ValidationError(f"Peers config file not found: {path}")
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValidationError(f"Invalid peers JSON config '{path}': {error}") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("peers"), dict) or not payload["peers"]:
        raise ValidationError("Peers config must contain a non-empty 'peers' object")
    return {peer_id: validate_peer_entry(peer_id, entry) for peer_id, entry in payload["peers"].items()}


def build_invocation(peer, mode, prompt, timeout_seconds, output_file=None):
    """Construct shell=False argv and optional stdin prompt from the frozen M1.3 templates."""
    if mode not in {"read_only", "write"}:
        raise ValidationError("mode must be 'read_only' or 'write'")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValidationError("prompt must be a non-empty string")
    if type(timeout_seconds) is not int or timeout_seconds < 1 or timeout_seconds > 3600:
        raise ValidationError("timeout_seconds must be an integer between 1 and 3600")

    extra_args = list(peer.args) + list(peer.read_only_args if mode == "read_only" else peer.write_args)
    if peer.kind == "codex":
        if output_file is None:
            raise ValidationError("codex invocation requires an output_file path")
        sandbox = "read-only" if mode == "read_only" else "workspace-write"
        argv = [
            *peer.command,
            "exec",
            "--ephemeral",
            "--sandbox",
            sandbox,
            "-c",
            'approval_policy="never"',
        ]
        for server_name in peer.disable_mcp_servers:
            argv.extend(["-c", f"mcp_servers.{server_name}.enabled=false"])
        argv.extend(extra_args)
        argv.extend(["--json", "-o", str(output_file), "-"])
        return argv, prompt

    argv = [
        *peer.command,
        *extra_args,
        "--sandbox",
        "--output-format",
        "json",
        "--print-timeout",
        f"{timeout_seconds}s",
        "-p",
        prompt,
    ]
    return argv, None
