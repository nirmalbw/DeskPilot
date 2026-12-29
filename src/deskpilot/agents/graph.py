"""LangGraph multi-agent debate and single-reviewer pipeline (fail-closed)."""

from __future__ import annotations

from typing import Any, Literal, TypedDict, cast
from uuid import uuid4

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from deskpilot.agents.cache import AgentCache, build_cache_key
from deskpilot.agents.providers import (
    PROMPT_VERSION,
    AgentOutput,
    AgentProvider,
    RoleName,
    _parse_agent_output,
)
from deskpilot.agents.tools import TOOL_VERSION, MarketSnapshot, build_evidence_pack
from deskpilot.agents.validator import detect_prompt_injection, validate_output
from deskpilot.contracts import (
    AgentVerdict,
    EvidenceItem,
    RiskReviewOutput,
    RoleReport,
    Variant,
)

FinalStatus = Literal["VALID_PASS", "VALID_VETO", "VALID_ABSTAIN", "SYSTEM_FAILURE"]


class DebateState(TypedDict):
    snapshot: MarketSnapshot
    variant: Variant
    evidence: list[EvidenceItem]
    bull: RoleReport | None
    bear: RoleReport | None
    bull_rebuttal: RoleReport | None
    bear_rebuttal: RoleReport | None
    single_reviewer: RoleReport | None
    risk_review: RiskReviewOutput | None
    validation_errors: list[str]
    trace_records: list[dict[str, Any]]
    final_verdict: AgentVerdict
    final_status: FinalStatus
    cache_hits: int
    latency_ms: float
    tokens_in: int
    tokens_out: int
    provider_name: str
    is_simulated: bool


def _invoke_role(
    state: DebateState,
    role: RoleName,
    prior_messages: list[AgentOutput],
    provider: AgentProvider,
    cache: AgentCache | None,
) -> dict[str, Any]:
    snap = state["snapshot"]
    evidence = state["evidence"]
    canonical_input = {
        "snapshot": snap.model_dump(mode="json"),
        "evidence": [item.model_dump(mode="json") for item in evidence],
        "prior_messages": [msg.model_dump(mode="json") for msg in prior_messages],
    }
    cache_key = build_cache_key(
        snap.snapshot_id,
        provider.model,
        TOOL_VERSION,
        PROMPT_VERSION,
        role,
        canonical_input,
        provider_name=provider.name,
        is_simulated=provider.is_simulated,
    )

    cache_hit = False
    output: AgentOutput | None = None
    telemetry: dict[str, int | float] = {"latency_ms": 0.0, "tokens_in": 0, "tokens_out": 0}
    uncached_telemetry: dict[str, int | float] = {
        "latency_ms": 0.0,
        "tokens_in": 0,
        "tokens_out": 0,
    }
    errors = list(state["validation_errors"])
    traces = list(state["trace_records"])
    cache_hits = state["cache_hits"]

    if cache is not None:
        cached = cache.get(cache_key)
        if cached is not None:
            try:
                output = _parse_agent_output(role, cached["output"])
                raw_tel = cached.get("telemetry", {})
                if isinstance(raw_tel, dict):
                    uncached_telemetry = {
                        "latency_ms": float(raw_tel.get("latency_ms", 0.0)),
                        "tokens_in": int(raw_tel.get("tokens_in", 0)),
                        "tokens_out": int(raw_tel.get("tokens_out", 0)),
                    }
                cache_hit = True
                cache_hits += 1
            except Exception as exc:
                err_msg = f"CACHE_CORRUPT:{role}:{exc}"
                errors.append(err_msg)
                traces.append(
                    {
                        "role": role,
                        "ok": False,
                        "cache_hit": True,
                        "cache_key": cache_key,
                        "provider": provider.name,
                        "model": provider.model,
                        "is_simulated": provider.is_simulated,
                        "latency_ms": 0.0,
                        "tokens_in": 0,
                        "tokens_out": 0,
                        "uncached_latency_ms": 0.0,
                        "uncached_tokens_in": 0,
                        "uncached_tokens_out": 0,
                        "validation_ok": False,
                        "validation_errors": [err_msg],
                        "citation_accuracy": 0.0,
                        "unsupported_claims": 0,
                        "injection_detected": False,
                        "error_kind": "schema",
                        "error": err_msg,
                    }
                )
                return {
                    "validation_errors": errors,
                    "trace_records": traces,
                    "cache_hits": cache_hits,
                }

    if output is None:
        try:
            output, telemetry = provider.generate_role(role, snap, evidence, prior_messages)
            uncached_telemetry = dict(telemetry)
        except Exception as exc:
            err_code = "PROVIDER_TIMEOUT" if isinstance(exc, TimeoutError) else "PROVIDER_ERROR"
            err_msg = f"{err_code}:{role}:{type(exc).__name__}:{exc}"
            errors.append(err_msg)
            traces.append(
                {
                    "role": role,
                    "ok": False,
                    "cache_hit": False,
                    "cache_key": cache_key,
                    "provider": provider.name,
                    "model": provider.model,
                    "is_simulated": provider.is_simulated,
                    "latency_ms": 0.0,
                    "tokens_in": 0,
                    "tokens_out": 0,
                    "uncached_latency_ms": 0.0,
                    "uncached_tokens_in": 0,
                    "uncached_tokens_out": 0,
                    "validation_ok": False,
                    "validation_errors": [err_msg],
                    "citation_accuracy": 0.0,
                    "unsupported_claims": 0,
                    "injection_detected": False,
                    "error_kind": "provider",
                    "error": f"{err_code}:{exc}",
                }
            )
            return {
                "validation_errors": errors,
                "trace_records": traces,
                "cache_hits": cache_hits,
            }

    lat = float(telemetry.get("latency_ms", 0.0))
    tin = int(telemetry.get("tokens_in", 0))
    tout = int(telemetry.get("tokens_out", 0))
    traces.append(
        {
            "role": role,
            "ok": True,
            "cache_hit": cache_hit,
            "cache_key": cache_key,
            "provider": provider.name,
            "model": provider.model,
            "is_simulated": provider.is_simulated,
            "latency_ms": lat,
            "tokens_in": tin,
            "tokens_out": tout,
            "uncached_latency_ms": float(uncached_telemetry.get("latency_ms", 0.0)),
            "uncached_tokens_in": int(uncached_telemetry.get("tokens_in", 0)),
            "uncached_tokens_out": int(uncached_telemetry.get("tokens_out", 0)),
            "validation_ok": False,
            "validation_errors": [],
            "citation_accuracy": 0.0,
            "unsupported_claims": 0,
            "injection_detected": False,
            "error_kind": "none",
        }
    )

    state_field = "risk_review" if role == "risk_manager" else role
    return {
        state_field: output,
        "validation_errors": errors,
        "trace_records": traces,
        "cache_hits": cache_hits,
        "latency_ms": state["latency_ms"] + lat,
        "tokens_in": state["tokens_in"] + tin,
        "tokens_out": state["tokens_out"] + tout,
    }


def _collect_outputs(state: DebateState) -> list[tuple[str, AgentOutput]]:
    pairs: list[tuple[str, AgentOutput]] = []
    for key in ("bull", "bear", "bull_rebuttal", "bear_rebuttal", "single_reviewer", "risk_review"):
        val = cast(AgentOutput | None, state.get(key))
        if val is not None:
            pairs.append((key, val))
    return pairs


def _stance_to_verdict(stance: str) -> tuple[AgentVerdict, FinalStatus]:
    if stance == "SUPPORT":
        return AgentVerdict.PASS, "VALID_PASS"
    if stance == "OPPOSE":
        return AgentVerdict.VETO, "VALID_VETO"
    return AgentVerdict.ABSTAIN, "VALID_ABSTAIN"


def _verdict_to_status(verdict: AgentVerdict) -> FinalStatus:
    if verdict == AgentVerdict.PASS:
        return "VALID_PASS"
    if verdict == AgentVerdict.VETO:
        return "VALID_VETO"
    return "VALID_ABSTAIN"


def build_decision_graph(
    provider: AgentProvider,
    *,
    cache: AgentCache | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    require_human_interrupt: bool = False,
) -> Any:
    """Compile the sequential LangGraph debate pipeline (laptop-friendly CPU mode)."""
    # Sequential Bull -> Bear execution avoids local CPU contention on laptop Ollama runs
    # while keeping Bull and Bear logically independent (neither receives the other's report).
    builder: StateGraph[DebateState] = StateGraph(DebateState)

    def build_evidence_node(state: DebateState) -> dict[str, Any]:
        try:
            evidence = build_evidence_pack(state["snapshot"])
            return {"evidence": evidence}
        except Exception as exc:
            return {"validation_errors": [*state["validation_errors"], f"EVIDENCE_ERROR:{exc}"]}

    def single_reviewer_node(state: DebateState) -> dict[str, Any]:
        if state["validation_errors"]:
            return {}
        return _invoke_role(state, "single_reviewer", [], provider, cache)

    def bull_node(state: DebateState) -> dict[str, Any]:
        if state["validation_errors"]:
            return {}
        return _invoke_role(state, "bull", [], provider, cache)

    def bear_node(state: DebateState) -> dict[str, Any]:
        if state["validation_errors"]:
            return {}
        return _invoke_role(state, "bear", [], provider, cache)

    def bull_rebuttal_node(state: DebateState) -> dict[str, Any]:
        if state["validation_errors"]:
            return {}
        prior: list[AgentOutput] = [m for m in (state["bull"], state["bear"]) if m is not None]
        return _invoke_role(state, "bull_rebuttal", prior, provider, cache)

    def bear_rebuttal_node(state: DebateState) -> dict[str, Any]:
        if state["validation_errors"]:
            return {}
        prior: list[AgentOutput] = [m for m in (state["bull"], state["bear"]) if m is not None]
        return _invoke_role(state, "bear_rebuttal", prior, provider, cache)

    def risk_manager_node(state: DebateState) -> dict[str, Any]:
        if state["validation_errors"]:
            return {}
        prior: list[AgentOutput] = [
            m
            for m in (
                state["bull"],
                state["bear"],
                state["bull_rebuttal"],
                state["bear_rebuttal"],
            )
            if m is not None
        ]
        return _invoke_role(state, "risk_manager", prior, provider, cache)

    def validate_node(state: DebateState) -> dict[str, Any]:
        errors = list(state["validation_errors"])
        snap = state["snapshot"]
        note_hits = detect_prompt_injection(snap.sector_note) if snap.sector_note else []
        note_errors = [f"PROMPT_INJECTION:untrusted:sector_note:{hit}" for hit in note_hits]
        errors.extend(note_errors)

        reports = dict(_collect_outputs(state))
        updated_traces: list[dict[str, Any]] = []
        for rec in state["trace_records"]:
            entry = dict(rec)
            if not entry.get("ok", False):
                updated_traces.append(entry)
                continue
            role = str(entry.get("role", ""))
            label = "risk_review" if role == "risk_manager" else role
            report = reports.get(label)
            if report is None:
                entry["validation_ok"] = False
                entry["validation_errors"] = [f"MISSING_OUTPUT:{role}"]
                entry["citation_accuracy"] = 0.0
                entry["unsupported_claims"] = 0
                entry["injection_detected"] = bool(note_hits)
                entry["error_kind"] = "injection" if note_hits else "schema"
                errors.append(f"{label}:MISSING_OUTPUT:{role}")
                updated_traces.append(entry)
                continue

            vr = validate_output(
                report,
                state["evidence"],
                snap.cutoff_utc,
                expected_masked_symbol=snap.masked_symbol,
            )
            role_errors = list(vr.errors)
            if not vr.ok:
                errors.extend(f"{label}:{err}" for err in vr.errors)
            inj = vr.injection_detected or bool(note_hits)
            role_ok = vr.ok and not note_hits
            if inj:
                error_kind = "injection"
            elif not vr.ok:
                error_kind = "schema"
            else:
                error_kind = "none"

            entry["validation_ok"] = role_ok
            entry["validation_errors"] = role_errors + note_errors
            entry["citation_accuracy"] = vr.citation_accuracy
            entry["unsupported_claims"] = vr.unsupported_claims
            entry["injection_detected"] = inj
            entry["error_kind"] = error_kind
            updated_traces.append(entry)

            # Persist only validated outputs from clean snapshots into AgentCache.
            if cache is not None and not entry.get("cache_hit") and role_ok:
                cache.put(
                    str(entry["cache_key"]),
                    {
                        "output": report.model_dump(mode="json"),
                        "telemetry": {
                            "latency_ms": float(entry.get("uncached_latency_ms", 0.0)),
                            "tokens_in": int(entry.get("uncached_tokens_in", 0)),
                            "tokens_out": int(entry.get("uncached_tokens_out", 0)),
                        },
                    },
                )

        return {"validation_errors": errors, "trace_records": updated_traces}

    def finalize_node(state: DebateState) -> dict[str, Any]:
        variant = state["variant"]
        if variant == Variant.A:
            return {"final_verdict": AgentVerdict.PASS, "final_status": "VALID_PASS"}

        if state["validation_errors"]:
            return {"final_verdict": AgentVerdict.ABSTAIN, "final_status": "SYSTEM_FAILURE"}

        if variant == Variant.B:
            single = state["single_reviewer"]
            if single is None:
                return {
                    "validation_errors": ["MISSING_SINGLE_REVIEWER"],
                    "final_verdict": AgentVerdict.ABSTAIN,
                    "final_status": "SYSTEM_FAILURE",
                }
            verdict, status = _stance_to_verdict(single.stance)
            return {"final_verdict": verdict, "final_status": status}

        review = state["risk_review"]
        if review is None:
            return {
                "validation_errors": ["MISSING_RISK_REVIEW"],
                "final_verdict": AgentVerdict.ABSTAIN,
                "final_status": "SYSTEM_FAILURE",
            }
        return {
            "final_verdict": review.verdict,
            "final_status": _verdict_to_status(review.verdict),
        }

    def human_review_node(state: DebateState) -> dict[str, Any]:
        decision = interrupt(
            {
                "snapshot_id": state["snapshot"].snapshot_id,
                "masked_symbol": state["snapshot"].masked_symbol,
                "variant": state["variant"].value,
                "final_verdict": state["final_verdict"].value,
                "final_status": state["final_status"],
                "validation_errors": list(state["validation_errors"]),
            }
        )
        # Never allow human approval to override a SYSTEM_FAILURE or VETO.
        approved = decision is True or (
            isinstance(decision, str) and decision.strip().lower() in {"approve", "approved", "yes"}
        )
        if not approved and state["final_status"] == "VALID_PASS":
            return {"final_verdict": AgentVerdict.VETO, "final_status": "VALID_VETO"}
        return {}

    def route_start(state: DebateState) -> str:
        return "finalize" if state["variant"] == Variant.A else "build_evidence"

    def route_after_evidence(state: DebateState) -> str:
        if state["validation_errors"]:
            return "finalize"
        return "single_reviewer" if state["variant"] == Variant.B else "bull"

    def route_after_bear(state: DebateState) -> str:
        return "bull_rebuttal" if state["variant"] == Variant.D else "risk_manager"

    builder.add_node("build_evidence", build_evidence_node)
    builder.add_node("single_reviewer", single_reviewer_node)
    builder.add_node("bull", bull_node)
    builder.add_node("bear", bear_node)
    builder.add_node("bull_rebuttal", bull_rebuttal_node)
    builder.add_node("bear_rebuttal", bear_rebuttal_node)
    builder.add_node("risk_manager", risk_manager_node)
    builder.add_node("validate", validate_node)
    builder.add_node("finalize", finalize_node)

    builder.add_conditional_edges(START, route_start, ["build_evidence", "finalize"])
    builder.add_conditional_edges(
        "build_evidence", route_after_evidence, ["single_reviewer", "bull", "finalize"]
    )
    builder.add_edge("single_reviewer", "validate")
    builder.add_edge("bull", "bear")
    builder.add_conditional_edges("bear", route_after_bear, ["bull_rebuttal", "risk_manager"])
    builder.add_edge("bull_rebuttal", "bear_rebuttal")
    builder.add_edge("bear_rebuttal", "risk_manager")
    builder.add_edge("risk_manager", "validate")
    builder.add_edge("validate", "finalize")

    if require_human_interrupt:
        builder.add_node("human_review", human_review_node)
        builder.add_edge("finalize", "human_review")
        builder.add_edge("human_review", END)
    else:
        builder.add_edge("finalize", END)

    # Only a paused human review needs saved state; otherwise checkpointing is pure overhead.
    if checkpointer is None and require_human_interrupt:
        checkpointer = InMemorySaver()
    return builder.compile(checkpointer=checkpointer)


def make_initial_state(
    snapshot: MarketSnapshot,
    variant: Variant,
    provider: AgentProvider,
) -> DebateState:
    return DebateState(
        snapshot=snapshot,
        variant=variant,
        evidence=[],
        bull=None,
        bear=None,
        bull_rebuttal=None,
        bear_rebuttal=None,
        single_reviewer=None,
        risk_review=None,
        validation_errors=[],
        trace_records=[],
        final_verdict=AgentVerdict.ABSTAIN,
        final_status="SYSTEM_FAILURE",
        cache_hits=0,
        latency_ms=0.0,
        tokens_in=0,
        tokens_out=0,
        provider_name=provider.name,
        is_simulated=provider.is_simulated,
    )


def run_decision_graph(
    snapshot: MarketSnapshot,
    variant: Variant,
    provider: AgentProvider,
    *,
    cache: AgentCache | None = None,
    require_human_interrupt: bool = False,
    thread_id: str | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    graph: Any | None = None,
) -> DebateState:
    """Execute the LangGraph decision pipeline and return the final typed DebateState.

    Compiling costs far more than one run, so callers with many candidates should build the
    graph once with `build_decision_graph` and pass it as `graph`.
    """
    if graph is None:
        graph = build_decision_graph(
            provider,
            cache=cache,
            checkpointer=checkpointer,
            require_human_interrupt=require_human_interrupt,
        )
    tid = thread_id or f"{snapshot.snapshot_id}:{variant.value}:{uuid4().hex[:8]}"
    result = graph.invoke(
        make_initial_state(snapshot, variant, provider),
        config={"configurable": {"thread_id": tid}},
    )
    return cast(DebateState, result)
