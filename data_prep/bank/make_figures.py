#!/usr/bin/env python3
"""T04 — Figures de visualisation du prétraitement des transactions bancaires TTRS.

Lit uniquement les rapports versionnés de la tâche (data_prep/bank/quality_report.md et
docs/contracts/bank-ttrs.md ; quality.json s'il est versionné) et écrit les PNG dans data_prep/bank/figures/.
Aucun chiffre n'est recalculé à partir des données : chaque valeur affichée vient d'un rapport. Une figure
dont la statistique manque dans les rapports n'est pas produite.

Usage (depuis la racine du dépôt) :
    python data_prep/bank/make_figures.py [--out-dir data_prep/bank/figures]
"""
from __future__ import annotations

import argparse
import re
from collections import Counter
from pathlib import Path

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
CONTRAT = HERE.parent.parent / "docs" / "contracts" / "bank-ttrs.md"
SOURCE = "Banque TTRS (Hugging Face, révision 654843a)"
EXPORT = "bank_transactions.parquet, bank_customers.parquet"
QR, CT = "data_prep/bank/quality_report.md", "docs/contracts/bank-ttrs.md"


def entier(s: str) -> int:
    return int(re.sub(r"[\s  ]", "", s))


def ligne_resultat(qr: str, libelle: str) -> str:
    m = re.search(r"^\|\s*" + re.escape(libelle) + r"\s*\|\s*(.+?)\s*\|\s*$", qr, flags=re.M)
    if m is None:
        raise SystemExit(f"Statistique introuvable dans quality_report.md : {libelle}")
    return m.group(1)


def types_contrat(texte: str) -> dict[str, dict[str, int]]:
    """Types déclarés par champ dans chaque section « ## <fichier>.parquet » du contrat."""
    out = {}
    for bloc in re.split(r"^## ", texte, flags=re.M)[1:]:
        titre = bloc.splitlines()[0].strip()
        if not titre.endswith(".parquet"):
            continue
        types = [c.split("|")[2].strip().replace(" nullable", "")
                 for c in bloc.splitlines() if c.startswith("| `")]
        out[titre] = dict(Counter(types))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out-dir", type=Path, default=HERE / "figures")
    args = ap.parse_args()
    qr = (HERE / "quality_report.md").read_text(encoding="utf-8")
    F = Figures(args.out_dir, SOURCE, HERE)
    if (HERE / "quality.json").exists():
        raise SystemExit("quality.json est versionné : l'ajouter comme source des figures 01 et 05")

    # 01 — aucun taux de manquants par colonne publié
    F.skip("01_valeurs_manquantes.png", "aucun nombre de valeurs manquantes par colonne ; quality.json non versionné")

    # 02 — lignes et clients ; seul motif de rejet publié : lignes invalides (type et domaine)
    src, exp = (entier(x) for x in ligne_resultat(qr, "Lignes source / lignes exportées").split("/"))
    cli, tab = (entier(x) for x in ligne_resultat(qr, "Clients distincts / lignes dans la table clients").split("/"))
    inval = entier(ligne_resultat(qr, "Lignes invalides d'après les contrôles de type et de domaine"))
    fig_avant_apres(F, [("Opérations\n(source → export)", src, exp),
                        ("Clients\n(distincts → table clients)", cli, tab)],
                    [("Lignes invalides\n(type et domaine)", inval)] if inval else None, EXPORT, [QR],
                    f"Aucune ligne rejetée :\n{fr_int(inval)} ligne invalide (type et domaine)\n(source : quality_report.md)")

    # 03 — types déclarés dans le contrat
    fig_types(F, types_contrat(CONTRAT.read_text(encoding="utf-8")), EXPORT, [CT])

    # 04 — pas de cible
    F.skip("04_cible.png", "sans objet : pas de cible, segmentation descriptive")

    # 05 — période seulement (les effectifs mensuels sont dans quality.json, non versionné)
    d0, d1 = (x.strip() for x in ligne_resultat(qr, "Première et dernière date").split("/"))
    n_dates = entier(ligne_resultat(qr, "Dates distinctes"))
    fig_periode(F, d0, d1, [f"{fr_int(n_dates)} dates distinctes", f"{fr_int(exp)} opérations exportées"],
                EXPORT, [QR])
    F.bilan()


if __name__ == "__main__":
    main()
