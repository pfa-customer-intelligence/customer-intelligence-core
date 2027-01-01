"""Journaux détaillés : mêmes lignes gardées et mêmes rejets que ``prepare_full.py``."""

import datetime as dt
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from data_prep.kkbox import prepare_log_details as details
from data_prep.kkbox.prepare_full import COLUMNS, connect, finalize, ingest


class PrepareLogDetailsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        rng = np.random.default_rng(0)
        rows = [[f"m{rng.integers(40)}", f"2016{rng.integers(1, 4):02d}{rng.integers(1, 29):02d}",
                 *(str(n) for n in rng.integers(0, 9, 6)), f"{rng.random() * 9000:.3f}"] for _ in range(600)]
        rows += [rows[0], rows[1], ["m1", "20160105", "-1", "0", "0", "0", "0", "1", "5.0"], ["", "20160105", *"000001", "5.0"],
                 ["m2", "20161399", *"000001", "5.0"], ["m3", "20160106", *"000001", "90000.5"],
                 ["m4", "20160107", "", *"00001", "5.0"], ["m5", "20160108", "-2", *"00001", "99999.0"]]
        self.csv = self.root / "user_logs.csv"
        self.csv.write_text("\n".join(",".join(row) for row in [COLUMNS["user_logs"], *rows]) + "\n", encoding="utf-8")

    def reference(self):
        folder = self.root / "reference"
        folder.mkdir()
        connection = connect(folder, "300MB", threads=2)
        state = ingest(self.csv, "user_logs", folder / "etape.parquet", connection)
        report = finalize("user_logs", [folder / "etape.parquet"], folder, connection)
        connection.close()
        return folder / "user_logs", state, report

    def test_same_rows_and_rejections_as_full_preparation(self):
        folder, state, expected = self.reference()
        for size in (97, 5000, 1 << 20):  # lignes coupées entre deux blocs
            with self.subTest(block=size):
                output = self.root / f"sortie-{size}"
                original, details.blocks = details.blocks, lambda stream, found: original(stream, found, size)
                try:
                    report = details.run([("user_logs", self.csv)], dt.date(2016, 1, 1), output, folder, "300MB")
                finally:
                    details.blocks = original
                source = report["sources"]["user_logs.csv"]
                self.assertEqual((source["sha256"], source["lignes"]), (state["sha256"], state["lignes"]))
                self.assertEqual(source["rejets"], expected["rejets"])
                self.assertEqual(sum(month["lignes"] for month in report["mois"].values()), expected["retenues"])
                self.assertTrue(all(month["conforme_reference"] for month in report["mois"].values()))
        january = pd.read_parquet(output / "2016-01.parquet")
        self.assertEqual(january.columns.tolist(), COLUMNS["user_logs"])

    def test_first_day_and_difference_with_reference(self):
        folder, _, _ = self.reference()
        report = details.run([("user_logs", self.csv)], dt.date(2016, 2, 1), self.root / "fevrier", folder, "300MB")
        self.assertEqual(list(report["mois"]), ["2016-02", "2016-03"])
        frame = pd.read_parquet(folder / "2016-03.parquet")
        frame.iloc[1:].to_parquet(folder / "2016-03.parquet", index=False)
        with self.assertRaisesRegex(ValueError, "référence"):
            details.run([("user_logs", self.csv)], dt.date(2016, 2, 1), self.root / "ecart", folder, "300MB")

    def test_unexpected_header_is_refused(self):
        self.csv.write_text("a,b\n1,2\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "en-tête"):
            details.run([("user_logs", self.csv)], dt.date(2016, 1, 1), self.root / "x", None, "300MB")


if __name__ == "__main__":
    unittest.main()
