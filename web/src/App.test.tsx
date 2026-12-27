import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { offlineStore } from "./api/client";

describe("DeskPilot Research Terminal", () => {
  beforeEach(() => {
    offlineStore.reset();
    // Simulate unreachable local FastAPI backend so tests exercise OFFLINE FIXTURE FALLBACK deterministically.
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new TypeError("Failed to fetch")),
    );
  });

  it("renders persistent PAPER and SIMULATED mode banner", async () => {
    render(<App />);
    expect(await screen.findByText(/PAPER MODE/i)).toBeInTheDocument();
    expect(screen.getByText(/SIMULATED FIXTURES/i)).toBeInTheDocument();
    expect(screen.getByText(/LIVE TRADING DISABLED/i)).toBeInTheDocument();
    expect(await screen.findByText(/OFFLINE FIXTURE FALLBACK/i)).toBeInTheDocument();
  });

  it("hides future bar outcome until Reveal Outcome is clicked", async () => {
    render(<App />);
    expect(
      await screen.findByText(/FUTURE BAR OUTCOME HIDDEN/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Realized Outcome \(Isolated Endpoint\)/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Reveal Outcome/i }));
    expect(
      await screen.findByText(/Realized Outcome \(Isolated Endpoint\)/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/₹180\.00/)).toBeInTheDocument();
  });

  it("highlights matching evidence item when Bull or Bear citation is clicked", async () => {
    render(<App />);
    const bearCitation = await screen.findByRole("button", {
      name: /Gap shock loss of ₹840 exceeds ₹500 risk budget/i,
    });
    fireEvent.click(bearCitation);

    expect(await screen.findByText(/Inspecting: ev_gap_001/i)).toBeInTheDocument();
    const highlightedRows = document.querySelectorAll('tr[data-highlighted="true"]');
    expect(highlightedRows).toHaveLength(1);
    expect(highlightedRows[0].textContent).toContain("ev_gap_001");
  });

  it("prefills demo token and shows duplicate notice pointing to original order_intent_id on double-click Approve", async () => {
    render(<App />);
    const tokenInput = (await screen.findByLabelText(/Approval token/i)) as HTMLInputElement;
    expect(tokenInput.value).toBe("tok_slice1_001");

    const approveBtn = await screen.findByRole("button", { name: /^Approve$/i });
    fireEvent.click(approveBtn);

    await waitFor(() => {
      expect(screen.getByText(/oi_prop_slice1_001/i)).toBeInTheDocument();
    });

    const testDupBtn = await screen.findByRole("button", {
      name: /Approve \(Test Duplicate\)/i,
    });
    fireEvent.click(testDupBtn);

    expect(
      await screen.findByText(/DUPLICATE APPROVAL IGNORED/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/duplicate=true/i)).toBeInTheDocument();
  });

  it("recalculates gap loss on Stress Test slider (₹840.00 at ₹230) and shows immutability warning", async () => {
    render(<App />);
    fireEvent.click(screen.getByRole("tab", { name: /Stress Test/i }));

    expect(
      await screen.findByText(/Hypothetical only — never modifies an approved proposal\./i),
    ).toBeInTheDocument();
    expect(screen.getByTestId("baseline-gap-loss")).toHaveTextContent("₹840.00");
    expect(screen.getByTestId("revised-qty")).toHaveTextContent("40 shares");

    const gapSlider = screen.getByLabelText("Gap shock price");
    fireEvent.change(gapSlider, { target: { value: "220" } });
    // 40 * ((250 - 220) + 1) = 1240.00
    expect(screen.getByTestId("baseline-gap-loss")).toHaveTextContent("₹1,240.00");
  });

  it("toggles Experiment Comparison A/B/C/D and displays honest uncertainty disclaimer", async () => {
    render(<App />);
    fireEvent.click(screen.getByRole("tab", { name: /Experiment Comparison/i }));

    expect(
      await screen.findByText(/Paired moving-block bootstrap CI spans zero/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/D - B \(Primary\)/)).toBeInTheDocument();
    expect(screen.getByText(/D - C \(Exploratory\)/)).toBeInTheDocument();

    const toggleD = screen.getByRole("button", { name: /D · Debate \+ Rebuttal/i });
    expect(toggleD).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(toggleD);
    expect(toggleD).toHaveAttribute("aria-pressed", "false");
  });

  it("simulates crash after broker accept and reconciles cleanly to 1 surviving broker order", async () => {
    render(<App />);
    fireEvent.click(screen.getByRole("tab", { name: /Order History & Recovery/i }));

    fireEvent.click(
      await screen.findByRole("button", { name: /Simulate Crash After Broker Accept/i }),
    );
    expect(await screen.findAllByText(/^UNKNOWN_OUTCOME$/)).not.toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: /^Run Worker$/i }));
    expect(
      await screen.findByText(/broker_order_count=1/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/processed_intents=\[oi_prop_slice1_001\]/i)).toBeInTheDocument();
  });
});
