# Market Study: Trained on 2010–2019, Tested on 2020–2026

Can a model trained on ten years of NSE prices pick stocks that beat the average over the following seven? Here it could not. This page explains how that was measured, why it happened, and how easily the same data could have been made to say the opposite.

Unless a line says otherwise, every number comes from [artifacts/market_study.json](../artifacts/market_study.json). The same file feeds the **Market Study** tab in the web interface.

## Result

| 2020-01-01 to 2026-12-28 | Return a year | Volatility | Sharpe | Worst drop | ₹1 became |
| --- | ---: | ---: | ---: | ---: | ---: |
| Trained model, after costs | 12.7% | 15.3% | 0.47 | −30.3% | ₹2.31 |
| Average of the same 200 stocks, no costs | 17.0% | 19.7% | 0.59 | −41.4% | ₹2.99 |
| Nifty 50 | 11.1% | 17.5% | 0.35 | −38.4% | ₹2.09 |
| Nifty 500 | 13.4% | 17.3% | 0.47 | −38.3% | ₹2.40 |
| Momentum rule, after costs | 31.8% | 27.2% | 0.93 | −38.0% | ₹6.89 |

Two tests were named in advance:

| Test | Result | 95% range | Verdict |
| --- | ---: | ---: | --- |
| **Money:** yearly growth after costs, against the average stock | −3.6% | −12.7% to +5.8% | Unclear, leaning negative |
| **Ranking:** correlation between the model's ranking and next month's returns | +0.041 | −0.008 to +0.073 | Unclear, leaning positive |

In the practice years the ranking correlation was 0.092, so it more than halved. The model finished behind the average for all 21 possible starting days, by 1.3% to 5.0% a year. Among 1,000 portfolios that picked 20 stocks blindly each month, 87% did better before costs.

## Why it fell behind

This part was worked out after the test years were opened. It explains the result and did not choose anything.

Average return over the next month, by how volatile a stock had been over the past year:

| | Calmest fifth | Second | Middle | Fourth | Wildest fifth |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2010–2019 | +1.05% | +0.62% | +0.61% | +0.43% | −0.50% |
| 2020–2026 | +1.17% | +1.52% | +1.75% | +2.00% | +1.82% |

In the training years the wildest stocks lost money, so the model learned to prefer calm ones. Its holdings were calmer than 84% of the list on average. After 2020 that preference became a handicap. Once its lower market risk is allowed for, the model was level with the average: −0.2% a year, with a range of −7.8% to +6.6%.

The momentum rule, which has nothing to train, did not carry that handicap. It beat the average by 12.7% a year, with a range of +0.7% to +26.7%, and it was ahead for all 21 starting days. Treat this as a lead to test on new data. The rule was in the plan as a baseline, but this comparison was not one of the two named tests, and its range only just clears zero.

## How to fool yourself with the same data

Each step keeps the mistakes above it. The model type and the test years never change. This table was also built after the test years were opened, as a demonstration.

| Step | Return a year |
| --- | ---: |
| The honest test | 12.7% |
| Test only on companies that are large today | 23.7% |
| Train on that same list | 42.3% |
| Let training see the test years | 66.4% |
| Trade free, at the closing price the signal came from | 66.9% |

Using today's list of large companies does the most damage, because the list already knows who won. Trained on it, the model learns to buy small, thinly traded companies. In the first three years, 34% of its picks were not yet among the 200 most traded. Once training also sees the test years, that rises to 60%.

Some mistakes barely matter alone here. Ignoring costs adds 0.6 points, dropping failed companies adds 0.4, and trading at the signal's own closing price adds nothing, because the model trades only once a month.

## Data

The prices come from a public archive of daily NSE files, [KewAmaj/nse-eod-duckdb](https://huggingface.co/datasets/KewAmaj/nse-eod-duckdb) at revision `10645f9dd9ec`. It covers June 2008 to 28 December 2026 in 7.9 million rows. Its licence is listed only as "other", so this repository holds code, checksums and derived results, and never the prices. If the archive disappears, the study cannot be recomputed without another source.

Raw exchange files need three repairs before they are fit for research:

- **Failed companies stay in.** 1,402 companies were kept because each was once among the 250 most traded. 220 of them no longer trade.
- **Renamed tickers are joined.** 517 ticker changes were linked: 440 by the issuer part of the ISIN, and 77 older ones, which have no ISIN, because the new ticker started from the old one's last closing price.
- **Corporate actions are not crashes.** The archive records 560. Another 141 were found from a market rule: NSE does not let a share open more than 20% below its base price, so a lower opening means that the exchange reset the base for a split or demerger. Real crashes such as Satyam open inside the band and fall during the day, so they stay in.

| Check | Outcome |
| --- | --- |
| Closing prices against a second public archive, 2017–2026 | All 3,911,670 shared prices match, including 634 tickers that later disappeared |
| Daily returns against Upstox, for 143 companies drawn at random from those still trading | 98.5% of 465,742 agree within half a point |
| Daily returns that differ from Upstox by over five points | 52, explained below |

Half of the 52 large differences come from two companies whose old Upstox prices are distorted. One is rounded so coarsely that it moves in steps of 6% to 11%. The other has a fixed ₹30 taken off, which inflates every percentage move. Of the other 26, Upstox moves more in 16. Eight of those are one-day falls of 22% to 89% where this panel moves 5% or less, as happens when a split or demerger is left unadjusted. This panel moves more in 10, and some of those are its own misses, such as the 2013 Wipro demerger.

The first check was run once by hand. The Upstox checks run in `deskpilot study fetch`.

## Method

**Companies.** On each date, the 200 ordinary shares with the highest median traded value over the past 126 sessions. A share also needs a price of at least ₹20 and trades on 240 of the past 252 sessions.

**Signals.** 20 measures from price and volume: momentum over several periods, reversal, distance from the 52-week high and 200-day average, volatility, market sensitivity, skew, trading range and liquidity. Each is turned into a rank within that day's 200 companies. The full list is in [factors.py](../src/deskpilot/study/factors.py).

**Target.** The rank of each share's return from the next session's opening price to the opening price 21 sessions later.

**Choosing a model.** Each candidate was trained on the years before a practice year and scored on that year, for 2014 to 2019. Samples whose 21-day outcome overlapped the practice year were dropped.

| Candidate | Average ranking correlation | t-statistic |
| --- | ---: | ---: |
| **Ridge regression (chosen)** | 0.092 | 2.68 |
| Ridge and boosted trees, averaged | 0.090 | 2.64 |
| Boosted trees, small | 0.085 | 2.58 |
| Boosted trees, large | 0.070 | 2.47 |
| Momentum rule (baseline, cannot be chosen) | 0.041 | 1.66 |

**Trading.** ₹10 lakh, spread over 20 shares and reviewed every 21 sessions. A holding is sold when it ranks below 40th.

- A decision made at one close trades at the next open.
- Orders pay delivery taxes and fees plus 0.10% slippage.
- Only whole shares are bought.
- A share locked at a single price all day does not fill.
- A share that stops trading for a month is closed at its last price.

**Ranges.** The 95% ranges come from a moving-block bootstrap with 5,000 resamples. Blocks are 21 sessions for returns and 13 weeks for the ranking, because neighbouring values are related.

## What keeps it honest

- **The design is locked first.** `deskpilot study freeze` works only from data up to 2019 and stores a fingerprint of every choice. `deskpilot study test` refuses to run if a choice or the training data has changed. Freezing again needs a reason, which is published, and each opening of the test years is logged in [market_study_protocol.json](../artifacts/market_study_protocol.json).
- **Future data cannot leak backwards.** A test replaces all prices after a date and confirms that every earlier signal and company list stays the same. The study also fails if later data changes what the model learned from the past.
- **The accounting is checked twice.** A slow, separately written ledger replays the trading day by day and must agree with the fast version.
- **The tests can fail.** Eight bugs were planted on purpose, including a signal that sees tomorrow's price and a missing fee. All eight were caught.

One change was made after the test years were opened. Fitting in single precision let the sixth decimal of the weights vary with the number of CPU threads, so the fit now uses double precision. No headline number moved. Two entries in the table of returns by tenth changed by 0.001 of a percentage point.

## Limits

- **One market and one test period.** Seven years is short, which is why the ranges are wide.
- **The lock has no outside witness.** The design was frozen and the test years opened on the same day, before the first commit. The log is honest but cannot prove itself.
- **People remember.** The model never saw prices after 2019, but its designers knew broadly how markets behaved since.
- **Dividends and tax are left out** for the model, the average and the indices alike.
- **Costs are today's.** The current fee schedule is applied to every year.
- **Some corporate actions are missed.** Demergers worth less than about 20% of the price look like losses.
- **21 special sessions are missing,** mostly weekend and Diwali trading.

## Reproduce it

```bash
uv sync --frozen
uv run deskpilot study show     # print the published result; needs no data
uv run deskpilot study fetch    # download, clean and cross-check (about 3 minutes, 160 MB)
uv run deskpilot study test     # recompute the test years, under a minute
```

So far this has been run only on Windows. `fetch` writes to `data/licensed/nse/`, which git ignores. To repeat the model choice as well, run `deskpilot study freeze`. It asks for a reason, because the test years have already been opened.
