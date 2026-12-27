"""Deterministic offline fixtures for the Section 3 first working slice.

All responses here are explicitly labeled SIMULATED FIXTURES — never live market data
or real LLM inference.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from deskpilot.contracts import (
    SECTION3_FIXTURE,
    AgentVerdict,
    Citation,
    EvidenceItem,
    RiskReviewOutput,
    RoleReport,
)

SLICE1_CUTOFF_UTC = datetime(2026, 3, 2, 10, 0, 0, tzinfo=UTC)  # 15:30:00 IST
SLICE1_EXPIRY_UTC = SLICE1_CUTOFF_UTC + timedelta(minutes=30)

SLICE1_DAILY_BARS: list[dict[str, str | int | float]] = [
    {
        "date": "2026-02-23",
        "open": 236.0,
        "high": 240.0,
        "low": 235.0,
        "close": 239.0,
        "volume": 120000,
    },
    {
        "date": "2026-02-24",
        "open": 239.5,
        "high": 242.0,
        "low": 238.0,
        "close": 241.0,
        "volume": 135000,
    },
    {
        "date": "2026-02-25",
        "open": 241.0,
        "high": 244.0,
        "low": 240.0,
        "close": 243.5,
        "volume": 148000,
    },
    {
        "date": "2026-02-26",
        "open": 243.5,
        "high": 246.5,
        "low": 242.0,
        "close": 245.5,
        "volume": 162000,
    },
    {
        "date": "2026-02-27",
        "open": 245.5,
        "high": 248.0,
        "low": 244.0,
        "close": 247.5,
        "volume": 175000,
    },
    {
        "date": "2026-03-02",
        "open": 247.5,
        "high": 250.0,
        "low": 246.5,
        "close": 249.5,
        "volume": 210000,
    },
]


def slice1_evidence() -> list[EvidenceItem]:
    """Typed, cutoff-stamped evidence items visible to all agent roles."""
    masked = str(SECTION3_FIXTURE["masked_symbol"])
    return [
        EvidenceItem(
            evidence_id="ev_mom5_001",
            metric="momentum_5d",
            value=0.0439,
            unit="ratio",
            source="synthetic_daily_bars_v1",
            cutoff_utc=SLICE1_CUTOFF_UTC,
            masked_symbol=masked,
            relative_session=0,
        ),
        EvidenceItem(
            evidence_id="ev_prob_001",
            metric="model_p_pos_net_5d",
            value=0.62,
            unit="probability",
            source="rule_baseline_v1",
            cutoff_utc=SLICE1_CUTOFF_UTC,
            masked_symbol=masked,
            relative_session=0,
        ),
        EvidenceItem(
            evidence_id="ev_vol_001",
            metric="rolling_vol_20d",
            value=0.018,
            unit="daily_std",
            source="synthetic_daily_bars_v1",
            cutoff_utc=SLICE1_CUTOFF_UTC,
            masked_symbol=masked,
            relative_session=0,
        ),
        EvidenceItem(
            evidence_id="ev_adv_001",
            metric="adv_20d_shares",
            value=158333,
            unit="shares",
            source="synthetic_daily_bars_v1",
            cutoff_utc=SLICE1_CUTOFF_UTC,
            masked_symbol=masked,
            relative_session=0,
        ),
        EvidenceItem(
            evidence_id="ev_gap_001",
            metric="gap_stress_loss",
            value=float(Decimal("840.00")),
            unit="INR",
            source="python_stress_engine_v1",
            cutoff_utc=SLICE1_CUTOFF_UTC,
            masked_symbol=masked,
            relative_session=0,
        ),
    ]


def slice1_fixture_reports() -> dict[str, RoleReport | RiskReviewOutput]:
    """SIMULATED deterministic role responses for the Section 3 offline slice."""
    bull = RoleReport(
        role="bull",
        stance="SUPPORT",
        summary=(
            "[SIMULATED FIXTURE] Positive 5-session momentum and model forecast above "
            "0.55 threshold."
        ),
        invalidation_condition=(
            "Close drops below ₹240 reference stop or 5-day momentum turns negative."
        ),
        citations=[
            Citation(
                evidence_id="ev_mom5_001",
                operator=">",
                claimed_value=0.0439,
                threshold=0.0,
                unit="ratio",
                claim="5-session momentum is positive at 0.0439",
            ),
            Citation(
                evidence_id="ev_prob_001",
                operator=">=",
                claimed_value=0.62,
                threshold=0.55,
                unit="probability",
                claim="Model forecast probability meets entry threshold",
            ),
        ],
    )
    bear = RoleReport(
        role="bear",
        stance="OPPOSE",
        summary=(
            "[SIMULATED FIXTURE] Gap-down risk (₹840) exceeds ₹500 risk budget and "
            "vol is non-trivial."
        ),
        invalidation_condition=(
            "Overnight gap risk falls below stop budget or volatility compresses."
        ),
        citations=[
            Citation(
                evidence_id="ev_gap_001",
                operator=">",
                claimed_value=840.0,
                threshold=500.0,
                unit="INR",
                claim="Gap shock loss of ₹840 exceeds ₹500 risk budget",
            ),
            Citation(
                evidence_id="ev_vol_001",
                operator=">",
                claimed_value=0.018,
                threshold=0.015,
                unit="daily_std",
                claim="Daily volatility is elevated above 1.5%",
            ),
        ],
    )
    risk_mgr = RiskReviewOutput(
        verdict=AgentVerdict.PASS,
        reason_codes=["MOMENTUM_SUPPORTED", "GAP_RISK_DISCLOSED"],
        summary=(
            "[SIMULATED FIXTURE] PASS subject to hard Python sizing cap (40 shares) and "
            "disclosed gap loss."
        ),
        counterargument=(
            "Gap exit at ₹230 loses ₹840, above ₹500 risk budget; stop is not a guaranteed ceiling."
        ),
        citations=[
            Citation(
                evidence_id="ev_prob_001",
                operator=">=",
                claimed_value=0.62,
                threshold=0.55,
                unit="probability",
                claim="Model probability meets baseline threshold",
            ),
            Citation(
                evidence_id="ev_gap_001",
                operator="==",
                claimed_value=840.0,
                threshold=None,
                unit="INR",
                claim="Gap loss scenario explicitly recorded at ₹840",
            ),
        ],
    )
    return {"bull": bull, "bear": bear, "risk_manager": risk_mgr}
