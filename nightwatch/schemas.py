"""Compatibility shim.

The event contract now lives in :mod:`nightwatch.validation` and the ordering
contract in :mod:`nightwatch.ordering`.  This module keeps the old import
path working so existing code and tests do not break.
"""

from __future__ import annotations

from .validation import (  # noqa: F401
    CUSTOMER_FIELDS,
    EVENT_FIELDS,
    MONEY,
    MONEY_IN,
    MONEY_OUT,
    OUT_TYPES,
    REASONS,
    ValidationError,
    _dt,
    _path,
    is_known_account,
    validate,
    validate_config,
)

__all__ = [
    "CUSTOMER_FIELDS",
    "EVENT_FIELDS",
    "MONEY",
    "MONEY_IN",
    "MONEY_OUT",
    "OUT_TYPES",
    "REASONS",
    "ValidationError",
    "validate",
    "validate_config",
    "is_known_account",
]
