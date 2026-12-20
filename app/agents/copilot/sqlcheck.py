"""Contrôle du SQL écrit par le LLM avant toute exécution (COP-01, COP-02).

Le SQL est du PostgreSQL analysé par sqlglot. Il est accepté seulement s'il s'agit d'une instruction
unique de lecture dont chaque nœud appartient à une liste blanche de constructions, de fonctions et de
types, qui ne cite que les objets exposés de la source traitée (ou ses propres CTE), sans préfixe de
schéma, et dont chaque colonne est autorisée. Les motifs de refus sont internes : l'utilisateur ne
reçoit qu'un message générique, sans nom d'objet.
"""

import logging
import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.agents.copilot.exposure import Exposure, all_object_names

logging.getLogger("sqlglot").setLevel(logging.ERROR)

MAX_SQL_CHARS = 4000
MAX_TABLE_REFERENCES = 6

STRUCTURE = (
    exp.Select, exp.Union, exp.Intersect, exp.Except, exp.Subquery, exp.With, exp.CTE, exp.From, exp.Join, exp.Where,
    exp.Group, exp.Having, exp.Order, exp.Ordered, exp.Limit, exp.Offset, exp.Distinct, exp.Alias, exp.TableAlias,
    exp.Table, exp.Column, exp.Identifier, exp.Star, exp.Literal, exp.Null, exp.Boolean, exp.Paren, exp.Tuple,
    exp.Window, exp.WindowSpec, exp.Filter, exp.WithinGroup, exp.Interval, exp.DataType, exp.Var,
    exp.And, exp.Or, exp.Not, exp.Neg, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Is, exp.In, exp.Between,
    exp.Like, exp.ILike, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.DPipe,
)
FUNCTIONS = (
    exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max, exp.Stddev, exp.StddevPop, exp.StddevSamp, exp.Variance,
    exp.VariancePop, exp.Median, exp.PercentileCont, exp.PercentileDisc, exp.CountIf, exp.GroupConcat,
    exp.DateTrunc, exp.TimestampTrunc, exp.Extract, exp.Cast, exp.TryCast, exp.Coalesce, exp.Round, exp.Case,
    exp.If, exp.Nullif, exp.Greatest, exp.Least, exp.Abs, exp.Floor, exp.Ceil, exp.Lower, exp.Upper, exp.Length,
    exp.Trim, exp.Substring, exp.Concat, exp.TimeToStr, exp.CurrentDate,
    exp.RowNumber, exp.Rank, exp.DenseRank, exp.Lag, exp.Lead, exp.FirstValue, exp.LastValue, exp.Ntile,
    exp.PercentRank, exp.CumeDist,
)
ALLOWED_NODES = STRUCTURE + FUNCTIONS
CAST_TYPES = {
    exp.DataType.Type.INT, exp.DataType.Type.BIGINT, exp.DataType.Type.SMALLINT, exp.DataType.Type.DECIMAL,
    exp.DataType.Type.DOUBLE, exp.DataType.Type.FLOAT, exp.DataType.Type.TEXT, exp.DataType.Type.VARCHAR,
    exp.DataType.Type.CHAR, exp.DataType.Type.DATE, exp.DataType.Type.TIMESTAMP, exp.DataType.Type.TIMESTAMPTZ,
    exp.DataType.Type.BOOLEAN, exp.DataType.Type.INTERVAL,
}
ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)


IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]{0,62}")


class SqlRejected(Exception):
    """Requête refusée avant exécution ; ``reason`` est interne (journaux, retour au LLM), jamais affiché."""

    def __init__(self, reason: str, detail: str | None = None):
        super().__init__(reason)
        self.reason = reason
        # Identifiant fautif (colonne, fonction), renvoyé au LLM seulement s'il a la forme d'un identifiant simple.
        self.detail = detail if detail and IDENTIFIER.fullmatch(detail) else None


@dataclass
class CheckedSql:
    """Requête acceptée : arbre analysé, objets exposés cités, filtres déclarés."""

    tree: exp.Expression
    objects: list[str]
    filters: list[str] = field(default_factory=list)

    def render(self, dialect: str) -> str:
        return self.tree.sql(dialect=dialect)


def _name(node: exp.Expression) -> str:
    return (node.name or "").lower()


def _check_nodes(tree: exp.Expression) -> None:
    for node in tree.walk():
        if not isinstance(node, ALLOWED_NODES):
            if isinstance(node, exp.Func):
                raise SqlRejected("function_not_allowed", node.sql_name().lower())
            raise SqlRejected("construct_not_allowed")
        if isinstance(node, exp.DataType) and node.this not in CAST_TYPES:
            raise SqlRejected("type_not_allowed")
        if isinstance(node, exp.Coalesce) and any(
                isinstance(argument, exp.Literal) and not argument.is_string and float(argument.this) == 0
                for argument in node.expressions):
            # Une valeur absente n'est jamais remplacée par zéro.
            raise SqlRejected("missing_as_zero")


def _defined_names(tree: exp.Expression) -> tuple[set[str], set[str]]:
    """CTE définies par la requête et alias (colonnes, tables, sous-requêtes) déclarés n'importe où."""
    ctes = {_name(cte.args["alias"]) for cte in tree.find_all(exp.CTE)}
    aliases = {(alias.alias or "").lower() for alias in tree.find_all(exp.Alias)}
    for table_alias in tree.find_all(exp.TableAlias):
        aliases.add(_name(table_alias))
        aliases.update(_name(column) for column in table_alias.columns)
    return ctes, aliases - {""}


def check_sql(sql: str, exposure: Exposure) -> CheckedSql:
    """Valide ``sql`` pour la source de ``exposure`` ; lève ``SqlRejected`` sinon."""
    if not isinstance(sql, str) or not sql.strip() or len(sql) > MAX_SQL_CHARS:
        raise SqlRejected("empty_or_too_long")
    try:
        statements = [statement for statement in sqlglot.parse(sql, read="postgres") if statement is not None]
    except (SqlglotError, ValueError, TypeError, RecursionError):
        raise SqlRejected("parse_error") from None
    if len(statements) != 1:
        raise SqlRejected("statement_count")
    tree = statements[0]
    if not isinstance(tree, ROOTS):
        raise SqlRejected("not_a_select")
    _check_nodes(tree)

    ctes, aliases = _defined_names(tree)
    exposed = exposure.names()
    known_everywhere = all_object_names()
    if ctes & known_everywhere:
        raise SqlRejected("cte_shadows_object")
    objects: list[str] = []
    tables = list(tree.find_all(exp.Table))
    if len(tables) > MAX_TABLE_REFERENCES:
        raise SqlRejected("too_many_tables")
    for table in tables:
        if table.args.get("db") or table.args.get("catalog") or not isinstance(table.this, exp.Identifier):
            raise SqlRejected("schema_or_table_function")
        name = _name(table)
        if name in ctes:
            continue
        if name not in exposed:
            raise SqlRejected("cross_source" if name in known_everywhere else "unknown_object")
        if name not in objects:
            objects.append(name)
    if not objects:
        raise SqlRejected("no_exposed_object")

    columns = set().union(*(exposure.column_names(name) for name in objects))
    # Qualificatif (nom ou alias de table) → objet exposé ; un alias de CTE ou de sous-requête reste libre.
    owners: dict[str, str | None] = {}
    for table in tables:
        name = _name(table)
        target = name if name in exposed and name not in ctes else None
        owners[name] = target
        if table.args.get("alias"):
            owners[_name(table.args["alias"])] = target
    for column in tree.find_all(exp.Column):
        if column.args.get("db") or column.args.get("catalog"):
            raise SqlRejected("schema_or_table_function")
        qualifier = (column.table or "").lower()
        if qualifier and qualifier not in owners and qualifier not in aliases:
            raise SqlRejected("unknown_object")
        if isinstance(column.this, exp.Star):
            continue
        name = _name(column)
        owner = owners.get(qualifier) if qualifier else None
        known = exposure.column_names(owner) if owner else columns
        if name not in known and (owner or name not in aliases):
            raise SqlRejected("unknown_column", name)

    filters = [condition.this.sql(dialect="postgres") for condition in tree.find_all(exp.Where, exp.Having)]
    return CheckedSql(tree=tree, objects=objects, filters=filters)
