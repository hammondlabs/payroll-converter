from __future__ import annotations

from dataclasses import dataclass, field
import re

from payroll_converter.journal.config import AccountRule, JournalConfig, Location


@dataclass
class JournalLine:
    period: str
    entity: str
    location: str
    employee: str
    account: str
    debit: float
    credit: float
    description: str
    cls: str = ""


@dataclass
class ValidationIssue:
    severity: str  # ERROR | WARNING | INFO
    source: str
    key: str
    message: str


@dataclass
class EmployeeFact:
    """One employee's monthly-aggregated payroll, ready for line building."""
    employee_id: str
    location_name: str
    department: str
    values: dict[str, float]
    name: str = ""


@dataclass
class JournalResult:
    lines: list[JournalLine]
    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return any(i.severity == "ERROR" for i in self.issues)


def build_journal(
    facts: list[EmployeeFact],
    config: JournalConfig,
    period: str,
    *,
    optional_keys: frozenset[str] | set[str] = frozenset(),
) -> JournalResult:
    """Build journal lines from employee facts.

    ``optional_keys`` are canonical keys that are expected to match no rule on some entities
    (e.g. EE/ER/EE+ER benefit variants where only one variant posts per entity). Unmatched
    optional keys are ignored silently; unmatched *other* keys raise a WARNING so a genuinely
    new/unmapped payroll field is surfaced.
    """
    lines: list[JournalLine] = []
    issues: list[ValidationIssue] = []

    paying_entity = config.paying_entity

    for fact in facts:
        location = _resolve_location(fact.location_name, config)
        if location is None:
            issues.append(
                ValidationIssue(
                    "ERROR",
                    f"employee {fact.employee_id}",
                    fact.location_name,
                    f"Location '{fact.location_name}' is not in locations config.",
                )
            )
            continue

        post_entity = location.entity or paying_entity
        cls = fact.department if config.class_from_department else ""

        for key, value in fact.values.items():
            if not value:
                continue
            rule = _find_rule(config.accounts, post_entity, key)
            if rule is None:
                if key not in optional_keys:
                    # a genuinely unexpected unmapped key -> surface it
                    issues.append(
                        ValidationIssue(
                            "WARNING",
                            f"employee {fact.employee_id}",
                            key,
                            f"No account rule for key '{key}' on entity '{post_entity}' "
                            f"(value {value:.2f} not posted).",
                        )
                    )
                continue
            _post_rule(lines, rule, fact, value, period, location, post_entity, paying_entity, cls)

    _validate_balanced(lines, issues)
    return JournalResult(lines=lines, issues=issues)


def _post_rule(
    lines: list[JournalLine],
    rule: AccountRule,
    fact: EmployeeFact,
    value: float,
    period: str,
    location: Location,
    post_entity: str,
    paying_entity: str,
    cls: str,
) -> None:
    is_paying = post_entity == paying_entity
    description = _fill_template(rule.description or rule.pattern, fact, location)

    loc_account = _fill_template(rule.location_account, fact, location)
    if loc_account:
        debit, credit = _sided_amount(value, rule.side)
        lines.append(
            JournalLine(
                period=period,
                entity=post_entity,
                location=location.qb_location,
                employee=fact.employee_id,
                account=loc_account,
                debit=debit,
                credit=credit,
                description=description,
                cls=cls,
            )
        )

    if is_paying:
        return

    # Intercompany mirror lines posted on the paying entity.
    ic_debit = _fill_template(rule.ic_debit, fact, location)
    ic_credit = _fill_template(rule.ic_credit, fact, location)
    if ic_debit:
        debit, credit = _sided_amount(value, "debit")
        lines.append(
            JournalLine(
                period=period,
                entity=paying_entity,
                location=location.qb_location_ic,
                employee=fact.employee_id,
                account=ic_debit,
                debit=debit,
                credit=credit,
                description=description,
                cls=cls,
            )
        )
    if ic_credit:
        debit, credit = _sided_amount(value, "credit")
        lines.append(
            JournalLine(
                period=period,
                entity=paying_entity,
                location=location.qb_location_ic,
                employee=fact.employee_id,
                account=ic_credit,
                debit=debit,
                credit=credit,
                description=description,
                cls=cls,
            )
        )


def _sided_amount(value: float, side: str) -> tuple[float, float]:
    """Post to the configured side; a negative value flips to the opposite side
    so amounts stay positive and QBO-import friendly."""
    amount = round(value, 2)
    if side == "debit":
        return (amount, 0.0) if amount >= 0 else (0.0, -amount)
    return (0.0, amount) if amount >= 0 else (-amount, 0.0)


def _resolve_location(location_name: str, config: JournalConfig) -> Location | None:
    name = _norm(location_name)
    for loc in config.locations:
        if _norm(loc.match_value) == name:
            return loc
    return None


def _find_rule(accounts: list[AccountRule], entity: str, key: str) -> AccountRule | None:
    ent = _norm(entity)
    key_norm = _norm(key)
    key_ci = key_norm.lower()

    best: AccountRule | None = None
    best_score = -1
    for rule in accounts:
        target_ent = _norm(rule.entity or "*")
        if target_ent not in (ent, "*", ""):
            continue

        if rule.pattern_type == "regex":
            if not re.search(rule.pattern, key):
                continue
            type_score = 40
        else:  # literal, case-insensitive
            if _norm(rule.pattern).lower() != key_ci:
                continue
            type_score = 80

        entity_score = 200 if target_ent == ent else 100
        score = entity_score + type_score + rule.priority
        if score > best_score:
            best_score = score
            best = rule
    return best


def _fill_template(template: str, fact: EmployeeFact, location: Location) -> str:
    if not template:
        return ""
    name = fact.name or fact.employee_id
    parts = name.split()
    first = parts[0] if parts else ""
    last = " ".join(parts[1:]) if len(parts) > 1 else ""
    first_initial = f"{first[:1]}." if first else ""
    return (
        template.replace("{Employee}", name)
        .replace("{Name}", name)
        .replace("{FirstInitial}", first_initial)
        .replace("{First}", first)
        .replace("{Last}", last)
        .replace("{Id}", fact.employee_id)
        .replace("{Entity}", location.entity)
        .replace("{Location}", location.code)
    ).strip()


def _validate_balanced(lines: list[JournalLine], issues: list[ValidationIssue]) -> None:
    # overall
    total_debit = round(sum(l.debit for l in lines), 2)
    total_credit = round(sum(l.credit for l in lines), 2)
    if abs(total_debit - total_credit) > 0.01:
        issues.append(
            ValidationIssue(
                "ERROR", "balance", "ALL",
                f"Overall debits ({total_debit:.2f}) != credits ({total_credit:.2f}).",
            )
        )
    # per entity (each entity's JE must independently balance)
    entities = sorted({l.entity for l in lines})
    for entity in entities:
        d = round(sum(l.debit for l in lines if l.entity == entity), 2)
        c = round(sum(l.credit for l in lines if l.entity == entity), 2)
        if abs(d - c) > 0.01:
            issues.append(
                ValidationIssue(
                    "ERROR", "balance", entity,
                    f"Entity {entity} debits ({d:.2f}) != credits ({c:.2f}).",
                )
            )


def _norm(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("​", "").replace("\r", "")).strip()
