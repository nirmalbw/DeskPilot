import { render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import published from "../../artifacts/market_study.json";
import App from "./App";
import type { MarketStudy as Study } from "./api/generated";
import MarketStudy, { headline } from "./components/MarketStudy";

const study = published as Study;
const pct = (value: number) => `${(value * 100).toFixed(1)}%`;

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.location.hash = "";
});

it("opens from a #study link and shows the published result without a server", async () => {
  window.location.hash = "#study";
  render(<App />);
  expect(await screen.findByText(/HISTORICAL TEST ON REAL PRICES/)).toBeInTheDocument();
  expect(await screen.findByText(new RegExp(headline(study.test.money_test)))).toBeInTheDocument();
  for (const key of ["model", "average", "nifty50"] as const) {
    expect(screen.getAllByText(pct(study.test.results[key].yearly_return)).length).toBeGreaterThan(0);
  }
});

it("states the verdict the numbers support, including failure", () => {
  const gap = { yearly_gap: -0.04, low: -0.1, high: 0.02, verdict: "unclear" as const };
  expect(headline(gap)).toMatch(/did not beat/);
  expect(headline({ ...gap, yearly_gap: 0.04 })).toMatch(/not by enough to rule out luck/);
  expect(headline({ ...gap, verdict: "worse" })).toMatch(/did worse/);
  expect(headline({ ...gap, verdict: "better" })).toMatch(/^The trained model beat/);
});

it("keeps the written explanation true to the data", () => {
  const later = study.test.after_the_fact;
  const { training_years: before, test_years: after } = later.month_ahead_return_calmest_to_wildest;
  // "Before 2020 the wildest stocks lost money ... then the pattern flipped."
  expect(before[4]).toBeLessThan(0);
  expect(after[4]).toBeGreaterThan(after[0]);
  // "Each step adds one mistake": every step must inflate the result further.
  const steps = later.bias_ladder.map((s) => s.yearly_return);
  expect([study.test.results.model.yearly_return, ...steps]).toEqual(
    [study.test.results.model.yearly_return, ...steps].sort((a, b) => a - b),
  );
});

it("lists every year and every changed choice in plain words", () => {
  render(<MarketStudy study={study} error={null} />);
  const years = screen.getByRole("heading", { name: "Year by year" }).closest("section")!;
  expect(within(years).getAllByRole("row")).toHaveLength(1 + Object.keys(study.test.by_year.model).length);
  const choices = screen.getByRole("heading", { name: /other choices/ }).closest("section")!;
  expect(within(choices).getAllByRole("row")).toHaveLength(1 + study.test.robustness.length);
  expect(choices.textContent).not.toMatch(/_/); // No raw keys from the file leak into the page.
});

it("explains a missing result instead of showing an empty page", () => {
  render(<MarketStudy study={null} error="Study result not found." />);
  expect(screen.getByText(/Study result not found/)).toBeInTheDocument();
});
