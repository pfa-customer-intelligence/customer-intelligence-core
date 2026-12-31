"""Historique KKBox complet : règles de T02, fusion, doublons, flux 7z et manifeste, sur de petits fichiers."""

import csv
import hashlib
import importlib.util
import tempfile
import unittest
from pathlib import Path

import duckdb

SPEC = importlib.util.spec_from_file_location("prepare_full", Path(__file__).with_name("prepare_full.py"))
prepare = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prepare)

TX = "msno,payment_method_id,payment_plan_days,plan_list_price,actual_amount_paid,is_auto_renew,transaction_date,membership_expire_date,is_cancel\n"
LOGS = "msno,date,num_25,num_50,num_75,num_985,num_100,num_unq,total_secs\n"
FILES = {
    "members_v3": "msno,city,bd,gender,registered_via,registration_init_time\n"
                  "a=,1,0,,7,20110911\nb=,4,25,male,9,20160315\nb=,5,26,female,9,20160316\n",
    "train": "msno,is_churn\na=,1\nb=,0\n",
    "train_v2": "msno,is_churn\na=,0\nc=,2\n",
    # La deuxième ligne de _v2 répète exactement une ligne de l'original.
    "transactions": TX + "a=,41,30,149,149,1,20170201,20170303,0\nb=,41,30,149,149,1,20170210,20170205,1\n"
                         "b=,41,30,149,-1,1,20170210,20170312,0\nb=,41,30,149,149,2,20170210,20170312,0\n",
    "transactions_v2": TX + "a=,41,30,149,149,1,20170303,20170402,0\na=,41,30,149,149,1,20170201,20170303,0\n"
                            "b=,41,30,149,149,1,20171340,20170312,0\n",
    "user_logs": LOGS + "a=,20170227,1,0,0,0,5,6,1200.5\na=,20170227,1,0,0,0,5,6,1200.5\n"
                        "a=,20170227,2,0,0,0,5,6,1200.5\nb=,20170228,1,0,0,0,5,6,90000\n",
    "user_logs_v2": LOGS + "a=,20170301,1,0,0,0,5,6,60\nb=,20170301,1,,0,0,5,6,60\n,20170301,1,0,0,0,5,6,60\n",
}


class PrepareFullTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.raw = self.root / "raw"
        self.raw.mkdir()
        for name, text in FILES.items():
            (self.raw / f"{name}.csv").write_text(text, encoding="utf-8")
        self.manifest = self.root / "manifeste.csv"
        self.write_manifest()

    def write_manifest(self, **changed):
        with self.manifest.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["table", "fichier", "taille_octets", "sha256"])
            for name in ("members_v3", "train_v2", "transactions_v2", "user_logs_v2"):
                data = FILES[name].encode()
                writer.writerow([name, f"{name}.csv", len(data), changed.get(name, hashlib.sha256(data).hexdigest())])

    def run_all(self):
        output = self.root / "out"
        return output, prepare.run(self.raw, output, list(prepare.SOURCES), self.manifest, memory_limit="500MB")

    def rows(self, query):
        return duckdb.connect().execute(query).fetchall()

    def test_rules_merge_and_duplicates(self):
        output, report = self.run_all()
        tables = report["tables"]
        self.assertEqual(tables["transactions"]["rejets"],
                         {"date invalide": 1, "indicateur invalide": 1, "valeur négative": 1})
        self.assertEqual(tables["transactions"]["retenues"], 3)
        self.assertEqual(tables["transactions"]["doublons_supprimes"], 1)
        self.assertEqual(tables["transactions"]["expiration_avant_transaction_signalees"], 1)
        self.assertEqual(tables["user_logs"]["rejets"],
                         {"clé absente": 1, "mesure manquante": 1, "total_secs impossible": 1})
        # Même (msno, date) avec une autre mesure : pas un doublon exact, gardé et signalé.
        self.assertEqual((tables["user_logs"]["retenues"], tables["user_logs"]["doublons_supprimes"],
                          tables["user_logs"]["cles_msno_date_en_double"]), (3, 1, 1))
        self.assertEqual(sorted(path.name for path in (output / "user_logs").iterdir()),
                         ["2017-02.parquet", "2017-03.parquet"])
        self.assertEqual(tables["train_v2"]["rejets"], {"cible invalide": 1})
        self.assertEqual(tables["members"]["retenues"], 2)
        self.assertEqual(self.rows(f"SELECT bd, bd_raw_invalid FROM '{output / 'members_clean.parquet'}' WHERE msno='a='"),
                         [(None, True)])
        self.assertFalse(list(output.glob("_etape_*")))

    def test_monthly_coverage(self):
        _, report = self.run_all()
        february, march = report["couverture_mensuelle"]
        self.assertEqual((february["mois"], february["transactions"], february["journaux"],
                          february["jours_avec_journaux"], february["jours_du_mois"]), ("2017-02", 2, 2, 1, 28))
        self.assertEqual((march["mois"], march["transactions"], march["journaux"]), ("2017-03", 1, 1))

    def test_manifest_mismatch_is_refused(self):
        self.write_manifest(transactions_v2="0" * 64)
        with self.assertRaisesRegex(ValueError, "transactions_v2.csv"):
            self.run_all()

    def test_silver_export_follows_t02(self):
        synthesis = self.root / "synthese.csv"
        synthesis.write_text("table,lignes_source,lignes_exportees,lignes_non_retenues\nmembers,2,2,0\ntrain,2,1,1\n"
                             "transactions,3,2,1\nuser_logs,3,1,2\n", encoding="utf-8")
        output = self.root / "silver"
        report = prepare.export_silver(self.raw, output, self.manifest, synthesis, memory_limit="500MB")
        self.assertEqual({name: row["lignes"] for name, row in report.items()},
                         {"members": 2, "train": 1, "transactions": 2, "user_logs": 1})
        self.assertEqual(sorted(path.name for path in output.iterdir() if path.is_file()),
                         ["members_clean.parquet", "synthese_exports.csv", "train_clean.parquet",
                          "transactions_clean.parquet", "user_logs_clean.parquet"])
        types = dict(self.rows(f"SELECT column_name, column_type FROM (DESCRIBE SELECT * FROM '{output / 'user_logs_clean.parquet'}')"))
        self.assertEqual((types["date"], types["num_25"], types["total_secs"]), ("TIMESTAMP", "BIGINT", "DOUBLE"))
        synthesis.write_text(synthesis.read_text(encoding="utf-8").replace("train,2,1,1", "train,2,2,0"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "train : 1 lignes"):
            prepare.export_silver(self.raw, self.root / "silver2", self.manifest, synthesis, memory_limit="500MB")

    def test_7z_stream_equals_csv(self):
        import py7zr

        _, from_csv = self.run_all()
        for name in FILES:
            with py7zr.SevenZipFile(self.raw / f"{name}.csv.7z", "w") as archive:
                archive.write(self.raw / f"{name}.csv", f"{name}.csv")
            (self.raw / f"{name}.csv").unlink()
        self.assertEqual(prepare.run(self.raw, self.root / "out7z", list(prepare.SOURCES), self.manifest, "500MB"),
                         from_csv)


if __name__ == "__main__":
    unittest.main()
