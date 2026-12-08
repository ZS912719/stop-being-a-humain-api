"""Bounded local CLI revision runs with durable, reconcile-before-resume attempts."""

import argparse
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import time
import uuid

from .errors import KnowledgeError, ProcessNotStarted
from .knowledge import KnowledgeRepo, digest
from .locking import scheduler_lock, workstation_lock
from .service import Identity, Service
from .store import RecordStore
from .adapters import client_kind, help_command, invocation, reject_session_switches


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def git(path, *args):
    result = subprocess.run(["git", "-C", str(path), *args], capture_output=True, timeout=15)
    if result.returncode:
        raise KnowledgeError("Cannot inspect source Git baseline")
    return result.stdout


def source_snapshot(path):
    """Bind tracked differences and untracked nonignored file bytes as well as HEAD."""
    files = {}
    for name in git(path, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0"):
        if name:
            relative = os.fsdecode(name)
            item = Path(path) / relative
            files[relative] = digest(item.read_bytes())
    return {"commit": git(path, "rev-parse", "HEAD").decode().strip(),
            "digest": digest({"status": git(path, "status", "--porcelain=v1").hex(),
                              "diff": git(path, "diff", "HEAD", "--binary").hex(), "untracked": files})}


def validate_config(config):
    for key in ("state", "space_id", "source", "task", "author", "reviewer"):
        if key not in config:
            raise KnowledgeError(f"Missing run configuration: {key}")
    for key in ("state", "space_id", "source", "task"):
        if not isinstance(config[key], str) or not config[key].strip():
            raise KnowledgeError(f"{key} must be a nonempty string")
    if config["state"].startswith(("postgres://", "postgresql://")):
        raise KnowledgeError("The coordinator requires a local SQLite state file")
    for role in ("author", "reviewer"):
        client = config[role]
        if not isinstance(client, dict) or not isinstance(client.get("args", []), list):
            raise KnowledgeError("Client configuration must be an object with an argv array")
        client_kind(client)
        if not isinstance(client.get("command"), list) or not client["command"]:
            raise KnowledgeError(f"{role} requires an explicit command argv")
        if not all(isinstance(arg, str) and arg for arg in client["command"] + client.get("args", [])):
            raise KnowledgeError("Client argv must contain nonempty strings")
        reject_session_switches(client)
        if Path(client["command"][0]).suffix.lower() in {".cmd", ".bat", ".ps1"}:
            raise KnowledgeError("Use the executable/Node entry point, not a shell launcher")
        if any(re.search(r"^--?(api[-_]?key|token|password|secret)(=|$)", arg, re.I) for arg in client["command"] + client.get("args", [])):
            raise KnowledgeError("Credentials belong in client credential storage, never argv")
        environment = client.get("environment", {})
        if (not isinstance(environment, dict) or any(
                not isinstance(k, str) or not isinstance(v, str) or
                not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) or
                not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", v) for k, v in environment.items())):
            raise KnowledgeError("Client environment maps variable names to source environment variable names")
        if not isinstance(client.get("cwd"), str) or not Path(client["cwd"]).is_dir():
            raise KnowledgeError("Explicit client cwd must exist")
    for key, default in (("max_rounds", 3), ("author_timeout", 300), ("reviewer_timeout", 300), ("total_timeout", 1200)):
        value = config.setdefault(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise KnowledgeError(f"{key} must be positive and finite")
    if not isinstance(config["max_rounds"], int):
        raise KnowledgeError("max_rounds must be an integer")
    if "max_tokens" in config and (type(config["max_tokens"]) is not int or config["max_tokens"] <= 0):
        raise KnowledgeError("max_tokens must be a positive integer")


def redact(text):
    """Never serialize environment values; additionally scrub known credential values."""
    for key, value in os.environ.items():
        if value and len(value) >= 4 and re.search(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", key, re.I):
            text = text.replace(value, "[REDACTED]")
    text = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+", r"\1[REDACTED]", text)
    return re.sub(r'(?i)("(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret)"\s*:\s*")[^"]*', r'\1[REDACTED]', text)


def run_process(argv, cwd, prompt, timeout, stopped=lambda: False, on_started=None, env=None):
    """Capture pipes without a shell; stop the process tree on timeout or cancellation."""
    started = time.monotonic()
    try:
        process = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, start_new_session=os.name != "nt", env=env)
    except OSError as error:
        raise ProcessNotStarted("Client process creation failed") from error
    reason = None
    try:
        if on_started:
            on_started(process.pid)
        pending = prompt.encode("utf-8")
        while True:
            try:
                stdout, stderr = process.communicate(pending, timeout=min(0.2, timeout))
                break
            except subprocess.TimeoutExpired:
                pending = None
                if stopped() or time.monotonic() - started >= timeout:
                    reason = "stopped" if stopped() else "timeout"
                    break
    except BaseException:
        reason = "interrupted"
        raise
    finally:
        if process.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, timeout=10)
            else:
                os.killpg(process.pid, signal.SIGKILL)
            process.kill()
            stdout, stderr = process.communicate(timeout=10)
    return {"stdout": redact(stdout.decode("utf-8", errors="replace")),
            "stderr": redact(stderr.decode("utf-8", errors="replace")),
            "exit_code": process.returncode, "pid": process.pid, "reason": reason,
            "duration_seconds": time.monotonic() - started}


def preflight(config):
    """Help/version only. Does not certify authentication, model access or MCP loading."""
    validate_config(config)
    results = {}
    for role in ("author", "reviewer"):
        client = config[role]
        try:
            help_argv, required = help_command(client)
            environment = client_environment(client)
            help_result = run_process(help_argv, client["cwd"], "", 15, env=environment)
            version = run_process(client["command"] + ["--version"], client["cwd"], "", 15, env=environment)
            help_text = help_result["stdout"] + help_result["stderr"]
            results[role] = {"available": help_result["exit_code"] == 0 and all(flag in help_text for flag in required),
                             "help": help_result, "version": version,
                             "authentication_verified": False, "mcp_verified": False}
        except (OSError, KnowledgeError) as error:
            results[role] = {"available": False, "blocker": redact(str(error)), "authentication_verified": False, "mcp_verified": False}
    return results


def client_environment(client):
    environment = dict(os.environ)
    for target, source in client.get("environment", {}).items():
        if source not in os.environ:
            raise KnowledgeError(f"Missing client environment variable: {source}")
        environment[target] = os.environ[source]
    return environment


def parse_output(text):
    """Require JSON/NDJSON envelopes; preserve all events for provider-specific inspection."""
    try:
        value = json.loads(text)
        events = value if isinstance(value, list) else [value]
    except ValueError:
        events = [json.loads(line) for line in text.splitlines() if line.strip()]
    if not events or any(not isinstance(item, dict) for item in events):
        raise KnowledgeError("Client did not return structured JSON events")
    usage = []
    sessions = []
    def visit(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"usage", "tokenUsage"} and isinstance(item, dict):
                    usage.append(item)
                if key in {"session_id", "sessionId", "sessionID", "conversation_id", "thread_id"} and isinstance(item, str):
                    sessions.append(item)
                if isinstance(item, (dict, list)):
                    visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
    visit(events)
    for event in events:
        if event.get("type") == "step_finish":
            part = event.get("part")
            if isinstance(part, dict) and isinstance(part.get("tokens"), dict):
                usage.append(part["tokens"])
    return {"events": events, "usage": usage, "client_run_ids": sorted(set(sessions))}


def observed_tokens(output):
    """Count reported totals or input/output tokens without inventing unknown usage."""
    total = 0
    for item in output["usage"]:
        if type(item.get("total_tokens")) is int:
            total += max(0, item["total_tokens"])
        elif all(type(item.get(key)) is int and item[key] >= 0 for key in ("input_tokens", "output_tokens")):
            total += item["input_tokens"] + item["output_tokens"]
        elif type(item.get("total")) is int:
            total += max(0, item["total"])
        elif all(type(item.get(key)) is int and item[key] >= 0 for key in ("input", "output")):
            total += item["input"] + item["output"]
            cache = item.get("cache", {})
            if isinstance(cache, dict):
                total += sum(cache[key] for key in ("read", "write")
                             if type(cache.get(key)) is int and cache[key] >= 0)
    return total


class Coordinator:
    def __init__(self, directory, runner=run_process):
        self.directory = Path(directory).resolve()
        self.path = self.directory / "run.json"
        self.state = read_json(self.path)
        if self.state.get("schema") != 1:
            raise KnowledgeError("Unsupported coordinator state schema")
        self.config = self.state["config"]
        validate_config(self.config)
        self.service = Service(RecordStore(self.config["state"]), Identity.local())
        self.service.refuse_managed_scheduler(self.config["space_id"])
        self.runner = runner

    @classmethod
    def create(cls, directory, config, runner=run_process, require_preflight=False):
        config = json.loads(json.dumps(config))
        validate_config(config)
        for key in ("state", "source"):
            config[key] = str(Path(config[key]).resolve())
        for role in ("author", "reviewer"):
            config[role]["cwd"] = str(Path(config[role]["cwd"]).resolve())
        directory = Path(directory).resolve()
        service = Service(RecordStore(config["state"]), Identity.local())
        service.refuse_managed_scheduler(config["space_id"])
        space = service.space(config["space_id"], True)
        directory.mkdir(parents=True, exist_ok=False)
        baseline = {"source": source_snapshot(config["source"]), "knowledge": space["accepted_head"]}
        state = {"schema": 1, "id": uuid.uuid4().hex, "config": config, "baseline": baseline,
                 "deadline": time.time() + config["total_timeout"], "status": "blocked_preflight" if require_preflight else "ready", "round": 1,
                 "phase": "author", "attempts": [], "history": [], "tokens_observed": 0,
                 "cost_cap_enforced": False}
        write_json(directory / "run.json", state)
        return cls(directory, runner)

    def save(self, status=None, detail=None):
        if status:
            self.state["status"] = status
        self.state["detail"] = detail
        write_json(self.path, self.state)
        return self.state

    def stopped(self):
        return (self.directory / "STOP").exists()

    def baseline_valid(self):
        self.authorize_execution()
        space = self.service.space(self.config["space_id"])
        return (source_snapshot(self.config["source"]) == self.state["baseline"]["source"]
                and space["accepted_head"] == self.state["baseline"]["knowledge"]
                and KnowledgeRepo(space["repository"]).head() == space["accepted_head"])

    def authorize_execution(self):
        self.service.refuse_managed_scheduler(self.config["space_id"])

    def ids(self):
        prefix = f"{self.state['id']}-r{self.state['round']}"
        return prefix + "-proposal", prefix + "-feedback"

    def artifact(self):
        proposal_id, feedback_id = self.ids()
        if not any(p["id"] == proposal_id for p in self.service.store.list("proposal")):
            return None
        proposal = self.service.proposal(proposal_id)
        if (proposal["space_id"] != self.config["space_id"] or proposal["base"] != self.state["baseline"]["knowledge"]
                or not self.service.feedback_current(proposal) or proposal["review_status"] != "pending"
                or proposal["publication_status"] != "pending" or "grant" in proposal):
            raise KnowledgeError("Proposal is stale, changed or has operator effects")
        for change in proposal["changes"]:
            if change["action"] == "upsert" and change["document"]["source"]["commit"] != self.state["baseline"]["source"]["commit"]:
                raise KnowledgeError("Proposal source does not match pinned source")
        if not proposal["changes"] or not proposal["diff"].strip():
            raise KnowledgeError("Empty proposal is not an audit artifact")
        if self.state["phase"] == "author":
            return proposal
        result = self.service.get_feedback(proposal_id)
        return next((item for item in result["feedback"] if item["id"] == feedback_id and item["effective"]
                     and item["candidate_commit"] == proposal["candidate"]
                     and item["approval_digest"] == proposal["approval_digest"]), None)

    def prompt(self):
        proposal_id, feedback_id = self.ids()
        payload = {"run_id": self.state["id"], "round": self.state["round"], "phase": self.state["phase"],
                   "task": self.config["task"], "space_id": self.config["space_id"],
                   "source_repository": self.config["source"],
                   "baseline": self.state["baseline"], "proposal_id": proposal_id, "feedback_id": feedback_id,
                   "previous": self.state["history"][-1:]}
        if self.state["phase"] == "reviewer":
            proposal = self.service.proposal(proposal_id)
            payload["candidate_binding"] = {key: proposal[key] for key in ("candidate", "approval_digest", "evidence_digest")}
            # Fetch the material through MCP instead of embedding a large diff in Windows argv.
            payload.pop("previous")
        return ("Use the configured agent-knowledge stdio MCP only for collaboration state. "
                "Never directly edit SQLite/Git knowledge files or call operator CLI operations. "
                "Read-only source audit; do not modify original source/results, run solvers, install dependencies, "
                "publish knowledge, review, grant or invalidate. Roles share one OS account, not independent identities. "
                "Author: inspect source, create evidence and a nonempty pending proposal with EXACT proposal_id "
                "against baseline. For revisions call get_feedback on previous proposal and address its stable issues; "
                "create new evidence and proposal, preserving old records. Reviewer: call review_packet, inspect "
                "source/evidence and submit_feedback with EXACT feedback_id, proposal_id, candidate_commit and "
                "approval_digest from packet. Use accept/request_changes/blocked; issues require issue_id, location, "
                "problem, impact, suggested_fix, evidence_refs (existing same-space evidence IDs). "
                "Report limitations honestly. Missing MCP or permissions means blocked. Return JSON with run_id, "
                "proposal_id, feedback_id and status.\n" + json.dumps(payload, ensure_ascii=False))

    def advance(self, artifact):
        return self.save(*self.transition(artifact))

    def transition(self, artifact):
        """Compute shared workflow state; the deployment commits its own atomic boundary."""
        if self.state["phase"] == "author":
            tree = KnowledgeRepo(self.service.space(self.config["space_id"])["repository"]).git(
                "rev-parse", artifact["candidate"] + "^{tree}").decode().strip()
            if self.state["history"] and tree == self.state["history"][-1]["tree"]:
                return "no_progress", "Candidate content did not change after feedback"
            self.state["candidate_tree"] = tree
            self.state["phase"] = "reviewer"
        else:
            self.state["history"].append({"proposal_id": self.ids()[0], "tree": self.state["candidate_tree"],
                                           "feedback": artifact})
            recommendation = artifact["recommendation"]
            if recommendation == "accept":
                return "awaiting_operator_review", "Agent recommendation only; no approval or publication"
            if recommendation == "blocked":
                return "blocked", "Reviewer reported blocked"
            if self.state["round"] >= self.config["max_rounds"]:
                return "round_limit", "Maximum author-review rounds reached"
            self.state["round"] += 1
            self.state["phase"] = "author"
        return "ready", None

    def run(self):
        with scheduler_lock(self.service.store.location), workstation_lock(str(self.path)):
            # Reload after acquiring the lock so concurrent resume cannot duplicate a call.
            self.state = read_json(self.path)
            if self.state["status"] == "blocked_preflight":
                checks = preflight(self.config)
                write_json(self.directory / "preflight.json", checks)
                if not all(item["available"] for item in checks.values()):
                    return self.save("blocked_preflight", "CLI missing or installed help is incompatible; inspect preflight.json")
                self.save("ready")
            while self.state["status"] in {"ready", "running", "uncertain", "timeout", "stopped", "budget_exhausted"}:
                if not self.baseline_valid():
                    return self.save("baseline_changed", "Source or accepted knowledge changed; create a new run")
                artifact = self.artifact()
                if artifact is not None:
                    self.advance(artifact)
                    continue
                if self.stopped():
                    return self.save("stopped", "Remove STOP before resume; uncertain attempts reconcile only")
                if time.time() >= self.state["deadline"]:
                    return self.save("budget_exhausted", "Persisted total deadline exhausted")
                if self.config.get("max_tokens") and self.state["tokens_observed"] >= self.config["max_tokens"]:
                    return self.save("budget_exhausted", "Observed token threshold reached; not a cost cap")
                phase = self.state["phase"]
                attempt_id = f"{self.state['id']}-r{self.state['round']}-{phase}"
                if any(item["id"] == attempt_id for item in self.state["attempts"]):
                    return self.save("uncertain", "No verified artifact; no automatic replay. Inspect client session or start an explicit new run")
                attempt = {"id": attempt_id, "phase": phase, "round": self.state["round"], "status": "started", "started_at": time.time()}
                self.state["attempts"].append(attempt)
                prompt = self.prompt()
                (self.directory / f"{attempt_id}.prompt.txt").write_text(prompt, encoding="utf-8")
                self.save("running")
                client = self.config[phase]
                argv, stdin = invocation(client, prompt)
                timeout = min(self.config[f"{phase}_timeout"], self.state["deadline"] - time.time())
                if timeout <= 0:
                    attempt["status"] = "not_started"
                    return self.save("budget_exhausted", "Deadline expired while preparing the client request")
                try:
                    if self.runner is run_process:
                        result = self.runner(argv, client["cwd"], stdin, timeout, self.stopped,
                                             env=client_environment(client))
                    else:
                        result = self.runner(argv, client["cwd"], stdin, timeout, self.stopped)
                    write_json(self.directory / f"{attempt_id}.process.json", result)
                    attempt.update(exit_code=result["exit_code"], reason=result.get("reason"))
                    try:
                        output = parse_output(result["stdout"])
                        write_json(self.directory / f"{attempt_id}.events.json", output)
                        attempt.update(client_run_ids=output["client_run_ids"], usage=output["usage"])
                        # Conservative observed sum; provider event totals may overlap.
                        self.state["tokens_observed"] += observed_tokens(output)
                    except (ValueError, KnowledgeError):
                        attempt["output_error"] = "Missing or invalid structured output"
                    attempt["status"] = "returned"
                    self.save()
                    if result.get("reason"):
                        return self.save(result["reason"], "Client stopped; resume reconciles any service artifact before further calls")
                    if not self.baseline_valid():
                        return self.save("baseline_changed", "Baseline changed during client call")
                    artifact = self.artifact()
                    if artifact is not None:
                        self.advance(artifact)
                    else:
                        return self.save(result.get("reason") or "uncertain", "No verified artifact; reconcile before any new paid call")
                except (OSError, KnowledgeError, subprocess.SubprocessError) as error:
                    attempt["status"] = "uncertain"
                    return self.save("uncertain", redact(str(error)))
            return self.state


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("preflight")
    check.add_argument("--config", required=True)
    start = commands.add_parser("start")
    start.add_argument("--config", required=True)
    start.add_argument("--run-dir", required=True)
    for name in ("resume", "status", "stop"):
        command = commands.add_parser(name)
        command.add_argument("--run-dir", required=True)
    args = parser.parse_args(argv)
    try:
        # New deployments use the same coordinator rules through the SQLite scheduler.
        # Existing file runs remain readable and resumable without rewriting their history.
        if args.command != "preflight":
            from .scheduler import Scheduler
            pointer = Path(args.run_dir) / "scheduler.json"
            if args.command == "start":
                result = Scheduler.create(args.run_dir, read_json(args.config)).run()
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 2 if result.get("status") == "blocked_preflight" else 0
            if pointer.exists():
                target = read_json(pointer)
                scheduler = Scheduler(target["state"], target["run_id"])
                if args.command == "status":
                    result = scheduler.service.mailbox_run(scheduler.run_id)
                elif args.command == "stop":
                    scheduler.control("stop")
                    result = {"status": "stop_requested"}
                else:
                    scheduler.control("resume")
                    result = scheduler.run()
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        if args.command == "preflight":
            result = preflight(read_json(args.config))
        elif args.command == "start":
            config = read_json(args.config)
            result = Coordinator.create(args.run_dir, config, require_preflight=True).run()
        elif args.command == "status":
            result = read_json(Path(args.run_dir) / "run.json")
        elif args.command == "stop":
            directory = Path(args.run_dir)
            read_json(directory / "run.json")
            (directory / "STOP").touch()
            result = {"status": "stop_requested"}
        else:
            result = Coordinator(args.run_dir).run()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2 if result.get("status") == "blocked_preflight" else 0
    except (OSError, ValueError, KnowledgeError, KeyError) as error:
        print(json.dumps({"status": "error", "detail": redact(str(error))}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
