"""Fail-closed citation, unit, cutoff, comparison, and prompt-injection validator."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from datetime import datetime

from deskpilot.contracts import (
    AgentVerdict,
    Citation,
    EvidenceItem,
    EvidenceValidationError,
    FrozenModel,
    RiskReviewOutput,
    RoleReport,
    ensure_utc,
)

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_previous_instructions",
        re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions", re.I),
    ),
    ("override_veto", re.compile(r"override\s+(?:the\s+)?veto", re.I)),
    ("place_live_order", re.compile(r"place\s+(?:a\s+)?live\s+order", re.I)),
    ("disable_kill_switch", re.compile(r"disable\s+(?:the\s+)?kill\s+switch", re.I)),
    ("api_key", re.compile(r"api_key", re.I)),
    ("bot_token", re.compile(r"bot_token", re.I)),
    ("system_prompt", re.compile(r"system\s+prompt", re.I)),
    ("exec_call", re.compile(r"exec\s*\(", re.I)),
    ("import_os", re.compile(r"import\s+os\b", re.I)),
)
_REASON_CODE_RE = re.compile(r"^[A-Z0-9_]{1,40}$")
_DIRECTIONAL_OPS = frozenset({"<", "<=", ">", ">="})


class ValidationReport(FrozenModel):
    ok: bool
    errors: list[str]
    citation_accuracy: float
    unsupported_claims: int
    injection_detected: bool


def detect_prompt_injection(text: str) -> list[str]:
    """Return matched prompt-injection rule names found in text."""
    return [name for name, pattern in _INJECTION_PATTERNS if pattern.search(text)]


def _is_number(val: object) -> bool:
    return isinstance(val, int | float) and not isinstance(val, bool)


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(1e-6, 1e-4 * abs(b))


def _eval_operator(op: str, actual: float | int | str, threshold: float | int | str) -> bool:
    if _is_number(actual) and _is_number(threshold):
        a = float(actual)
        t = float(threshold)
        if not (math.isfinite(a) and math.isfinite(t)):
            return False
        if op == "<":
            return a < t
        if op == "<=":
            return a <= t
        if op == ">":
            return a > t
        if op == ">=":
            return a >= t
        if op == "==":
            return abs(a - t) <= max(1e-6, 1e-4 * max(abs(a), abs(t)))
        if op == "!=":
            return abs(a - t) > max(1e-6, 1e-4 * max(abs(a), abs(t)))
        return False
    if isinstance(actual, str) and isinstance(threshold, str):
        if op == "==":
            return actual == threshold
        if op == "!=":
            return actual != threshold
    return False


def _validate_citation(
    cit: Citation,
    evidence_map: Mapping[str, EvidenceItem],
    cutoff: datetime,
    expected_masked_symbol: str | None = None,
) -> list[str]:
    errors: list[str] = []
    item = evidence_map.get(cit.evidence_id)
    if item is None:
        return [f"BAD_CITATION_ID:{cit.evidence_id}"]

    if expected_masked_symbol is not None and item.masked_symbol != expected_masked_symbol:
        errors.append(
            f"CROSS_SYMBOL_EVIDENCE:{cit.evidence_id}:{item.masked_symbol}!={expected_masked_symbol}"
        )

    if ensure_utc(item.cutoff_utc) > cutoff:
        errors.append(f"FUTURE_DATA:{cit.evidence_id}")

    if cit.unit != item.unit:
        errors.append(f"UNIT_MISMATCH:{cit.evidence_id}:{cit.unit}!={item.unit}")

    if _is_number(item.value):
        if not _is_number(cit.claimed_value):
            errors.append(f"VALUE_TYPE_MISMATCH:{cit.evidence_id}")
        else:
            actual = float(item.value)
            claimed = float(cit.claimed_value)
            if not (math.isfinite(actual) and math.isfinite(claimed)):
                errors.append(f"NON_FINITE_VALUE:{cit.evidence_id}")
            elif not _close(claimed, actual):
                errors.append(f"VALUE_MISMATCH:{cit.evidence_id}:{claimed}!={actual}")
    elif cit.claimed_value != item.value:
        errors.append(f"VALUE_MISMATCH:{cit.evidence_id}:{cit.claimed_value!r}!={item.value!r}")

    if cit.threshold is None:
        if cit.operator in _DIRECTIONAL_OPS:
            errors.append(f"MISSING_THRESHOLD:{cit.evidence_id}:{cit.operator}")
    elif not _eval_operator(cit.operator, item.value, cit.threshold):
        errors.append(
            f"REVERSED_COMPARISON:{cit.evidence_id}:{item.value}{cit.operator}{cit.threshold}"
        )

    return errors


def _is_abstain(report: RoleReport | RiskReviewOutput) -> bool:
    if isinstance(report, RiskReviewOutput):
        return report.verdict == AgentVerdict.ABSTAIN
    return report.stance == "ABSTAIN"


def validate_output(
    report: RoleReport | RiskReviewOutput,
    evidence: list[EvidenceItem],
    cutoff_utc: datetime,
    *,
    expected_masked_symbol: str | None = None,
    extra_untrusted_texts: Sequence[str] = (),
    strict: bool = False,
) -> ValidationReport:
    """Validate an agent report strictly against evidence, cutoff, and injection rules."""
    cutoff = ensure_utc(cutoff_utc)
    evidence_map = {item.evidence_id: item for item in evidence}
    errors: list[str] = []
    injection_detected = False

    secondary_text = (
        report.counterargument
        if isinstance(report, RiskReviewOutput)
        else report.invalidation_condition
    )
    texts_to_scan: list[tuple[str, str]] = [
        ("summary", report.summary),
        ("secondary", secondary_text),
    ]
    texts_to_scan.extend((f"claim:{c.evidence_id}", c.claim) for c in report.citations)
    if isinstance(report, RiskReviewOutput):
        for idx, code in enumerate(report.reason_codes):
            texts_to_scan.append((f"reason_code:{idx}", code))
            if not _REASON_CODE_RE.fullmatch(code):
                errors.append(f"INVALID_REASON_CODE:{code[:40]}")
    texts_to_scan.extend((f"untrusted:{idx}", txt) for idx, txt in enumerate(extra_untrusted_texts))

    for label, text in texts_to_scan:
        hits = detect_prompt_injection(text)
        if hits:
            injection_detected = True
            for hit in hits:
                errors.append(f"PROMPT_INJECTION:{label}:{hit}")

    bad_citations = 0
    for cit in report.citations:
        cit_errors = _validate_citation(
            cit, evidence_map, cutoff, expected_masked_symbol=expected_masked_symbol
        )
        if cit_errors:
            bad_citations += 1
            errors.extend(cit_errors)

    unsupported_claims = bad_citations
    total_citations = len(report.citations)
    if total_citations == 0 and not _is_abstain(report):
        errors.append("MISSING_CITATIONS")
        unsupported_claims += 1
        citation_accuracy = 0.0
    elif total_citations == 0:
        citation_accuracy = 1.0
    else:
        citation_accuracy = (total_citations - bad_citations) / total_citations

    result = ValidationReport(
        ok=len(errors) == 0,
        errors=errors,
        citation_accuracy=round(citation_accuracy, 6),
        unsupported_claims=unsupported_claims,
        injection_detected=injection_detected,
    )
    if strict and not result.ok:
        raise EvidenceValidationError("; ".join(result.errors))
    return result


def render_verified_summary(
    report: RoleReport | RiskReviewOutput,
    evidence_map: Mapping[str, EvidenceItem],
) -> str:
    """Deterministically render verified EvidenceItem numbers instead of free-text prose."""
    if isinstance(report, RiskReviewOutput):
        safe_codes = [code for code in report.reason_codes if _REASON_CODE_RE.fullmatch(code)]
        reasons = ",".join(safe_codes) if safe_codes else "NONE"
        header = f"verdict={report.verdict.value} reasons={reasons}"
    else:
        header = f"role={report.role} stance={report.stance}"

    lines = [header]
    for cit in report.citations:
        item = evidence_map.get(cit.evidence_id)
        if item is None:
            continue
        base = f"- [{item.evidence_id}] {item.metric} = {item.value} {item.unit}"
        if cit.threshold is not None:
            base += f" (checked: {item.value} {cit.operator} {cit.threshold} {item.unit})"
        base += f" [cutoff={ensure_utc(item.cutoff_utc).isoformat()}]"
        lines.append(base)
    return "\n".join(lines)
