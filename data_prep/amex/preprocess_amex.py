#!/usr/bin/env python3
"""T03 - Nettoyage, contrôles et export Silver AmEx (American Express - Default Prediction).

Applique EXACTEMENT les 13 décisions proposées, à confirmer dans docs/contracts/ (issue #36) (voir README.md),
sans en ajouter :
pas de rééquilibrage, pas de suppression de colonne ou de ligne, pas d'imputation, pas d'écrêtage,
pas de débruitage, pas d'agrégation, pas de découpage. La cible `target` est un DÉFAUT DE PAIEMENT
(120 jours après le dernier relevé), pas un churn.

Étapes :
  0. Empreintes des CSV d'entrée (SHA-256, lignes physiques).
  1. Lecture des CSV bruts par DuckDB vers une table de travail Parquet (dossier tmp, supprimée à la fin).
  2. Profil d'entrée (lignes, NULL par colonne, modalités catégorielles brutes).
  3. Export Silver : statements.parquet (trié customer_ID, S_2, par tranches de clients pour borner la
     mémoire, écrit avec pyarrow) et labels.parquet.
  4. Contrôles bloquants a à i sur les fichiers écrits.
  5. Rapports : reports/quality_report.md toujours ; docs/dictionary.md et manifest.json seulement si tout est OK.
     La section « Reproductibilité et ressources » compare les empreintes à celles du manifest précédent.

Usage :
  .venv/bin/python data_prep/amex/preprocess_amex.py [--data-dir ~/code/pfa-ci/data/amex/raw]
      [--out-dir ~/code/pfa-ci/data/amex/silver] [--tmp-dir ~/code/pfa-ci/data/amex/tmp] [--memory-limit 6GB]
Code de sortie : 0 si tous les contrôles passent, 1 sinon (aucun manifest n'est alors écrit).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import resource
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pyarrow
import pyarrow.parquet as pq

from inspect_amex import (CATEGORICAL, DATE_COL, ID_COL, PREFIX_LABELS, TIMINGS, Step, file_fingerprint,
                          fmt_dur, fmt_int, fmt_pct, fmt_size, md_table, prefix_of, q, sniff_types, tilde)

HERE = Path(__file__).resolve().parent
REPORTS, DOCS = HERE / "reports", HERE / "docs"
PROFILE_JSON = REPORTS / "column_profile.json"

SOURCE = "amex"
DATE_MIN, DATE_MAX = "2017-03-01", "2018-03-31"
DATE_FMT = "%Y-%m-%d"
LOW_CARDINALITY = ["B_31", "D_87"]          # décision 11
F32_ABS_TOL = 1e-4                          # contrôle h : au-delà, l'écart relatif décide
F32_REL_TOL = 1e-6                          # contrôle h : bloquant si dépassé (float32 ≈ 6e-8)
N_RANGES = 16                               # tranches de customer_ID pour le tri borné en mémoire
ROW_GROUP = 122_880                         # lignes par groupe de lignes Parquet


# --------------------------------------------------------------------------- utilitaires
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(64 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def git_info() -> dict:
    def run(*a):
        try:
            return subprocess.run(["git", "-C", str(HERE), *a], capture_output=True, text=True,
                                  check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return None
    script = Path(__file__).resolve()
    return {"commit_head": run("rev-parse", "HEAD"),
            "commit_script": run("log", "-1", "--format=%H", "--", script.name),
            "script_modifie_ou_non_commite": bool(run("status", "--porcelain", "--", script.name))}


def canon_sql(x: str) -> str:
    """Représentation canonique d'une modalité lue en texte brut (décision 9).

    Valeur entière codée en flottant → entier en texte (« 2.0 » → « 2 », « -1 » → « -1 ») ;
    toute autre valeur (texte, décimal non entier) est conservée telle quelle ; NULL reste NULL.
    """
    d = f"try_cast({x} AS DOUBLE)"
    return (f"CASE WHEN {x} IS NULL THEN NULL "
            f"WHEN {d} IS NOT NULL AND isfinite({d}) AND {d} = trunc({d}) AND abs({d}) < 9.0e15 "
            f"THEN CAST(CAST({d} AS BIGINT) AS VARCHAR) ELSE {x} END")


class Checks:
    def __init__(self):
        self.items: list[dict] = []

    def add(self, cid: str, libelle: str, ok: bool, valeur: str, details: str = ""):
        self.items.append({"id": cid, "controle": libelle, "statut": "OK" if ok else "ÉCHEC",
                           "valeur": valeur, "details": details})
        print(f"    [{'OK' if ok else 'ÉCHEC'}] {cid}. {libelle} — {valeur}", flush=True)

    @property
    def all_ok(self) -> bool:
        return all(i["statut"] == "OK" for i in self.items)


# --------------------------------------------------------------------------- programme principal
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, default=Path("~/code/pfa-ci/data/amex/raw"))
    ap.add_argument("--out-dir", type=Path, default=Path("~/code/pfa-ci/data/amex/silver"))
    ap.add_argument("--tmp-dir", type=Path, default=Path("~/code/pfa-ci/data/amex/tmp"),
                    help="dossier temporaire de DuckDB et de la table de travail")
    ap.add_argument("--memory-limit", default="6GB")
    args = ap.parse_args()

    t_start = time.perf_counter()
    run_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    raw = args.data_dir.expanduser().resolve()
    out = args.out_dir.expanduser().resolve()
    tmp_dir = args.tmp_dir.expanduser().resolve()
    tmp_dir.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    REPORTS.mkdir(exist_ok=True)
    DOCS.mkdir(exist_ok=True)
    data_csv, labels_csv = raw / "train_data.csv", raw / "train_labels.csv"
    stage = tmp_dir / "stage_statements.parquet"
    st_out, lab_out, manifest = out / "statements.parquet", out / "labels.parquet", out / "manifest.json"
    previous = read_previous_manifest(manifest)  # pour la section « Reproductibilité et ressources »
    manifest.unlink(missing_ok=True)  # un manifest n'existe que pour un export entièrement contrôlé

    con = duckdb.connect()
    con.execute(f"SET memory_limit = '{args.memory_limit}'")
    con.execute(f"SET temp_directory = '{tmp_dir}'")
    con.execute("SET preserve_insertion_order = true")
    con.execute("SET enable_progress_bar = false")
    print(f"DuckDB {duckdb.__version__} | pyarrow {pyarrow.__version__} | mémoire {args.memory_limit} "
          f"| temp {tilde(tmp_dir)} | sortie {tilde(out)}")
    checks = Checks()

    # ------------------------------------------------------------------ 0. empreintes d'entrée
    with Step("0. Empreintes des CSV d'entrée (SHA-256)"):
        inputs = [file_fingerprint(data_csv), file_fingerprint(labels_csv)]

    # ------------------------------------------------------------------ 1. lecture brute
    with Step("1. Lecture de train_data.csv (DuckDB) vers la table de travail"):
        sniffed = sniff_types(con, data_csv)
        columns = list(sniffed)
        variables = [c for c in columns if c not in (ID_COL, DATE_COL)]
        # types de LECTURE : texte pour la clé, la date et les catégorielles (valeurs brutes intactes),
        # entier si DuckDB détecte un entier (B_31), DOUBLE sinon
        read_types = {}
        for c, t in sniffed.items():
            if c in (ID_COL, DATE_COL) or c in CATEGORICAL or t == "VARCHAR":
                read_types[c] = "VARCHAR"
            elif t in ("BIGINT", "INTEGER", "SMALLINT", "TINYINT"):
                read_types[c] = "BIGINT"
            else:
                read_types[c] = "DOUBLE"
        cols_sql = "{" + ", ".join(f"'{c}': '{t}'" for c, t in read_types.items()) + "}"
        stage.unlink(missing_ok=True)
        con.execute(f"""COPY (SELECT * FROM read_csv('{data_csv}', header = true, delim = ',',
                                                     columns = {cols_sql}, auto_detect = false))
                        TO '{stage}' (FORMAT parquet, COMPRESSION zstd)""")
        con.execute(f"CREATE VIEW s_in AS SELECT * FROM read_parquet('{stage}')")
        con.execute(f"""CREATE TABLE l_in AS SELECT * FROM read_csv('{labels_csv}', header = true, delim = ',',
                        columns = {{'customer_ID': 'VARCHAR', 'target': 'BIGINT'}}, auto_detect = false)""")

    # types Silver (décisions 4, 9, 11 et typage)
    silver_types = {"source": "VARCHAR", "is_synthetic": "BOOLEAN", ID_COL: "VARCHAR", DATE_COL: "DATE"}
    for c in variables:
        if c in CATEGORICAL:
            silver_types[c] = "VARCHAR"
        elif read_types[c] == "BIGINT":
            silver_types[c] = "BIGINT"      # B_31 : type entier d'origine conservé (décision 11)
        else:
            silver_types[c] = "FLOAT"
    float_cols = [c for c in variables if silver_types[c] == "FLOAT"]
    cats = [c for c in variables if c in CATEGORICAL]

    # ------------------------------------------------------------------ 2. profil d'entrée
    with Step("2. Profil d'entrée (lignes, NULL, modalités brutes)"):
        n_in = con.execute("SELECT count(*) FROM s_in").fetchone()[0]
        nn = con.execute("SELECT " + ", ".join(f"count({q(c)})" for c in columns) + " FROM s_in").fetchone()
        nulls_in = {c: n_in - k for c, k in zip(columns, nn)}
        nl_in = con.execute("SELECT count(*), count(customer_ID), count(target) FROM l_in").fetchone()
        n_lab_in = nl_in[0]
        nulls_lab_in = {"customer_ID": n_lab_in - nl_in[1], "target": n_lab_in - nl_in[2]}
        cat_map_in = {}
        for c in cats:
            cat_map_in[c] = con.execute(f"""SELECT {q(c)} AS brut, {canon_sql(q(c))} AS canon, count(*) AS n
                                            FROM s_in GROUP BY 1 ORDER BY 3 DESC, 1""").fetchall()

    # ------------------------------------------------------------------ 3. export
    with Step("3a. Export statements.parquet (trié customer_ID, S_2)"):
        sel = [f"'{SOURCE}' AS source", "false AS is_synthetic", q(ID_COL),
               f"CAST(try_strptime({q(DATE_COL)}, '{DATE_FMT}') AS DATE) AS {q(DATE_COL)}"]
        for c in variables:
            if c in CATEGORICAL:
                sel.append(f"{canon_sql(q(c))} AS {q(c)}")
            else:
                sel.append(f"CAST({q(c)} AS {silver_types[c]}) AS {q(c)}")
        part = st_out.with_name(st_out.name + ".partial")
        part.unlink(missing_ok=True)
        st_out.unlink(missing_ok=True)
        # Un tri global de 5,5 M lignes × 190 colonnes dépasse la limite mémoire : on trie par tranches
        # consécutives de customer_ID (bornes = clients distincts triés, découpés en N_RANGES parts égales),
        # chaque tranche triée par DuckDB puis ajoutée dans l'ordre au même fichier Parquet. Le résultat est
        # globalement trié par (customer_ID, S_2) ; les bornes et les groupes de lignes sont déterministes.
        ids = [r[0] for r in con.execute(f"SELECT DISTINCT {q(ID_COL)} FROM s_in WHERE {q(ID_COL)} IS NOT NULL "
                                         f"ORDER BY 1").fetchall()]
        step = max(1, math.ceil(len(ids) / N_RANGES))
        bounds = ids[::step]
        del ids
        order = f"ORDER BY {q(ID_COL)}, CAST(try_strptime({q(DATE_COL)}, '{DATE_FMT}') AS DATE)"
        base = f"SELECT {', '.join(sel)} FROM s_in"
        queries = []
        for i, lo in enumerate(bounds):
            cond = f"{q(ID_COL)} >= ?" + (f" AND {q(ID_COL)} < ?" if i + 1 < len(bounds) else "")
            params = [lo] + ([bounds[i + 1]] if i + 1 < len(bounds) else [])
            queries.append((f"{base} WHERE {cond} {order}", params))
        queries.append((f"{base} WHERE {q(ID_COL)} IS NULL {order}", []))  # aucun en pratique (contrôle b)
        writer = None
        try:
            for k, (sql, params) in enumerate(queries, 1):
                tbl = con.execute(sql, params).to_arrow_table()
                if writer is None:
                    writer = pq.ParquetWriter(part, tbl.schema, compression="zstd")
                if tbl.num_rows:
                    writer.write_table(tbl.cast(writer.schema), row_group_size=ROW_GROUP)
                print(f"    tranche {k}/{len(queries)} : {tbl.num_rows:,} lignes".replace(",", " "), flush=True)
                del tbl
        finally:
            if writer is not None:
                writer.close()
        part.rename(st_out)

    with Step("3b. Export labels.parquet (trié customer_ID)"):
        part = lab_out.with_name(lab_out.name + ".partial")
        part.unlink(missing_ok=True)
        lab_out.unlink(missing_ok=True)
        con.execute(f"""COPY (SELECT '{SOURCE}' AS source, customer_ID, CAST(target AS TINYINT) AS target
                              FROM l_in ORDER BY customer_ID)
                        TO '{part}' (FORMAT parquet, COMPRESSION zstd)""")
        part.rename(lab_out)

    con.execute(f"CREATE VIEW st AS SELECT * FROM read_parquet('{st_out}')")
    con.execute(f"CREATE VIEW st_rn AS SELECT * FROM read_parquet('{st_out}', file_row_number = true)")
    con.execute(f"CREATE VIEW lb AS SELECT * FROM read_parquet('{lab_out}')")
    st_types = {r[0]: r[1] for r in con.execute("DESCRIBE st").fetchall()}
    lb_types = {r[0]: r[1] for r in con.execute("DESCRIBE lb").fetchall()}

    # ------------------------------------------------------------------ 4. contrôles
    with Step("4a. Contrôle a — nombre de lignes"):
        n_st = con.execute("SELECT count(*) FROM st").fetchone()[0]
        n_lb = con.execute("SELECT count(*) FROM lb").fetchone()[0]
        csv_rows = inputs[0]["lignes_physiques"] - 1
        csv_lab_rows = inputs[1]["lignes_physiques"] - 1
        checks.add("a", "Lignes en sortie = lignes en entrée (statements)", n_st == n_in == csv_rows,
                   f"CSV {fmt_int(csv_rows)} → lu {fmt_int(n_in)} → Silver {fmt_int(n_st)}")
        checks.add("a", "Lignes en sortie = lignes en entrée (labels)", n_lb == n_lab_in == csv_lab_rows,
                   f"CSV {fmt_int(csv_lab_rows)} → lu {fmt_int(n_lab_in)} → Silver {fmt_int(n_lb)}")

    with Step("4b. Contrôle b — unicité des clés"):
        dup_key, null_key = con.execute(f"""
            SELECT (SELECT count(*) FROM (SELECT 1 FROM st GROUP BY {q(ID_COL)}, {q(DATE_COL)} HAVING count(*) > 1)),
                   count(*) FILTER ({q(ID_COL)} IS NULL OR {q(DATE_COL)} IS NULL) FROM st""").fetchone()
        checks.add("b", "(customer_ID, S_2) unique et sans NULL dans statements", dup_key == 0 and null_key == 0,
                   f"{fmt_int(dup_key)} clé(s) en double, {fmt_int(null_key)} clé(s) avec NULL")
        dup_lab, null_lab = con.execute("""
            SELECT (SELECT count(*) FROM (SELECT 1 FROM lb GROUP BY customer_ID HAVING count(*) > 1)),
                   count(*) FILTER (customer_ID IS NULL) FROM lb""").fetchone()
        checks.add("b", "customer_ID unique et sans NULL dans labels", dup_lab == 0 and null_lab == 0,
                   f"{fmt_int(dup_lab)} doublon(s), {fmt_int(null_lab)} NULL")

    with Step("4c. Contrôle c — dates S_2"):
        bad_in = con.execute(f"""SELECT count(*) FROM s_in
                                 WHERE try_strptime({q(DATE_COL)}, '{DATE_FMT}') IS NULL""").fetchone()[0]
        dmin, dmax, n_null_d, n_out_range = con.execute(f"""
            SELECT min({q(DATE_COL)}), max({q(DATE_COL)}), count(*) FILTER ({q(DATE_COL)} IS NULL),
                   count(*) FILTER ({q(DATE_COL)} < DATE '{DATE_MIN}' OR {q(DATE_COL)} > DATE '{DATE_MAX}')
            FROM st""").fetchone()
        last_month = con.execute(f"""SELECT strftime(m, '%Y-%m'), count(*) FROM
                                     (SELECT max({q(DATE_COL)}) AS m FROM st GROUP BY {q(ID_COL)}) GROUP BY 1
                                     ORDER BY 1""").fetchall()
        checks.add("c", f"S_2 valide ({DATE_FMT}) et dans [{DATE_MIN} ; {DATE_MAX}]",
                   bad_in == 0 and n_null_d == 0 and n_out_range == 0 and st_types[DATE_COL] == "DATE",
                   f"{fmt_int(bad_in)} non convertible(s), {fmt_int(n_out_range)} hors période ; "
                   f"min {dmin}, max {dmax} ; type {st_types[DATE_COL]}")

    with Step("4d. Contrôle d — correspondance statements ↔ labels"):
        no_lab, no_st, multi = con.execute(f"""
            WITH c AS (SELECT DISTINCT {q(ID_COL)} AS cid FROM st),
                 j AS (SELECT c.cid, count(lb.customer_ID) AS n FROM c LEFT JOIN lb ON lb.customer_ID = c.cid GROUP BY 1)
            SELECT count(*) FILTER (n = 0), (SELECT count(*) FROM lb WHERE customer_ID NOT IN (SELECT cid FROM c)),
                   count(*) FILTER (n > 1) FROM j""").fetchone()
        n_cust = con.execute(f"SELECT count(DISTINCT {q(ID_COL)}) FROM st").fetchone()[0]
        checks.add("d", "Chaque client de statements a exactement un label, et inversement",
                   no_lab == 0 and no_st == 0 and multi == 0,
                   f"{fmt_int(n_cust)} clients ; {fmt_int(no_lab)} sans label, {fmt_int(multi)} avec plusieurs labels, "
                   f"{fmt_int(no_st)} label(s) sans relevé")

    with Step("4e. Contrôle e — valeurs de target"):
        tvals_in = con.execute("SELECT target, count(*) FROM l_in GROUP BY 1 ORDER BY 1 NULLS LAST").fetchall()
        tvals = con.execute("SELECT target, count(*) FROM lb GROUP BY 1 ORDER BY 1 NULLS LAST").fetchall()
        ok_e = ({t for t, _ in tvals} <= {0, 1} and {t for t, _ in tvals_in} <= {0, 1}
                and dict(tvals) == dict(tvals_in) and lb_types["target"] == "TINYINT")
        checks.add("e", "target ne contient que 0 et 1", ok_e,
                   ", ".join(f"{t} : {fmt_int(n)} ({fmt_pct(n / n_lb)})" for t, n in tvals)
                   + f" ; type {lb_types['target']}")
        prevalence = dict(tvals).get(1, 0) / n_lb

    with Step("4f. Contrôle f — NULL par colonne avant / après"):
        nn = con.execute("SELECT " + ", ".join(f"count({q(c)})" for c in columns) + " FROM st").fetchone()
        nulls_out = {c: n_st - k for c, k in zip(columns, nn)}
        prov_nulls = con.execute("SELECT count(*) FILTER (source IS NULL OR is_synthetic IS NULL) FROM st").fetchone()[0]
        nl = con.execute("SELECT count(*) FILTER (customer_ID IS NULL), count(*) FILTER (target IS NULL) FROM lb").fetchone()
        diff = [c for c in columns if nulls_in[c] != nulls_out[c]]
        diff_lab = [c for c, v in zip(["customer_ID", "target"], nl) if v != nulls_lab_in[c]]
        checks.add("f", "Nombre de NULL identique avant / après, pour chaque colonne",
                   not diff and not diff_lab and prov_nulls == 0,
                   f"{len(columns) - len(diff)}/{len(columns)} colonnes de statements et "
                   f"{2 - len(diff_lab)}/2 de labels identiques ; {fmt_int(sum(nulls_out.values()))} NULL au total "
                   f"(entrée {fmt_int(sum(nulls_in.values()))}) ; source/is_synthetic : {prov_nulls} NULL",
                   ("Colonnes différentes : " + ", ".join(diff + diff_lab)) if diff or diff_lab else "")

    with Step("4g. Contrôle g — modalités catégorielles (bijection brut ↔ canonique)"):
        g_rows, g_ok = [], True
        for c in cats:
            m_in = cat_map_in[c]
            raw_vals = {r for r, _, _ in m_in}
            canon_vals = {k for _, k, _ in m_in}
            pairs = {(r, k) for r, k, _ in m_in}
            bij = len(raw_vals) == len(canon_vals) == len(pairs)
            exp = {k: n for _, k, n in m_in}
            got = dict(con.execute(f"SELECT {q(c)}, count(*) FROM st GROUP BY 1").fetchall())
            same = exp == got
            nulls_ok = (None in raw_vals) == (None in got) and exp.get(None, 0) == got.get(None, 0)
            ok = bij and same and nulls_ok and st_types[c] == "VARCHAR"
            g_ok &= ok
            g_rows.append({"colonne": c, "modalites_brutes": len([v for v in raw_vals if v is not None]),
                           "modalites_silver": len([v for v in got if v is not None]),
                           "correspondance": [{"brut": r, "silver": k, "n": n} for r, k, n in m_in], "ok": ok})
        checks.add("g", "Modalités catégorielles en bijection avec les valeurs d'origine", g_ok,
                   f"{sum(r['ok'] for r in g_rows)}/{len(g_rows)} variables ; "
                   f"{sum(r['modalites_brutes'] for r in g_rows)} modalités brutes → "
                   f"{sum(r['modalites_silver'] for r in g_rows)} modalités Silver (hors NULL), aucune fusion ni perte")

    with Step(f"4h. Contrôle h — écart float32 ({len(float_cols)} colonnes)"):
        f32 = {}
        batch = 20
        for i in range(0, len(float_cols), batch):
            cols = float_cols[i:i + batch]
            parts = []
            for c in cols:
                x, y = f"s.{q(c)}", f"CAST(o.{q(c)} AS DOUBLE)"
                parts += [f"max(abs({y} - {x}))",
                          f"max(abs({y} - {x}) / abs({x})) FILTER ({x} <> 0)",
                          f"count(*) FILTER (({x} IS NULL) <> ({y} IS NULL))"]
            row = con.execute(f"""
                SELECT {', '.join(parts)}
                FROM s_in s JOIN st o ON o.{q(ID_COL)} = s.{q(ID_COL)}
                 AND o.{q(DATE_COL)} = CAST(try_strptime(s.{q(DATE_COL)}, '{DATE_FMT}') AS DATE)""").fetchone()
            for j, c in enumerate(cols):
                a, r, mism = row[3 * j:3 * j + 3]
                f32[c] = {"ecart_abs_max": a or 0.0, "ecart_rel_max": r or 0.0, "null_desalignes": mism}
            print(f"    {min(i + batch, len(float_cols))}/{len(float_cols)} colonnes", flush=True)
        for c, e in f32.items():
            if e["null_desalignes"] or e["ecart_rel_max"] > F32_REL_TOL:
                e["statut"] = "ÉCHEC"
            elif e["ecart_abs_max"] > F32_ABS_TOL:
                e["statut"] = "OK (écart relatif)"
            else:
                e["statut"] = "OK"
        worst = max(f32, key=lambda c: f32[c]["ecart_abs_max"])
        worst_rel = max(f32, key=lambda c: f32[c]["ecart_rel_max"])
        above = [c for c, e in f32.items() if e["ecart_abs_max"] > F32_ABS_TOL]
        failed = [c for c, e in f32.items() if e["statut"] == "ÉCHEC"]
        checks.add("h", f"Écart dû au float32 (absolu ≤ {F32_ABS_TOL:g}, sinon relatif ≤ {F32_REL_TOL:g})", not failed,
                   f"écart absolu max {f32[worst]['ecart_abs_max']:.3e} ({worst}) ; écart relatif max "
                   f"{f32[worst_rel]['ecart_rel_max']:.3e} ({worst_rel}) ; {len(above)} colonne(s) au-dessus de "
                   f"{F32_ABS_TOL:g} en absolu, toutes sous {F32_REL_TOL:g} en relatif" if not failed else
                   f"{len(failed)} colonne(s) en échec : {', '.join(failed)}")

    with Step("4i. Contrôle i — tri de statements"):
        unsorted = con.execute(f"""
            SELECT count(*) FROM (
              SELECT {q(ID_COL)} AS c, {q(DATE_COL)} AS d,
                     lag({q(ID_COL)}) OVER (ORDER BY file_row_number) AS pc,
                     lag({q(DATE_COL)}) OVER (ORDER BY file_row_number) AS pd
              FROM st_rn)
            WHERE pc IS NOT NULL AND (c < pc OR (c = pc AND d <= pd))""").fetchone()[0]
        checks.add("i", "statements trié strictement par (customer_ID, S_2)", unsorted == 0,
                   f"{fmt_int(unsorted)} rupture(s) d'ordre sur {fmt_int(n_st)} lignes")

    # ------------------------------------------------------------------ 5. sorties documentaires
    with Step("5. Informations complémentaires et rapports"):
        hist = con.execute(f"""
            WITH c AS (SELECT {q(ID_COL)} AS cid, count(*) AS n FROM st GROUP BY 1)
            SELECT n = 13 AS complet, count(*), avg(lb.target) FROM c JOIN lb ON lb.customer_ID = c.cid
            GROUP BY 1 ORDER BY 1""").fetchall()
        hist = {bool(k): {"clients": n, "taux_defaut": r} for k, n, r in hist}
        profile = json.loads(PROFILE_JSON.read_text(encoding="utf-8"))
        ctx = dict(run_at=run_at, n_st=n_st, n_lb=n_lb, n_cust=n_cust, prevalence=prevalence, hist=hist,
                   dmin=dmin, dmax=dmax, last_month=last_month, columns=columns, variables=variables,
                   silver_types=silver_types, st_types=st_types, lb_types=lb_types, nulls_out=nulls_out,
                   f32=f32, g_rows=g_rows, profile=profile, sizes={"statements": st_out.stat().st_size,
                                                                   "labels": lab_out.stat().st_size})
        flags = column_flags(ctx)
        ctx["flags"] = flags

    ok = checks.all_ok
    if ok:  # le dictionnaire n'est réécrit que si tous les contrôles passent
        (DOCS / "dictionary.md").write_text(render_dictionary(ctx), encoding="utf-8")
    result = {}
    if ok:
        with Step("6. Empreintes des sorties et manifest"):
            outputs = []
            for path, n, types in ((st_out, n_st, st_types), (lab_out, n_lb, lb_types)):
                outputs.append({"fichier": path.name, "chemin": tilde(path), "taille_octets": path.stat().st_size,
                                "sha256": sha256_file(path), "lignes": n, "colonnes": len(types),
                                "schema": [{"colonne": c, "type": t} for c, t in types.items()]})
            result = {
                "description": "Export Silver AmEx (T03). Cible : défaut de paiement à 120 jours, pas un churn.",
                "source": SOURCE, "date_execution": run_at,
                "script": "data_prep/amex/preprocess_amex.py", "git": git_info(),
                "versions": {"python": sys.version.split()[0], "duckdb": duckdb.__version__,
                             "pyarrow": pyarrow.__version__},
                "parametres": {"data_dir": tilde(raw), "out_dir": tilde(out), "tmp_dir": tilde(tmp_dir),
                               "memory_limit": args.memory_limit},
                "entrees": inputs,
                "sorties": outputs,
                "controles": checks.items,
                "prevalence_target": prevalence,
            }
    stage.unlink(missing_ok=True)
    total = time.perf_counter() - t_start
    ctx.update(checks=checks.items, ok=ok, total=total, timings=list(TIMINGS),
               outputs=result.get("sorties"), previous=previous, memory_limit=args.memory_limit,
               tmp_dir=tmp_dir, stage=stage, stage_removed=not stage.exists(),
               peak_rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024)
    (REPORTS / "quality_report.md").write_text(render_quality(ctx), encoding="utf-8")
    if ok:
        result["duree_totale_s"] = round(total, 1)
        result["durees_etapes_s"] = {n: round(d, 2) for n, d in TIMINGS}
        manifest.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        for o in result["sorties"]:
            print(f"    {o['fichier']}: {fmt_size(o['taille_octets'])} sha256={o['sha256']}")
        print(f"\nTous les contrôles sont OK. Manifest : {tilde(manifest)}")
    else:
        print("\nÉCHEC d'au moins un contrôle : aucun manifest écrit (voir reports/quality_report.md).",
              file=sys.stderr)
    print(f"Durée totale : {fmt_dur(total)}")
    return 0 if ok else 1


# --------------------------------------------------------------------------- signalements
def missing_blocks(nulls: dict[str, int], columns: list[str]) -> dict[str, dict]:
    """Groupes (≥ 2 colonnes) ayant exactement le même nombre de NULL non nul (décision 3)."""
    groups: dict[int, list[str]] = {}
    for c in columns:
        if nulls[c] > 0 and c not in (ID_COL, DATE_COL):
            groups.setdefault(nulls[c], []).append(c)
    blocks = sorted(((n, cs) for n, cs in groups.items() if len(cs) > 1), key=lambda x: (-len(x[1]), -x[0]))
    return {f"M{i}": {"n_manquants": n, "colonnes": cs} for i, (n, cs) in enumerate(blocks, 1)}


def column_flags(ctx) -> dict:
    n = ctx["n_st"]
    pcols = ctx["profile"]["colonnes"]
    blocks = missing_blocks(ctx["nulls_out"], ctx["columns"])
    block_of = {c: b for b, v in blocks.items() for c in v["colonnes"]}
    extremes = set(ctx["profile"].get("numeriques_remarquables", []))
    noise = set()
    for c, p in pcols.items():
        s = p.get("statistiques")
        if not s or s.get("q01") is None:
            continue
        n_filled = n - p["n_manquants"]
        if (0 <= s["q01"] < 0.01 and s["min"] >= 0 and s["q50"] < 0.01 and s["n_zeros"] < 0.001 * n_filled):
            noise.add(c)
    flags = {}
    for c in ctx["columns"]:
        f = []
        rate = ctx["nulls_out"][c] / n
        if rate > 0.95:
            f.append("manquants > 95 %")
        if c in block_of:
            f.append(f"bloc de manquants {block_of[c]}")
        if c in LOW_CARDINALITY:
            nd = pcols[c]["statistiques"]["n_distinct_approx"]
            f.append(f"faible cardinalité ({nd} valeur{'s' if nd > 1 else ''} distincte{'s' if nd > 1 else ''})")
        if c in extremes:
            f.append("valeurs extrêmes")
        if c in noise:
            f.append("bruit suspecté [0 ; 0,01]")
        flags[c] = f
    return {"par_colonne": flags, "blocs": blocks, "extremes": sorted(extremes, key=ctx["columns"].index),
            "bruit": sorted(noise, key=ctx["columns"].index),
            "tres_manquantes": [c for c in ctx["columns"] if ctx["nulls_out"][c] / n > 0.95]}


def role_of(c: str) -> str:
    if c == ID_COL:
        return "clé"
    if c == DATE_COL:
        return "clé, date"
    if c in ("source", "is_synthetic"):
        return "provenance"
    if c == "target":
        return "cible"
    return "catégorielle" if c in CATEGORICAL else "numérique"


# --------------------------------------------------------------------------- rapports
def limits_section(ctx) -> list[str]:
    h, n = ctx["hist"], ctx["n_st"]
    fl = ctx["flags"]
    lm = ", ".join(f"{m} : {fmt_int(k)} clients" for m, k in ctx["last_month"])
    ext = ctx["profile"]["colonnes"]
    top = sorted(fl["extremes"], key=lambda c: -(ext[c]["statistiques"]["max"] or 0))[:5]
    return [
        "## Limites et points d'attention\n",
        f"- **Décision 1 — déséquilibre de la cible conservé.** Aucun rééquilibrage ni échantillonnage : les "
        f"{fmt_int(n)} relevés et {fmt_int(ctx['n_lb'])} clients sont tous conservés. Prévalence du défaut de "
        f"paiement (`target` = 1) : **{fmt_pct(ctx['prevalence'])}**. Les modèles et métriques devront en tenir compte.",
        f"- **Décision 6 — export au niveau du relevé.** Aucune agrégation par client. Le taux de défaut diffère "
        f"selon la longueur de l'historique : **{fmt_pct(h[False]['taux_defaut'], 1)}** pour les "
        f"{fmt_int(h[False]['clients'])} clients ayant moins de 13 relevés, contre "
        f"**{fmt_pct(h[True]['taux_defaut'], 1)}** pour les {fmt_int(h[True]['clients'])} clients à 13 relevés.",
        f"- **Décision 8 — période couverte limitée.** S_2 va du {ctx['dmin']} au {ctx['dmax']} ; dernier relevé "
        f"de chaque client par mois : {lm}. La fenêtre de 120 jours de la cible couvre donc la même période "
        f"calendaire pour tous les clients : rien ne garantit la validité sur d'autres périodes.",
        f"- **Décision 10 — valeurs extrêmes conservées.** Aucun écrêtage ni transformation. "
        f"{len(fl['extremes'])} colonnes signalées « valeurs extrêmes » dans le dictionnaire (valeurs très au-delà "
        f"de leur plage q01–q99, par ex. " + ", ".join(f"`{c}` max {ext[c]['statistiques']['max']:,.0f}".replace(",", " ")
                                                       for c in top) + ").",
        f"- **Décision 12 — bruit non retiré.** Les valeurs d'origine sont conservées. **Suspicion** (non "
        f"vérifiée) d'un bruit ajouté dans [0 ; 0,01] : {len(fl['bruit'])} colonnes numériques ont au moins la "
        f"moitié de leurs valeurs dans [0 ; 0,01), un minimum ≥ 0 et moins de 0,1 % de valeurs exactement nulles. "
        f"Elles sont signalées « bruit suspecté » dans le dictionnaire.",
        "",
    ]


def read_previous_manifest(path: Path) -> dict | None:
    """Résumé du manifest de l'exécution précédente (s'il existe), avant son remplacement."""
    try:
        m = json.loads(path.read_text(encoding="utf-8"))
        return {"date_execution": m.get("date_execution"), "git": m.get("git", {}),
                "memory_limit": m.get("parametres", {}).get("memory_limit"),
                "sha256": {o["fichier"]: o["sha256"] for o in m.get("sorties", [])}}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def reproducibility_section(ctx) -> list[str]:
    L = ["## Reproductibilité et ressources\n"]
    prev, outs = ctx.get("previous"), ctx.get("outputs")
    if not outs:
        L.append("- Comparaison des empreintes : sans objet, aucun manifest écrit pour cette exécution.")
    elif not prev:
        L.append("- Comparaison des empreintes : aucun manifest précédent lisible dans le dossier de sortie.")
    else:
        g = prev["git"]
        L.append(f"- Comparaison avec le manifest de l'exécution précédente ({prev['date_execution']}, "
                 f"`--memory-limit {prev['memory_limit']}`, commit `{(g.get('commit_head') or '?')[:7]}`, "
                 f"script modifié ou non commité : {g.get('script_modifie_ou_non_commite')}) :\n")
        rows = []
        for o in outs:
            old = prev["sha256"].get(o["fichier"])
            rows.append([f"`{o['fichier']}`", f"`{old}`" if old else "absent", f"`{o['sha256']}`",
                         "✅ oui" if old == o["sha256"] else "❌ non"])
        L.append(md_table(["Fichier", "Exécution précédente", "Cette exécution", "Identique"], rows, "llll"))
        L.append("")
    L.append(f"- Limite mémoire DuckDB de cette exécution : `--memory-limit {ctx['memory_limit']}` ; "
             f"pic de mémoire résidente du processus : {fmt_size(ctx['peak_rss'])}.")
    L.append(f"- Export par tranches : `statements.parquet` est écrit en {N_RANGES} tranches consécutives de "
             f"`customer_ID` (bornes déterministes), chacune triée par DuckDB puis ajoutée dans l'ordre au même "
             f"fichier par pyarrow ; le contrôle i vérifie le tri global. Si la mémoire manque, augmenter "
             f"`N_RANGES` plutôt que la limite.")
    L.append(f"- Table de travail `{tilde(ctx['stage'])}` : "
             f"{'supprimée en fin d’exécution' if ctx['stage_removed'] else 'non supprimée'} "
             f"(dossier temporaire `{tilde(ctx['tmp_dir'])}`).\n")
    return L


def render_quality(ctx) -> str:
    L = []
    w = L.append
    w("# T03 — Rapport de qualité de l'export Silver AmEx\n")
    w(f"*Généré le {ctx['run_at']} par `data_prep/amex/preprocess_amex.py`. Durée totale : {fmt_dur(ctx['total'])}.*\n")
    w(f"> Résultat global : **{'tous les contrôles sont OK' if ctx['ok'] else 'ÉCHEC — aucun manifest écrit'}**.\n>\n"
      "> La cible `target` est un **défaut de paiement** dans les 120 jours suivant le dernier relevé (pas un churn).\n")
    w("## Sorties\n")
    if ctx.get("outputs"):
        w(md_table(["Fichier (hors dépôt)", "Lignes", "Colonnes", "Taille", "SHA-256"], [
            [f"`{o['chemin']}`", fmt_int(o["lignes"]), o["colonnes"], fmt_size(o["taille_octets"]), f"`{o['sha256']}`"]
            for o in ctx["outputs"]], "lrrrl"))
    else:
        w(md_table(["Fichier", "Lignes", "Taille"], [
            ["statements.parquet", fmt_int(ctx["n_st"]), fmt_size(ctx["sizes"]["statements"])],
            ["labels.parquet", fmt_int(ctx["n_lb"]), fmt_size(ctx["sizes"]["labels"])]], "lrr"))
    w("\nEmpreintes des entrées, versions et commit : voir `manifest.json` à côté des fichiers Silver.\n")
    w("## Contrôles bloquants\n")
    w(md_table(["", "Contrôle", "Valeur obtenue", "Statut"], [
        [i["id"], i["controle"], i["valeur"] + (f" — {i['details']}" if i["details"] else ""),
         "✅ OK" if i["statut"] == "OK" else "❌ ÉCHEC"] for i in ctx["checks"]], "llll"))
    w("")
    # g détail
    w("### g. Correspondance des modalités catégorielles\n")
    w(md_table(["Variable", "Modalités brutes", "Modalités Silver", "Correspondance (brut → Silver : relevés)", "Statut"], [
        [f"`{r['colonne']}`", r["modalites_brutes"], r["modalites_silver"],
         ", ".join(f"`{m['brut'] if m['brut'] is not None else 'NULL'}` → `{m['silver'] if m['silver'] is not None else 'NULL'}` : "
                   f"{fmt_int(m['n'])}" for m in r["correspondance"]),
         "OK" if r["ok"] else "ÉCHEC"] for r in ctx["g_rows"]], "lrrll"))
    # h détail
    f32 = ctx["f32"]
    w("\n### h. Écart dû au passage en float32, par colonne\n")
    w(f"Écart mesuré sur chaque relevé entre la valeur lue dans le CSV (float64) et la valeur Silver (float32), "
      f"après jointure sur (customer_ID, S_2). Règle : écart absolu ≤ {F32_ABS_TOL:g} → OK ; au-delà, OK si "
      f"l'écart relatif reste ≤ {F32_REL_TOL:g} (précision float32 ≈ 6e-8), sinon ÉCHEC. Les colonnes au-dessus de "
      f"{F32_ABS_TOL:g} en absolu sont celles dont les valeurs atteignent plusieurs milliers.\n")
    ordered = sorted(f32, key=lambda c: -f32[c]["ecart_abs_max"])
    rows = [[f"`{c}`", f"{f32[c]['ecart_abs_max']:.3e}", f"{f32[c]['ecart_rel_max']:.3e}",
             fmt_int(f32[c]["null_desalignes"]), f32[c]["statut"]] for c in ordered]
    hdr = ["Colonne", "Écart absolu max", "Écart relatif max", "NULL désalignés", "Statut"]
    w("Les 15 plus grands écarts absolus :\n")
    w(md_table(hdr, rows[:15], "lrrrl"))
    w(f"\n<details><summary>Toutes les colonnes float32 ({len(rows)})</summary>\n")
    w(md_table(hdr, rows, "lrrrl"))
    w("\n</details>\n")
    w("\n".join(limits_section(ctx)))
    w("\n".join(reproducibility_section(ctx)))
    w("## Durées des étapes\n")
    w(md_table(["Étape", "Durée"], [[n, fmt_dur(s)] for n, s in ctx["timings"]]
               + [["**Total**", f"**{fmt_dur(ctx['total'])}**"]], "lr"))
    return "\n".join(L) + "\n"


def render_dictionary(ctx) -> str:
    L = []
    w = L.append
    fl, n = ctx["flags"], ctx["n_st"]
    w("# Dictionnaire des données Silver AmEx\n")
    w(f"*Généré par `data_prep/amex/preprocess_amex.py` le {ctx['run_at']}. Taux de manquants calculés sur "
      f"l'export Silver ; signalements issus de `reports/column_profile.json` et des décisions proposées (issue #36).*\n")
    w("## Tables\n")
    w(md_table(["Table", "Fichier", "Grain", "Clé", "Lignes", "Colonnes", "Tri"], [
        ["`statements`", "`statements.parquet`", "un relevé mensuel d'un client", "(customer_ID, S_2)",
         fmt_int(n), len(ctx["st_types"]), "customer_ID, S_2"],
        ["`labels`", "`labels.parquet`", "un client", "customer_ID", fmt_int(ctx["n_lb"]), len(ctx["lb_types"]),
         "customer_ID"]], "lllrrrl"))
    w("\nLes deux tables sont reliées par `customer_ID` (chaque client de `statements` a exactement un label et "
      "inversement). Elles sont écrites hors dépôt, dans `~/code/pfa-ci/data/amex/silver/` par défaut, en Parquet "
      "compressé zstd.\n")
    w("## La cible : `target` (défaut de paiement)\n")
    w(f"- **Définition :** `target` = 1 si le client **fait défaut de paiement**, c'est-à-dire ne rembourse pas le "
      f"montant dû, dans les **120 jours** qui suivent la date de son **dernier relevé** ; 0 sinon.\n"
      f"- **Horizon :** 120 jours après le dernier relevé. Tous les clients ont leur dernier relevé en "
      f"{', '.join(m for m, _ in ctx['last_month'])}.\n"
      f"- **Prévalence :** {fmt_pct(ctx['prevalence'])} de clients en défaut ({fmt_int(round(ctx['prevalence'] * ctx['n_lb']))} "
      f"sur {fmt_int(ctx['n_lb'])}). Classes conservées telles quelles (aucun rééquilibrage).\n"
      f"- **Ce n'est pas un churn.** Le churn désigne l'arrêt de la relation par le client (résiliation, départ "
      f"vers un concurrent). Ici, le client peut rester client : l'événement est un **incident de crédit** "
      f"(non-remboursement). Les deux notions ne doivent pas être confondues ni comparées directement.\n"
      f"- **Type :** entier 8 bits (`TINYINT`), valeurs 0 et 1 uniquement.\n")
    w("## Signalements\n")
    w(md_table(["Signalement", "Signification", "Colonnes"], [
        ["manquants > 95 %", "plus de 95 % de NULL (conservées, NULL non imputés)", len(fl["tres_manquantes"])],
        ["bloc de manquants Mx", "même nombre exact de NULL que les autres colonnes du bloc (aucun traitement)",
         sum(len(b["colonnes"]) for b in fl["blocs"].values())],
        ["faible cardinalité", "1 à 2 valeurs distinctes ; type d'origine conservé (décision 11)", len(LOW_CARDINALITY)],
        ["valeurs extrêmes", "parmi les 20 colonnes les plus extrêmes ou asymétriques de l'inspection ; non écrêtées",
         len(fl["extremes"])],
        ["bruit suspecté [0 ; 0,01]", "≥ 50 % des valeurs dans [0 ; 0,01), min ≥ 0, < 0,1 % de zéros exacts ; "
         "suspicion non vérifiée, valeurs conservées", len(fl["bruit"])],
    ], "llr"))
    w(f"\nColonnes à plus de 95 % de manquants : {', '.join(f'`{c}`' for c in fl['tres_manquantes'])}.\n")
    w("### Blocs de manquants\n")
    w(md_table(["Bloc", "NULL", "Taux", "Colonnes"], [
        [b, fmt_int(v["n_manquants"]), fmt_pct(v["n_manquants"] / n), ", ".join(f"`{c}`" for c in v["colonnes"])]
        for b, v in fl["blocs"].items()], "lrrl"))
    w("\n*Un bloc indique un même nombre de NULL ; que ces NULL tombent sur les mêmes lignes n'a pas été vérifié.*\n")
    w("## Colonnes de `labels`\n")
    w(md_table(["Colonne", "Type Silver", "Rôle", "Manquants", "Description"], [
        ["`source`", ctx["lb_types"]["source"], "provenance", "0 %", "constante `'amex'` (isolation des populations)"],
        ["`customer_ID`", ctx["lb_types"]["customer_ID"], "clé", "0 %", "identifiant anonymisé du client"],
        ["`target`", ctx["lb_types"]["target"], "cible", "0 %", "défaut de paiement à 120 jours (1) ou non (0)"],
    ], "lllrl"))
    w("\n## Colonnes de `statements`\n")
    w("Familles : D délinquance, S dépenses, P paiement, B solde, R risque. Les variables sont anonymisées par "
      "AmEx ; seul leur préfixe indique la famille. Catégorielles : texte canonique (« 2.0 » → « 2 », « -1 » "
      "conservé, NULL conservé), sans encodage.\n")
    desc = {"source": "constante `'amex'` (isolation des populations)",
            "is_synthetic": "constante `false` : données observées, non synthétiques",
            ID_COL: "identifiant anonymisé du client", DATE_COL: "date du relevé mensuel"}
    rows = []
    for c, t in ctx["st_types"].items():
        pre = prefix_of(c) if c in ctx["columns"] else "autre"
        fam = PREFIX_LABELS[pre] if pre != "autre" else "—"
        rate = ctx["nulls_out"].get(c, 0) / n
        sig = list(fl["par_colonne"].get(c, []))
        if desc.get(c):
            sig = [desc[c]] + sig
        rows.append([f"`{c}`", "statements", t, pre if pre != "autre" else "—", fam, role_of(c),
                     fmt_pct(rate), "; ".join(sig)])
    w(md_table(["Colonne", "Table", "Type Silver", "Préfixe", "Famille", "Rôle", "Manquants", "Signalements"],
               rows, "llllllrl"))
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    sys.exit(main())
