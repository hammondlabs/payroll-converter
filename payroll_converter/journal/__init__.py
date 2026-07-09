"""BambooHR payroll -> QBO intercompany journal-entry automation."""

from payroll_converter.journal.config import JournalConfig, build_config, load_config
from payroll_converter.journal.engine import JournalResult, build_journal
from payroll_converter.journal.bamboo_adapter import (
    OPTIONAL_KEYS,
    build_employee_facts,
    read_bamboo_export,
)

__all__ = [
    "JournalConfig",
    "build_config",
    "load_config",
    "JournalResult",
    "build_journal",
    "read_bamboo_export",
    "build_employee_facts",
    "OPTIONAL_KEYS",
]
