"""Exécution bornée d'une requête validée : lecture seule, durée, lignes et taille plafonnées.

La requête du LLM est englobée par le backend : ``WITH <objets exposés> SELECT * FROM (<requête>)
LIMIT COPILOT_MAX_ROWS+1``. La ligne supplémentaire signale une troncature ; aucun total n'est
calculé. Une valeur absente reste ``null``.
"""

import json
import math
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import duckdb
import psycopg
from psycopg.rows import dict_row, tuple_row

from app.agents.copilot.exposure import Exposure, introspect, published_values
from app.agents.copilot.sqlcheck import CheckedSql
from app.core.config import Settings
from app.gold import Database
from app.gold import connect as connect_gold
from app.gold import publications


#: Réglages PostgreSQL de la seule transaction du Copilot. Les vues filtrées sont estimées à une ligne : le planificateur
#: choisirait une boucle imbriquée, sans fin sur un million de scores. Le parallélisme dépasse la mémoire partagée de Docker.
PLANNER = {"enable_nestloop": "off", "max_parallel_workers_per_gather": "0", "work_mem": "64MB", "jit": "off"}
#: Comptage d'opérations ou de relevés écrit par le code : la table entière est lue. Deux processus de plus la lisent deux fois
#: plus vite ; chacun garde sa propre liste de clients, donc sans mémoire partagée.
COUNT_PLANNER = {**PLANNER, "max_parallel_workers_per_gather": "2", "enable_parallel_hash": "off"}


class QueryFailed(Exception):
    """Échec d'exécution : ``code`` stable (``query_timeout``, ``sql_error``, ``gold_unavailable``)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]]
    truncation: dict[str, Any] | None
    raw_types: dict[str, str]


def via_views(settings: Settings) -> bool:
    return bool(settings.copilot_database_url)


@contextmanager
def connect_copilot(settings: Settings):
    """Compte ``copilot_reader`` (vues ``copilot.*``) si configuré, sinon la connexion Gold en lecture seule."""
    if not settings.copilot_database_url:
        with connect_gold(settings) as db:
            if not db.postgres:
                _lock_duckdb(db)
            yield db
        return
    with psycopg.connect(settings.copilot_database_url, row_factory=dict_row, connect_timeout=5) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        yield Database(connection, True)


def _lock_duckdb(db: Database) -> None:
    """Défense en profondeur : aucun fichier ni URL lisible depuis le SQL, réglage verrouillé. Les connexions à un
    même fichier partagent une instance DuckDB : si une autre l'a déjà verrouillée sans accès externe, rien à faire ;
    verrouillée avec accès externe, la connexion est refusée."""
    locked, external = db.connection.execute(
        "SELECT current_setting('lock_configuration'), current_setting('enable_external_access')").fetchone()
    if locked:
        if external:
            raise QueryFailed("gold_unavailable")
        return
    db.connection.execute("SET enable_external_access = false")
    db.connection.execute("SET lock_configuration = true")


def load_exposure(settings: Settings, source: str) -> Exposure | None:
    """Publication et colonnes exposées de la source ; ``None`` si aucun lot n'est publié."""
    try:
        with connect_copilot(settings) as db:
            if via_views(settings):
                info = db.one("SELECT source, batch_id, published_at, data_origin FROM copilot.published_batches WHERE source=?",
                              (source,))
            else:
                info = publications(db, [source]).get(source)
            if info is None:
                return None
            exposure = introspect(db, source, info, via_views=via_views(settings))
            published_values(db, exposure)
            return exposure
    except (duckdb.Error, psycopg.Error, OSError) as exc:
        raise QueryFailed("gold_unavailable") from exc


def build_query(checked: CheckedSql, exposure: Exposure, period, *, postgres: bool, max_rows: int) -> tuple[str, list]:
    """Requête finale : CTE des seuls objets cités (paramétrées), requête du LLM englobée, ``LIMIT`` N+1."""
    bodies, params = [], []
    for name in checked.objects:
        body, values = exposure.cte(name, period)
        bodies.append(f"{name} AS ({body.replace('?', '%s') if postgres else body})")
        params.extend(values)
    inner = checked.render("postgres" if postgres else "duckdb")
    if postgres:
        inner = inner.replace("%", "%%")
    return f"WITH {', '.join(bodies)} SELECT * FROM ({inner}) AS copilot_result LIMIT {int(max_rows) + 1}", params


def plain_value(value: Any) -> Any:
    """Cellule sérialisable : dates ISO, décimaux en nombre ; une valeur absente reste ``None`` (jamais 0)."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Decimal):
        return float(value) if value.is_finite() else None
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    return str(value)


def _raw_type(values: list[Any]) -> str:
    present = [value for value in values if value is not None]
    if not present:
        return "unknown"
    if all(isinstance(value, (datetime, date)) for value in present):
        return "date"
    if all(isinstance(value, (int, float, Decimal)) and not isinstance(value, bool) for value in present):
        return "number"
    if all(isinstance(value, str) for value in present):
        return "text"
    return "other"


def _fetch(db: Database, query: str, params: list, settings: Settings, planner: dict[str, str] = PLANNER) -> tuple[list[str], list[tuple]]:
    seconds = settings.copilot_statement_timeout_seconds
    if db.postgres:
        db.connection.execute(f"SET LOCAL statement_timeout = {int(seconds) * 1000}")
        for name, value in planner.items():
            db.connection.execute(f"SET LOCAL {name} = '{value}'")
        cursor = db.connection.cursor(row_factory=tuple_row)
        cursor.execute(query, params)
        return [column.name for column in cursor.description], cursor.fetchall()
    timer = threading.Timer(seconds, db.connection.interrupt)
    timer.start()
    try:
        cursor = db.connection.execute(query, params)
        return [column[0] for column in cursor.description], cursor.fetchall()
    finally:
        timer.cancel()


def run_query(settings: Settings, checked: CheckedSql, exposure: Exposure, period, planner: dict[str, str] = PLANNER) -> QueryResult:
    """Exécute la requête validée dans une transaction en lecture seule ; lève ``QueryFailed``."""
    connected = False
    try:
        with connect_copilot(settings) as db:
            connected = True
            query, params = build_query(checked, exposure, period, postgres=db.postgres, max_rows=settings.copilot_max_rows)
            columns, raw_rows = _fetch(db, query, params, settings, planner)
    except (duckdb.InterruptException, psycopg.errors.QueryCanceled) as exc:
        raise QueryFailed("query_timeout") from exc
    except (duckdb.Error, psycopg.Error, OSError) as exc:
        raise QueryFailed("sql_error" if connected else "gold_unavailable") from exc
    return cap(columns, raw_rows, settings)


def unique_columns(columns: list[str]) -> list[str]:
    """Noms de colonnes uniques (PostgreSQL garde les doublons, DuckDB les renomme) : ``x``, ``x_2``, ``x_3``…"""
    seen: set[str] = set()
    result = []
    for column in columns:
        name, index = column, 1
        while name in seen:
            index += 1
            name = f"{column}_{index}"
        seen.add(name)
        result.append(name)
    return result


def cap(columns: list[str], raw_rows: list[tuple], settings: Settings) -> QueryResult:
    """Garde au plus N lignes et au plus ``COPILOT_MAX_RESULT_BYTES`` ; toute coupe est déclarée."""
    limit = settings.copilot_max_rows
    truncation = None
    columns = unique_columns(columns)
    if len(raw_rows) > limit:
        truncation = {"reason": "rows", "shown": limit, "at_least": limit + 1}
        raw_rows = raw_rows[:limit]
    raw_types = {column: _raw_type([row[index] for row in raw_rows]) for index, column in enumerate(columns)}
    rows = [[plain_value(value) for value in row] for row in raw_rows]
    size = len(json.dumps({"columns": columns, "rows": rows}, ensure_ascii=False).encode("utf-8"))
    if size > settings.copilot_max_result_bytes:
        kept, total = [], len(json.dumps({"columns": columns, "rows": []}, ensure_ascii=False).encode("utf-8"))
        for row in rows:
            total += len(json.dumps(row, ensure_ascii=False).encode("utf-8")) + 1
            if total > settings.copilot_max_result_bytes:
                break
            kept.append(row)
        at_least = truncation["at_least"] if truncation else len(rows)
        truncation = {"reason": "bytes", "shown": len(kept), "at_least": max(at_least, len(kept) + 1)}
        rows = kept
    return QueryResult(columns=columns, rows=rows, truncation=truncation, raw_types=raw_types)
