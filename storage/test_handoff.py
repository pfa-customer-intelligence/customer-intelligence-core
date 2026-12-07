import csv
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import Mock

import pyarrow as pa
from pyarrow import parquet

from convert_telco import convert
from handoff import read_evidence
from transfer import CheckedUpload, put_files


class HandoffTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write_json(self, name, report):
        path = self.root / name
        path.write_text(json.dumps(report), encoding="utf-8")
        return path

    def test_amex_selects_correct_section_and_rejects_swapped_export(self):
        path = self.root / "labels.parquet"
        parquet.write_table(pa.table({"target": [1]}), path)
        report = self.write_json("manifest.json", {
            "source": "amex",
            "entrees": [{"fichier": "train_labels.csv", "sha256": "0" * 64, "taille_octets": 12}],
            "sorties": [{"fichier": path.name, "sha256": "1" * 64, "taille_octets": path.stat().st_size}],
        })
        self.assertEqual(read_evidence(report, "amex", "bronze", "original")["train_labels.csv"],
                         ("0" * 64, 12, None))
        client = Mock()
        args = Mock(layer="silver", role="data", source="amex", manifest=report, files=[path])
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            put_files(client, args)
        self.assertEqual(client.mock_calls, [])

    def test_bank_reads_archive_and_export_fingerprints(self):
        report = self.write_json("quality.json", {
            "source": "bank",
            "source_url": "https://example.test/data/ttrs.csv.gz",
            "source_sha256": "2" * 64,
            "source_bytes": 12,
            "exports": {"bank_transactions.parquet": {"sha256": "3" * 64, "bytes": 24}},
        })
        self.assertEqual(read_evidence(report, "bank", "bronze", "original")["ttrs.csv.gz"], ("2" * 64, 12, None))
        self.assertEqual(read_evidence(report, "bank", "silver", "data")["bank_transactions.parquet"],
                         ("3" * 64, 24, None))

    def test_kkbox_rejects_wrong_silver_row_count(self):
        report = self.root / "synthese_exports.csv"
        report.write_text("table,lignes_source,lignes_exportees,lignes_non_retenues\nuser_logs,3,2,1\n",
                          encoding="utf-8")
        path = self.root / "user_logs_clean.parquet"
        parquet.write_table(pa.table({"total_secs": [60]}), path)
        client = Mock()
        args = Mock(layer="silver", role="data", source="kkbox", manifest=report, files=[path])
        with self.assertRaisesRegex(ValueError, "Nombre de lignes"):
            put_files(client, args)
        self.assertEqual(client.mock_calls, [])

    def test_upload_rejects_changed_bytes_before_returning_last_chunk(self):
        path = self.root / "train.csv"
        path.write_bytes(b"abcdef")
        with path.open("rb") as stream:
            upload = CheckedUpload(stream, 6, hashlib.sha256(b"abc123").hexdigest())
            self.assertEqual(upload.read(3), b"abc")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                upload.read(3)

    def test_telco_preserves_leading_zero_and_blank_values(self):
        path = self.root / "telco_clean.csv"
        path.write_text('Customer ID,Zip Code,City\n001,01234,\n002,02345,NA\n003,03456,""\n', encoding="utf-8")
        dictionary = self.root / "dictionnaire_donnees.csv"
        with dictionary.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["colonne", "type"])
            writer.writerows([(name, "str") for name in ("Customer ID", "Zip Code", "City")])
        output = self.root / "telco_clean.parquet"
        rows, digest = convert(path, dictionary, output)
        self.assertEqual((rows, digest), (3, hashlib.sha256(path.read_bytes()).hexdigest()))
        with self.assertRaisesRegex(ValueError, "4 attendues"):
            convert(path, dictionary, output, expected_rows=4)
        table = parquet.read_table(output)
        self.assertEqual(table["Customer ID"].to_pylist(), ["001", "002", "003"])
        self.assertEqual(table["Zip Code"].to_pylist(), ["01234", "02345", "03456"])
        self.assertEqual(table["City"].to_pylist(), [None, "NA", ""])


if __name__ == "__main__":
    main()