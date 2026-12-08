"""Domain error hierarchy shared across Agent Knowledge subpackages."""


class KnowledgeError(Exception):
    """An actionable domain error."""


class ProcessNotStarted(KnowledgeError):
    """The OS rejected process creation before any client code could execute."""


class Conflict(KnowledgeError):
    """The caller must refresh state before retrying."""


class Denied(KnowledgeError):
    """The trusted transport identity lacks permission."""


class ContractValidationError(KnowledgeError):
    """A versioned handoff contract payload violated schema or invariant rules."""
