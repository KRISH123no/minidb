"""Exception hierarchy. Every user-visible failure is a MiniDBError."""


class MiniDBError(Exception):
    """Base class for anything the engine reports back to the caller."""


class ParseError(MiniDBError):
    """Raised by the lexer or parser on malformed SQL."""


class CatalogError(MiniDBError):
    """Unknown table, duplicate table, unknown column."""


class PlanError(MiniDBError):
    """The statement parses but cannot be turned into a valid plan."""


class StorageError(MiniDBError):
    """Corrupt page, oversized record, oversized index key."""
