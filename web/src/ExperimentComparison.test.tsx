import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import recorded from "../../artifacts/experiment_latest.json";
import { loadExperiment } from "./api/client";
import type { DisagreementCase, ExperimentResponse } from "./api/generated";
import ExperimentComparison from "./components/ExperimentComparison";

const run = recorded as unknown as ExperimentResponse;

it("shows the recorded run when no server is running", async () => {
  render(<ExperimentComparison experiment={await loadExperiment("offline_fixture")} />);

  const row = screen.getByText("D · Debate + Rebuttal", { selector: "strong" }).closest("tr")!;
  const { sharpe, turnover } = run.variants.D.metrics;
  expect(row).toHaveTextContent(sharpe.toFixed(2));
  expect(row).toHaveTextContent(`${turnover!.toFixed(2)}×`);
});

it("says so when debate never changed a verdict, and lists the trades when it did", () => {
  const changed: DisagreementCase = {
    snapshot_id: "exp_1",
    session_date: "2025-08-01",
    masked_symbol: "SYN_009",
    b_verdict: "PASS",
    d_verdict: "VETO",
    ref_trade_net_ret_5d: -0.03,
    impact: "helped_avoid_loss",
    is_synthetic: true,
  };
  const { rerender } = render(<ExperimentComparison experiment={{ ...run, disagreements: [] }} />);
  expect(screen.getByText(/same verdict on every trade/)).toBeInTheDocument();

  rerender(<ExperimentComparison experiment={{ ...run, disagreements: [changed] }} />);
  expect(screen.queryByText(/same verdict on every trade/)).not.toBeInTheDocument();
  expect(screen.getByText("SYN_009")).toBeInTheDocument();
});
