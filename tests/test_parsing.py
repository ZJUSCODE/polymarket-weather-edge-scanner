import unittest
import json
from pathlib import Path
from types import SimpleNamespace

from weather_edge.backtest import (
    dedupe_predictions,
    filter_prediction_records,
    load_history,
    market_slug_from_url,
    resolved_yes,
    summarize,
    evidence_status,
    profitability_status,
    SettledPrediction,
    PredictionRecord,
    BacktestReport,
)
from weather_edge.polymarket import parse_temperature_band, parse_weather_event
from weather_edge.weather import DailyDistribution
from weather_edge.models import Station, TemperatureBand, WeatherEvent, WeatherMarket
from weather_edge.observations import parse_raw_metar_temperature
from weather_edge.paper import append_paper_snapshot, summarize_paper_history
from weather_edge.cli import (
    ascii_temperature_label,
    date_filter_reason,
    filter_results,
    parse_date,
)
from weather_edge.web import score_trade_signals


class ParsingTests(unittest.TestCase):
    def test_exact_celsius_band(self):
        band = parse_temperature_band("22C", "C")
        self.assertEqual(band.min_value, 22)
        self.assertEqual(band.max_value, 22)
        self.assertTrue(band.contains(21.6))
        self.assertTrue(band.contains(22.4))
        self.assertFalse(band.contains(22.6))

    def test_below_band(self):
        band = parse_temperature_band("21C or below", "C")
        self.assertIsNone(band.min_value)
        self.assertEqual(band.max_value, 21)
        self.assertTrue(band.contains(20.9))
        self.assertFalse(band.contains(21.6))

    def test_between_fahrenheit_band(self):
        band = parse_temperature_band("between 38-39F", "F")
        self.assertEqual(band.min_value, 38)
        self.assertEqual(band.max_value, 39)
        self.assertTrue(band.contains(38.4))
        self.assertFalse(band.contains(40.0))

    def test_parse_station_and_event(self):
        event = parse_weather_event(
            {
                "slug": "highest-temperature-in-shanghai-on-april-29-2026",
                "title": "Highest temperature in Shanghai on April 29?",
                "description": "recorded at the Shanghai Pudong International Airport Station in degrees Celsius. https://www.wunderground.com/history/daily/cn/shanghai/ZSPD",
                "resolutionSource": "https://www.wunderground.com/history/daily/cn/shanghai/ZSPD",
                "eventDate": "2026-04-29",
                "markets": [],
            }
        )
        self.assertEqual(event.station_code, "ZSPD")
        self.assertEqual(event.target_date, "2026-04-29")
        self.assertEqual(event.metric, "high")
        self.assertEqual(event.unit, "C")

    def test_fahrenheit_resolution_not_confused_by_toggle_text(self):
        event = parse_weather_event(
            {
                "slug": "lowest-temperature-in-nyc-on-april-29-2026",
                "title": "Lowest temperature in NYC on April 29?",
                "description": "This market will resolve to the lowest temperature recorded at the LaGuardia Airport Station in degrees Fahrenheit. To toggle between Fahrenheit and Celsius, switch the Temperature setting between F and C.",
                "resolutionSource": "https://www.wunderground.com/history/daily/us/ny/new-york-city/KLGA",
                "eventDate": "2026-04-29",
                "markets": [],
            }
        )
        self.assertEqual(event.unit, "F")

    def test_hong_kong_observatory_station(self):
        event = parse_weather_event(
            {
                "slug": "lowest-temperature-in-hong-kong-on-april-29-2026",
                "title": "Lowest temperature in Hong Kong on April 29?",
                "description": "This market will resolve to the temperature range that contains the lowest temperature recorded by the Hong Kong Observatory in degrees Celsius.",
                "resolutionSource": "https://www.weather.gov.hk/en/cis/climat.htm",
                "eventDate": "2026-04-29",
                "markets": [],
            }
        )
        self.assertEqual(event.station_code, "HKO")


class ProbabilityTests(unittest.TestCase):
    def test_distribution_probability(self):
        station = Station("TEST", "Test", 0, 0)
        distribution = DailyDistribution(
            station=station,
            target_date="2026-04-29",
            metric="high",
            unit="C",
            values=[21.8, 22.1, 22.5, 23.2],
            model="fixture",
        )
        band = parse_temperature_band("22C", "C")
        self.assertAlmostEqual(distribution.probability(band), 0.75)

    def test_parse_raw_metar_temperature(self):
        self.assertEqual(parse_raw_metar_temperature("RJTT 280900Z 18012KT 9999 FEW030 23/15 Q1012"), 23)
        self.assertEqual(parse_raw_metar_temperature("KLGA 280900Z 01005KT 10SM M02/M08 A3012"), -2)

    def test_directional_trade_signals_include_yes_and_no(self):
        station = Station("TEST", "Test", 0, 0)
        distribution = DailyDistribution(
            station=station,
            target_date="2026-04-29",
            metric="high",
            unit="C",
            values=[22.0, 22.1, 22.2, 22.3],
            model="fixture",
        )
        event = WeatherEvent(
            title="Highest temperature in Test on April 29?",
            slug="test-event",
            url="https://example.test/event",
            description="",
            resolution_source="",
            station_code="TEST",
            station_name="Test",
            target_date="2026-04-29",
            metric="high",
            unit="C",
            closed=False,
            markets=[
                WeatherMarket(
                    question="Will it be 22C?",
                    slug="yes-market",
                    url="https://example.test/yes",
                    band=TemperatureBand("22C", "C", 22, 22),
                    yes_price=0.2,
                    best_bid=0.18,
                    best_ask=0.2,
                    last_trade_price=None,
                    liquidity=2000,
                    accepting_orders=True,
                    raw={},
                ),
                WeatherMarket(
                    question="Will it be 30C?",
                    slug="no-market",
                    url="https://example.test/no",
                    band=TemperatureBand("30C", "C", 30, 30),
                    yes_price=0.75,
                    best_bid=0.7,
                    best_ask=0.75,
                    last_trade_price=None,
                    liquidity=2000,
                    accepting_orders=True,
                    raw={},
                ),
            ],
            raw={},
        )

        signals = score_trade_signals(
            event=event,
            station=station,
            distribution=distribution,
            price_field="bestAsk",
            min_edge=0.05,
            min_model_probability=0.01,
            only_accepting_orders=True,
            base_risk_flags=[],
        )

        self.assertEqual([item.action for item in signals], ["BUY YES", "BUY NO"])
        self.assertEqual(signals[0].temperature_label, "22C")
        self.assertEqual(signals[1].temperature_label, "30C")
        self.assertAlmostEqual(signals[0].edge, 0.8)
        self.assertAlmostEqual(signals[1].market_probability, 0.3)


class CliHelperTests(unittest.TestCase):
    def test_date_filter_reason(self):
        window = (parse_date("2026-04-28"), parse_date("2026-05-04"))
        self.assertIsNone(date_filter_reason("2026-04-28", window))
        self.assertIsNone(date_filter_reason("2026-05-04", window))
        self.assertIn("before", date_filter_reason("2026-04-27", window))
        self.assertIn("after", date_filter_reason("2026-05-05", window))

    def test_ascii_temperature_label(self):
        self.assertEqual(ascii_temperature_label("19\u00b0C or higher"), "19C or higher")
        self.assertEqual(ascii_temperature_label("70-71\u00b0F"), "70-71F")

    def test_filter_results(self):
        rows = [
            SimpleNamespace(risk_flags=["same_day"], best_bid=0.1, best_ask=0.12),
            SimpleNamespace(risk_flags=[], best_bid=0.1, best_ask=0.3),
            SimpleNamespace(risk_flags=[], best_bid=0.1, best_ask=0.12),
        ]
        filtered = filter_results(rows, max_spread=0.05, no_same_day=True, no_thin_liquidity=False)
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0].best_ask, 0.12)


class BacktestTests(unittest.TestCase):
    def test_market_slug_from_url(self):
        self.assertEqual(
            market_slug_from_url("https://polymarket.com/event/foo?tid=bar-1"),
            "bar-1",
        )

    def test_resolved_yes_from_outcome_prices(self):
        market = WeatherMarket(
            question="q",
            slug="s",
            url="u",
            band=TemperatureBand("29C", "C", 29, 29),
            yes_price=1,
            best_bid=None,
            best_ask=None,
            last_trade_price=None,
            liquidity=None,
            accepting_orders=False,
            raw={
                "closed": True,
                "umaResolutionStatus": "resolved",
                "outcomePrices": "[\"1\", \"0\"]",
            },
        )
        self.assertEqual(resolved_yes(market), 1)
        market.raw["outcomePrices"] = "[\"0\", \"1\"]"
        self.assertEqual(resolved_yes(market), 0)

    def test_load_history_and_dedupe(self):
        line1 = {
            "captured_at": "2026-04-28T00:00:00Z",
            "results": [
                {
                    "event_slug": "event",
                    "market_url": "https://polymarket.com/event/event?tid=market",
                    "model_probability": 0.7,
                    "market_probability": 0.5,
                    "edge": 0.2,
                }
            ],
        }
        line2 = {
            "captured_at": "2026-04-28T01:00:00Z",
            "results": [
                {
                    "event_slug": "event",
                    "market_slug": "market",
                    "market_url": "https://polymarket.com/event/event?tid=market",
                    "model_probability": 0.8,
                    "market_probability": 0.55,
                    "edge": 0.25,
                }
            ],
        }
        path = Path.cwd() / "tests" / "_history_test.jsonl"
        try:
            path.write_text(json.dumps(line1) + "\n" + json.dumps(line2) + "\n", encoding="utf-8")
            records = load_history(str(path))
        finally:
            if path.exists():
                path.unlink()
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].market_slug, "market")
        latest = dedupe_predictions(records, "latest")
        self.assertEqual(len(latest), 1)
        self.assertAlmostEqual(latest[0].model_probability, 0.8)

    def test_filter_prediction_records(self):
        records = [
            PredictionRecord(
                captured_at=None,
                event_slug="e1",
                market_slug="m1",
                event_title="",
                market_question="",
                market_url="",
                station_code="",
                target_date="2026-04-28",
                metric="high",
                band_label="29C",
                model_probability=0.8,
                market_probability=0.4,
                edge=0.4,
                best_bid=0.1,
                best_ask=0.12,
                risk_flags=["same_day"],
            ),
            PredictionRecord(
                captured_at=None,
                event_slug="e2",
                market_slug="m2",
                event_title="",
                market_question="",
                market_url="",
                station_code="",
                target_date="2026-04-29",
                metric="high",
                band_label="30C",
                model_probability=0.7,
                market_probability=0.4,
                edge=0.3,
                best_bid=0.1,
                best_ask=0.3,
                risk_flags=[],
            ),
            PredictionRecord(
                captured_at=None,
                event_slug="e3",
                market_slug="m3",
                event_title="",
                market_question="",
                market_url="",
                station_code="",
                target_date="2026-04-29",
                metric="high",
                band_label="31C",
                model_probability=0.65,
                market_probability=0.5,
                edge=0.15,
                best_bid=0.1,
                best_ask=0.12,
                risk_flags=[],
            ),
        ]

        filtered = filter_prediction_records(
            records,
            min_edge=0.1,
            max_spread=0.05,
            no_same_day=True,
            no_thin_liquidity=True,
        )

        self.assertEqual([record.market_slug for record in filtered], ["m3"])

    def test_summarize(self):
        prediction = PredictionRecord(
            captured_at=None,
            event_slug="e",
            market_slug="m",
            event_title="",
            market_question="",
            market_url="",
            station_code="",
            target_date="2026-04-28",
            metric="high",
            band_label="29C",
            model_probability=0.75,
            market_probability=0.5,
            edge=0.25,
        )
        settled = SettledPrediction(
            prediction=prediction,
            actual_yes=1,
            brier=0.0625,
            market_brier=0.25,
            profit_per_share=0.5,
            roi=1.0,
        )
        report = BacktestReport(settled=[settled], unresolved=[], missing=[], dedupe_mode="")
        summary = summarize(report, [0, 0.2])
        self.assertEqual(summary["settled_count"], 1)
        self.assertAlmostEqual(summary["brier_score"], 0.0625)
        self.assertAlmostEqual(summary["avg_profit_per_share"], 0.5)
        self.assertEqual(summary["evidence_status"], "insufficient_samples")
        self.assertEqual(summary["profitability_status"], "not_enough_data")

    def test_evidence_status(self):
        self.assertEqual(evidence_status(0), "no_settled_samples")
        self.assertEqual(evidence_status(29), "insufficient_samples")
        self.assertEqual(evidence_status(30), "usable_sample")
        self.assertEqual(profitability_status(30, 0.01), "profitable_sample")
        self.assertEqual(profitability_status(30, -0.01), "unprofitable_sample")

    def test_paper_history_summary(self):
        path = Path.cwd() / "tests" / "_paper_test.jsonl"
        try:
            if path.exists():
                path.unlink()
            append_paper_snapshot(
                str(path),
                [],
                {"result_count": 0},
                [],
            )
            append_paper_snapshot(
                str(path),
                [{"market_slug": "m1", "action": "BUY YES"}],
                {"result_count": 1},
                [],
            )
            summary = summarize_paper_history(str(path))
        finally:
            if path.exists():
                path.unlink()
        self.assertEqual(summary["snapshots"], 2)
        self.assertEqual(summary["trade_snapshots"], 1)
        self.assertEqual(summary["no_trade_snapshots"], 1)
        self.assertEqual(summary["signals"], 1)


if __name__ == "__main__":
    unittest.main()
