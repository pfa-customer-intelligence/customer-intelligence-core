#!/usr/bin/env python3
"""T03 — Figures de visualisation du prétraitement AmEx.

Figures 01 à 05 : lues uniquement dans les rapports versionnés de la tâche (reports/quality_report.md,
reports/column_profile.json, docs/dictionary.md), sans recalcul à partir des données. Une figure dont la
statistique manque dans les rapports n'est pas produite.

Figures 06, 08 et 10 : calculées sur les exports Silver hors dépôt (<data-root>/silver/statements.parquet et
labels.parquet), lus colonne par colonne et par lots avec pyarrow, sans charger le fichier entier en mémoire.
Toutes les lignes sont utilisées (aucun échantillonnage). Aucune figure ne montre un client individuel ni un
customer_ID. Si les exports sont absents, seules les figures 01 à 05 sont produites.

Usage (depuis la racine du dépôt) :
    python data_prep/amex/make_figures.py [--data-root ~/code/pfa-ci/data/amex]
        [--out-dir data_prep/amex/reports/figures]
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

# ============================================================================
# STYLE COMMUN DES FIGURES DE PRÉTRAITEMENT (T01 à T04)
# Ce bloc est identique dans data_prep/{telco,kkbox,amex,bank}/make_figures.py.
# Toute modification doit être reportée dans les quatre scripts.
# ============================================================================
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter, MaxNLocator  # noqa: E402

FIGSIZE, DPI = (10, 6), 120
BLEU, ORANGE, GRIS, ENCRE, ENCRE2 = "#2b6cb0", "#dd6b20", "#a0aec0", "#1a202c", "#4a5568"
MAX_COLONNES = 30
plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 10, "axes.titlesize": 11, "axes.titleweight": "bold",
    "axes.titlecolor": ENCRE, "axes.labelsize": 10, "axes.labelcolor": ENCRE2,
    "axes.spines.top": False, "axes.spines.right": False, "axes.edgecolor": "#cbd5e0",
    "axes.grid": True, "grid.color": "#e2e8f0", "grid.linewidth": 0.8, "axes.axisbelow": True,
    "xtick.color": ENCRE2, "ytick.color": ENCRE2, "legend.frameon": False,
})


def fr_int(n) -> str:
    """Entier au format français (espace insécable entre les milliers)."""
    return f"{int(round(n)):,}".replace(",", " ")


def fr_num(x: float, d: int = 1) -> str:
    return f"{x:,.{d}f}".replace(",", " ").replace(".", ",")


def fr_pct(x: float, d: int = 1) -> str:
    return fr_num(x, d) + " %"


FMT_INT = FuncFormatter(lambda v, _: fr_int(v))
FMT_PCT = FuncFormatter(lambda v, _: fr_num(v, 0) + " %")


class Figures:
    """Écrit les PNG d'une source et tient la liste des figures produites ou non disponibles."""

    def __init__(self, out_dir, source: str, base_dir):
        self.out_dir, self.source, self.base_dir = out_dir, source, base_dir
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.produites: list[str] = []
        self.non_disponibles: list[tuple[str, str]] = []

    def new(self, ncols: int = 1, width_ratios=None):
        kw = {"gridspec_kw": {"width_ratios": width_ratios}} if width_ratios else {}
        return plt.subplots(1, ncols, figsize=FIGSIZE, **kw)

    def save(self, fig, name: str, titre: str, export: str, rapports: list) -> None:
        """Titre (quoi), sous-titre (source et export), note (rapports d'origine), PNG déterministe."""
        fig.text(0.012, 0.975, titre, fontsize=14, fontweight="bold", color=ENCRE, ha="left", va="top")
        fig.text(0.012, 0.925, f"Source : {self.source}  ·  export : {export}", fontsize=10.5,
                 color=ENCRE2, ha="left", va="top")
        fig.text(0.012, 0.012, "Rapport d'origine : " + ", ".join(rapports), fontsize=8.5,
                 color=ENCRE2, ha="left", va="bottom")
        fig.tight_layout(rect=(0, 0.045, 1, 0.885))
        rendu = fig.canvas.get_renderer()
        largeur = fig.bbox.width
        for t in fig.texts + [t for ax in fig.axes for t in ax.texts + [ax.title, ax._left_title]]:
            if t.get_visible() and t.get_text() and t.get_window_extent(rendu).x1 > largeur + 1:
                raise SystemExit(f"{name} : texte coupé à droite : {t.get_text()[:60]!r}")
        fig.savefig(self.out_dir / name, dpi=DPI, metadata={"Software": None})
        plt.close(fig)
        self.produites.append(name)

    def skip(self, name: str, raison: str) -> None:
        self.non_disponibles.append((name, raison))

    def bilan(self) -> None:
        print(f"Figures écrites dans {self.out_dir} :")
        for n in self.produites:
            print(f"  ✓ {n}")
        for n, r in self.non_disponibles:
            print(f"  – {n} : non disponible dans les rapports ({r})")


def panneau_vide(ax, message: str) -> None:
    ax.axis("off")
    ax.text(0.5, 0.5, message, ha="center", va="center", fontsize=10, color=ENCRE2, wrap=True,
            transform=ax.transAxes, bbox={"boxstyle": "round,pad=0.8", "fc": "#f7fafc", "ec": "#e2e8f0"})


def fig_manquants(F, lignes, export, rapports, n_colonnes_total, precision="") -> None:
    """01 : lignes = [(colonne, taux en %)], 30 colonnes au maximum, triées par taux décroissant."""
    lignes = sorted(lignes, key=lambda r: (-r[1], r[0]))[:MAX_COLONNES]
    fig, ax = F.new()
    y = list(range(len(lignes)))[::-1]
    ax.barh(y, [r[1] for r in lignes], color=BLEU, height=0.7)
    ax.set_yticks(y, [r[0] for r in lignes], fontsize=8 if len(lignes) > 20 else 9)
    ax.set_xlim(0, 100)
    ax.xaxis.set_major_formatter(FMT_PCT)
    ax.set_xlabel("Taux de valeurs manquantes (% des lignes)")
    ax.grid(axis="y", visible=False)
    for yi, (_, v) in zip(y, lignes):
        ax.text(v + 1, yi, fr_pct(v), va="center", fontsize=7.5 if len(lignes) > 20 else 8.5, color=ENCRE)
    affichees = f"{len(lignes)} colonnes affichées sur {n_colonnes_total}"
    nb_nulles = sum(1 for r in lignes if r[1] == 0)
    if nb_nulles == len(lignes):
        affichees += " ; aucune valeur manquante dans les colonnes affichées"
    ax.set_title(affichees + (f" ({precision})" if precision else ""), loc="left", fontweight="normal",
                 fontsize=9.5, color=ENCRE2)
    F.save(fig, "01_valeurs_manquantes.png", "Taux de valeurs manquantes par colonne", export, rapports)


def fig_avant_apres(F, groupes, rejets, export, rapports, message_rejets="",
                    titre_rejets="Rejets par motif") -> None:
    """02 : groupes = [(libellé, avant, après)] ; rejets = [(motif, lignes)] ou None."""
    fig, (a1, a2) = F.new(2, width_ratios=[1.6, 1])
    x = range(len(groupes))
    w = 0.38
    b1 = a1.bar([i - w / 2 for i in x], [g[1] for g in groupes], w, color=GRIS, label="Avant nettoyage")
    b2 = a1.bar([i + w / 2 for i in x], [g[2] for g in groupes], w, color=BLEU, label="Après nettoyage")
    for bars in (b1, b2):
        for b in bars:
            a1.annotate(fr_int(b.get_height()), (b.get_x() + b.get_width() / 2, b.get_height()), xytext=(0, 4),
                        textcoords="offset points", ha="center", va="bottom", fontsize=7.5, rotation=90,
                        rotation_mode="default", color=ENCRE)
    a1.set_xticks(list(x), [g[0] for g in groupes], fontsize=9)
    a1.yaxis.set_major_formatter(FMT_INT)
    a1.set_ylabel("Effectif (lignes ou clients)")
    a1.set_ylim(0, max(max(g[1], g[2]) for g in groupes) * 1.5)
    a1.set_xlim(-0.75, len(groupes) - 0.25)
    a1.grid(axis="x", visible=False)
    a1.legend(loc="upper center", ncol=2)
    a1.set_title("Effectifs avant / après", loc="left")
    if rejets:
        y = list(range(len(rejets)))[::-1]
        a2.barh(y, [r[1] for r in rejets], color=ORANGE, height=0.55)
        a2.set_yticks(y, [r[0] for r in rejets], fontsize=9)
        a2.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=5))
        a2.xaxis.set_major_formatter(FMT_INT)
        a2.set_xlabel("Lignes rejetées")
        xmax = max([r[1] for r in rejets] + [1])
        a2.set_xlim(0, xmax * 1.35)
        for yi, r in zip(y, rejets):
            a2.text(r[1] + xmax * 0.02, yi, fr_int(r[1]), va="center", fontsize=9, color=ENCRE)
        a2.grid(axis="y", visible=False)
        a2.set_title(titre_rejets, loc="left")
    else:
        panneau_vide(a2, message_rejets or "Rejets par motif :\nnon disponibles dans les rapports")
        a2.set_title(titre_rejets, loc="left")
    F.save(fig, "02_lignes_avant_apres.png", "Lignes et clients avant / après nettoyage", export, rapports)


def fig_types(F, comptes, export, rapports) -> None:
    """03 : comptes = {table: {type: nombre de colonnes}}."""
    types = sorted({t for c in comptes.values() for t in c},
                   key=lambda t: (-sum(c.get(t, 0) for c in comptes.values()), t))
    tables = list(comptes)
    fig, ax = F.new()
    h = 0.8 / len(tables)
    couleurs = [BLEU, ORANGE, GRIS, ENCRE2]
    for k, tab in enumerate(tables):
        ys = [len(types) - 1 - i + (len(tables) - 1) * h / 2 - k * h for i in range(len(types))]
        vals = [comptes[tab].get(t, 0) for t in types]
        ax.barh(ys, vals, h, color=couleurs[k % 4], label=f"{tab} ({sum(vals)} colonnes)")
        for yv, v in zip(ys, vals):
            if v:
                ax.text(v, yv, f" {v}", va="center", fontsize=8.5, color=ENCRE)
    ax.set_yticks([len(types) - 1 - i for i in range(len(types))], types)
    ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    ax.xaxis.set_major_formatter(FMT_INT)
    ax.set_xlabel("Nombre de colonnes")
    ax.set_xlim(0, max(v for c in comptes.values() for v in c.values()) * 1.12)
    ax.grid(axis="y", visible=False)
    ax.legend(loc="lower right")
    F.save(fig, "03_types_colonnes.png", "Répartition des colonnes par type", export, rapports)


def fig_cible(F, classes, export, rapports, nom_cible, precision="") -> None:
    """04 : classes = [(libellé, part en %, effectif ou None)]."""
    fig, ax = F.new()
    x = range(len(classes))
    bars = ax.bar(list(x), [c[1] for c in classes], 0.55, color=[BLEU, ORANGE][:len(classes)])
    for b, c in zip(bars, classes):
        txt = fr_pct(c[1], 2 if c[2] is not None else 1)
        if c[2] is not None:
            txt += f"\n({fr_int(c[2])} clients)"
        ax.text(b.get_x() + b.get_width() / 2, b.get_height() + 1.5, txt, ha="center", va="bottom",
                fontsize=10, color=ENCRE)
    ax.set_xticks(list(x), [c[0] for c in classes])
    ax.set_ylim(0, 100)
    ax.yaxis.set_major_formatter(FMT_PCT)
    ax.set_ylabel("Part des clients (%)")
    ax.grid(axis="x", visible=False)
    ax.set_title(f"Cible : {nom_cible}" + (f" — {precision}" if precision else ""), loc="left",
                 fontweight="normal", fontsize=9.5, color=ENCRE2)
    F.save(fig, "04_cible.png", "Répartition de la cible", export, rapports)


def fig_mois(F, mois, series, export, rapports, log=False, nom="05_couverture_temporelle.png",
             titre="Couverture temporelle : lignes par mois", ylabel="Nombre de lignes par mois") -> None:
    """05 : mois = ['AAAA-MM', ...] ; series = {libellé: [effectifs]}."""
    fig, ax = F.new()
    k = len(series)
    w = 0.8 / k
    for j, (lib, vals) in enumerate(series.items()):
        ax.bar([i - 0.4 + w / 2 + j * w for i in range(len(mois))], vals, w, color=[BLEU, ORANGE][j % 2],
               label=lib)
    pas = max(1, len(mois) // 14)
    ax.set_xticks(list(range(0, len(mois), pas)), mois[::pas], rotation=45, ha="right", fontsize=8.5)
    ax.set_xlim(-0.6, len(mois) - 0.4)
    if log:
        ax.set_yscale("log")
        ylabel += " (échelle logarithmique)"
    ax.yaxis.set_major_formatter(FMT_INT)
    ax.set_ylabel(ylabel)
    ax.set_xlabel("Mois")
    ax.grid(axis="x", visible=False)
    if k > 1:
        ax.legend(loc="upper left")
    ax.set_title(f"{mois[0]} → {mois[-1]} ({len(mois)} mois)", loc="left", fontweight="normal",
                 fontsize=9.5, color=ENCRE2)
    F.save(fig, nom, titre, export, rapports)


def fig_periode(F, debut: str, fin: str, details: list, export, rapports) -> None:
    """05 (variante) : seule la période est publiée, sans effectifs mensuels."""
    from datetime import date
    d0, d1 = date.fromisoformat(debut), date.fromisoformat(fin)
    fig, ax = F.new()
    ax.barh([0], [(d1 - d0).days + 1], left=[0], height=0.35, color=BLEU)
    ax.set_yticks([])
    ax.set_ylim(-1, 1.2)
    ax.set_xlim(-25, (d1 - d0).days + 26)
    ticks, y, m = [], d0.year, d0.month
    while date(y, m, 1) <= d1:
        ticks.append(date(y, m, 1))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    ax.set_xticks([(t - d0).days for t in ticks], [t.strftime("%Y-%m") for t in ticks], rotation=45,
                  ha="right", fontsize=8.5)
    ax.set_xlabel("Date (jours, début de chaque mois)")
    ax.grid(axis="y", visible=False)
    ax.text(0, 0.35, debut, ha="left", va="bottom", fontsize=10, color=ENCRE)
    ax.text((d1 - d0).days + 1, 0.35, fin, ha="right", va="bottom", fontsize=10, color=ENCRE)
    ax.text(((d1 - d0).days + 1) / 2, -0.55, "\n".join(details), ha="center", va="center", fontsize=10,
            color=ENCRE2)
    ax.set_title("Période couverte (effectifs mensuels non publiés dans les rapports)", loc="left",
                 fontweight="normal", fontsize=9.5, color=ENCRE2)
    F.save(fig, "05_couverture_temporelle.png", "Couverture temporelle : période couverte", export, rapports)
# ============================================================================
# FIN DU STYLE COMMUN
# ============================================================================

HERE = Path(__file__).resolve().parent
SOURCE = "AmEx (Kaggle American Express - Default Prediction)"
EXPORT = "statements.parquet, labels.parquet (Silver)"
QR, PROF, DICO = ("data_prep/amex/reports/quality_report.md", "data_prep/amex/reports/column_profile.json",
                  "data_prep/amex/docs/dictionary.md")
SILVER = ["<data-root>/silver/statements.parquet", "<data-root>/silver/labels.parquet"]
FAMILLES = {"D": "Délinquance", "S": "Dépenses", "P": "Paiement", "B": "Solde", "R": "Risque"}
LOT = 250_000  # lignes lues par lot


def entier(s: str) -> int:
    return int(re.sub(r"[\s  ]", "", s))


def exiger(m, quoi: str):
    if m is None:
        raise SystemExit(f"Statistique introuvable dans les rapports : {quoi}")
    return m


def tableau_md(texte: str, titre: str) -> list[dict]:
    """Tableau Markdown qui suit le titre « ## <titre> »."""
    bloc = texte.split(f"## {titre}\n", 1)[1].split("\n## ", 1)[0]
    lignes = [ln for ln in bloc.splitlines() if ln.startswith("|")]
    entete = [c.strip() for c in lignes[0].strip("|").split("|")]
    return [dict(zip(entete, (c.strip().strip("`") for c in ln.strip("|").split("|")))) for ln in lignes[2:]]


def barres(F, nom, titre, etiquettes, valeurs, ylabel, xlabel, textes, rapports, sous_titre, couleur=BLEU,
           ylim=None, yfmt=FMT_INT) -> None:
    fig, ax = F.new()
    bars = ax.bar(range(len(valeurs)), valeurs, 0.7, color=couleur)
    haut = ylim[1] if ylim else max(valeurs) * 1.15
    for b, t in zip(bars, textes):
        ax.text(b.get_x() + b.get_width() / 2, b.get_height() + haut * 0.01, t, ha="center", va="bottom",
                fontsize=8.5, color=ENCRE)
    ax.set_xticks(range(len(valeurs)), etiquettes, fontsize=9)
    marge = max(0.6, (3 - len(valeurs)) / 2 + 0.6)
    ax.set_xlim(-marge, len(valeurs) - 1 + marge)
    ax.set_ylim(*(ylim or (0, haut)))
    ax.yaxis.set_major_formatter(yfmt)
    ax.set_ylabel(ylabel)
    ax.set_xlabel(xlabel)
    ax.grid(axis="x", visible=False)
    ax.set_title(sous_titre, loc="left", fontweight="normal", fontsize=9.5, color=ENCRE2)
    F.save(fig, nom, titre, EXPORT, rapports)


# --------------------------------------------------------------------------- 01 à 05 : rapports
def figures_rapports(F) -> dict:
    qr = (HERE / "reports" / "quality_report.md").read_text(encoding="utf-8")
    prof = json.loads((HERE / "reports" / "column_profile.json").read_text(encoding="utf-8"))
    dico = (HERE / "docs" / "dictionary.md").read_text(encoding="utf-8")
    st = tableau_md(dico, "Colonnes de `statements`")
    lb = tableau_md(dico, "Colonnes de `labels`")

    # 01 — manquants par colonne de statements (dictionnaire, calculé sur l'export Silver)
    taux = [(r["Colonne"], float(r["Manquants"].replace("%", "").strip())) for r in st]
    fig_manquants(F, taux, EXPORT, [DICO], len(taux), "statements.parquet, taux calculés sur l'export Silver")

    # 02 — contrôles a et d du rapport de qualité, clients bruts du profil d'inspection
    a = re.findall(r"^\| a \| Lignes en sortie = lignes en entrée \((\w+)\) \| CSV ([\d\s ]+) → lu [\d\s ]+ → "
                   r"Silver ([\d\s ]+) \|", qr, flags=re.M)
    lignes = {t: (entier(c), entier(s)) for t, c, s in a}
    exiger(lignes.get("statements") and lignes.get("labels"), "contrôle a")
    n_cli = entier(exiger(re.search(r"^\| d \| [^|]+\| ([\d\s ]+) clients ;", qr, flags=re.M),
                          "contrôle d").group(1))
    fig_avant_apres(F, [("Relevés\n(statements)", *lignes["statements"]), ("Labels", *lignes["labels"]),
                        ("Clients", prof["clients"]["n_clients"], n_cli)], None, EXPORT, [QR, PROF],
                    "Aucun motif de rejet publié :\naucune ligne retirée\n(contrôle a de quality_report.md)")

    # 03 — types Silver par table (dictionnaire)
    fig_types(F, {"statements.parquet": dict(Counter(r["Type Silver"] for r in st)),
                  "labels.parquet": dict(Counter(r["Type Silver"] for r in lb))}, EXPORT, [DICO])

    # 04 — cible (contrôle e)
    e = exiger(re.search(r"^\| e \| [^|]+\| 0 : ([\d\s ]+) \(([\d.]+) %\), 1 : ([\d\s ]+) \(([\d.]+) %\)",
                         qr, flags=re.M), "contrôle e")
    fig_cible(F, [("target = 0\n(pas de défaut)", float(e.group(2)), entier(e.group(1))),
                  ("target = 1\n(défaut de paiement)", float(e.group(4)), entier(e.group(3)))],
              EXPORT, [QR], "target", "défaut de paiement à 120 jours après le dernier relevé, pas un churn")

    # 05 — relevés par mois (profil d'inspection)
    mois = [m for m in prof["dates"]["releves_par_mois"] if m["mois"]]
    fig_mois(F, [m["mois"] for m in mois], {"relevés": [m["n"] for m in mois]}, EXPORT, [PROF],
             ylabel="Nombre de relevés par mois")
    return prof


# --------------------------------------------------------------------------- 06 à 10 : exports Silver
def lire_par_lots(fichier: pq.ParquetFile, colonnes: list[str]):
    yield from fichier.iter_batches(batch_size=LOT, columns=colonnes, use_threads=False)


def figures_silver(F, data_root: Path, prof: dict) -> None:
    st_path, lb_path = data_root / "silver" / "statements.parquet", data_root / "silver" / "labels.parquet"
    if not (st_path.exists() and lb_path.exists()):
        for n in ("06_releves_par_client.png", "08_manquants_par_famille.png", "10_variables_selon_cible.png"):
            F.skip(n, f"exports Silver absents de {data_root}/silver")
        return
    st = pq.ParquetFile(st_path)
    n_rows = st.metadata.num_rows
    labels = pq.read_table(lb_path, columns=["customer_ID", "target"])
    lab_ids, lab_tgt = labels["customer_ID"].combine_chunks(), labels["target"].to_numpy()

    # Un passage sur customer_ID : relevés par client
    nb: dict[str, int] = {}
    for b in lire_par_lots(st, ["customer_ID"]):
        for v in pc.value_counts(b.column(0)).to_pylist():
            nb[v["values"]] = nb.get(v["values"], 0) + v["counts"]
    if sum(nb.values()) != n_rows or len(nb) != len(labels):
        raise SystemExit("Comptage incohérent avec les métadonnées des exports Silver")

    # 06 — relevés par client
    hist = Counter(nb.values())
    k = sorted(hist)
    ref = prof["clients"]["releves_par_client"]["effectifs"]
    ecart = "identique" if all(hist[i] == ref.get(str(i)) for i in k) else "DIFFÉRENT"
    barres(F, "06_releves_par_client.png", "Nombre de relevés par client", [str(i) for i in k], [hist[i] for i in k],
           "Nombre de clients", "Nombre de relevés mensuels du client",
           [f"{fr_int(hist[i])}\n{fr_pct(100 * hist[i] / len(nb))}" for i in k], SILVER[:1],
           f"{fr_int(len(nb))} clients, {fr_int(n_rows)} relevés ; {ecart} au profil d'inspection")

    # 08 — manquants par famille, à partir des null_count des métadonnées Parquet (aucune donnée lue)
    md = st.metadata
    nulls = Counter()
    for i in range(md.num_row_groups):
        rg = md.row_group(i)
        for j in range(rg.num_columns):
            c = rg.column(j)
            if c.statistics is None or not c.statistics.has_null_count:
                raise SystemExit(f"Statistique null_count absente pour {c.path_in_schema}")
            nulls[c.path_in_schema] += c.statistics.null_count
    fam_cols = {f: [c for c in st.schema_arrow.names if c.startswith(f + "_") and c != "S_2"] for f in FAMILLES}
    taux = {f: 100 * sum(nulls[c] for c in cs) / (n_rows * len(cs)) for f, cs in fam_cols.items()}
    barres(F, "08_manquants_par_famille.png", "Taux de valeurs manquantes par famille de variables",
           [f"{f}_ {FAMILLES[f]}\n({len(fam_cols[f])} colonnes)" for f in FAMILLES], [taux[f] for f in FAMILLES],
           "Cellules manquantes (% des cellules de la famille)", "Famille (préfixe de la variable)",
           [fr_pct(taux[f]) for f in FAMILLES], SILVER[:1],
           "Total des NULL de la famille / (relevés × colonnes de la famille) ; S_2 (date) exclue",
           ylim=(0, 100), yfmt=FMT_PCT)

    # 10 — 6 variables numériques parmi les moins manquantes, défaut contre non-défaut
    num = [f.name for f in st.schema_arrow if pa.types.is_floating(f.type)]
    choix = sorted(num, key=lambda c: (nulls[c], st.schema_arrow.names.index(c)))[:6]
    nbins = 40
    bornes = {c: (prof["colonnes"][c]["statistiques"]["q01"], prof["colonnes"][c]["statistiques"]["q99"]) for c in choix}
    h = {c: np.zeros((2, nbins), dtype=np.int64) for c in choix}
    for b in lire_par_lots(st, ["customer_ID"] + choix):
        y = lab_tgt[pc.index_in(b.column(0), value_set=lab_ids).to_numpy(zero_copy_only=False)]
        for c in choix:
            v = b.column(c).to_numpy(zero_copy_only=False).astype(np.float64)
            for t in (0, 1):
                h[c][t] += np.histogram(v[(y == t) & ~np.isnan(v)], bins=nbins, range=bornes[c])[0]
    fig, axes = plt.subplots(2, 3, figsize=FIGSIZE)
    for ax, c in zip(axes.flat, choix):
        lo, hi = bornes[c]
        x = lo + (np.arange(nbins) + 0.5) * (hi - lo) / nbins
        for t, coul, lab in ((0, BLEU, "target = 0"), (1, ORANGE, "target = 1 (défaut)")):
            ax.step(x, 100 * h[c][t] / h[c][t].sum(), where="mid", color=coul, lw=1.8, label=lab)
        ax.set_title(f"{c} ({fr_pct(100 * nulls[c] / n_rows, 2)} manquants)", fontsize=9.5)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: fr_num(v, 0) + " %"))
        ax.tick_params(labelsize=8)
        ax.set_xlabel("Valeur (entre q01 et q99, sans unité)", fontsize=8)
    axes.flat[0].set_ylabel("% des relevés de la classe", fontsize=8.5)
    axes.flat[3].set_ylabel("% des relevés de la classe", fontsize=8.5)
    axes.flat[0].legend(fontsize=8, loc="upper right")
    F.save(fig, "10_variables_selon_cible.png", "Distribution de 6 variables selon la cible", EXPORT,
           SILVER + [PROF + " (bornes q01-q99)"])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-root", type=Path, default=Path("~/code/pfa-ci/data/amex"))
    ap.add_argument("--out-dir", type=Path, default=HERE / "reports" / "figures")
    args = ap.parse_args()
    F = Figures(args.out_dir, SOURCE, HERE)
    prof = figures_rapports(F)
    figures_silver(F, args.data_root.expanduser(), prof)
    F.bilan()


if __name__ == "__main__":
    main()
