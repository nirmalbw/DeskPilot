"""Gap-shock and historical return-vector stress calculations."""

from __future__ import annotations

import math
from decimal import Decimal

from deskpilot.contracts import ZERO, FrozenModel, ValidationError, round_paise


class GapStressResult(FrozenModel):
    quantity: int
    entry_price: Decimal
    shock_price: Decimal
    friction_per_share: Decimal
    loss_per_share: Decimal
    total_loss: Decimal


class HistoricalStressResult(FrozenModel):
    scenario_pnls: list[Decimal]
    worst_loss: Decimal
    p95_loss: Decimal


def gap_shock_impact(
    quantity: int,
    entry_price: Decimal,
    shock_price: Decimal,
    friction_per_share: Decimal,
) -> GapStressResult:
    """Compute conservative gap-down exit loss for a long equity position."""
    if quantity < 0:
        raise ValidationError("quantity must be non-negative.")
    for name, val in (
        ("entry_price", entry_price),
        ("shock_price", shock_price),
        ("friction_per_share", friction_per_share),
    ):
        if not val.is_finite() or val < 0:
            raise ValidationError(f"{name} must be finite and non-negative.")

    loss_per_share = max(ZERO, entry_price - shock_price + friction_per_share)
    return GapStressResult(
        quantity=quantity,
        entry_price=entry_price,
        shock_price=shock_price,
        friction_per_share=friction_per_share,
        loss_per_share=round_paise(loss_per_share),
        total_loss=round_paise(Decimal(quantity) * loss_per_share),
    )


def historical_vector_stress(
    positions: list[tuple[str, int, Decimal]],
    return_vectors: list[list[float]],
) -> HistoricalStressResult:
    """Apply historical scenario return vectors across `(symbol, qty, price)` positions."""
    if not return_vectors:
        raise ValidationError("return_vectors must not be empty.")
    for symbol, qty, price in positions:
        if qty < 0 or not price.is_finite() or price < 0:
            raise ValidationError(f"Invalid position for {symbol}: qty/price must be non-negative.")

    n_pos = len(positions)
    scenario_pnls: list[Decimal] = []
    for i, vec in enumerate(return_vectors):
        if len(vec) != n_pos:
            raise ValidationError(
                f"return_vectors[{i}] length {len(vec)} does not match {n_pos} positions."
            )
        if not all(math.isfinite(r) for r in vec):
            raise ValidationError(f"return_vectors[{i}] contains non-finite return.")
        pnl = sum(
            (
                Decimal(qty) * price * Decimal(str(r))
                for (_, qty, price), r in zip(positions, vec, strict=True)
            ),
            ZERO,
        )
        scenario_pnls.append(round_paise(pnl))

    losses = sorted(max(ZERO, -pnl) for pnl in scenario_pnls)
    idx = 0.95 * (len(losses) - 1)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    frac = Decimal(str(idx - lo))
    p95_loss = round_paise(losses[lo] + (losses[hi] - losses[lo]) * frac)

    return HistoricalStressResult(
        scenario_pnls=scenario_pnls,
        worst_loss=losses[-1],
        p95_loss=p95_loss,
    )
