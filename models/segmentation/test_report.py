"""Tests du rapport agrégé T15 : profils, seuils comparés, stabilité, risque / valeur."""

from datetime import date, timedelta
from tempfile import TemporaryDirectory
import tempfile
from pathlib import Path
import unittest

import duckdb

from .report import build_report, risk_value_assessment, stability, threshold_comparison
from .risk_value import assess_source_support, cross_source_refused, risk_value_segments
from .test_bank import write_tables
from .verify_ttrs import check_gold_connection, window_coverage

# Lots couvrant [2019-11-01, 2020-02-29] pour que les fenêtres de 2019-12-01 à 2020-03-01
# soient toutes couvertes. Clients : a très actif (tous les jours), b régulier, c rare,
# d ancien, e client vu après as_of (hors population), f jamais observé avant le 2020-03-01.
START = date(2019, 11, 1)
END = date(2020, 2, 29)


def long_history(directory):
    transactions = []
    index = 0
    day = START
    while day <= END:
        iso = day.isoformat()
        if day >= date(2020, 1, 31):
            transactions += [("a", iso, 1), ("a", iso, 2), ("a", iso, 3)]
            if day.day % 2 == 0:
                transactions += [("b", iso, 4)]
            if day.day % 4 == 0:
                transactions += [("b", iso, 5), ("b", iso, 6)]
            if day.day % 5 == 0:
                transactions.append(("c", iso, 1))  # 6 opérations : frequent à 5, pas à 7
        else:
            transactions += [("a", iso, 1), ("b", iso, 2), ("c", iso, 3)]
            if day.day % 15 == 0:
                transactions.append(("d", iso, 7))
        index += 1
        day += timedelta(days=1)
    transactions.append(("e", "2020-03-05", 1))
    customers = [("a", "2019-11-01"), ("b", "2019-11-01"), ("c", "2019-11-01"),
                 ("d", "2019-11-01"), ("e", "2020-03-05"), ("f", "2020-03-01")]
    return write_tables(directory, customers, transactions, with_first_seen=True)


class ReportTest(unittest.TestCase):
    def test_threshold_comparison_orders_segments_by_count(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            customers, transactions = long_history(directory)
            rows = threshold_comparison(db, transactions, customers, date(2020, 3, 1),
                                        thresholds=(5, 100, 3))
            self.assertEqual([row["frequent_count"] for row in rows], [5, 100, 3])
            for row in rows:
                segments = row["segments"]
                eligible_segments = {name: item for name, item in segments.items()
                                     if name != "not_eligible"}
                self.assertEqual(sum(item["clients"] for item in eligible_segments.values()),
                                 row["eligible"])
                self.assertAlmostEqual(
                    sum(item["share_of_eligible"] for item in eligible_segments.values()),
                    1.0, places=6)
                self.assertEqual(segments["not_eligible"]["clients"], 2)
                self.assertEqual(sum(item["clients"] for item in eligible_segments.values())
                                 + segments["not_eligible"]["clients"], 6)
            frequent = [row["segments"]["frequent"]["clients"] for row in rows]
            self.assertEqual(frequent, [3, 0, 3])
            self.assertIsNone(rows[0]["frequent_change_vs_previous"])
            self.assertEqual(rows[1]["frequent_change_vs_previous"],
                             frequent[1] - frequent[0])

    def test_stability_reports_parts_transitions_and_excludes_after_as_of(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            customers, transactions = long_history(directory)
            report = stability(db, transactions, customers,
                               [date(2019, 12, 1), date(2020, 1, 1), date(2020, 2, 1),
                                date(2020, 3, 1)])
            self.assertEqual(len(report["dates"]), 4)
            self.assertEqual(len(report["transitions"]), 3)
            last = report["dates"][-1]
            self.assertEqual(last["as_of"], "2020-03-01")
            # e (observé le 2020-03-05) et f (premier vu le 2020-03-01) hors population.
            self.assertEqual(last["population_eligible"], 4)
            self.assertEqual(last["segments"]["not_eligible"]["clients"], 2)
            self.assertEqual(last["segments"]["frequent"]["clients"], 3)  # a, b et c (6)
            self.assertEqual(last["segments"]["occasional"]["clients"], 0)
            self.assertEqual(last["segments"]["no_recent_activity"]["clients"], 1)  # d
            self.assertEqual(last["segments"]["no_history"]["clients"], 0)
            # e (premier vu le 2020-03-05) et f (premier vu le 2020-03-01, jour de as_of)
            # sont tous deux observés à ou après as_of.
            self.assertEqual(last["segments"]["not_eligible"]["reasons"]["observed_after_as_of"], 2)
            self.assertNotIn("no_observation", last["segments"]["not_eligible"]["reasons"])
            for transition in report["transitions"]:
                matrix = transition["transition_matrix"]
                self.assertEqual(sum(sum(row.values()) for row in matrix.values()),
                                 transition["common_eligible"])
                self.assertEqual(transition["changed_segment"] + transition["unchanged_segment"],
                                 transition["common_eligible"])
                self.assertAlmostEqual(
                    transition["change_rate"],
                    transition["changed_segment"] / transition["common_eligible"], places=6)
            for name, summary in report["share_summary"].items():
                self.assertLessEqual(summary["share_min"], summary["share_mean"])
                self.assertLessEqual(summary["share_mean"], summary["share_max"])

    def test_build_report_is_aggregate_only_and_covers_all_sections(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            customers, transactions = long_history(directory)
            report = build_report(db, transactions, customers, date(2020, 3, 1),
                                  stability_dates=["2019-12-01", "2020-01-01", "2020-03-01"],
                                  thresholds=[3, 5])
            text = repr(report)
            for key in ("bank:ttrs:a", "bank:ttrs:b", "bank:ttrs:e"):
                self.assertNotIn(key, text)
            self.assertEqual(report["aggregate"]["as_of"], "2020-03-01")
            self.assertEqual(report["aggregate"]["batch_id"], "ttrs-654843a-run2")
            self.assertEqual(report["aggregate"]["origin"], "silver/ttrs-654843a-run2")
            self.assertEqual(report["aggregate"]["rule"]["frequent_count"], 5)
            self.assertEqual(len(report["threshold_comparison"]), 2)
            self.assertEqual(report["threshold_grid"][0]["comparison"], "operations_30d >= 3")
            self.assertEqual(report["rule"]["frequent_count"], 5)
            self.assertEqual(len(report["stability"]["dates"]), 3)
            summaries = {row["frequent_count"]: row for row in report["stability_by_threshold"]}
            self.assertEqual(set(summaries), {3, 5})
            self.assertEqual(summaries[5]["share_frequent_max"], report["stability"]["share_summary"]["frequent"]["share_max"])
            rates = [row["change_rate"] for row in report["stability"]["transitions"] if row["change_rate"] is not None]
            self.assertAlmostEqual(summaries[5]["mean_change_rate"], sum(rates) / len(rates))
            self.assertFalse(report["risk_value"]["bank"]["supported"])
            self.assertFalse(report["risk_value"]["amex"]["supported"])
            self.assertTrue(report["risk_value"]["kkbox"]["supported"])
            self.assertEqual(report["risk_value"]["rule_version"], "risk_value_v2")
            for note in report["notes"]:
                self.assertIsInstance(note, str)
            self.assertNotIn("amount_raw", text)


class RiskValueTest(unittest.TestCase):
    def churn(self, source="kkbox", date_value="2020-03-01", origin="observed"):
        return {
            "customer_key": [f"{source}:1", f"{source}:2", f"{source}:3"],
            "prediction_at": [date_value] * 3,
            "probability": [0.9, 0.2, None],
            "data_origin": [origin] * 3,
        }

    def clv(self, source="kkbox", date_value="2020-03-01", origin="observed",
            unavailable=("no_current_subscription", "no_current_subscription", "no_current_subscription"),
            revenue=(None, None, None)):
        import pandas as pd
        return pd.DataFrame({
            "customer_key": [f"{source}:1", f"{source}:2", f"{source}:3"],
            "as_of": [date_value] * 3,
            "revenue_clv": list(revenue),
            "amount_unit": ["source"] * 3,
            "data_origin": [origin] * 3,
            "unavailable_reason": list(unavailable),
        })

    def test_segments_by_compatible_source_and_reasons(self):
        import pandas as pd
        clv = self.clv(unavailable=(None, None, None), revenue=(50.0, 10.0, 5.0))
        frame, report = risk_value_segments(pd.DataFrame(self.churn()), clv)
        segments = frame["segment"].tolist()
        self.assertEqual(segments, ["high_risk_high_value", "low_risk_low_value",
                                    "unscored"])
        self.assertEqual(frame.loc[2, "segment_reason"], "no_churn_score")
        self.assertEqual(report["scored_both"], 2)
        self.assertEqual(report["source"], "kkbox")
        self.assertEqual(report["rule"]["rule_version"], "risk_value_v2")
        self.assertEqual(report["segments"]["high_risk_high_value"]["clients"], 1)
        # Médiane de tout le lot (5, 10, 50), client sans churn compris.
        self.assertEqual(report["rule"]["value_threshold"], 10.0)
        self.assertEqual(report["clv_computable"], 3)
        self.assertTrue(frame["value_threshold"].eq(10.0).all())

    def test_four_segments_exist_and_unavailable_clv_is_outside_the_median(self):
        import pandas as pd
        keys = [f"telco:{index}" for index in range(5)]
        common = {"customer_key": keys, "data_origin": "synthetic"}
        churn = pd.DataFrame({**common, "prediction_at": "2020-03-01", "probability": [0.9, 0.9, 0.1, 0.1, 0.9]})
        clv = pd.DataFrame({**common, "as_of": "2020-03-01", "revenue_clv": [40.0, 10.0, 30.0, 20.0, None],
                            "amount_unit": "source", "unavailable_reason": [None] * 4 + ["already_churned"]})
        frame, report = risk_value_segments(churn, clv)
        self.assertEqual(report["rule"]["value_threshold"], 25.0)
        self.assertEqual(frame["segment"].tolist(), ["high_risk_high_value", "high_risk_low_value",
                                                      "low_risk_high_value", "low_risk_low_value", "unscored"])

    def test_cli_dates_an_undated_clv_and_checks_it(self):
        import pandas as pd
        from .risk_value import run_risk_value
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            churn = pd.DataFrame(self.churn("telco", origin="synthetic"))
            clv = self.clv("telco", origin="synthetic", unavailable=(None, "already_churned", "horizon_beyond_follow_up"),
                           revenue=(50.0, None, None)).drop(columns="as_of")
            churn.to_parquet(folder / "churn.parquet")
            clv.to_parquet(folder / "clv.parquet")
            paths = (folder / "churn.parquet", folder / "clv.parquet")
            date = pd.Timestamp(churn["prediction_at"].iloc[0]).date().isoformat()
            with self.assertRaisesRegex(ValueError, "--as-of"):
                run_risk_value(*paths, folder / "a.parquet", folder / "a.json")
            with self.assertRaises(ValueError):
                run_risk_value(*paths, folder / "b.parquet", folder / "b.json", "1999-01-01")
            run_risk_value(*paths, folder / "c.parquet", folder / "c.json", date)
            frame = pd.read_parquet(folder / "c.parquet")
            self.assertEqual(frame["segment"].tolist(), ["high_risk_low_value", "unscored", "unscored"])
            self.assertTrue(frame["value_threshold"].eq(50.0).all())
            self.assertEqual(frame.loc[1, "segment_reason"], "clv_unavailable:already_churned")
            with self.assertRaisesRegex(ValueError, "nouveaux fichiers"):
                run_risk_value(*paths, folder / "c.parquet", folder / "c.json", date)

    def test_kkbox_null_clv_is_documented_unavailable(self):
        import pandas as pd
        frame, report = risk_value_segments(pd.DataFrame(self.churn()), self.clv())
        self.assertEqual(set(frame["segment"]), {"unscored"})
        self.assertTrue(frame["segment_reason"].tolist()[0].startswith("clv_unavailable:"))
        self.assertEqual(report["scored_both"], 0)
        self.assertIsNone(report["rule"]["value_threshold"])
        self.assertTrue(frame["value_threshold"].isna().all())
        self.assertEqual(report["reasons"]["clv_unavailable:no_current_subscription"], 2)
        self.assertEqual(report["reasons"]["no_churn_score"], 1)

    def test_refuses_mixed_source_date_or_origin(self):
        import pandas as pd
        with self.assertRaisesRegex(ValueError, "sources différentes"):
            risk_value_segments(pd.DataFrame(self.churn("kkbox")), self.clv("telco"))
        with self.assertRaisesRegex(ValueError, "Dates de référence"):
            risk_value_segments(pd.DataFrame(self.churn(date_value="2020-03-01")),
                                self.clv(date_value="2020-02-01"))
        with self.assertRaisesRegex(ValueError, "origines de données"):
            risk_value_segments(pd.DataFrame(self.churn(origin="observed")),
                                self.clv(origin="synthetic"))
        mixed = self.churn()
        mixed["customer_key"] = ["kkbox:1", "telco:2", "kkbox:3"]
        mixed["data_origin"] = ["observed", "synthetic", "observed"]
        self.assertIn("plusieurs sources", cross_source_refused(
            pd.DataFrame(mixed), self.clv()))

    def test_bank_and_amex_sources_are_not_risk_value(self):
        import pandas as pd
        with self.assertRaisesRegex(ValueError, "TTRS"):
            risk_value_segments(pd.DataFrame(self.churn("bank")), self.clv("bank"))
        with self.assertRaisesRegex(ValueError, "défaut"):
            risk_value_segments(pd.DataFrame(self.churn("amex")), self.clv("amex"))
        assessment = assess_source_support(pd.DataFrame(self.churn("bank")),
                                           self.clv("bank"))
        self.assertFalse(assessment["supported"])
        self.assertEqual(assessment["source"], "bank")
        # Sans entrées : non résolu.
        self.assertFalse(assess_source_support()["supported"])
        self.assertEqual(risk_value_assessment()["bank"]["supported"], False)

    def test_assess_supported_when_compatible(self):
        import pandas as pd
        assessment = assess_source_support(pd.DataFrame(self.churn()), self.clv())
        self.assertTrue(assessment["supported"])
        self.assertEqual(assessment["source"], "kkbox")


class VerifyTtrsTest(unittest.TestCase):
    def test_window_coverage_detects_uncovered_window(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            customers, transactions = long_history(directory)
            db.read_parquet(str(transactions)).create_view("bank_transactions")
            rows = window_coverage(db, [date(2019, 11, 1), date(2019, 12, 1), date(2020, 3, 1)])
            self.assertFalse(rows[0]["covered"])  # début du lot 2019-11-01 > 2019-10-02
            self.assertTrue(rows[1]["covered"])
            self.assertTrue(rows[2]["covered"])
            self.assertGreater(rows[2]["operations"], 0)
            self.assertEqual(rows[2]["active_days"], 30)

    def test_gold_connection_unavailable_without_configuration(self):
        self.assertEqual(check_gold_connection({})["status"], "unavailable")
        result = check_gold_connection({"T15_POSTGRES_DSN":
                                        "host=127.0.0.1 port=1 dbname=x user=x password=x"})
        self.assertEqual(result["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
