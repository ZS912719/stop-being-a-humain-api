"""Pure v1 contracts, validators, errors, canonical digests, and stdio MCP framing."""

from .contracts import (
    CLIENT_KINDS,
    CONTRACT_VERSION,
    EXECUTION_STATUSES,
    IN_FLIGHT_INTENDED_STATES,
    INTENDED_STATES,
    KNOWLEDGE_AVAILABILITY,
    KNOWLEDGE_OPERATIONS,
    RECONCILIATION_DECISIONS,
    SYNC_SOURCE_KINDS,
    SYNC_STATUSES,
    WRITE_MODES,
    normalize_relative_path,
    validate_execution_receipt,
    validate_execution_request,
    validate_knowledge_proposal,
    validate_knowledge_reference,
    validate_synchronization_receipt,
)
from .digest import canonical_digest, canonical_json, sha256_hex
from .errors import Conflict, ContractValidationError, Denied, KnowledgeError, ProcessNotStarted
from .mcp import serve_client

__version__ = "0.2.0"

__all__ = [
    "CLIENT_KINDS",
    "CONTRACT_VERSION",
    "Conflict",
    "ContractValidationError",
    "Denied",
    "EXECUTION_STATUSES",
    "IN_FLIGHT_INTENDED_STATES",
    "INTENDED_STATES",
    "KNOWLEDGE_AVAILABILITY",
    "KNOWLEDGE_OPERATIONS",
    "KnowledgeError",
    "ProcessNotStarted",
    "RECONCILIATION_DECISIONS",
    "SYNC_SOURCE_KINDS",
    "SYNC_STATUSES",
    "WRITE_MODES",
    "canonical_digest",
    "canonical_json",
    "normalize_relative_path",
    "serve_client",
    "sha256_hex",
    "validate_execution_receipt",
    "validate_execution_request",
    "validate_knowledge_proposal",
    "validate_knowledge_reference",
    "validate_synchronization_receipt",
]
