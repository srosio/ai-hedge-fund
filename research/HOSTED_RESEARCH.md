# Hosted Gold and Bitcoin research pilot

This fork preserves the original MIT-licensed AI Hedge Fund code. The original
equity analysts, portfolio engine, paper ledger and backtest remain unchanged.
The separate `hedge_fund.market_research` entry point adapts the original
quantitative RSI implementation, `Signal` and `LLMClient` contracts for
read-only Gold and Bitcoin research. It does not use the original equity
analysts on gold or bitcoin; those agents require actual company financial
statements. The public market research workflow never instantiates the
Financial Datasets client, wallet, exchange account or broker, even in paper
mode. Original terminal commands remain available for their separate purposes.

## Architecture

1. Fixed, keyless Biquote broker-reference prices and completed 4H candles
   (derived analytics only, no redistributing raw feed), and Marketlight
   attributed aggregate momentum and futures stress (CC BY 4.0), plus dated official US dollar and Treasury-yield context.
2. Timestamp, instrument, source, continuity, and market-session checks.
   Source gaps do not become zero values or false signals. XAUUSD broker
   sessions and BTC aggregate activity are treated separately.
3. Independent structure and futures-stress research roles use separate
   Gemini calls if the inputs are eligible. The market research runner
   stops further AI calls after the first quota or validation failure.
   No model-generated buy/sell commands or sizing are passed to a portfolio.
4. A versioned, timestamped report includes source and availability, separate
   views, uncertainties, generation time and a four-hour expiration time.
   The report uses the upstream Signal type with zero numeric conviction
   because the views are not calibrated predictions.
5. The public Actions runner logs only status/counts plus a recipient-encrypted
   report (RSA-OAEP-3072 / AES-256-GCM). The decryption key is not in GitHub.
   No personal data, raw bars, plaintext AI output, or API credentials are
   committed, logged, or uploaded as public artifacts. The owner can have the
   report privately retrieved and decoded by their configured assistant.
6. Next phase: a private authenticated result receiver for Macro Desk,
   a durable report cache, validated historical Gold/BTC data for the
   upstream paper/backtest engine, and asset-specific session/fill semantics.
   The current pilot does **not** claim full Gold/BTC portfolio/backtest
   support, 24/7 monitoring, or automatic trade actions.

## Historical portfolio replay

The `--simulate` flag evaluates two illustrative deterministic fixed rules on
synchronized completed 4H Gold and Bitcoin candles. Analyst prose is never
converted to sizing. The original portfolio blender, RiskLimits, order builder
and SimBroker operate on virtual micro-lots (0.01 oz and 0.0001 BTC), with a
hypothetical $10,000 starting balance, long-only caps, and an assumed 10 bps
half-spread per side. Decisions at a completed close fill only at a later
contiguous observed close. Gaps invalidate pending orders; no holiday fills are
invented. Stop-out stays latched. The report contains derived NAV/aggregate
metrics and bounded simulated-fill history, not raw candles. The short rolling
sample is an engineering exercise, not evidence of a profitable strategy or a
persistent live paper account. No additional AI calls are used for replay.

## Setup and run

- Create a dedicated **unbilled free-tier** Gemini project in Google AI Studio.
  Confirm that `gemini-3.5-flash-lite` is available in that project's rate limits.
  The official pricing page lists free input/output for this model, but actual
  account eligibility and quota can vary. Never enable billing or paid
  fallback for this pilot. Only public derived facts are sent to the free API;
  its free tier may use submissions to improve the service.
- Under the repository's `dev` environment secrets, save the key as `GEMINI_API_KEY` only.
  Do not paste it into issues, commits, logs, or chat.
- Actions → Gold and Bitcoin research pilot → Run workflow (main).
  Start in `diagnostics` (no AI requests). Then use `research` and check
  the free-only confirmation after verifying the unbilled project.
- A research run can call Gemini at most **four** times, once per eligible
  asset/role; no retries, alternate models, Google Search grounding or paid
  fallbacks. A future four-hour schedule would allow at most 24 requests per
  day before any separately authorized manual runs. Do not enable a schedule
  until actual free quotas and the private reporting path are verified.
- GitHub public-repository standard Linux runners are included without a
  compute-minute charge; larger runners are not used. No public artifacts
  are uploaded and no paid storage or cloud services are introduced.
- The workflow is manual-only for now and pins the run to this fork's
  main branch. Future upstream syncs are reviewed before changing this
  workflow. The public encryption key is safe to share; the private key
  must be kept outside GitHub.

Local development in the existing virtual environment:
```
python -m pytest hedge_fund/market_research -q
python -m hedge_fund.market_research --mode diagnostics --simulate --output /tmp/market-report.json
```
The explicit output option is only for private local use. Do not add the
result file to a public repo.

Sources:
- https://api.biquote.io/terms.html
- https://marketlight.ai/developers
- https://creativecommons.org/licenses/by/4.0/
- https://ai.google.dev/gemini-api/docs/pricing
- https://ai.google.dev/gemini-api/docs/rate-limits
- https://docs.github.com/en/billing/concepts/product-billing/github-actions
