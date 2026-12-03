#!/usr/bin/env python3
"""T03 - Inspection des données AmEx (American Express - Default Prediction).

INSPECTION SEULEMENT : aucun nettoyage, aucune transformation, aucune décision.
La cible `target` est un DÉFAUT DE PAIEMENT (120 jours après le dernier relevé).

Étapes :
  0. Empreinte des fichiers bruts (taille, SHA-256, lignes physiques).
  1. Conversion de train_data.csv en Parquet brut (une seule fois, hors dépôt).
  2. Calculs a à i via DuckDB (lecture en flux, limite mémoire).
  3. Écriture de reports/inspection_report.md et reports/column_profile.json.

Usage :
  .venv/bin/python data_prep/amex/inspect_amex.py [--data-dir ~/code/pfa-ci/data/amex/raw]
      [--memory-limit 6GB] [--threads N]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path

import duckdb

CATEGORICAL = ["B_30", "B_38", "D_114", "D_116", "D_117", "D_120", "D_126",
               "D_63", "D_64", "D_66", "D_68"]
ID_COL, DATE_COL = "customer_ID", "S_2"
PREFIX_LABELS = {"D": "Délinquance", "S": "Dépenses", "P": "Paiement",
                 "B": "Solde", "R": "Risque", "autre": "Autre"}
HERE = Path(__file__).resolve().parent
REPORTS = HERE / "reports"

TIMINGS: list[tuple[str, float]] = []


# --------------------------------------------------------------------------- utils
class Step:
    """Affiche le début, la fin et la durée d'une étape."""

    def __init__(self, name: str):
        self.name = name

    def __enter__(self):
        self.t0 = time.perf_counter()
        print(f"[{datetime.now():%H:%M:%S}] ▶ {self.name}", flush=True)
        return self

    def __exit__(self, *exc):
        dt = time.perf_counter() - self.t0
        TIMINGS.append((self.name, dt))
        status = "✗" if exc[0] else "✓"
        print(f"[{datetime.now():%H:%M:%S}] {status} {self.name} ({fmt_dur(dt)})", flush=True)
        return False


def fmt_dur(s: float) -> str:
    if s < 60:
        return f"{s:.1f} s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{int(m)} min {s:02.0f} s"
    h, m = divmod(m, 60)
    return f"{int(h)} h {int(m):02d} min"


def fmt_int(n) -> str:
    return "—" if n is None else f"{int(n):,}".replace(",", " ")


def fmt_pct(x, digits=2) -> str:
    return "—" if x is None else f"{100 * x:.{digits}f} %"


def fmt_num(x) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "—"
    if x == 0:
        return "0"
    ax = abs(x)
    if ax >= 1e5 or ax < 1e-3:
        return f"{x:.3e}"
    return f"{x:.4f}"


def fmt_size(b: int) -> str:
    for unit in ["o", "Ko", "Mo", "Go", "To"]:
        if b < 1024 or unit == "To":
            return f"{b:.2f} {unit}" if unit != "o" else f"{b} o"
        b /= 1024
    return str(b)


def clean(x):
    """Rend une valeur sérialisable en JSON (NaN/inf → None)."""
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return None
    return x


def tilde(p) -> str:
    """Chemin affiché avec ~ à la place du dossier personnel."""
    p, home = str(p), str(Path.home())
    return "~" + p[len(home):] if p.startswith(home) else p


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def prefix_of(col: str) -> str:
    p = col.split("_", 1)[0]
    return p if p in ("D", "S", "P", "B", "R") and col not in (ID_COL, DATE_COL) else "autre"


def md_table(headers: list[str], rows: list[list], align: str | None = None) -> str:
    align = align or "l" + "r" * (len(headers) - 1)
    sep = ["---:" if a == "r" else ":---" for a in align]
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join(sep) + " |"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


# --------------------------------------------------------------------------- étapes
def file_fingerprint(path: Path) -> dict:
    """Taille, SHA-256 et nombre de lignes physiques (une seule lecture)."""
    size = path.stat().st_size
    h, newlines, done, next_report = hashlib.sha256(), 0, 0, 2 * 1024**3
    with path.open("rb") as f:
        while chunk := f.read(64 * 1024 * 1024):
            h.update(chunk)
            newlines += chunk.count(b"\n")
            done += len(chunk)
            if done >= next_report:
                print(f"    {path.name}: {done / size:5.1%} lu", flush=True)
                next_report += 2 * 1024**3
            last = chunk[-1:]
    if size and last != b"\n":
        newlines += 1  # dernière ligne sans saut de ligne final
    return {"fichier": path.name, "chemin": tilde(path), "taille_octets": size,
            "sha256": h.hexdigest(), "lignes_physiques": newlines}


def sniff_types(con, csv: Path) -> dict[str, str]:
    rows = con.execute(f"DESCRIBE SELECT * FROM read_csv('{csv}')").fetchall()
    return {r[0]: r[1] for r in rows}


def convert_to_parquet(con, csv: Path, parquet: Path, sniffed: dict[str, str]) -> bool:
    """Copie brute de travail : mêmes colonnes, même ordre de lignes, valeurs inchangées.

    customer_ID, S_2 et les colonnes texte restent VARCHAR (S_2 garde son format
    brut pour l'étape e) ; les colonnes détectées numériques sont lues en DOUBLE
    (un entier est représenté exactement), sans aucune autre modification.
    """
    if parquet.exists():
        print(f"    Parquet déjà présent, réutilisé : {parquet}")
        return False
    parquet.parent.mkdir(parents=True, exist_ok=True)
    types = {c: ("VARCHAR" if t == "VARCHAR" or c in (ID_COL, DATE_COL) else "DOUBLE")
             for c, t in sniffed.items()}
    cols = "{" + ", ".join(f"'{c}': '{t}'" for c, t in types.items()) + "}"
    tmp = parquet.with_name(parquet.name + ".partial")
    tmp.unlink(missing_ok=True)
    con.execute(f"""
        COPY (SELECT * FROM read_csv('{csv}', header = true, delim = ',',
                                     columns = {cols}, auto_detect = false))
        TO '{tmp}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 122880)
    """)
    tmp.rename(parquet)
    return True


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, default=Path("~/code/pfa-ci/data/amex/raw"))
    ap.add_argument("--memory-limit", default="6GB")
    ap.add_argument("--threads", type=int, default=None)
    args = ap.parse_args()

    t_start = time.perf_counter()
    raw = args.data_dir.expanduser().resolve()
    base = raw.parent
    tmp_dir, interim = base / "tmp", base / "interim"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    data_csv, labels_csv = raw / "train_data.csv", raw / "train_labels.csv"
    parquet = interim / "train_data.parquet"
    REPORTS.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect()
    con.execute(f"SET memory_limit = '{args.memory_limit}'")
    con.execute(f"SET temp_directory = '{tmp_dir}'")
    con.execute("SET preserve_insertion_order = true")
    if args.threads:
        con.execute(f"SET threads = {args.threads}")
    con.execute("SET enable_progress_bar = false")
    print(f"DuckDB {duckdb.__version__} | mémoire {args.memory_limit} | temp {tilde(tmp_dir)}")

    R: dict = {"genere_le": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "duckdb": duckdb.__version__, "memory_limit": args.memory_limit}

    # ---------------------------------------------------------------- a. fichiers
    with Step("a. Empreinte des fichiers (taille, SHA-256)"):
        files = [file_fingerprint(data_csv), file_fingerprint(labels_csv)]

    with Step("b0. Détection des types (échantillon CSV)"):
        sniffed = sniff_types(con, data_csv)
        sniffed_labels = sniff_types(con, labels_csv)

    with Step("1. Conversion CSV → Parquet (si absent)"):
        created = convert_to_parquet(con, data_csv, parquet, sniffed)
    R["parquet"] = {"chemin": tilde(parquet), "taille_octets": parquet.stat().st_size,
                    "cree_pendant_cette_execution": created}

    con.execute(f"CREATE VIEW data AS SELECT * FROM read_parquet('{parquet}')")
    con.execute(f"CREATE VIEW data_rn AS SELECT * FROM read_parquet('{parquet}', file_row_number = true)")
    con.execute(f"CREATE VIEW labels AS SELECT * FROM read_csv('{labels_csv}')")

    pq_types = {r[0]: r[1] for r in con.execute("DESCRIBE data").fetchall()}
    columns = list(pq_types)
    n_rows = con.execute("SELECT count(*) FROM data").fetchone()[0]
    n_lab_rows = con.execute("SELECT count(*) FROM labels").fetchone()[0]
    files[0].update(lignes_donnees=n_rows, colonnes=len(columns))
    files[1].update(lignes_donnees=n_lab_rows, colonnes=len(sniffed_labels))
    R["fichiers"] = files
    R["controle_conversion"] = {
        "lignes_csv_hors_entete": files[0]["lignes_physiques"] - 1,
        "lignes_parquet": n_rows,
        "identique": files[0]["lignes_physiques"] - 1 == n_rows,
    }

    # ---------------------------------------------------------------- b. schéma
    with Step("b. Schéma"):
        schema = [{"colonne": c, "type_deduit_csv": sniffed[c], "type_parquet": pq_types[c],
                   "prefixe": prefix_of(c), "categorielle": c in CATEGORICAL} for c in columns]
    R["schema"] = schema
    missing_cat = [c for c in CATEGORICAL if c not in columns]

    # ---------------------------------------------------------------- c. manquants
    with Step("c. Valeurs manquantes"):
        exprs = ", ".join(f"count({q(c)})" for c in columns)
        counts = con.execute(f"SELECT {exprs} FROM data").fetchone()
        missing = {c: {"n_manquants": n_rows - k, "taux_manquants": (n_rows - k) / n_rows}
                   for c, k in zip(columns, counts)}
        thresholds = {f">{int(t * 100)}%": sum(1 for m in missing.values() if m["taux_manquants"] > t)
                      for t in (0.5, 0.8, 0.95)}
        # groupes de colonnes au taux de manquants strictement identique (≥ 2 colonnes, taux > 0)
        groups: dict[int, list[str]] = {}
        for c, m in missing.items():
            if m["n_manquants"] > 0:
                groups.setdefault(m["n_manquants"], []).append(c)
        same_missing = sorted(([n, cs] for n, cs in groups.items() if len(cs) > 1), key=lambda x: -len(x[1]))
    R["manquants"] = {"seuils": thresholds,
                      "colonnes_sans_manquant": sum(1 for m in missing.values() if m["n_manquants"] == 0),
                      "groupes_meme_nombre_de_manquants": [{"n_manquants": n, "colonnes": cs} for n, cs in same_missing]}

    # ---------------------------------------------------------------- d. doublons
    with Step("d. Doublons"):
        hash_expr = "hash(" + ", ".join(q(c) for c in columns) + ")"
        con.execute(f"""CREATE TEMP TABLE dup_hash AS
                        SELECT h, count(*) AS n FROM (SELECT {hash_expr} AS h FROM data)
                        GROUP BY h HAVING count(*) > 1""")
        n_hash_groups, n_hash_excess = con.execute(
            "SELECT count(*), coalesce(sum(n - 1), 0) FROM dup_hash").fetchone()
        exact_excess = 0
        if n_hash_groups:  # vérification exacte des candidats (collision de hachage possible)
            exact_excess = con.execute(f"""
                WITH cand AS (SELECT * FROM data WHERE {hash_expr} IN (SELECT h FROM dup_hash))
                SELECT (SELECT count(*) FROM cand) - (SELECT count(*) FROM (SELECT DISTINCT * FROM cand))
            """).fetchone()[0]
        key_groups, key_excess, key_rows = con.execute(f"""
            SELECT count(*), coalesce(sum(n - 1), 0), coalesce(sum(n), 0) FROM (
              SELECT count(*) AS n FROM data GROUP BY {q(ID_COL)}, {q(DATE_COL)} HAVING count(*) > 1)
        """).fetchone()
        null_keys = con.execute(
            f"SELECT count(*) FILTER ({q(ID_COL)} IS NULL), count(*) FILTER ({q(DATE_COL)} IS NULL) FROM data"
        ).fetchone()
    R["doublons"] = {
        "lignes_identiques": {"groupes": n_hash_groups, "lignes_en_trop": exact_excess,
                              "lignes_en_trop_selon_hachage": n_hash_excess},
        "cle_customer_ID_S_2": {"groupes": key_groups, "lignes_en_trop": key_excess,
                                "lignes_concernees": key_rows},
        "customer_ID_nul": null_keys[0], "S_2_nul": null_keys[1],
    }

    # ---------------------------------------------------------------- e. dates
    with Step("e. Date S_2"):
        patterns = con.execute(f"""
            SELECT coalesce(regexp_replace(regexp_replace({q(DATE_COL)}, '[0-9]', '9', 'g'), '[A-Za-z]', 'A', 'g'), 'NULL') AS motif,
                   count(*) AS n FROM data GROUP BY 1 ORDER BY 2 DESC""").fetchall()
        examples = con.execute(f"SELECT {q(DATE_COL)} FROM data WHERE {q(DATE_COL)} IS NOT NULL LIMIT 1").fetchone()
        n_null, n_bad, dmin, dmax, n_days = con.execute(f"""
            SELECT count(*) FILTER (s IS NULL),
                   count(*) FILTER (s IS NOT NULL AND d IS NULL),
                   min(d), max(d), count(DISTINCT d)
            FROM (SELECT {q(DATE_COL)} AS s, try_cast({q(DATE_COL)} AS DATE) AS d FROM data)""").fetchone()
        by_month = con.execute(f"""
            SELECT strftime(try_cast({q(DATE_COL)} AS DATE), '%Y-%m') AS mois, count(*) AS n
            FROM data GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
        by_weekday = con.execute(f"""
            SELECT isodow(try_cast({q(DATE_COL)} AS DATE)) AS j, count(*) FROM data GROUP BY 1 ORDER BY 1""").fetchall()
    R["dates"] = {"motifs_format_brut": [{"motif": m, "n": n} for m, n in patterns],
                  "exemple_format": examples[0] if examples else None,
                  "n_nuls": n_null, "n_non_convertibles": n_bad,
                  "part_non_convertibles": n_bad / n_rows,
                  "date_min": str(dmin), "date_max": str(dmax), "jours_distincts": n_days,
                  "releves_par_mois": [{"mois": m, "n": n} for m, n in by_month],
                  "releves_par_jour_semaine_iso": [{"jour": j, "n": n} for j, n in by_weekday]}

    # ---------------------------------------------------------------- f. clients
    with Step("f. Clients (relevés par client, ordre chronologique)"):
        con.execute(f"""
            CREATE TEMP TABLE seq AS
            SELECT {q(ID_COL)} AS cid, file_row_number AS rn,
                   try_cast({q(DATE_COL)} AS DATE) AS d,
                   lag(try_cast({q(DATE_COL)} AS DATE)) OVER (PARTITION BY {q(ID_COL)} ORDER BY file_row_number) AS d_prev
            FROM data_rn""")
        con.execute("""
            CREATE TEMP TABLE cust AS
            SELECT cid, count(*) AS n, min(rn) AS rmin, max(rn) AS rmax,
                   count(*) FILTER (d < d_prev) AS n_reculs,
                   count(*) FILTER (d = d_prev) AS n_egaux
            FROM seq GROUP BY cid""")
        n_cust = con.execute("SELECT count(*) FROM cust").fetchone()[0]
        nmin, q1, med, q3, nmax, nmean = con.execute(
            "SELECT min(n), quantile_disc(n, 0.25), quantile_disc(n, 0.5), quantile_disc(n, 0.75), max(n), avg(n) FROM cust"
        ).fetchone()
        dist = dict(con.execute("SELECT n, count(*) FROM cust GROUP BY n ORDER BY n").fetchall())
        n_unsorted, n_equal, n_noncontig = con.execute("""
            SELECT count(*) FILTER (n_reculs > 0), count(*) FILTER (n_egaux > 0),
                   count(*) FILTER (rmax - rmin + 1 <> n) FROM cust""").fetchone()
        # le fichier est-il globalement trié par customer_ID ?
        id_decreases = con.execute(f"""
            SELECT count(*) FROM (SELECT {q(ID_COL)} AS c, lag({q(ID_COL)}) OVER (ORDER BY file_row_number) AS p FROM data_rn)
            WHERE c < p""").fetchone()[0]
        # écart entre relevés consécutifs (jours)
        gaps = con.execute("""
            SELECT quantile_disc(g, [0.01, 0.25, 0.5, 0.75, 0.99]), min(g), max(g) FROM (
              SELECT date_diff('day', d_prev, d) AS g FROM seq WHERE d_prev IS NOT NULL)""").fetchone()
        last_month = con.execute("""
            SELECT strftime(dl, '%Y-%m'), count(*) FROM (SELECT cid, max(d) AS dl FROM seq GROUP BY cid)
            GROUP BY 1 ORDER BY 1""").fetchall()
    R["clients"] = {
        "n_clients": n_cust,
        "releves_par_client": {"min": nmin, "q1": q1, "mediane": med, "q3": q3, "max": nmax, "moyenne": nmean,
                               "effectifs": {str(k): dist.get(k, 0) for k in range(1, 14)},
                               "effectif_plus_de_13": sum(v for k, v in dist.items() if k > 13)},
        "clients_ordre_non_chronologique": n_unsorted,
        "clients_avec_deux_releves_meme_date_consecutifs": n_equal,
        "clients_releves_non_contigus": n_noncontig,
        "fichier_trie_par_customer_ID": id_decreases == 0,
        "ruptures_tri_customer_ID": id_decreases,
        "ecart_jours_entre_releves": {"q01_q25_q50_q75_q99": gaps[0], "min": gaps[1], "max": gaps[2]},
        "mois_du_dernier_releve": [{"mois": m, "n": n} for m, n in last_month],
    }

    # ---------------------------------------------------------------- g. catégorielles
    with Step("g. Variables catégorielles"):
        cats = {}
        for c in [c for c in CATEGORICAL if c in columns]:
            vc = con.execute(f"""SELECT {q(c)}::VARCHAR AS v, count(*) AS n FROM data
                                 GROUP BY 1 ORDER BY (v IS NULL), n DESC""").fetchall()
            cats[c] = [{"modalite": v if v is not None else None, "n": n, "part": n / n_rows} for v, n in vc]
    R["categorielles"] = cats

    # ---------------------------------------------------------------- h. numériques
    numeric = [c for c in columns if c not in CATEGORICAL and c not in (ID_COL, DATE_COL)
               and pq_types[c] in ("DOUBLE", "BIGINT", "INTEGER", "FLOAT")]
    stats: dict[str, dict] = {}
    with Step(f"h. Variables numériques ({len(numeric)} colonnes)"):
        batch = 12
        for i in range(0, len(numeric), batch):
            cols = numeric[i:i + batch]
            parts = []
            for c in cols:
                x = q(c)
                parts += [f"min({x})", f"max({x})", f"avg({x})", f"stddev_samp({x})",
                          f"quantile_cont({x}, [0.01, 0.5, 0.99])", f"skewness({x})",
                          f"approx_count_distinct({x})", f"count(*) FILTER ({x} = 0)",
                          f"count(*) FILTER ({x} < 0)"]
            row = con.execute(f"SELECT {', '.join(parts)} FROM data").fetchone()
            for j, c in enumerate(cols):
                mn, mx, mean, sd, qs, sk, nd, nz, nneg = row[j * 9:(j + 1) * 9]
                qs = qs or [None, None, None]
                stats[c] = {"min": mn, "max": mx, "moyenne": mean, "ecart_type": sd,
                            "q01": qs[0], "q50": qs[1], "q99": qs[2], "asymetrie": sk,
                            "n_distinct_approx": nd, "n_zeros": nz, "n_negatifs": nneg}
            print(f"    {min(i + batch, len(numeric))}/{len(numeric)} colonnes", flush=True)

    # Score « remarquable » : valeurs extrêmes hors de [q01, q99] relativement à
    # l'étendue q99 - q01, et asymétrie absolue. Classement = moyenne des deux rangs.
    def extremity(s):
        if s["min"] is None or s["q01"] is None:
            return 0.0
        spread = s["q99"] - s["q01"]
        tail = max(s["max"] - s["q99"], s["q01"] - s["min"])
        if spread <= 0:
            return math.inf if tail > 0 else 0.0
        return tail / spread

    for c, s in stats.items():
        s["extremite"] = extremity(s)
    ranked_ext = sorted(stats, key=lambda c: -stats[c]["extremite"])
    ranked_sk = sorted(stats, key=lambda c: -abs(stats[c]["asymetrie"] or 0))
    rank = {c: (ranked_ext.index(c) + ranked_sk.index(c)) / 2 for c in stats}
    remarkable = sorted(stats, key=lambda c: rank[c])[:20]
    R["numeriques_remarquables"] = remarkable

    # ---------------------------------------------------------------- i. labels
    with Step("i. Labels"):
        lab_ids, lab_dups_groups, lab_dups_excess = con.execute("""
            SELECT (SELECT count(DISTINCT customer_ID) FROM labels),
                   count(*), coalesce(sum(n - 1), 0)
            FROM (SELECT count(*) AS n FROM labels GROUP BY customer_ID HAVING count(*) > 1)""").fetchone()
        target_dist = con.execute(
            "SELECT target::VARCHAR, count(*) FROM labels GROUP BY 1 ORDER BY 1 NULLS LAST").fetchall()
        no_label = con.execute(
            "SELECT count(*) FROM cust WHERE cid NOT IN (SELECT customer_ID FROM labels)").fetchone()[0]
        no_data = con.execute(
            "SELECT count(DISTINCT customer_ID) FROM labels WHERE customer_ID NOT IN (SELECT cid FROM cust)").fetchone()[0]
        target_by_n = con.execute("""
            SELECT c.n, count(*), avg(l.target) FROM cust c JOIN labels l ON l.customer_ID = c.cid
            GROUP BY 1 ORDER BY 1""").fetchall()
    R["labels"] = {
        "lignes": n_lab_rows, "colonnes": list(sniffed_labels), "types": sniffed_labels,
        "customer_ID_uniques": lab_ids, "doublons_groupes": lab_dups_groups, "doublons_lignes_en_trop": lab_dups_excess,
        "repartition_target": [{"target": t, "n": n, "part": n / n_lab_rows} for t, n in target_dist],
        "clients_data_sans_label": no_label, "clients_label_sans_data": no_data,
        "taux_defaut_par_nb_releves": [{"n_releves": k, "n_clients": n, "taux_defaut": r} for k, n, r in target_by_n],
    }

    # ---------------------------------------------------------------- sorties
    profile = {}
    for s in schema:
        c = s["colonne"]
        p = {"type_deduit_csv": s["type_deduit_csv"], "type_parquet": s["type_parquet"],
             "prefixe": s["prefixe"], "famille": PREFIX_LABELS[s["prefixe"]],
             "categorielle": s["categorielle"], **missing[c]}
        if c in stats:
            p["statistiques"] = {k: clean(v) for k, v in stats[c].items()}
            p["remarquable"] = c in remarkable
        if c in cats:
            p["modalites"] = cats[c]
        profile[c] = p
    R["duree_totale_s"] = time.perf_counter() - t_start
    R["durees_etapes_s"] = {n: round(d, 2) for n, d in TIMINGS}

    out_json = {
        "description": "Profil de colonnes AmEx (T03, inspection seulement). Agrégats uniquement, aucune ligne brute.",
        "cible": "target = défaut de paiement dans les 120 jours après le dernier relevé",
        **{k: v for k, v in R.items() if k not in ("schema", "categorielles")},
        "colonnes_categorielles_absentes": missing_cat,
        "colonnes": profile,
    }
    (REPORTS / "column_profile.json").write_text(
        json.dumps(out_json, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (REPORTS / "inspection_report.md").write_text(
        render_report(R, files, schema, missing, thresholds, cats, stats, remarkable, n_rows), encoding="utf-8")
    print(f"\nRapports écrits dans {REPORTS}")
    print(f"Durée totale : {fmt_dur(time.perf_counter() - t_start)}")


# --------------------------------------------------------------------------- rapport
def render_report(R, files, schema, missing, thresholds, cats, stats, remarkable, n_rows) -> str:
    L: list[str] = []
    w = L.append
    cl, d, lab, dup = R["clients"], R["dates"], R["labels"], R["doublons"]
    w("# T03 — Rapport d'inspection AmEx (American Express - Default Prediction)\n")
    w(f"*Généré le {R['genere_le']} par `data_prep/amex/inspect_amex.py` (DuckDB {R['duckdb']}, "
      f"limite mémoire {R['memory_limit']}). Durée totale : {fmt_dur(R['duree_totale_s'])}.*\n")
    w("> **Inspection seulement.** Aucune donnée n'a été nettoyée ni transformée ; ce rapport décrit l'état "
      "brut des fichiers pour préparer les décisions du groupe.\n>\n"
      "> **Cible :** `target` = 1 si le client fait **défaut de paiement** dans les 120 jours suivant son "
      "dernier relevé. Ce n'est pas un churn.\n")

    w("## Synthèse\n")
    tgt = {t["target"]: t for t in lab["repartition_target"]}
    w(md_table(["Indicateur", "Valeur"], [
        ["Relevés (lignes de train_data)", fmt_int(n_rows)],
        ["Colonnes de train_data", fmt_int(len(schema))],
        ["Clients distincts (train_data)", fmt_int(cl["n_clients"])],
        ["Clients labellisés", fmt_int(lab["customer_ID_uniques"])],
        ["target = 1 (défaut)", f"{fmt_int(tgt.get('1', {}).get('n'))} ({fmt_pct(tgt.get('1', {}).get('part'))})"],
        ["Colonnes > 50 % / > 80 % / > 95 % manquantes",
         f"{thresholds['>50%']} / {thresholds['>80%']} / {thresholds['>95%']}"],
        ["Lignes entièrement dupliquées (en trop)", fmt_int(dup["lignes_identiques"]["lignes_en_trop"])],
        ["Doublons (customer_ID, S_2) (lignes en trop)", fmt_int(dup["cle_customer_ID_S_2"]["lignes_en_trop"])],
        ["Période couverte (S_2)", f"{d['date_min']} → {d['date_max']}"],
    ], "lr"))
    w("")

    # a
    w("## a. Fichiers\n")
    w(md_table(["Fichier", "Taille", "SHA-256", "Lignes de données", "Colonnes"], [
        [f"`{f['fichier']}`", fmt_size(f["taille_octets"]), f"`{f['sha256']}`",
         fmt_int(f["lignes_donnees"]), f["colonnes"]] for f in files], "lrlrr"))
    cc = R["controle_conversion"]
    w(f"\nCopie de travail Parquet (hors dépôt) : `{R['parquet']['chemin']}` — "
      f"{fmt_size(R['parquet']['taille_octets'])}. Contrôle : {fmt_int(cc['lignes_csv_hors_entete'])} lignes CSV "
      f"(hors en-tête) vs {fmt_int(cc['lignes_parquet'])} lignes Parquet → "
      f"{'identique' if cc['identique'] else '**DIFFÉRENT**'}.\n")

    # b
    w("## b. Schéma\n")
    by_prefix: dict[str, int] = {}
    for s in schema:
        by_prefix[s["prefixe"]] = by_prefix.get(s["prefixe"], 0) + 1
    w(md_table(["Préfixe", "Famille", "Colonnes", "dont catégorielles"], [
        [p, PREFIX_LABELS[p], by_prefix.get(p, 0),
         sum(1 for s in schema if s["prefixe"] == p and s["categorielle"])]
        for p in ["D", "S", "P", "B", "R", "autre"]], "llrr"))
    types_csv: dict[str, int] = {}
    for s in schema:
        types_csv[s["type_deduit_csv"]] = types_csv.get(s["type_deduit_csv"], 0) + 1
    w("\nTypes déduits par DuckDB sur l'échantillon CSV : "
      + ", ".join(f"{t} = {n}" for t, n in sorted(types_csv.items(), key=lambda x: -x[1])) + ".\n")
    w("Colonnes non `DOUBLE` ou catégorielles (le détail des 190 colonnes est dans `column_profile.json`) :\n")
    w(md_table(["Colonne", "Type déduit (CSV)", "Type Parquet", "Préfixe", "Catégorielle"], [
        [f"`{s['colonne']}`", s["type_deduit_csv"], s["type_parquet"], s["prefixe"],
         "oui" if s["categorielle"] else "non"]
        for s in schema if s["type_deduit_csv"] != "DOUBLE" or s["categorielle"]], "lllll"))
    w("\n*Note : S_2 et les colonnes texte sont conservées en VARCHAR dans le Parquet (format brut) ; "
      "les colonnes numériques sont stockées en DOUBLE, sans autre modification.*\n")

    # c
    w("## c. Valeurs manquantes\n")
    w(md_table(["Seuil", "Colonnes"], [[f"taux {k}", v] for k, v in thresholds.items()]
               + [["aucun manquant", R["manquants"]["colonnes_sans_manquant"]]], "lr"))
    w("\nColonnes triées par taux de manquants décroissant (toutes les colonnes ayant au moins un manquant) :\n")
    ordered = sorted(missing.items(), key=lambda kv: -kv[1]["taux_manquants"])
    rows = [[f"`{c}`", prefix_of(c), fmt_int(m["n_manquants"]), fmt_pct(m["taux_manquants"])]
            for c, m in ordered if m["n_manquants"] > 0]
    w("<details><summary>Afficher le tableau complet ({} colonnes)</summary>\n".format(len(rows)))
    w(md_table(["Colonne", "Préfixe", "Manquants", "Taux"], rows, "llrr"))
    w("\n</details>\n")
    w("Les 30 premières :\n")
    w(md_table(["Colonne", "Préfixe", "Manquants", "Taux"], rows[:30], "llrr"))
    w("\nTaux moyen de manquants par préfixe :\n")
    pref_rows = []
    for p in ["D", "S", "P", "B", "R"]:
        cs = [m["taux_manquants"] for c, m in missing.items() if prefix_of(c) == p]
        if cs:
            pref_rows.append([p, PREFIX_LABELS[p], len(cs), fmt_pct(sum(cs) / len(cs)),
                              sum(1 for x in cs if x > 0.5)])
    w(md_table(["Préfixe", "Famille", "Colonnes", "Taux moyen", "Colonnes > 50 %"], pref_rows, "llrrr"))
    grp = [g for g in R["manquants"]["groupes_meme_nombre_de_manquants"] if len(g["colonnes"]) >= 3]
    if grp:
        w("\nGroupes de colonnes ayant **exactement le même nombre** de manquants (≥ 3 colonnes) — "
          "indice possible de blocs manquants ensemble :\n")
        w(md_table(["Manquants", "Taux", "Colonnes"], [
            [fmt_int(g["n_manquants"]), fmt_pct(g["n_manquants"] / n_rows),
             ", ".join(f"`{c}`" for c in g["colonnes"])] for g in grp[:15]], "rrl"))
    w("")

    # d
    w("## d. Doublons\n")
    li, ck = dup["lignes_identiques"], dup["cle_customer_ID_S_2"]
    w(md_table(["Contrôle", "Groupes", "Lignes en trop"], [
        ["Lignes entièrement identiques (190 colonnes)", fmt_int(li["groupes"]), fmt_int(li["lignes_en_trop"])],
        ["Clé (customer_ID, S_2)", fmt_int(ck["groupes"]), fmt_int(ck["lignes_en_trop"])],
    ], "lrr"))
    w(f"\ncustomer_ID nul : {fmt_int(dup['customer_ID_nul'])} ; S_2 nul : {fmt_int(dup['S_2_nul'])}. "
      "(Lignes identiques : hachage des 190 colonnes, puis vérification exacte des candidats.)\n")

    # e
    w("## e. Date S_2\n")
    w(md_table(["Motif du format brut (9 = chiffre)", "Lignes", "Part"],
               [[f"`{m['motif']}`", fmt_int(m["n"]), fmt_pct(m["n"] / n_rows)] for m in d["motifs_format_brut"]],
               "lrr"))
    w(f"\nExemple de valeur : `{d['exemple_format']}`. Valeurs nulles : {fmt_int(d['n_nuls'])}. "
      f"Non convertibles en date : {fmt_int(d['n_non_convertibles'])} ({fmt_pct(d['part_non_convertibles'], 4)}). "
      f"Date min : **{d['date_min']}**, date max : **{d['date_max']}**, {fmt_int(d['jours_distincts'])} jours distincts.\n")
    w("Relevés par mois :\n")
    w(md_table(["Mois", "Relevés", "Part"],
               [[m["mois"] or "non convertible", fmt_int(m["n"]), fmt_pct(m["n"] / n_rows)]
                for m in d["releves_par_mois"]], "lrr"))
    jours = ["", "lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]
    w("\nRelevés par jour de la semaine : " + ", ".join(
        f"{jours[x['jour']] if x['jour'] else 'n/c'} {fmt_pct(x['n'] / n_rows, 1)}"
        for x in d["releves_par_jour_semaine_iso"]) + ".\n")

    # f
    w("## f. Clients\n")
    rp = cl["releves_par_client"]
    w(f"**{fmt_int(cl['n_clients'])}** customer_ID distincts dans train_data.\n")
    w(md_table(["min", "Q1", "médiane", "Q3", "max", "moyenne"],
               [[rp["min"], rp["q1"], rp["mediane"], rp["q3"], rp["max"], f"{rp['moyenne']:.2f}"]], "rrrrrr"))
    w("\nEffectif de clients par nombre de relevés :\n")
    w(md_table(["Relevés"] + [str(k) for k in range(1, 14)],
               [["Clients"] + [fmt_int(rp["effectifs"][str(k)]) for k in range(1, 14)],
                ["Part"] + [fmt_pct(rp["effectifs"][str(k)] / cl["n_clients"], 1) for k in range(1, 14)]],
               "l" + "r" * 13))
    if rp["effectif_plus_de_13"]:
        w(f"\nClients avec plus de 13 relevés : {fmt_int(rp['effectif_plus_de_13'])}.")
    g = cl["ecart_jours_entre_releves"]
    w("\n" + md_table(["Contrôle d'ordre", "Résultat"], [
        ["Clients dont les relevés ne sont pas dans l'ordre chronologique du fichier",
         fmt_int(cl["clients_ordre_non_chronologique"])],
        ["Clients avec deux relevés consécutifs à la même date", fmt_int(cl["clients_avec_deux_releves_meme_date_consecutifs"])],
        ["Clients dont les relevés ne sont pas contigus dans le fichier", fmt_int(cl["clients_releves_non_contigus"])],
        ["Fichier trié par customer_ID", "oui" if cl["fichier_trie_par_customer_ID"]
         else f"non ({fmt_int(cl['ruptures_tri_customer_ID'])} ruptures)"],
        ["Écart entre relevés consécutifs (jours) : q01 / q25 / médiane / q75 / q99",
         " / ".join(str(x) for x in g["q01_q25_q50_q75_q99"])],
        ["Écart min / max (jours)", f"{g['min']} / {g['max']}"],
    ], "lr"))
    w("\nMois du dernier relevé de chaque client :\n")
    w(md_table(["Mois", "Clients"], [[m["mois"], fmt_int(m["n"])] for m in cl["mois_du_dernier_releve"]], "lr"))
    w("")

    # g
    w("## g. Variables catégorielles\n")
    w("Modalités et effectifs sur l'ensemble des relevés (NULL = valeur manquante).\n")
    for c, vals in cats.items():
        w(f"**`{c}`** — {len([v for v in vals if v['modalite'] is not None])} modalités non nulles\n")
        w(md_table(["Modalité", "Relevés", "Part"],
                   [[f"`{v['modalite']}`" if v["modalite"] is not None else "*NULL*", fmt_int(v["n"]),
                     fmt_pct(v["part"])] for v in vals], "lrr"))
        w("")

    # h
    w("## h. Variables numériques (20 colonnes remarquables)\n")
    w(f"{len(stats)} colonnes numériques (hors identifiant, date et catégorielles) ; le détail complet est "
      "dans `column_profile.json`. Sélection : moyenne du rang d'**extrémité** "
      "(`max(max − q99, q01 − min) / (q99 − q01)`, valeurs très éloignées du cœur de la distribution) "
      "et du rang d'**asymétrie** absolue (skewness).\n")
    w(md_table(["Colonne", "min", "q01", "médiane", "moyenne", "q99", "max", "écart-type", "asymétrie", "extrémité"], [
        [f"`{c}`", fmt_num(s["min"]), fmt_num(s["q01"]), fmt_num(s["q50"]), fmt_num(s["moyenne"]),
         fmt_num(s["q99"]), fmt_num(s["max"]), fmt_num(s["ecart_type"]), fmt_num(s["asymetrie"]),
         "∞" if math.isinf(s["extremite"]) else f"{s['extremite']:.1f}"]
        for c, s in ((c, stats[c]) for c in remarkable)], "l" + "r" * 9))
    neg = sorted(((c, s["n_negatifs"]) for c, s in stats.items() if s["n_negatifs"]), key=lambda x: -x[1])
    flat = [c for c, s in stats.items() if s["q01"] is not None and s["q01"] == s["q99"]]
    w(f"\nColonnes numériques avec des valeurs négatives : {len(neg)} sur {len(stats)}. "
      f"Colonnes dont q01 = q99 (quasi constantes sur 98 % des valeurs non nulles) : "
      f"{', '.join(f'`{c}`' for c in flat) or 'aucune'}.\n")
    lowcard = sorted((c for c, s in stats.items() if s["n_distinct_approx"] is not None and s["n_distinct_approx"] <= 30),
                     key=lambda c: stats[c]["n_distinct_approx"])
    if lowcard:
        w("Colonnes numériques non déclarées catégorielles mais avec ≤ 30 valeurs distinctes (approx.) : "
          + ", ".join(f"`{c}` ({stats[c]['n_distinct_approx']})" for c in lowcard) + ".\n")

    # i
    w("## i. Labels (`train_labels.csv`)\n")
    w(md_table(["Contrôle", "Valeur"], [
        ["Lignes", fmt_int(lab["lignes"])],
        ["Colonnes", ", ".join(f"`{c}` ({lab['types'][c]})" for c in lab["colonnes"])],
        ["customer_ID uniques", fmt_int(lab["customer_ID_uniques"])],
        ["Doublons de customer_ID (lignes en trop)", fmt_int(lab["doublons_lignes_en_trop"])],
        ["Clients de train_data sans label", fmt_int(lab["clients_data_sans_label"])],
        ["Clients labellisés absents de train_data", fmt_int(lab["clients_label_sans_data"])],
    ], "lr"))
    w("\nRépartition de `target` (défaut de paiement) :\n")
    w(md_table(["target", "Signification", "Clients", "Part"], [
        [t["target"], {"0": "pas de défaut", "1": "défaut de paiement"}.get(t["target"], "valeur inattendue"),
         fmt_int(t["n"]), fmt_pct(t["part"])] for t in lab["repartition_target"]], "llrr"))
    w("\nTaux de défaut selon le nombre de relevés du client (constat descriptif) :\n")
    w(md_table(["Relevés"] + [str(x["n_releves"]) for x in lab["taux_defaut_par_nb_releves"]],
               [["Clients"] + [fmt_int(x["n_clients"]) for x in lab["taux_defaut_par_nb_releves"]],
                ["Taux de défaut"] + [fmt_pct(x["taux_defaut"], 1) for x in lab["taux_defaut_par_nb_releves"]]],
               "l" + "r" * len(lab["taux_defaut_par_nb_releves"])))
    w("")

    # Observations
    w("## Observations et questions ouvertes\n")
    w("*Constats factuels issus des sections ci-dessus. Aucune décision n'est prise ici : chaque point est "
      "une question à trancher par le groupe.*\n")
    for i, (obs, question) in enumerate(observations(R, missing, thresholds, cats, stats, n_rows), 1):
        w(f"{i}. **Constat :** {obs}  \n   **Question :** {question}")
    w("\n## Durées des étapes\n")
    w(md_table(["Étape", "Durée"], [[n, fmt_dur(s)] for n, s in R["durees_etapes_s"].items()]
               + [["**Total**", f"**{fmt_dur(R['duree_totale_s'])}**"]], "lr"))
    return "\n".join(L) + "\n"


def default_by_history(lab) -> str:
    t = lab["taux_defaut_par_nb_releves"]
    full = [x for x in t if x["n_releves"] == 13]
    short = [x for x in t if x["n_releves"] < 13]
    if not full or not short:
        return ""
    rate_short = sum(x["taux_defaut"] * x["n_clients"] for x in short) / sum(x["n_clients"] for x in short)
    return (f"Taux de défaut : {fmt_pct(full[0]['taux_defaut'], 1)} chez les clients à 13 relevés contre "
            f"{fmt_pct(rate_short, 1)} chez les autres (section i).")


def observations(R, missing, thresholds, cats, stats, n_rows):
    cl, d, lab, dup = R["clients"], R["dates"], R["labels"], R["doublons"]
    rp = cl["releves_par_client"]
    out = []
    tgt = {t["target"]: t for t in lab["repartition_target"]}
    p1 = tgt.get("1", {}).get("part")
    out.append((f"`target` = 1 (défaut de paiement) concerne {fmt_pct(p1)} des {fmt_int(lab['lignes'])} clients "
                f"labellisés : les classes sont déséquilibrées.",
                "Faut-il rééquilibrer (pondération, échantillonnage) ou garder la distribution d'origine, et quelle "
                "métrique d'évaluation retenir ?"))
    very = sorted((c for c, m in missing.items() if m["taux_manquants"] > 0.95), key=lambda c: -missing[c]["taux_manquants"])
    out.append((f"{thresholds['>95%']} colonnes ont plus de 95 % de valeurs manquantes "
                f"({', '.join(f'`{c}`' for c in very)}), {thresholds['>80%']} plus de 80 % et "
                f"{thresholds['>50%']} plus de 50 %.",
                "Quel seuil de manquants justifie d'écarter une colonne ? Le fait d'être manquant porte-t-il une "
                "information (à vérifier en croisant avec `target`) ?"))
    grp = [g for g in R["manquants"]["groupes_meme_nombre_de_manquants"] if len(g["colonnes"]) >= 3]
    if grp:
        out.append((f"{len(grp)} groupes d'au moins 3 colonnes partagent exactement le même nombre de manquants "
                    f"(le plus grand : {len(grp[0]['colonnes'])} colonnes à {fmt_pct(grp[0]['n_manquants'] / n_rows)}).",
                    "Ces colonnes sont-elles manquantes sur les mêmes lignes (même source ou même période) ? "
                    "Faut-il les traiter comme un bloc ?"))
    li, ck = dup["lignes_identiques"], dup["cle_customer_ID_S_2"]
    out.append((f"Lignes entièrement identiques : {fmt_int(li['lignes_en_trop'])} en trop ; doublons sur "
                f"(customer_ID, S_2) : {fmt_int(ck['lignes_en_trop'])} en trop.",
                "La clé (customer_ID, S_2) peut-elle être considérée comme identifiant unique d'un relevé ?"
                if ck["lignes_en_trop"] == 0 else
                "Comment traiter les relevés partageant la même clé (customer_ID, S_2) ?"))
    pat = d["motifs_format_brut"]
    out.append((f"S_2 a {len([p for p in pat if p['motif'] != 'NULL'])} format(s) brut(s) observé(s) "
                f"(`{pat[0]['motif']}` majoritaire), {fmt_int(d['n_non_convertibles'])} valeur(s) non convertible(s) "
                f"et {fmt_int(d['n_nuls'])} nulle(s) ; période {d['date_min']} → {d['date_max']} "
                f"({len(d['releves_par_mois'])} mois).",
                "Comment découper train / validation dans le temps (ou par client) compte tenu de cette période ?"))
    eff = rp["effectifs"]
    n13 = eff.get("13", 0)
    out.append((f"{fmt_pct(n13 / cl['n_clients'], 1)} des clients ont 13 relevés ; les autres en ont entre "
                f"{rp['min']} et 12 ({fmt_int(cl['n_clients'] - n13)} clients). "
                + default_by_history(lab),
                "Faut-il agréger l'historique par client (dernier relevé, moyennes, tendances…) et comment traiter "
                "les clients à historique court ?"))
    out.append((f"Ordre du fichier : {fmt_int(cl['clients_ordre_non_chronologique'])} client(s) avec relevés "
                f"non chronologiques, {fmt_int(cl['clients_releves_non_contigus'])} client(s) aux relevés non "
                f"contigus ; fichier {'trié' if cl['fichier_trie_par_customer_ID'] else 'non trié'} par customer_ID.",
                "Peut-on s'appuyer sur l'ordre du fichier, ou faut-il toujours trier explicitement par "
                "(customer_ID, S_2) dans les traitements ?"))
    lm = cl["mois_du_dernier_releve"]
    if lm:
        top = max(lm, key=lambda m: m["n"])
        if top["n"] == cl["n_clients"]:
            out.append((f"Tous les clients ({fmt_int(cl['n_clients'])}) ont leur dernier relevé en {top['mois']}, "
                        "y compris ceux qui ont peu de relevés : la fenêtre de 120 jours de la cible couvre donc "
                        "la même période calendaire pour tous.",
                        "Comment interpréter les clients à historique court (entrée récente ?) et le modèle "
                        "devra-t-il être appliqué à d'autres périodes que celle-ci ?"))
        else:
            out.append((f"Le dernier relevé de {fmt_pct(top['n'] / cl['n_clients'], 1)} des clients tombe en "
                        f"{top['mois']} ; les {fmt_int(cl['n_clients'] - top['n'])} autres ont un dernier relevé antérieur.",
                        "La fenêtre de 120 jours de la cible part-elle de dates différentes selon les clients, et "
                        "cela doit-il être pris en compte ?"))
    cat_null = {c: next((v["part"] for v in vals if v["modalite"] is None), 0) for c, vals in cats.items()}
    cat_neg = [c for c, vals in cats.items() if any(v["modalite"] is not None and v["modalite"].startswith("-") for v in vals)]
    out.append((f"Variables catégorielles : taux de NULL de {fmt_pct(min(cat_null.values()), 1)} à "
                f"{fmt_pct(max(cat_null.values()), 1)} (max pour `{max(cat_null, key=cat_null.get)}`) ; "
                f"{len(cat_neg)} ont une modalité négative ({', '.join(f'`{c}`' for c in cat_neg) or 'aucune'}) ; "
                "certaines sont codées en nombres décimaux, D_63 et D_64 en texte.",
                "NULL et une éventuelle modalité « -1 » sont-ils des catégories à part entière ? Quel encodage "
                "adopter (one-hot, ordinal, target encoding) ?"))
    ext = sorted(stats, key=lambda c: -stats[c]["extremite"])[:5]
    out.append((f"Plusieurs variables numériques ont des valeurs très éloignées de leur plage q01–q99 "
                f"(ex. {', '.join(f'`{c}`' for c in ext)}) et/ou une forte asymétrie (voir section h).",
                "Ces valeurs extrêmes sont-elles des erreurs, des codes spéciaux ou de vraies valeurs ? Faut-il "
                "écrêter, transformer (log, rang) ou laisser tel quel selon le modèle choisi ?"))
    lowcard = [c for c, s in stats.items() if s["n_distinct_approx"] is not None and s["n_distinct_approx"] <= 30]
    if lowcard:
        out.append((f"{len(lowcard)} variables numériques non déclarées catégorielles ont au plus ~30 valeurs "
                    f"distinctes ({', '.join(f'`{c}`' for c in lowcard[:12])}{'…' if len(lowcard) > 12 else ''}).",
                    "Faut-il les considérer comme catégorielles / ordinales plutôt que continues ?"))
    near0 = [c for c, s in stats.items() if s["q01"] is not None and 0 <= s["q01"] < 0.01 and s["min"] is not None
             and s["min"] >= 0 and s["q50"] is not None and s["q50"] < 0.01
             and s["n_zeros"] < 0.001 * (n_rows - missing[c]["n_manquants"])]
    if near0:
        out.append((f"{len(near0)} variables numériques ont une médiane et un q01 dans [0 ; 0,01) avec un minimum ≥ 0 : "
                    "au moins la moitié des valeurs est dans [0 ; 0,01), alors que moins de 0,1 % des valeurs renseignées valent exactement 0.",
                    "Ces petites valeurs non nulles traduisent-elles un bruit ajouté sur des valeurs entières ou nulles "
                    "(à vérifier), et faut-il en tenir compte ?"))
    n_nolab, n_nodata = lab["clients_data_sans_label"], lab["clients_label_sans_data"]
    out.append((f"{fmt_int(n_nolab)} client(s) de train_data sans label et {fmt_int(n_nodata)} client(s) labellisé(s) "
                f"sans relevé ; {fmt_int(lab['doublons_lignes_en_trop'])} doublon(s) dans les labels.",
                "La jointure relevés ↔ labels peut-elle se faire en inner join sans perte, ou faut-il prévoir un "
                "traitement des clients orphelins ?"))
    return out


if __name__ == "__main__":
    main()
