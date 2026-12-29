import type { ReactNode } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { MarketStudy as Study, StudyGap } from "../api/generated";

// Checked for colour-blind separation and contrast on the card background.
const COLOR = {
  model: "#cf8f3f",
  average: "#5b93c9",
  mistake: "#c8506b",
  context: "#7f8c99",
  grid: "#26323e",
  ink: "#f1ece1",
};
const TICK = { fill: "#9aa6b2", fontSize: 11, fontFamily: "IBM Plex Mono" };

const LINES = [
  { key: "average", label: "Average stock", color: COLOR.average },
  { key: "model", label: "Trained model", color: COLOR.model },
  { key: "nifty50", label: "Nifty 50", color: COLOR.context },
] as const;

const LADDER_LABELS: Record<string, string> = {
  honest: "The honest test",
  test_on_todays_list: "Test only on companies that are large today",
  train_on_todays_list: "Train on that same list",
  train_on_test_years: "Let training see the test years",
  free_trades_at_signal_price: "Trade free, at the price the signal came from",
};

const CHOICE_LABELS: Record<string, string> = {
  as_designed: "As designed",
  double_costs: "Double the trading costs",
  vanished_worth_nothing: "Shares that stop trading become worthless",
  ten_holdings: "10 stocks instead of 20",
  forty_holdings: "40 stocks instead of 20",
  retrained_every_year: "Retrain the model every January",
  cash_in_downtrends: "Hold cash while the market trend is down",
  momentum_rule: "Momentum rule instead of the model",
};

const pct = (value: number, digits = 1) => `${(value * 100).toFixed(digits)}%`;
const signed = (value: number, digits = 1) =>
  `${value < 0 ? "−" : "+"}${(Math.abs(value) * 100).toFixed(digits)}%`;
/** Round axis marks that cover the data: 0, 1, 2 rather than 0.8, 1.6, 2.4. */
const marks = (values: number[], step: number) => {
  const first = Math.floor(Math.min(0, ...values) / step);
  const last = Math.ceil(Math.max(0, ...values) / step);
  return Array.from({ length: last - first + 1 }, (_, i) => (first + i) * step);
};
const lakh = (inr: number) => `₹${(inr / 100_000).toFixed(1)} lakh`;

export function headline(gap: StudyGap): string {
  if (gap.verdict === "better") return "The trained model beat the average stock.";
  if (gap.verdict === "worse") return "The trained model did worse than the average stock.";
  return gap.yearly_gap > 0
    ? "The trained model finished ahead of the average stock, but not by enough to rule out luck."
    : "The trained model made money, but it did not beat the average stock.";
}

function Card({ title, lead, children }: { title: string; lead: ReactNode; children: ReactNode }) {
  return (
    <section className="card">
      <div className="card-title-row">
        <h3 className="card-title">{title}</h3>
      </div>
      <p className="study-lead">{lead}</p>
      {children}
    </section>
  );
}

function Legend({ items }: { items: { label: string; color: string }[] }) {
  return (
    <div className="study-legend">
      {items.map((item) => (
        <span key={item.label}>
          <span className="swatch" style={{ background: item.color }} aria-hidden="true" />
          {item.label}
        </span>
      ))}
    </div>
  );
}

function Numbers({ head, rows }: { head: string[]; rows: (string | number)[][] }) {
  return (
    <div className="table-wrap">
      <table className="ledger-table">
        <thead>
          <tr>
            {head.map((cell, i) => (
              <th key={cell} className={i ? "num" : undefined}>
                {cell}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row[0]}>
              {row.map((cell, i) => (
                <td key={head[i]} className={i ? "num" : undefined}>
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Details(props: { head: string[]; rows: (string | number)[][] }) {
  return (
    <details className="study-details">
      <summary>Show the numbers</summary>
      <Numbers {...props} />
    </details>
  );
}

interface TipProps {
  active?: boolean;
  label?: string | number;
  payload?: { name?: string; value?: number; color?: string }[];
  title: (label: string | number) => string;
  format: (value: number) => string;
}

function Tip({ active, label, payload, title, format }: TipProps) {
  if (!active || !payload?.length || label === undefined) return null;
  return (
    <div className="study-tip">
      <div className="text-muted">{title(label)}</div>
      {payload.map((p) => (
        <div key={p.name}>
          {payload.length > 1 && (
            <span className="swatch" style={{ background: p.color }} aria-hidden="true" />
          )}
          <strong>{format(p.value ?? 0)}</strong> <span className="text-muted">{p.name}</span>
        </div>
      ))}
    </div>
  );
}

function Growth({ curve }: { curve: Study["test"]["curve"] }) {
  const data = curve.dates.map((date, i) => ({
    date,
    average: curve.average[i],
    model: curve.model[i],
    nifty50: curve.nifty50[i],
  }));
  const last = data.length - 1;
  const rupees = marks([...curve.model, ...curve.average, ...curve.nifty50], 1);
  const januaries = curve.dates.filter((d, i) => i > 0 && d.slice(0, 4) !== curve.dates[i - 1].slice(0, 4));
  return (
    <>
      <Legend items={[...LINES]} />
      <figure className="study-figure" aria-label="Growth of one rupee, week by week">
        <ResponsiveContainer width="100%" height={270}>
          <LineChart data={data} margin={{ top: 10, right: 52, left: -8, bottom: 0 }}>
            <CartesianGrid stroke={COLOR.grid} vertical={false} />
            <XAxis
              dataKey="date"
              ticks={januaries}
              interval="preserveStartEnd"
              tickFormatter={(d: string) => d.slice(0, 4)}
              tick={TICK}
              tickLine={false}
              axisLine={{ stroke: COLOR.grid }}
            />
            <YAxis
              ticks={rupees}
              domain={[0, "dataMax"]}
              tickFormatter={(v: number) => `₹${v}`}
              tick={TICK}
              tickLine={false}
              axisLine={false}
            />
            <Tooltip
              content={<Tip title={(d) => `Week to ${d}`} format={(v) => `₹${v.toFixed(2)}`} />}
              cursor={{ stroke: "#374757" }}
            />
            {LINES.map((line) => (
              <Line
                key={line.key}
                dataKey={line.key}
                name={line.label}
                stroke={line.color}
                strokeWidth={2}
                strokeLinecap="round"
                strokeLinejoin="round"
                activeDot={{ r: 4, stroke: "#151c24", strokeWidth: 2 }}
                isAnimationActive={false}
                dot={({ cx, cy, index }: { cx: number; cy: number; index: number }) =>
                  index === last ? (
                    <g key={line.key}>
                      <circle cx={cx} cy={cy} r={4} fill={line.color} stroke="#151c24" strokeWidth={2} />
                      <text x={cx + 9} y={cy + 4} fill={COLOR.ink} fontSize={12} fontFamily="IBM Plex Mono">
                        ₹{data[last][line.key].toFixed(2)}
                      </text>
                    </g>
                  ) : (
                    <g key={`${line.key}-${index}`} />
                  )
                }
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </figure>
    </>
  );
}

function Ranges({ rows }: { rows: { label: string; gap: StudyGap }[] }) {
  const least = Math.min(0, ...rows.map((r) => r.gap.low));
  const most = Math.max(0, ...rows.map((r) => r.gap.high));
  const at = (value: number) => `${((value - least) / (most - least)) * 100}%`;
  return (
    <ul className="study-ranges">
      {rows.map(({ label, gap }) => (
        <li key={label}>
          <div className="study-range-text">
            <span>{label}</span>
            <span className="mono">
              <strong>{signed(gap.yearly_gap)}</strong>{" "}
              <span className="text-muted">
                {signed(gap.low)} to {signed(gap.high)}
              </span>
            </span>
          </div>
          <div className="study-range" aria-hidden="true">
            <span className="study-range-zero" style={{ left: at(0) }} />
            <span
              className="study-range-line"
              style={{ left: at(gap.low), right: `calc(100% - ${at(gap.high)})` }}
            />
            <span className="study-range-dot" style={{ left: at(gap.yearly_gap) }} />
          </div>
        </li>
      ))}
      <li className="study-range-axis" aria-hidden="true">
        <span style={{ left: at(0) }}>0</span>
        <span className="study-range-behind">Behind</span>
        <span className="study-range-ahead">Ahead</span>
      </li>
    </ul>
  );
}

function Payoff({ name, values, color, ticks }: {
  name: string;
  values: number[];
  color: string;
  ticks: number[];
}) {
  const names = ["Calmest", "Calm", "Middle", "Wild", "Wildest"];
  return (
    <figure className="study-figure" aria-label={`${name}: next-month return by volatility`}>
      <figcaption className="micro">{name}</figcaption>
      <ResponsiveContainer width="100%" height={190}>
        <BarChart data={values.map((v, i) => ({ group: names[i], v }))} margin={{ top: 12, right: 4, left: -14, bottom: 0 }}>
          <CartesianGrid stroke={COLOR.grid} vertical={false} />
          <XAxis
            dataKey="group"
            tickFormatter={(g: string) => (g === "Calmest" || g === "Wildest" ? g : "")}
            interval={0}
            tick={TICK}
            tickLine={false}
            axisLine={false}
          />
          <YAxis
            ticks={ticks}
            domain={[ticks[0], ticks[ticks.length - 1]]}
            tickFormatter={(v: number) => pct(v)}
            tick={TICK}
            tickLine={false}
            axisLine={false}
          />
          <Tooltip
            content={<Tip title={(g) => `${g} fifth`} format={(v) => signed(v, 2)} />}
            cursor={{ fill: "rgba(255,255,255,0.04)" }}
          />
          <ReferenceLine y={0} stroke="#5b6b7b" />
          <Bar dataKey="v" name="next month" fill={color} maxBarSize={24} radius={[4, 4, 0, 0]} isAnimationActive={false} />
        </BarChart>
      </ResponsiveContainer>
    </figure>
  );
}

export default function MarketStudy({ study, error }: { study: Study | null; error: string | null }) {
  if (error) {
    return (
      <div className="callout callout-terracotta">
        <strong>Market study unavailable:</strong> {error}
      </div>
    );
  }
  if (!study) return <div className="card text-muted mono">Loading the market study…</div>;

  const { test, protocol, data } = study;
  const { results, after_the_fact: later, luck } = test;
  const momentum = test.robustness.find((r) => r.key === "momentum_rule");
  const [firstYear, lastYear] = [test.period.first.slice(0, 4), test.period.last.slice(0, 4)];

  const ladder = [{ key: "honest", yearly_return: results.model.yearly_return }, ...later.bias_ladder];
  const highest = Math.max(...ladder.map((s) => s.yearly_return));
  const inflated = ladder[ladder.length - 1].yearly_return;

  const payoff = later.month_ahead_return_calmest_to_wildest;
  const payoffTicks = marks([...payoff.training_years, ...payoff.test_years], 0.005);

  const practice = protocol.validation[protocol.chosen_model];
  const ranking = [
    ...Object.entries(practice.by_year).map(([year, v]) => ({ year, v, test: false })),
    ...Object.entries(test.ranking_test.by_year).map(([year, v]) => ({ year, v, test: true })),
  ];

  const rankingTicks = marks(ranking.map((r) => r.v), 0.05);

  const bins = luck.bin_counts.map((count, i) => ({
    bin: i,
    count,
    range: `${pct(luck.bin_edges[i])} to ${pct(luck.bin_edges[i + 1])}`,
  }));
  const modelBin = luck.bin_edges.findIndex((edge) => edge > luck.model_before_costs) - 1;

  const tiles = [
    {
      label: "Trained model",
      value: results.model.yearly_return,
      note: `${lakh(test.trading.start_value_inr)} became ${lakh(test.trading.final_value_inr)}, after costs`,
    },
    { label: "Average stock", value: results.average.yearly_return, note: "All 200 held equally, with no costs" },
    { label: "Nifty 50", value: results.nifty50.yearly_return, note: "The index, without dividends" },
    { label: "Momentum rule", value: momentum?.yearly_return ?? 0, note: "Simple untrained baseline, after costs" },
  ];

  return (
    <div className="stack">
      <div className="view-header">
        <div>
          <h2 className="view-title">
            Trained on 2010–{test.period.trained_until.slice(0, 4)}, tested on {firstYear}–{lastYear}
          </h2>
          <p className="view-lead">
            {headline(test.money_test)} Every choice was locked before the test years were opened, so this is
            the result as it came out.
          </p>
        </div>
        <span className="badge badge-emerald">Real NSE prices</span>
      </div>

      <div className="grid-4 study-tiles">
        {tiles.map((tile) => (
          <div className="kpi" key={tile.label}>
            <div className="micro">{tile.label}</div>
            <div className="study-stat">
              {pct(tile.value)} <small>a year</small>
            </div>
            <div className="kpi-sub">{tile.note}</div>
          </div>
        ))}
      </div>

      <div className="grid-2">
        <Card title="What ₹1 became" lead="The model holds 20 of the 200 most-traded companies and trades once a month.">
          <Growth curve={test.curve} />
        </Card>
        <Card
          title="How sure is that?"
          lead="Yearly gap with its 95% confidence range. A bar that crosses the zero line could be chance."
        >
          <Ranges
            rows={[
              { label: "Model against the average stock", gap: test.money_test },
              { label: "Model against the Nifty 50", gap: test.versus_nifty50 },
              { label: "Model, allowing for its lower risk", gap: test.market_adjusted },
              { label: "Momentum rule against the average*", gap: later.momentum_rule_versus_average },
            ]}
          />
          <p className="kpi-sub">
            * Worked out after the test years were opened. It is a lead to check on new data, not a proven result.
          </p>
        </Card>
      </div>

      <div className="grid-2">
        <Card
          title={`How to turn ${pct(results.model.yearly_return)} into ${pct(inflated)}`}
          lead="Same model, same years. Each step adds one common backtesting mistake and keeps the ones above it."
        >
          <ol className="study-ladder">
            {ladder.map((step, i) => (
              <li key={step.key}>
                <span>
                  {i > 0 && <span className="text-muted">+ </span>}
                  {LADDER_LABELS[step.key] ?? step.key}
                </span>
                <span className="study-ladder-row">
                  <span
                    className="study-ladder-bar"
                    style={{
                      width: `${(step.yearly_return / highest) * 82}%`,
                      background: i ? COLOR.mistake : COLOR.model,
                    }}
                  />
                  <strong className="mono">{pct(step.yearly_return)}</strong>
                </span>
              </li>
            ))}
          </ol>
          <p className="kpi-sub">
            A list of today's large companies already knows who won. Trained on it, the model learns to buy small
            companies that hindsight says became big.
          </p>
        </Card>
        <Card
          title="Why the model fell behind"
          lead={`Before 2020 the wildest stocks lost money, so the model learned to avoid them. Its picks were calmer than ${pct(later.holdings_calmer_than, 0)} of the list. Then the pattern flipped.`}
        >
          <div className="grid-2 study-pair">
            <Payoff name="2010–2019: what it learned" values={payoff.training_years} color={COLOR.context} ticks={payoffTicks} />
            <Payoff name={`${firstYear}–${lastYear}: what happened`} values={payoff.test_years} color={COLOR.model} ticks={payoffTicks} />
          </div>
          <p className="kpi-sub">Average return over the next month, from the calmest fifth of stocks to the wildest.</p>
          <Details
            head={["Fifth", "2010–2019", `${firstYear}–${lastYear}`]}
            rows={["Calmest", "Calm", "Middle", "Wild", "Wildest"].map((name, i) => [
              name,
              signed(payoff.training_years[i], 2),
              signed(payoff.test_years[i], 2),
            ])}
          />
        </Card>
      </div>

      <div className="grid-2">
        <Card
          title="Skill or luck?"
          lead={`${luck.portfolios.toLocaleString("en-IN")} portfolios picked 20 stocks blindly each month. Before costs, ${pct(1 - luck.share_beaten, 0)} of them did better than the model.`}
        >
          <figure className="study-figure" aria-label="Yearly returns of blind portfolios, with the model marked">
            <ResponsiveContainer width="100%" height={210}>
              <BarChart data={bins} margin={{ top: 22, right: 8, left: -14, bottom: 0 }} barCategoryGap={1}>
                <CartesianGrid stroke={COLOR.grid} vertical={false} />
                <XAxis
                  dataKey="bin"
                  interval={4}
                  tickFormatter={(i: number) => pct(luck.bin_edges[i], 0)}
                  tick={TICK}
                  tickLine={false}
                  axisLine={{ stroke: COLOR.grid }}
                />
                <YAxis tick={TICK} tickLine={false} axisLine={false} />
                <Tooltip
                  content={<Tip title={(i) => `${bins[Number(i)].range} a year`} format={String} />}
                  cursor={{ fill: "rgba(255,255,255,0.04)" }}
                />
                <Bar dataKey="count" name="portfolios" fill={COLOR.context} maxBarSize={24} radius={[3, 3, 0, 0]} isAnimationActive={false} />
                <ReferenceLine
                  x={modelBin}
                  stroke={COLOR.model}
                  strokeWidth={2}
                  label={{
                    value: `Model ${pct(luck.model_before_costs)}`,
                    position: "top",
                    fill: COLOR.ink,
                    fontSize: 12,
                    fontFamily: "IBM Plex Mono",
                  }}
                />
              </BarChart>
            </ResponsiveContainer>
          </figure>
          <Details head={["Yearly return", "Portfolios"]} rows={bins.map((b) => [b.range, b.count])} />
        </Card>
        <Card
          title="Did its ranking keep working?"
          lead={`Above zero means the model ordered next month's returns better than chance. The average fell from ${practice.mean_ic.toFixed(3)} in practice to ${test.ranking_test.mean_ic.toFixed(3)} in the test${test.ranking_test.verdict === "unclear" ? ", where chance can no longer be ruled out" : ""}.`}
        >
          <Legend
            items={[
              { label: "Practice years", color: COLOR.context },
              { label: "Test years", color: COLOR.model },
            ]}
          />
          <figure className="study-figure" aria-label="Rank correlation with next-month returns by year">
            <ResponsiveContainer width="100%" height={188}>
              <BarChart data={ranking} margin={{ top: 8, right: 8, left: -14, bottom: 0 }}>
                <CartesianGrid stroke={COLOR.grid} vertical={false} />
                <XAxis dataKey="year" tick={TICK} tickLine={false} axisLine={false} />
                <YAxis
                  ticks={rankingTicks}
                  domain={[rankingTicks[0], rankingTicks[rankingTicks.length - 1]]}
                  tickFormatter={(v: number) => v.toFixed(2)}
                  tick={TICK}
                  tickLine={false}
                  axisLine={false}
                />
                <Tooltip
                  content={<Tip title={String} format={(v) => v.toFixed(3)} />}
                  cursor={{ fill: "rgba(255,255,255,0.04)" }}
                />
                <ReferenceLine y={0} stroke="#5b6b7b" />
                <Bar dataKey="v" name="rank correlation" maxBarSize={24} radius={[4, 4, 0, 0]} isAnimationActive={false}>
                  {ranking.map((r) => (
                    <Cell key={r.year} fill={r.test ? COLOR.model : COLOR.context} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </figure>
          <Details
            head={["Year", "Used for", "Rank correlation"]}
            rows={ranking.map((r) => [r.year, r.test ? "Test" : "Practice", r.v.toFixed(3)])}
          />
        </Card>
      </div>

      <div className="grid-2">
        <Card title="Year by year" lead="After costs for the model. The average stock and the index pay none.">
          <Numbers
            head={["Year", "Model", "Average", "Nifty 50"]}
            rows={Object.keys(test.by_year.model).map((year) => [
              year,
              signed(test.by_year.model[year]),
              signed(test.by_year.average[year]),
              signed(test.by_year.nifty50[year]),
            ])}
          />
        </Card>
        <Card
          title="Would other choices have helped?"
          lead={`Starting on any of ${test.start_day.tried} different days left the model ${signed(test.start_day.ahead_min)} to ${signed(test.start_day.ahead_max)} a year against the average.`}
        >
          <Numbers
            head={["Change", "A year", "Sharpe", "Worst drop"]}
            rows={test.robustness.map((r) => [
              CHOICE_LABELS[r.key] ?? r.key,
              pct(r.yearly_return),
              r.sharpe.toFixed(2),
              `−${pct(r.worst_drop)}`,
            ])}
          />
        </Card>
      </div>

      <Card title="How the test was kept fair" lead={study.disclosure}>
        <ul className="study-notes">
          <li>
            The design was locked on {protocol.frozen_at.slice(0, 10)} under fingerprint{" "}
            <span className="mono">{protocol.design_sha256.slice(0, 12)}</span>, before any result after 2019 was
            computed. Test years opened: {protocol.times_test_years_opened}.
          </li>
          <li>
            Failed companies stay in. {test.period.companies} companies passed through the list during the test,
            and {test.period.companies_no_longer_trading} of them have since stopped trading.
          </li>
          <li>
            Orders fill at the next day's opening price and pay Indian delivery taxes, fees and 0.10% slippage.
            Shares locked at their daily price limit do not fill.
          </li>
          <li>
            {pct(data.second_source.agree_within_half_a_percent)} of{" "}
            {data.second_source.daily_returns_compared.toLocaleString("en-IN")} daily returns agree with a second
            source, Upstox, to within half a point.
          </li>
          <li>
            Dividends and tax are left out for everyone. A small spin-off that the price archive does not mark can
            look like a loss.
          </li>
        </ul>
      </Card>
    </div>
  );
}
