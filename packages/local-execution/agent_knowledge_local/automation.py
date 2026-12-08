"""Explicit local operator consent for bounded, managed scheduler runs."""

import time

from .errors import Conflict, Denied, KnowledgeError
from .knowledge import digest
from .locking import serialized


class AutomationService:
    @serialized
    def configure_unattended(self, space_id, enabled, expected, reason):
        self.operator()
        self._team_write(space_id)
        team = self._required_team(space_id)
        if type(enabled) is not bool or type(expected) is not int:
            raise KnowledgeError("enabled must be boolean and expected must be an integer")
        if not isinstance(reason, str) or not reason.strip():
            raise KnowledgeError("A human consent or revocation reason is required")
        old = team.get("unattended", {"enabled": False, "revision": 0})
        if old["revision"] != expected:
            raise Conflict("Settings changed; reload before saving")
        if old["enabled"] == enabled:
            return {"unattended": old, "team_version": team["version"], "record": self._sync_team(team)}
        team["unattended"] = dict(enabled=enabled, revision=old["revision"] + 1,
                                  reason=reason.strip(), operator=self.identity.name, at=time.time())
        result = self._save_team(team)
        return dict(result, unattended=team["unattended"])

    def unattended_config(self, config):
        """Validate the exact operator-selected participants, scope and policy generation."""
        from .team import covers, scope_value, text_value
        team = self._team(config["space_id"])
        if team is None:
            return None
        self._team_write(config["space_id"])
        policy = team.get("unattended", {"enabled": False, "revision": 0})
        if (not policy["enabled"] or type(config.get("unattended_revision")) is not int
                or config.get("unattended_revision") != policy["revision"]):
            raise Denied("Unattended scheduling is off or consent changed; open ak configure and review the run")
        scope = scope_value(config.get("scope"))
        text_value(config.get("feature_key"), "scheduler feature key")
        if config["author"].get("agent_id") == config["reviewer"].get("agent_id"):
            raise KnowledgeError("Managed author and reviewer require distinct agent IDs")
        for phase, capability in (("author", "develop"), ("reviewer", "review")):
            member = team["agents"].get(config[phase].get("agent_id"))
            if (not member or member["status"] != "confirmed" or member["owner"] != self.identity.name
                    or capability not in member["capabilities"] or not covers(member["scope"], scope)):
                raise Denied("Scheduler participants must have confirmed local roles and cover the requested scope")
        return team

    @serialized
    def authorize_schedule(self, config, run_id, baseline):
        """Called only by the local scheduler create command, never by an MCP agent."""
        from .team import overlap
        self.operator()
        team = self.unattended_config(config)
        if team is None:
            return
        inputs = self._work_inputs(config["feature_key"], config["task"], config["scope"],
                                   "Execute the exact bounded scheduler configuration", "develop")
        conflicts = [w for w in team["works"].values() if w["status"] != "cancelled" and (
            w["feature_key"] == inputs["feature_key"] or overlap(w["scope"], inputs["scope"]))]
        if conflicts and (not isinstance(config.get("overlap_reason"), str) or not config["overlap_reason"].strip()):
            raise Conflict("Existing work overlaps this run; inspect it and supply overlap_reason if intentional")
        agents = {config[p]["agent_id"] for p in ("author", "reviewer")}
        if any(w["agent_id"] in agents and w["status"] == "running" for w in team["works"].values()):
            raise Conflict("A participant has unresolved running work; finish or reconcile it first")
        for phase in ("author", "reviewer"):
            agent_id = config[phase]["agent_id"]
            member = team["agents"][agent_id]
            key = f"{run_id}-{phase}"
            work = dict(inputs, id=key, agent_id=agent_id, owner=self.identity.name,
                        capability="develop" if phase == "author" else "review", message_id=None,
                        member_digest=member["input_digest"], status="running", fence=1,
                        lease_until=time.time() + 300, started_at=time.time(),
                        override_reason=config.get("overlap_reason", ""),
                        automation=dict(run_id=run_id, phase=phase, revision=team["unattended"]["revision"],
                                        config_digest=digest(config), baseline=baseline,
                                        deadline=time.time() + config["total_timeout"],
                                        approved_config=config, approved_by=self.identity.name))
            team["works"][key] = work
        self._save_team(team)

    def automation_enabled(self, team, work):
        approval = work.get("automation")
        if not approval:
            return True
        policy = team.get("unattended", {})
        if (not policy.get("enabled", False) or policy.get("revision") != approval["revision"]
                or time.time() >= approval["deadline"]):
            return False
        try:
            run = self.store.get("mailbox_run", approval["run_id"])
        except KnowledgeError:
            return False
        state = run["state"]
        return (not run.get("paused") and not run.get("cancelled")
                and state["phase"] == approval["phase"] and state["status"] in {"ready", "running"}
                and digest(state["config"]) == approval["config_digest"])

    def check_schedule(self, config, run_id):
        team = self.unattended_config(config)
        if team is None:
            return
        for phase in ("author", "reviewer"):
            work = team["works"].get(f"{run_id}-{phase}")
            member = team["agents"][config[phase]["agent_id"]]
            if (not work or work["status"] != "running" or work["lease_until"] <= time.time()
                    or work["member_digest"] != member["input_digest"]
                    or work["automation"]["config_digest"] != digest(config)):
                raise Denied("Scheduler approval expired or changed; inspect and authorize a new run")

    @serialized
    def renew_schedule(self, config, run_id):
        self.check_schedule(config, run_id)
        team = self._team(config["space_id"])
        if team is None:
            return
        self.operator()
        for phase in ("author", "reviewer"):
            work = team["works"][f"{run_id}-{phase}"]
            work.update(lease_until=time.time() + 300, fence=work["fence"] + 1)
        self._save_team(team)

    @serialized
    def close_schedule(self, config, run_id, state, abandoned=False):
        self.operator()
        team = self._team(config["space_id"])
        if team is None:
            return
        self._team_write(config["space_id"])
        outcome = "cancelled" if abandoned or state["status"] == "cancelled" else (
            "delivered" if state["status"] == "awaiting_operator_review" else "blocked")
        changed = False
        for phase in ("author", "reviewer"):
            work = team["works"].get(f"{run_id}-{phase}")
            if not work or work["status"] != "running":
                continue
            inputs = dict(outcome=outcome, summary=f"Local scheduled {phase}: {state['status']}",
                artifact={"repository": config["source"], "commit": state["baseline"]["source"]["commit"],
                          "run_id": run_id}, checks=[f"Persisted scheduler outcome: {state['status']}"],
                limitations=["Advisory results require human review; no publication grant"])
            self._record_completion(team, work, inputs)
            changed = True
        if changed:
            self._save_team(team)

    def schedule_worker_environment(self, config, phase):
        if self._team(config["space_id"]) is None:
            return {}
        return {"AK_AGENT_ID": config[phase]["agent_id"]}
