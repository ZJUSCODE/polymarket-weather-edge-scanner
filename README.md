# Polymarket Weather Edge Scanner

Read-only prototype for scanning Polymarket daily temperature markets against an
ensemble weather forecast.

This project intentionally does not include wallet handling, private keys, order
signing, or auto-trading. It only reads public market data, estimates weather
probabilities, and prints possible positive-edge rows for manual review.

## What It Does

1. Fetches active Polymarket `daily-temperature` events.
2. Parses the event resolution station, target date, unit, and high/low metric.
3. Fetches Open-Meteo ensemble hourly `temperature_2m` data.
4. Converts each ensemble member into a daily high or low.
5. Scores each temperature band:

```text
edge = model_probability - market_probability
```

## Quick Start

From this folder:

```powershell
$env:PYTHONPATH = "src"
python -m weather_edge demo
```

Live event list:

```powershell
$env:PYTHONPATH = "src"
python -m weather_edge --config config.example.json list-events --limit 30
```

Live scan:

```powershell
$env:PYTHONPATH = "src"
python -m weather_edge --config config.example.json scan --limit 10 --show-skipped
```

Browser dashboard:

```powershell
$env:PYTHONPATH = "src"
python -m weather_edge --config config.example.json web --host 127.0.0.1 --port 8765
```

Then open:

```text
http://127.0.0.1:8765
```

The dashboard streams scan progress and partial results into the page while it
fetches Polymarket markets and Open-Meteo ensemble forecasts. It ranks both
`BUY YES` and `BUY NO` model signals, shows the exact temperature band, and
defaults to filtering same-day, wide-spread, and thin-liquidity rows. Each
dashboard scan also appends a paper-trading snapshot to
`logs\paper_trades.jsonl`; when no executable signal exists it records
`NO_TRADE` instead of pretending there is something to buy.

JSON output to the terminal:

```powershell
$env:PYTHONPATH = "src"
python -m weather_edge --config config.example.json scan --limit 10 --json
```

Write a scan file:

```powershell
$env:PYTHONPATH = "src"
python -m weather_edge --config config.example.json scan --limit 30 --out examples\latest_scan.json
python -m weather_edge --config config.example.json scan --limit 30 --out examples\latest_scan.csv
```

Append every scan to a history log for later calibration/backtesting:

```powershell
$env:PYTHONPATH = "src"
python -m weather_edge --config config.example.json scan --limit 30 --history logs\scans.jsonl
```

Backtest logged predictions after markets settle:

```powershell
$env:PYTHONPATH = "src"
python -m weather_edge backtest --history logs\scans.jsonl --out logs\backtest.csv
```

Use the same stricter filters as the dashboard:

```powershell
$env:PYTHONPATH = "src"
python -m weather_edge backtest --history logs\scans.jsonl --dedupe latest --no-same-day --no-thin-liquidity --max-spread 0.05 --out logs\backtest_strict.json --json
```

Backtest summaries include `evidence_status` and `profitability_status`. Treat
`no_settled_samples` or `insufficient_samples` as "not enough evidence"; do not
interpret a tiny sample as proof that the strategy can make money.

Paper-trading audit:

```powershell
$env:PYTHONPATH = "src"
python -m weather_edge paper-report --history logs\paper_trades.jsonl
```

Try the bundled resolved example:

```powershell
$env:PYTHONPATH = "src"
python -m weather_edge backtest --history examples\resolved_history.jsonl
```

Backtest metrics:

- `brier score`: lower is better; compares model probability against actual Yes/No.
- `market brier`: same metric using market implied probability.
- `hit rate`: whether model probability was on the right side of 50%.
- `avg profit/share`: simulated Yes-share payoff minus entry price.
- `avg ROI`: simulated profit divided by entry price.

The simulated return does not deduct fees, gas, failed fills, partial fills,
slippage, or opportunity cost. Treat it as a model-quality diagnostic first, not
as final PnL.

The `risk` column marks rows that need extra caution:

- `same_day`: the target date is today, so part of the weather may already be observed.
- `wide_spread`: the market bid/ask spread is at least 5 percentage points.
- `thin_liquidity`: the child market liquidity is below 1000.

Date filters:

```powershell
$env:PYTHONPATH = "src"
python -m weather_edge --config config.example.json list-events --limit 80 --from-date 2026-04-28 --to-date 2026-04-30
python -m weather_edge --config config.example.json scan --limit 80 --include-past --show-skipped
```

Tighter scan filters:

```powershell
$env:PYTHONPATH = "src"
python -m weather_edge --config config.example.json scan --limit 80 --top 10 --min-edge 0.08 --max-spread 0.03 --no-same-day
```

## Config

Edit `config.example.json` or copy it to your own file. The important section is
`stations`, because Polymarket resolves to Wunderground airport station IDs while
Open-Meteo needs latitude and longitude. The default config already includes
common current Polymarket stations such as NYC, Miami, Seattle, Atlanta, Chicago,
Austin, Denver, Los Angeles, San Francisco, Dallas, London, Paris, Seoul, Tokyo,
Shanghai, Hong Kong, Toronto, Sao Paulo, and Buenos Aires.

If the scanner says:

```text
station not in config
```

add that station code with coordinates.

## Notes

- This is not financial advice.
- This is not risk-free arbitrage. Weather forecasts can be wrong, market prices
  can move, and settlement data can differ from model grid data.
- Polymarket access is restricted in some jurisdictions. Do not bypass local or
  platform rules.
- The scanner uses `bestAsk` by default because that is closer to the cost of
  buying a Yes share than the last traded price.
- A high `edge` row is only a candidate for review. Check settlement source,
  station-vs-grid mismatch, spread, liquidity, and whether the day is already
  partially observed.

## Tests

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests
```
