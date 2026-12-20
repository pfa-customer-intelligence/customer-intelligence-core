"""Bloc de contexte et graphique, produits par le code à partir de la publication et des lignes renvoyées.

Le LLM n'écrit jamais population, période, filtres, fraîcheur ni troncature (COP-03) ; le graphique
est calculé sur les seules lignes renvoyées, sans appel au LLM.
"""

import re
from typing import Any

from app.agents.copilot.exposure import SOURCE_LABELS, SOURCE_NOTES, Exposure, customer_table, date_column
from app.core.config import Settings
from app.gold import publication_status

MONTH_OR_DAY = re.compile(r"^\d{4}-\d{2}(-\d{2}([T ][0-9:.+\-]*)?)?$")
SIMULATED_LABEL = "données simulées"


def _published(info: dict[str, Any]) -> str | None:
    value = info.get("published_at")
    return value.isoformat() if hasattr(value, "isoformat") else value


def context_block(exposure: Exposure, objects: list[str], filters: list[str], period, row_count: int,
                  truncation: dict[str, Any] | None, settings: Settings) -> dict[str, Any]:
    """Source, lot, origine, fraîcheur, population, période, filtres et nombre de lignes du résultat."""
    info = exposure.info
    status = publication_status(dict(info), settings)["status"]
    dated = [name for name in objects if date_column(name) and date_column(name) in exposure.column_names(name)]
    snapshot = [name for name in objects if name not in dated]
    period_block: dict[str, Any] = {}
    if dated:
        period_block["dated_objects"] = dated
        period_block["start"], period_block["end"] = (period[0].isoformat(), period[1].isoformat()) if period else (None, None)
        period_block["label"] = (f"du {period[0].isoformat()} au {period[1].isoformat()}" if period
                                 else "toute la période couverte par le lot publié")
    if snapshot:
        period_block["snapshot_objects"] = snapshot
        period_block["basis"] = "publication"
        period_block["snapshot_label"] = f"instantané à la publication du {(_published(info) or '')[:10]}"
    if truncation:
        rows_label = (f"tronqué : au moins {truncation['at_least']} lignes, total non calculé ; "
                      f"{truncation['shown']} lignes affichées")
    else:
        rows_label = f"{row_count} ligne{'s' if row_count > 1 else ''}"
    origin = info.get("data_origin")
    return {
        "source": exposure.source,
        "source_label": SOURCE_LABELS[exposure.source],
        "batch_id": info.get("batch_id"),
        "published_at": _published(info),
        "data_origin": origin,
        "simulated": origin != "observed",
        "origin_label": SIMULATED_LABEL if origin != "observed" else "données observées",
        "freshness": status,
        "freshness_days": settings.freshness_days,
        "population": f"clients du registre {customer_table(exposure.source)} du lot publié {info.get('batch_id')}",
        "objects": objects,
        "period": period_block,
        "filters": filters,
        "row_count": row_count,
        "truncated": truncation is not None,
        "truncation": truncation,
        "rows_label": rows_label,
        "note": SOURCE_NOTES.get(exposure.source),
    }


def _kind(values: list[Any], raw_type: str) -> str | None:
    present = [value for value in values if value is not None]
    if not present:
        return None
    if raw_type == "date" or (all(isinstance(value, str) for value in present) and all(MONTH_OR_DAY.match(value) for value in present)):
        return "date"
    if raw_type == "number":
        return "number"
    if all(isinstance(value, str) for value in present):
        return "text"
    return None


def chart(columns: list[str], rows: list[list[Any]], raw_types: dict[str, str], truncated: bool) -> dict[str, Any] | None:
    """Courbe (date ou mois + nombre), barres (texte + nombre), sinon aucun graphique."""
    if not rows:
        return None
    kinds = {column: _kind([row[index] for row in rows], raw_types.get(column, "other")) for index, column in enumerate(columns)}
    dates = [column for column in columns if kinds[column] == "date"]
    texts = [column for column in columns if kinds[column] == "text"]
    numbers = [column for column in columns if kinds[column] == "number"]
    if not numbers or not (dates or texts):
        return None
    chart_type, x = ("line", dates[0]) if dates else ("bar", texts[0])
    y = numbers[0]
    x_index, y_index = columns.index(x), columns.index(y)
    points = [{"x": row[x_index], "y": row[y_index]} for row in rows if row[x_index] is not None and row[y_index] is not None]
    if chart_type == "line":
        points.sort(key=lambda point: str(point["x"]))
    if not points:
        return None
    return {"type": chart_type, "x": x, "y": y, "points": points, "missing": len(rows) - len(points), "truncated": truncated}
