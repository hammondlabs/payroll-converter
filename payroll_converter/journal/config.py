from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config" / "journal"


@dataclass
class Location:
    code: str
    abbr: str
    match_field: str
    match_value: str
    entity: str
    qb_location: str
    qb_location_ic: str


@dataclass
class AccountRule:
    entity: str
    pattern_type: str
    pattern: str
    location_account: str
    side: str
    ic_debit: str
    ic_credit: str
    description: str
    priority: int


@dataclass
class JournalConfig:
    rules: dict[str, str]
    locations: list[Location]
    accounts: list[AccountRule]
    _raw: dict[str, Any] = field(default_factory=dict)

    # --- convenience accessors ---
    def rule(self, name: str, default: str = "") -> str:
        return str(self.rules.get(name, default))

    def rule_bool(self, name: str, default: bool = False) -> bool:
        val = str(self.rules.get(name, default)).strip().lower()
        return val in ("true", "1", "yes")

    @property
    def paying_entity(self) -> str:
        return self.rule("PayingEntity", "WHBC")

    @property
    def class_from_department(self) -> bool:
        return self.rule_bool("ClassFromDepartment", False)

    @property
    def export_columns(self) -> list[str]:
        raw = self.rule("Export_Columns").strip()
        return [c.strip() for c in raw.split(",") if c.strip()]

    @property
    def export_group_by(self) -> list[str]:
        raw = self.rule("Export_GroupBy").strip()
        return [c.strip() for c in raw.split(",") if c.strip()] or ["Account", "Location", "Description"]

    @property
    def export_aggregate(self) -> bool:
        return self.rule_bool("Export_Aggregate", True)

    @property
    def export_nest_parent(self) -> str:
        """Parent to nest matching accounts under on export, or "" when nesting is off."""
        if not self.rule_bool("Export_NestUnderParent", False):
            return ""
        return self.rule("Export_NestParent").strip()

    @property
    def export_nest_pattern(self) -> str:
        return self.rule("Export_NestPattern").strip()


def load_config(config_dir: str | Path | None = None) -> JournalConfig:
    base = Path(config_dir) if config_dir else DEFAULT_CONFIG_DIR
    return build_config(
        _read_json(base / "rules.json"),
        _read_json(base / "locations.json"),
        _read_json(base / "accounts.json"),
    )


def build_config(
    rules_raw: dict[str, Any],
    locations_raw: dict[str, Any],
    accounts_raw: dict[str, Any],
) -> JournalConfig:
    """Build a config from already-parsed JSON dicts (used for in-app overrides)."""
    rules = {str(k): str(v) for k, v in rules_raw.get("rules", {}).items()}

    locations = [
        Location(
            code=str(loc.get("code", "")),
            abbr=str(loc.get("abbr", "")),
            match_field=str(loc.get("matchField", "Location Name")),
            match_value=str(loc.get("matchValue", loc.get("code", ""))),
            entity=str(loc.get("entity", "")),
            qb_location=str(loc.get("qbLocation", "")),
            qb_location_ic=str(loc.get("qbLocationIC", "")),
        )
        for loc in locations_raw.get("locations", [])
    ]

    accounts = [
        AccountRule(
            entity=str(a.get("entity", "")),
            pattern_type=str(a.get("patternType", "literal")).lower(),
            pattern=str(a.get("pattern", a.get("key", ""))),
            location_account=str(a.get("locationAccount", "")),
            side=str(a.get("side", "")).lower(),
            ic_debit=str(a.get("icDebit", "")),
            ic_credit=str(a.get("icCredit", "")),
            description=str(a.get("description", "")),
            priority=int(a.get("priority", 0) or 0),
        )
        for a in accounts_raw.get("accounts", [])
    ]

    return JournalConfig(
        rules=rules,
        locations=locations,
        accounts=accounts,
        _raw={"rules": rules_raw, "locations": locations_raw, "accounts": accounts_raw},
    )


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Journal config file not found: {path}")
    with path.open(encoding="utf-8") as f:
        return json.load(f)
