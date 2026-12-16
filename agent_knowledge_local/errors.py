"""Domain error hierarchy for the v0.1 lightweight Peer-Bridge."""


class KnowledgeError(Exception):
    """Actionable domain error."""


class ProcessNotStarted(KnowledgeError):
    """The OS rejected child process creation before peer code executed."""


class Conflict(KnowledgeError):
    """State conflict or invalid lifecycle transition."""


class Denied(KnowledgeError):
    """Operation blocked by policy, approval gate, or recursion guard."""


class ValidationError(KnowledgeError):
    """Configuration, schema, or request payload failed validation."""
