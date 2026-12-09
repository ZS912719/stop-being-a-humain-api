"""Structured data models for the Issue acceptance review pipeline."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class ScopePolicy:
    all_issues: bool
    initial_issue_duplicate_check: bool
    all_followup_comments: bool
    exclude_pull_request_comments: bool


@dataclass(frozen=True)
class LabelPolicy:
    review_label: str
    auto_create_label: bool
    label_color: str
    label_description: str
    apply_on_out_of_scope: bool
    apply_on_external_notice: bool


@dataclass(frozen=True)
class ActorPolicy:
    authorized_actors: list[str]
    authorized_maintainers: list[str]
    authorized_implementation_bots: list[str]


@dataclass(frozen=True)
class PublisherIdentityPolicy:
    allowed_bot_logins: list[str]
    allowed_bot_user_ids: list[int]
    allowed_app_ids: list[int]
    require_bot_type: bool


@dataclass(frozen=True)
class ProviderPolicy:
    name: str
    model: str
    endpoint: str
    allowed_hosts: list[str]
    secret_name: str
    allow_repo_content_transfer: bool
    allow_redirects: bool


@dataclass(frozen=True)
class BudgetPolicy:
    currency: str
    accounting_period: str
    aggregate_budget_cny: float
    per_review_budget_cny: float
    max_calls_per_review: int
    max_input_tokens_per_review: int
    max_output_tokens_per_review: int
    request_timeout_seconds: int
    max_retries: int
    input_cny_per_1m_tokens: float
    output_cny_per_1m_tokens: float
    require_provider_hard_cap_note: bool


@dataclass(frozen=True)
class CorpusPolicy:
    max_pages: int
    per_page: int
    max_issues: int
    max_issue_excerpt_chars: int


@dataclass(frozen=True)
class TestPolicy:
    require_maintainer_plan_approval: bool
    cache_mode: str
    default_timeout_seconds: int
    max_timeout_seconds: int
    allow_network: bool
    allow_paid_calls: bool
    allowed_environments: list[str]
    allowed_command_prefixes: list[list[str]]


@dataclass(frozen=True)
class PublicationPolicy:
    comment_mode: str
    auto_close_completed: bool
    auto_close_duplicate: bool
    reviewer_version: str


@dataclass(frozen=True)
class OutputLimits:
    max_summary_chars: int
    max_cell_chars: int
    max_findings: int
    max_remediations: int
    max_duplicates: int
    max_report_chars: int


@dataclass(frozen=True)
class ReviewPolicy:
    schema_version: int
    skill_version: str
    skill_source_commit: str
    repository: str
    default_branch: str
    scope: ScopePolicy
    label_policy: LabelPolicy
    concurrency_mode: str
    actors: ActorPolicy
    publisher_identity: PublisherIdentityPolicy
    provider: ProviderPolicy
    budget: BudgetPolicy
    corpus: CorpusPolicy
    test_policy: TestPolicy
    publication: PublicationPolicy
    limits: OutputLimits

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AcceptanceCriterion:
    criterion_id: str
    text: str


@dataclass(frozen=True)
class ParsedCriteria:
    criteria: list[AcceptanceCriterion]
    criteria_digest: str
    error: str | None = None


@dataclass(frozen=True)
class TestSpec:
    __test__ = False

    test_id: str
    acceptance_ids: list[str]
    argv: list[str]
    working_directory: str
    environment: str
    setup_steps: list[Any]
    timeout_seconds: int
    network: str
    secret_names: list[str]
    paid_calls: bool
    proves: str
    does_not_prove: str
    required: bool


@dataclass(frozen=True)
class ParsedTestPlan:
    status: str  # "missing" | "malformed" | "empty_explicit" | "valid"
    tests: list[TestSpec]
    digest: str | None
    error: str | None = None


@dataclass(frozen=True)
class ApprovalProvenance:
    criteria_approved: bool
    criteria_approver: str | None
    criteria_comment_id: int | None
    criteria_digest: str
    test_plan_approved: bool
    test_plan_approver: str | None
    test_plan_comment_id: int | None
    test_plan_digest: str | None
    status: str  # "verified" | "pending" | "invalidated"
    invalidation_reason: str | None = None


@dataclass(frozen=True)
class ReviewRequestRef:
    comment_id: int | None
    author: str
    base_sha: str | None
    head_sha: str | None
    pull_request: int | None
    addresses: list[str]
    raw_source: str


@dataclass(frozen=True)
class ArtifactFlags:
    has_linked_commits_or_prs: bool
    has_structured_ac_criteria: bool
    has_test_plan_or_delivery_refs: bool

    @property
    def has_any_repo_artifact(self) -> bool:
        return (
            self.has_linked_commits_or_prs
            or self.has_structured_ac_criteria
            or self.has_test_plan_or_delivery_refs
        )


@dataclass(frozen=True)
class CandidateRevision:
    mode: str  # "triage" | "commit_review"
    status: str  # "not_applicable" | "resolved" | "needs_clarification"
    base_sha: str | None
    head_sha: str | None
    pull_request: int | None
    changed_files: list[str]
    diff_excerpt: str
    commit_messages: list[str]
    clarification_reason: str | None = None


@dataclass(frozen=True)
class HistoricalIssueRecord:
    number: int
    state: str
    title: str
    body_excerpt: str
    html_url: str
    updated_at: str


@dataclass(frozen=True)
class CorpusMetadata:
    examined_count: int
    pages_fetched: int
    truncated: bool
    newest_updated_at: str | None
    oldest_updated_at: str | None


@dataclass(frozen=True)
class CommentRecord:
    comment_id: int
    author_login: str
    author_id: int | None
    author_type: str
    app_id: int | None
    body: str
    created_at: str
    updated_at: str
    is_verified_publisher: bool
    review_key: str | None


@dataclass(frozen=True)
class ImmutablePacket:
    repository: str
    issue_number: int
    issue_url: str
    issue_state: str
    issue_author: str
    actor_login: str
    actor_category: str  # "authorized_maintainer" | "authorized_actor" | "authorized_implementation_bot" | "external"
    authorized_for_paid_review: bool
    event_name: str
    event_action: str
    review_nonce: str
    issue_title: str
    issue_body: str
    snapshot_digest: str
    review_key: str
    already_published: bool
    external_notice_already_posted: bool
    criteria: ParsedCriteria
    test_plan: ParsedTestPlan
    approvals: ApprovalProvenance
    artifact_flags: ArtifactFlags
    candidate: CandidateRevision
    comments: list[CommentRecord]
    prior_review_keys: list[str]
    historical_issues: list[HistoricalIssueRecord]
    corpus: CorpusMetadata
    reviewer_version: str
    reviewer_revision: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TestCheckResult:
    __test__ = False

    test_id: str
    acceptance_ids: list[str]
    environment: str
    mode: str  # "offline_isolated"
    status: str  # "pass" | "fail" | "timeout" | "unavailable" | "unrun"
    required: bool
    exit_code: int | None
    duration_seconds: float
    proves: str
    does_not_prove: str
    output_excerpt: str
    reason: str | None = None


@dataclass(frozen=True)
class TestEvidenceBundle:
    __test__ = False

    executed: bool
    skip_reason: str | None
    test_plan_digest: str | None
    approver: str | None
    results: list[TestCheckResult] = field(default_factory=list)

    @property
    def all_required_passed(self) -> bool:
        required = [r for r in self.results if r.required]
        if not required:
            return False
        return all(r.status == "pass" for r in required)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
