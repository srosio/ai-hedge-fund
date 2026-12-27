# Forward Gold and Bitcoin paper lab

Independent of Macro Desk's public dashboard. This module operates only on
private serialized virtual account state and a fresh validated research report.
No broker API, trade connection, withdrawal, live order or real-money account.

- Initial virtual balance: USD 10,000. Maximum two new long-only entries across
  both assets per Cambodia calendar day. No required minimum and no leverage.
- The fixed trial rule requires rising completed 4H structure, RSI 50–75, an
  accepted rising AI structure observation and accepted stress view. Mixed,
  closed, stale and incomplete evidence creates no new entry.
- Risk caps: 25% per asset, 50% gross, 0.5% illustrative risk sizing, 5% drawdown
  stop (latched). Marks are broker-reference observations, not exchange fills.
  Stops and 24h exits occur only on subsequent actual fresh sampled quotes;
  gaps can exceed the modeled stop. Exits are not subject to the entry cap.
- Uses original SimBroker and RiskLimits; asset micro-lots are explicit.
  Fill assumption: observed bid/ask plus 5 bps. No market-impact or real fee
  calibration. No indication of performance or suitable live trading strategy.
- One decision per UTC 4H bucket. Replays/older reports do not mutate state.
  Missing funding/quotes do not become fictitious trades or valuations.
- Learning is descriptive: closed trades, net simulated P&L, win rate and
  distinct exit days per asset. At least 30 closed trades over 20 exit days per
  asset before considering a strategy review; no autonomous retuning or claims
  about model training. Do not send the private ledger to the free AI provider.

Activate only in a separate private repository or other private durable store.
Keep report and portfolio state out of this public fork. A private scheduled
job can run the pinned public source, save the local report privately and
atomically advance the ledger and human-readable summary. Generate local
fixtures only when testing, never mix fixture fills with forward results.

## CLI

```
python -m hedge_fund.market_research --mode research --free-only-confirmed --output /private/report.json
python -m hedge_fund.market_research.paper_lab --report /private/report.json --state-in /private/ledger.json --state-out /private/next-ledger.json --summary-out /private/summary.json --initialize
```

Use `--initialize` only for the first dedicated private state creation. On
subsequent runs omit it and persist `next-ledger` only with conflict/replay checks.
