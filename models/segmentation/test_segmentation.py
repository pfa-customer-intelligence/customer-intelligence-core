"""Vérifie la segmentation T15 sur des données Telco fabriquées en mémoire.

1. chaque client reçoit au plus un segment, toujours le même (reproductibilité) ;
2. les bornes d'ancienneté et les contrats couvrent les 9 segments sans trou ;
3. l'ordre des règles est respecté (première règle correspondante) ;
4. les valeurs invalides produisent un motif, jamais un segment inventé ;
5. la cible ``Churn`` n'influence jamais l'affectation ;
6. les clés client et les colonnes obligatoires sont contrôlées ;
7. les profils sont cohérents avec l'affectation et le rendu Markdown reste valide ;
8. une version modifiée change l'empreinte des règles ;
9. la chaîne complète écrit hors du dépôt et refuse un chemin interne ou existant.
"""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import pandas as pd

from .engine import Condition, RuleSet, SegmentRule, assign_segments, output_outside_repo
from .telco import (
    OUTPUT_COLUMNS,
    RULESET,
    SEGMENTATION_VERSION,
    build_profiles,
    customer_keys,
    read_telco,
    render_markdown,
    run_segmentation,
    segment_telco,
)


def synthetic_telco(rows: int = 120) -> pd.DataFrame:
    """Telco minimal respectant le schéma T01 (source, customer_key, 43 colonnes utiles)."""
    contracts = ["Month-to-Month", "One Year", "Two Year"]
    tenures = [1, 6, 12, 13, 30, 48, 49, 60, 72]
    records = []
    for index in range(rows):
        customer_id = f"{index:04d}-SYNTH"
        records.append({
            "source": "telco",
            "customer_key": f"telco:{customer_id}",
            "Customer ID": customer_id,
            "Tenure in Months": tenures[index % len(tenures)],
            "Contract": contracts[(index // len(tenures)) % len(contracts)],
            "Age": 20 + index % 60,
            "Monthly Charge": 30.0 + index % 50,
            "Avg Monthly GB Download": index % 20,
            "Number of Dependents": index % 3,
            "Internet Type": ["DSL", "Cable", "Fiber Optic", "No Internet"][index % 4],
            "Payment Method": ["Bank Withdrawal", "Credit Card", "Mailed Check"][index % 3],
            "Offer": ["No Offer", "Offer A", "Offer B"][index % 3],
            "Partner": index % 2,
            "Paperless Billing": (index // 2) % 2,
            "Senior Citizen": (index // 3) % 2,
            "Churn": 1 if index % 4 == 0 else 0,
        })
    return pd.DataFrame(records)


class SegmentationEngineTest(unittest.TestCase):
    def test_one_segment_per_client_and_reproducible(self):
        telco = synthetic_telco()
        first = segment_telco(telco)
        second = segment_telco(telco.sample(frac=1.0, random_state=7).reset_index(drop=True))
        self.assertEqual(list(first.columns), OUTPUT_COLUMNS)
        self.assertEqual(len(first), len(telco))
        self.assertTrue(first["customer_key"].is_unique)
        self.assertTrue(first["customer_key"].is_monotonic_increasing)
        self.assertTrue(first["segment_id"].notna().all())
        self.assertTrue((first["segmentation_version"] == SEGMENTATION_VERSION).all())
        self.assertTrue((first["rules_fingerprint"] == RULESET.fingerprint()).all())
        self.assertTrue((first["data_origin"] == "synthetic").all())
        pd.testing.assert_frame_equal(first, second)

    def test_nine_disjoint_segments_cover_all_boundaries(self):
        telco = synthetic_telco()
        segments = segment_telco(telco)
        self.assertEqual(segments["segment_id"].nunique(), 9)
        self.assertEqual(telco.groupby("Contract").size().sum(), len(telco))
        for contract, suffix in (
            ("Month-to-Month", "flexible"), ("One Year", "un_an"), ("Two Year", "deux_ans"),
        ):
            for minimum, maximum, prefix in ((1, 12, "nouveau"), (13, 48, "confirme"), (49, 72, "fidele")):
                subset = telco.loc[
                    telco["Contract"].eq(contract)
                    & telco["Tenure in Months"].between(minimum, maximum)
                ]
                expected = {f"telco:{value}" for value in subset["Customer ID"]}
                assigned = set(segments.loc[segments["segment_id"].eq(f"telco_{prefix}_{suffix}"), "customer_key"])
                self.assertEqual(assigned, expected)

    def test_first_matching_rule_wins_and_unmatched_is_reported(self):
        ruleset = RuleSet(
            source="telco",
            segmentation_version="test_v1",
            data_origin="synthetic",
            required_columns=("Tenure in Months",),
            rules=(
                SegmentRule("premier", "Premier", "Tenure <= 12", (Condition("Tenure in Months", "range", maximum=12),)),
                SegmentRule("second", "Second", "Tenure <= 48", (Condition("Tenure in Months", "range", minimum=1, maximum=48),)),
            ),
        )
        frame = pd.DataFrame({"Tenure in Months": [12, 13, 60]})
        result = assign_segments(frame, ruleset, ["telco:a", "telco:b", "telco:c"])
        self.assertEqual(result["segment_id"].tolist()[:2], ["premier", "second"])
        self.assertTrue(pd.isna(result["segment_id"].iloc[2]))
        self.assertEqual(result["rule_rank"].tolist()[:2], [1, 2])
        reasons = result["unavailable_reason"].tolist()
        self.assertTrue(pd.isna(reasons[0]) and pd.isna(reasons[1]))
        self.assertEqual(reasons[2], "no_matching_rule")

    def test_invalid_values_explained_never_invented(self):
        telco = synthetic_telco(12).head(6).copy()
        telco.loc[0, "Tenure in Months"] = None       # invalid_tenure
        telco.loc[1, "Tenure in Months"] = 0          # invalid_tenure
        telco.loc[2, "Tenure in Months"] = 73         # invalid_tenure
        telco.loc[3, "Contract"] = None               # invalid_contract
        telco.loc[4, "Contract"] = "Inconnu"          # invalid_contract
        telco.loc[5, "Tenure in Months"] = 0          # les deux : ancienneté prioritaire
        telco.loc[5, "Contract"] = None
        result = segment_telco(telco)
        self.assertTrue(result["segment_id"].isna().all())
        self.assertEqual(
            result["unavailable_reason"].tolist(),
            ["invalid_tenure"] * 3 + ["invalid_contract"] * 2 + ["invalid_tenure"],
        )

    def test_target_never_changes_assignment(self):
        telco = synthetic_telco()
        base = segment_telco(telco)
        flipped = telco.copy()
        flipped["Churn"] = 1 - flipped["Churn"]
        without_target = telco.drop(columns=["Churn"])
        pd.testing.assert_frame_equal(base, segment_telco(flipped))
        pd.testing.assert_frame_equal(base, segment_telco(without_target))

    def test_keys_and_source_are_controlled(self):
        telco = synthetic_telco(4)
        keys = customer_keys(telco)
        self.assertEqual(keys.tolist(), telco["customer_key"].tolist())

        bad_prefix = telco.copy()
        bad_prefix.loc[0, "customer_key"] = "amex:0000-SYNTH"
        with self.assertRaisesRegex(ValueError, "telco:"):
            customer_keys(bad_prefix)

        mismatch = telco.copy()
        mismatch.loc[0, "customer_key"] = "telco:autre"
        with self.assertRaisesRegex(ValueError, "correspond"):
            customer_keys(mismatch)

        duplicated = pd.concat([telco, telco.head(1)], ignore_index=True)
        with self.assertRaisesRegex(ValueError, "double"):
            customer_keys(duplicated)

        missing = telco.drop(columns=["customer_key"])
        with self.assertRaisesRegex(ValueError, "customer_key"):
            customer_keys(missing)

        wrong_source = telco.assign(source="kkbox")
        with self.assertRaisesRegex(ValueError, "source"):
            segment_telco(wrong_source)

        missing_rule_column = telco.drop(columns=["Contract"])
        with self.assertRaisesRegex(ValueError, "Contract"):
            segment_telco(missing_rule_column)

    def test_profiles_match_assignment_and_markdown_rows(self):
        telco = synthetic_telco()
        segments = segment_telco(telco)
        profiles = build_profiles(telco, segments)
        self.assertEqual(profiles["rows_total"], len(telco))
        self.assertEqual(profiles["rows_assigned"], len(telco))
        self.assertEqual(profiles["rows_unassigned"], 0)
        self.assertEqual(profiles["segment_count"], 9)
        self.assertEqual(sum(segment["rows"] for segment in profiles["segments"]), len(telco))
        for segment in profiles["segments"]:
            self.assertEqual(segment["outcome"]["column"], "Churn")
            self.assertIn("jamais utilisé", segment["outcome"]["usage"])
            self.assertIsNotNone(segment["numeric"]["Tenure in Months"]["mean"])

        markdown = render_markdown(profiles)
        self.assertIn("Version de segmentation : `telco_segmentation_v1`", markdown)
        self.assertIn("Aucun : tous les clients ont reçu un segment.", markdown)
        rows = [line for line in markdown.splitlines() if line.startswith("| `telco_")]
        # 9 profils résumés dans le tableau (les 9 règles ont un rang numérique en début de ligne).
        self.assertEqual(len(rows), 9)
        for segment in profiles["segments"]:
            summary = [line for line in markdown.splitlines()
                       if line.startswith(f"| `{segment['segment_id']}` |")]
            self.assertEqual(len(summary), 1)
            self.assertEqual(summary[0].count("|"), 9)

    def test_markdown_without_churn_keeps_row_shape(self):
        telco = synthetic_telco(20).drop(columns=["Churn"])
        profiles = build_profiles(telco, segment_telco(telco))
        markdown = render_markdown(profiles)
        summary = [line for line in markdown.splitlines()
                   if line.startswith("| `telco_nouveau_flexible` |")]
        self.assertEqual(len(summary), 1)
        self.assertEqual(summary[0].count("|"), 9)
        self.assertTrue(summary[0].rstrip().endswith("| — |"))

    def test_unassigned_counts_and_reasons_in_profiles(self):
        telco = synthetic_telco(15).copy()
        telco.loc[0, "Tenure in Months"] = None
        telco.loc[1, "Contract"] = "Inconnu"
        profiles = build_profiles(telco, segment_telco(telco))
        self.assertEqual(profiles["rows_unassigned"], 2)
        self.assertEqual(profiles["unassigned_by_reason"], {"invalid_contract": 1, "invalid_tenure": 1})
        markdown = render_markdown(profiles)
        self.assertIn("| `invalid_contract` | 1 |", markdown)
        self.assertIn("| `invalid_tenure` | 1 |", markdown)

    def test_fingerprint_changes_with_version_or_rule(self):
        self.assertNotEqual(RULESET.fingerprint(), replace(RULESET, segmentation_version="v2").fingerprint())
        changed_rule = replace(
            RULESET.rules[0],
            conditions=(Condition("Tenure in Months", "range", minimum=1, maximum=11),
                        Condition("Contract", "in", values=("Month-to-Month",))),
        )
        changed = replace(RULESET, rules=(changed_rule, *RULESET.rules[1:]))
        self.assertNotEqual(RULESET.fingerprint(), changed.fingerprint())


class SegmentationOutputTest(unittest.TestCase):
    def test_output_must_stay_outside_repository(self):
        repo = Path(__file__).resolve().parents[2]
        with self.assertRaisesRegex(ValueError, "hors du dépôt"):
            output_outside_repo(repo / "models" / "segmentation" / "sortie")
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(output_outside_repo(Path(tmp)), Path(tmp).resolve())

    def test_end_to_end_outputs_are_deterministic_and_outside_repo(self):
        telco = synthetic_telco()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / "telco_clean.csv"
            telco.to_csv(csv_path, index=False)
            self.assertEqual(len(read_telco(csv_path)), len(telco))

            first_dir = root / "run1"
            second_dir = root / "run2"
            profiles = run_segmentation(csv_path, first_dir)
            run_segmentation(csv_path, second_dir)
            names = ("telco_segments.parquet", "telco_profiles.json", "telco_profiles.md")
            for name in names:
                self.assertEqual((first_dir / name).read_bytes(), (second_dir / name).read_bytes())

            segments = pd.read_parquet(first_dir / "telco_segments.parquet")
            self.assertEqual(list(segments.columns), OUTPUT_COLUMNS)
            self.assertEqual(len(segments), len(telco))
            stored = json.loads((first_dir / "telco_profiles.json").read_text(encoding="utf-8"))
            self.assertEqual(stored, profiles)
            self.assertEqual(stored["rules_fingerprint"], RULESET.fingerprint())

            with self.assertRaisesRegex(ValueError, "(?i)nouveau dossier"):
                run_segmentation(csv_path, first_dir)


if __name__ == "__main__":
    unittest.main()
