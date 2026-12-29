import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import App from "./App";

const STATUS = {
  enabled: true,
  market_open: true,
  activity: "Waiting",
  last_update_ist: "2026-12-28 11:00:00 IST",
  last_error: null,
  provider: "groq",
  model: "test-model",
  prices: [{ symbol: "INFY", price: "1088.10", exchange: "NSE" }],
  signals: { INFY: "DOWN" },
  positions: [],
  account: {
    equity: "502947.47",
    available: "502947.00",
    unrealized_pnl: "0.00",
    daily_loss_pct: 0,
    drawdown_pct: 0,
  },
  decisions: [
    {
      at_ist: "2026-12-28 11:00:00 IST",
      symbol: "INFY",
      outcome: "VETO",
      reason: "Edge too small",
      order_state: "REJECTED",
    },
  ],
  log: [],
};

afterEach(() => vi.unstubAllGlobals());

it("opens on live autopilot data and can pause new trades", async () => {
  const fetchMock = vi.fn(async (path: string, init?: RequestInit) => {
    let body: unknown = [];
    if (path === "/api/health") {
      body = {
        status: "ok",
        contract_version: "1.0.0",
        mode: "PAPER",
        live_enabled: false,
        halted: false,
        halt_reason: "",
        simulated: false,
        autopilot: true,
      };
    } else if (path === "/api/autopilot") {
      body = init?.method === "POST" ? { ...STATUS, enabled: false } : STATUS;
    }
    return new Response(JSON.stringify(body), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);

  render(<App />);
  expect(await screen.findByText("Edge too small")).toBeInTheDocument();
  expect(screen.getByText(/REAL PRICES, VIRTUAL MONEY/)).toBeInTheDocument();
  expect(screen.getByText("₹1,088.10")).toBeInTheDocument();
  expect(screen.getByText("Down, avoid")).toBeInTheDocument();
  expect(screen.queryByText("Experiment Comparison")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Pause new trades" }));
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Resume new trades" })).toBeInTheDocument(),
  );
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/autopilot",
    expect.objectContaining({ method: "POST", body: '{"enabled":false}' }),
  );
});
