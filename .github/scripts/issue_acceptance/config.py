"""Policy configuration loader and validator."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .models import (
    ActorPolicy,
    BudgetPolicy,
    CorpusPolicy,
    LabelPolicy,
    OutputLimits,
    ProviderPolicy,
    PublicationPolicy,
    PublisherIdentityPolicy,
    ReviewPolicy,
    ScopePolicy,
    TestPolicy,
)


class PolicyConfigError(ValueError):
    """Raised when the repository acceptance policy configuration is invalid."""


def _require_dict(obj: Any, name: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise PolicyConfigError(f"Expected object for policy section '{name}'")
    return obj


def _require_nonempty_str(obj: dict[str, Any], key: str, section: str) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        raise PolicyConfigError(f"Missing or empty string '{section}.{key}'")
    return val.strip()


def load_policy(path: str | Path) -> ReviewPolicy:
    """Load and validate `.github/issue-acceptance-config.json` with fail-closed checks."""
    config_path = Path(path)
    if not config_path.is_file():
        raise PolicyConfigError(f"Policy configuration file not found: {config_path}")
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PolicyConfigError(f"Invalid JSON in policy configuration: {exc}") from exc

    root = _require_dict(raw, "root")
    schema_version = root.get("schema_version")
    if schema_version != 1:
        raise PolicyConfigError(f"Unsupported schema_version: {schema_version!r}")

    scope_d = _require_dict(root.get("scope"), "scope")
    label_d = _require_dict(root.get("label_policy"), "label_policy")
    conc_d = _require_dict(root.get("concurrency"), "concurrency")
    actors_d = _require_dict(root.get("actors"), "actors")
    pub_id_d = _require_dict(root.get("publisher_identity"), "publisher_identity")
    prov_d = _require_dict(root.get("provider"), "provider")
    budget_d = _require_dict(root.get("budget"), "budget")
    corpus_d = _require_dict(root.get("corpus"), "corpus")
    test_d = _require_dict(root.get("test_policy"), "test_policy")
    pub_d = _require_dict(root.get("publication"), "publication")
    limits_d = _require_dict(root.get("limits"), "limits")

    allowed_logins = list(pub_id_d.get("allowed_bot_logins", []))
    allowed_ids = [int(x) for x in pub_id_d.get("allowed_bot_user_ids", [])]
    allowed_apps = [int(x) for x in pub_id_d.get("allowed_app_ids", [])]
    if not (allowed_logins or allowed_ids or allowed_apps):
        raise PolicyConfigError(
            "publisher_identity must configure at least one verified bot login, user ID, or app ID"
        )

    endpoint = _require_nonempty_str(prov_d, "endpoint", "provider")
    parsed_ep = urlparse(endpoint)
    allowed_hosts = [str(h).lower() for h in prov_d.get("allowed_hosts", []) if str(h).strip()]
    if parsed_ep.scheme != "https" or not parsed_ep.hostname:
        raise PolicyConfigError("provider.endpoint must use https://")
    if parsed_ep.hostname.lower() not in allowed_hosts:
        raise PolicyConfigError("provider.endpoint host must be present in provider.allowed_hosts")
    if bool(prov_d.get("allow_redirects", False)):
        raise PolicyConfigError("provider.allow_redirects must be false to prevent credential forwarding")

    cache_mode = _require_nonempty_str(test_d, "cache_mode", "test_policy")
    if cache_mode != "none":
        raise PolicyConfigError("test_policy.cache_mode must be 'none'")

    if bool(pub_d.get("auto_close_duplicate", False)):
        raise PolicyConfigError("publication.auto_close_duplicate must always be false")

    aggregate_cny = float(budget_d.get("aggregate_budget_cny", 0))
    per_review_cny = float(budget_d.get("per_review_budget_cny", 0))
    max_calls = int(budget_d.get("max_calls_per_review", 0))
    max_in = int(budget_d.get("max_input_tokens_per_review", 0))
    max_out = int(budget_d.get("max_output_tokens_per_review", 0))
    timeout_s = int(budget_d.get("request_timeout_seconds", 0))
    max_retries = int(budget_d.get("max_retries", -1))
    if (
        aggregate_cny <= 0
        or per_review_cny <= 0
        or max_calls <= 0
        or max_in <= 0
        or max_out <= 0
        or timeout_s <= 0
        or max_retries < 0
    ):
        raise PolicyConfigError("Budget limits must be positive (and max_retries >= 0)")

    return ReviewPolicy(
        schema_version=1,
        skill_version=_require_nonempty_str(root, "skill_version", "root"),
        skill_source_commit=_require_nonempty_str(root, "skill_source_commit", "root"),
        repository=_require_nonempty_str(root, "repository", "root"),
        default_branch=_require_nonempty_str(root, "default_branch", "root"),
        scope=ScopePolicy(
            all_issues=bool(scope_d.get("all_issues", True)),
            initial_issue_duplicate_check=bool(scope_d.get("initial_issue_duplicate_check", True)),
            all_followup_comments=bool(scope_d.get("all_followup_comments", True)),
            exclude_pull_request_comments=bool(scope_d.get("exclude_pull_request_comments", True)),
        ),
        label_policy=LabelPolicy(
            review_label=_require_nonempty_str(label_d, "review_label", "label_policy"),
            auto_create_label=bool(label_d.get("auto_create_label", True)),
            label_color=_require_nonempty_str(label_d, "label_color", "label_policy"),
            label_description=_require_nonempty_str(label_d, "label_description", "label_policy"),
            apply_on_out_of_scope=bool(label_d.get("apply_on_out_of_scope", False)),
            apply_on_external_notice=bool(label_d.get("apply_on_external_notice", False)),
        ),
        concurrency_mode=_require_nonempty_str(conc_d, "mode", "concurrency"),
        actors=ActorPolicy(
            authorized_actors=[str(a) for a in actors_d.get("authorized_actors", [])],
            authorized_maintainers=[str(a) for a in actors_d.get("authorized_maintainers", [])],
            authorized_implementation_bots=[
                str(a) for a in actors_d.get("authorized_implementation_bots", [])
            ],
        ),
        publisher_identity=PublisherIdentityPolicy(
            allowed_bot_logins=[str(x) for x in allowed_logins],
            allowed_bot_user_ids=allowed_ids,
            allowed_app_ids=allowed_apps,
            require_bot_type=bool(pub_id_d.get("require_bot_type", True)),
        ),
        provider=ProviderPolicy(
            name=_require_nonempty_str(prov_d, "name", "provider"),
            model=_require_nonempty_str(prov_d, "model", "provider"),
            endpoint=endpoint,
            allowed_hosts=allowed_hosts,
            secret_name=_require_nonempty_str(prov_d, "secret_name", "provider"),
            allow_repo_content_transfer=bool(prov_d.get("allow_repo_content_transfer", False)),
            allow_redirects=False,
        ),
        budget=BudgetPolicy(
            currency=_require_nonempty_str(budget_d, "currency", "budget"),
            accounting_period=_require_nonempty_str(budget_d, "accounting_period", "budget"),
            aggregate_budget_cny=aggregate_cny,
            per_review_budget_cny=per_review_cny,
            max_calls_per_review=max_calls,
            max_input_tokens_per_review=max_in,
            max_output_tokens_per_review=max_out,
            request_timeout_seconds=timeout_s,
            max_retries=max_retries,
            input_cny_per_1m_tokens=float(budget_d.get("input_cny_per_1m_tokens", 1.0)),
            output_cny_per_1m_tokens=float(budget_d.get("output_cny_per_1m_tokens", 2.0)),
            require_provider_hard_cap_note=bool(budget_d.get("require_provider_hard_cap_note", True)),
        ),
        corpus=CorpusPolicy(
            max_pages=int(corpus_d.get("max_pages", 5)),
            per_page=int(corpus_d.get("per_page", 100)),
            max_issues=int(corpus_d.get("max_issues", 200)),
            max_issue_excerpt_chars=int(corpus_d.get("max_issue_excerpt_chars", 600)),
        ),
        test_policy=TestPolicy(
            require_maintainer_plan_approval=bool(test_d.get("require_maintainer_plan_approval", True)),
            cache_mode=cache_mode,
            default_timeout_seconds=int(test_d.get("default_timeout_seconds", 180)),
            max_timeout_seconds=int(test_d.get("max_timeout_seconds", 300)),
            allow_network=bool(test_d.get("allow_network", False)),
            allow_paid_calls=bool(test_d.get("allow_paid_calls", False)),
            allowed_environments=[str(e) for e in test_d.get("allowed_environments", [])],
            allowed_command_prefixes=[
                [str(part) for part in cmd]
                for cmd in test_d.get("allowed_command_prefixes", [])
            ],
        ),
        publication=PublicationPolicy(
            comment_mode=_require_nonempty_str(pub_d, "comment_mode", "publication"),
            auto_close_completed=bool(pub_d.get("auto_close_completed", False)),
            auto_close_duplicate=False,
            reviewer_version=_require_nonempty_str(pub_d, "reviewer_version", "publication"),
        ),
        limits=OutputLimits(
            max_summary_chars=int(limits_d.get("max_summary_chars", 600)),
            max_cell_chars=int(limits_d.get("max_cell_chars", 320)),
            max_findings=int(limits_d.get("max_findings", 20)),
            max_remediations=int(limits_d.get("max_remediations", 20)),
            max_duplicates=int(limits_d.get("max_duplicates", 5)),
            max_report_chars=int(limits_d.get("max_report_chars", 24000)),
        ),
    )
