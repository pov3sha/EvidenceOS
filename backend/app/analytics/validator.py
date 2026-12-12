"""Layer 1 NL-to-SQL Security: Deny-by-Default PostgreSQL AST Allowlist using SQLGlot.

Rejects anything that fails to parse, has >1 statement, uses opaque commands, DML, DDL,
data-modifying CTEs, SELECT INTO / CTAS, row locking, dangerous functions, system catalogs,
SELECT *, cross/Cartesian joins, recursive CTEs, Unicode/comment obfuscation, or unbounded
result sets. Always returns SQL regenerated purely from the validated AST.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

MAX_SQL_LENGTH = 4000
MAX_JOINS = 4
MAX_SUBQUERY_DEPTH = 3

FORBIDDEN_SCHEMAS = frozenset(
    {"pg_catalog", "information_schema", "pg_toast", "pg_temp", "public"}
)

ALLOWED_FUNCTIONS = frozenset(
    {
        "count",
        "sum",
        "avg",
        "min",
        "max",
        "round",
        "abs",
        "ceil",
        "ceiling",
        "floor",
        "coalesce",
        "nullif",
        "lower",
        "upper",
        "trim",
        "btrim",
        "ltrim",
        "rtrim",
        "length",
        "char_length",
        "substring",
        "substr",
        "left",
        "right",
        "concat",
        "date_trunc",
        "extract",
        "date_part",
        "to_char",
        "greatest",
        "least",
    }
)

# Explicit deny-by-default AST node allowlist
ALLOWED_NODE_TYPES: tuple[type[exp.Expression], ...] = (
    exp.Select,
    exp.Union,
    exp.Intersect,
    exp.Except,
    exp.With,
    exp.CTE,
    exp.Table,
    exp.TableAlias,
    exp.From,
    exp.Join,
    exp.Where,
    exp.Group,
    exp.Having,
    exp.Order,
    exp.Ordered,
    exp.Limit,
    exp.Offset,
    exp.Distinct,
    exp.Subquery,
    exp.Alias,
    exp.Column,
    exp.Identifier,
    exp.Literal,
    exp.Boolean,
    exp.Null,
    exp.Paren,
    exp.Cast,
    exp.TryCast,
    exp.DataType,
    exp.DataTypeParam,
    exp.Interval,
    exp.Case,
    exp.If,
    # Boolean & comparison operators
    exp.And,
    exp.Or,
    exp.Not,
    exp.EQ,
    exp.NEQ,
    exp.GT,
    exp.GTE,
    exp.LT,
    exp.LTE,
    exp.In,
    exp.Between,
    exp.Like,
    exp.ILike,
    exp.Is,
    exp.Exists,
    # Arithmetic
    exp.Add,
    exp.Sub,
    exp.Mul,
    exp.Div,
    exp.Mod,
    exp.Neg,
    exp.DPipe,
    # Safe aggregate & scalar expressions
    exp.Count,
    exp.Sum,
    exp.Avg,
    exp.Min,
    exp.Max,
    exp.Round,
    exp.Abs,
    exp.Ceil,
    exp.Floor,
    exp.Coalesce,
    exp.Nullif,
    exp.Lower,
    exp.Upper,
    exp.Trim,
    exp.Length,
    exp.Substring,
    exp.Concat,
    exp.DateTrunc,
    exp.Extract,
    exp.Greatest,
    exp.Least,
    exp.Anonymous,  # Checked strictly against ALLOWED_FUNCTIONS below!
    exp.Var,
    exp.Tuple,
    exp.Window,
    exp.WindowSpec,
    exp.RowNumber,
    exp.Rank,
    exp.DenseRank,
)

# Invisible Unicode / bidi control chars used to obfuscate tokens
_OBFUSCATION_CATEGORIES = {"Cf", "Cc"}


@dataclass(slots=True)
class SqlValidationResult:
    allowed: bool
    validated_sql: str | None
    rule_triggered: str | None = None
    reason: str | None = None


def _contains_obfuscation(sql: str) -> bool:
    for ch in sql:
        if ch in ("\n", "\r", "\t"):
            continue
        cat = unicodedata.category(ch)
        if cat in _OBFUSCATION_CATEGORIES or ch == "\x00":
            return True
    return False


def _max_subquery_depth(node: exp.Expression, depth: int = 0) -> int:
    best = depth
    for child in node.iter_expressions():
        inc = 1 if isinstance(child, (exp.Subquery, exp.CTE)) else 0
        best = max(best, _max_subquery_depth(child, depth + inc))
    return best


def validate_and_regenerate_sql(
    raw_sql: str,
    *,
    allowed_views: dict[str, set[str]],  # view_name (lowercase) -> set of allowed column names (lowercase)
    max_rows: int = 500,
) -> SqlValidationResult:
    """Validate SQL strictly with SQLGlot (PostgreSQL dialect) and return regenerated SQL."""
    if not raw_sql or not raw_sql.strip():
        return SqlValidationResult(False, None, "empty_sql", "SQL query cannot be empty.")

    if len(raw_sql) > MAX_SQL_LENGTH:
        return SqlValidationResult(False, None, "sql_length_exceeded", f"SQL exceeds maximum length of {MAX_SQL_LENGTH} characters.")

    if _contains_obfuscation(raw_sql):
        return SqlValidationResult(False, None, "unicode_obfuscation", "SQL contains forbidden control or invisible Unicode characters.")

    # Reject SQL comments explicitly (neutralizes comment-based obfuscation & hints)
    if "--" in raw_sql or "/*" in raw_sql or "*/" in raw_sql:
        return SqlValidationResult(False, None, "comment_obfuscation", "SQL comments are forbidden in analytical queries.")

    # Strip single trailing semicolon only; reject embedded semicolons early as stacked-statement guard
    stripped = raw_sql.strip()
    if stripped.endswith(";"):
        stripped = stripped[:-1].strip()
    if ";" in stripped:
        return SqlValidationResult(False, None, "stacked_statements", "Multiple or stacked SQL statements are forbidden.")

    try:
        parsed_list = sqlglot.parse(stripped, read="postgres")
    except Exception as exc:
        return SqlValidationResult(False, None, "parse_error", f"Failed to parse PostgreSQL query: {exc}")

    parsed_non_empty = [s for s in parsed_list if s is not None]
    if len(parsed_non_empty) != 1:
        return SqlValidationResult(False, None, "stacked_statements", f"Expected exactly 1 statement, got {len(parsed_non_empty)}.")

    stmt = parsed_non_empty[0]

    # Reject opaque commands (COPY, DO, CALL, SET, RESET, LISTEN, EXECUTE, etc.)
    if isinstance(stmt, exp.Command) or any(True for _ in stmt.find_all(exp.Command)):
        return SqlValidationResult(False, None, "opaque_or_session_command", "Session/utility/opaque SQL commands (SET, RESET, COPY, DO, CALL) are forbidden.")

    # Top-level must strictly be SELECT or SetOperation (UNION/INTERSECT/EXCEPT)
    if not isinstance(stmt, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        return SqlValidationResult(
            False,
            None,
            "non_select_statement",
            f"Only SELECT / set operations are permitted; got {type(stmt).__name__}.",
        )

    # Check every node in AST against strict rules & allowlist
    # 1. Explicit high-signal rule checks for clear audit diagnostics
    for dml_type in (exp.Insert, exp.Update, exp.Delete, exp.Merge):
        if list(stmt.find_all(dml_type)):
            if list(stmt.find_all(exp.CTE)):
                return SqlValidationResult(False, None, "data_modifying_cte", "Data-modifying CTEs are forbidden.")
            return SqlValidationResult(False, None, "dml_forbidden", f"DML ({dml_type.__name__}) is forbidden.")

    for ddl_type in (exp.Create, exp.Drop, exp.Alter, exp.Grant, exp.Revoke, exp.TruncateTable):
        if list(stmt.find_all(ddl_type)):
            return SqlValidationResult(False, None, "ddl_forbidden", f"DDL ({ddl_type.__name__}) is forbidden.")

    if list(stmt.find_all(exp.Into)):
        return SqlValidationResult(False, None, "select_into_forbidden", "SELECT INTO is forbidden.")

    if list(stmt.find_all(exp.Lock)):
        return SqlValidationResult(False, None, "row_locking_forbidden", "Row-locking clauses (FOR UPDATE / FOR SHARE) are forbidden.")

    # Check WITH clauses for RECURSIVE
    for w in stmt.find_all(exp.With):
        if w.args.get("recursive"):
            return SqlValidationResult(False, None, "recursive_cte_forbidden", "Recursive CTEs are forbidden to prevent resource exhaustion.")

    # Check SELECT * (allow COUNT(*) ONLY!)
    for star in stmt.find_all(exp.Star):
        if not isinstance(star.parent, exp.Count):
            return SqlValidationResult(False, None, "select_star_forbidden", "SELECT * is forbidden; specify explicit column names.")

    # Check AST node types against deny-by-default allowlist
    for node in stmt.walk():
        if isinstance(node, exp.Star) and isinstance(node.parent, exp.Count):
            continue
        if not isinstance(node, ALLOWED_NODE_TYPES):
            return SqlValidationResult(
                False,
                None,
                "disallowed_ast_node",
                f"AST node type '{type(node).__name__}' is not in the allowlist.",
            )

    # Check function allowlist (catches pg_sleep, pg_read_file, lo_import, dblink, set_config, etc.)
    for fn in stmt.find_all(exp.Anonymous):
        fn_name = (fn.name or "").strip().lower()
        if fn_name not in ALLOWED_FUNCTIONS:
            return SqlValidationResult(
                False,
                None,
                "dangerous_or_disallowed_function",
                f"Function '{fn_name}' is not in the safe function allowlist.",
            )

    # Check join count and forbid Cartesian / CROSS joins
    joins = list(stmt.find_all(exp.Join))
    if len(joins) > MAX_JOINS:
        return SqlValidationResult(False, None, "too_many_joins", f"Query uses {len(joins)} joins; maximum allowed is {MAX_JOINS}.")
    for j in joins:
        kind = (j.args.get("kind") or "").upper()
        if kind == "CROSS" or (not j.args.get("on") and not j.args.get("using")):
            return SqlValidationResult(False, None, "cartesian_join_forbidden", "CROSS / Cartesian joins without explicit ON predicates are forbidden.")

    # Check comma-separated FROM tables (implicit Cartesian join!)
    for sel in stmt.find_all(exp.Select):
        from_clause = sel.args.get("from") or sel.args.get("from_")
        if from_clause is not None and len(list(from_clause.expressions)) > 0:
            return SqlValidationResult(False, None, "cartesian_join_forbidden", "Implicit comma-separated Cartesian joins are forbidden.")

    # Check subquery/CTE nesting depth
    depth = _max_subquery_depth(stmt)
    if depth > MAX_SUBQUERY_DEPTH:
        return SqlValidationResult(False, None, "max_depth_exceeded", f"Query nesting depth ({depth}) exceeds limit ({MAX_SUBQUERY_DEPTH}).")

    # Collect CTE names defined inside this query
    cte_names = {cte.alias_or_name.lower() for cte in stmt.find_all(exp.CTE) if cte.alias_or_name}

    # Resolve all referenced tables against allowlisted workspace views ONLY
    normalized_views = {k.lower(): {c.lower() for c in cols} for k, cols in allowed_views.items()}
    referenced_alias_to_view: dict[str, str] = {}
    referenced_views: set[str] = set()

    for tbl in stmt.find_all(exp.Table):
        schema_name = (tbl.db or "").strip().lower()
        catalog_name = (tbl.catalog or "").strip().lower()
        table_name = (tbl.name or "").strip().lower()

        if catalog_name:
            return SqlValidationResult(False, None, "non_allowlisted_object", f"Cross-catalog reference '{catalog_name}' is forbidden.")
        if schema_name and schema_name != "analytics":
            return SqlValidationResult(
                False,
                None,
                "system_catalog_or_schema_forbidden",
                f"Schema '{schema_name}' is forbidden; only workspace views in 'analytics' are permitted.",
            )
        if table_name in cte_names and not schema_name:
            continue
        if table_name.startswith("pg_") or table_name in FORBIDDEN_SCHEMAS:
            return SqlValidationResult(False, None, "system_catalog_or_schema_forbidden", f"System object '{table_name}' is forbidden.")
        if table_name not in normalized_views:
            return SqlValidationResult(
                False,
                None,
                "non_allowlisted_object",
                f"Table/view '{table_name}' is not an allowlisted dataset in this workspace.",
            )
        # Canonicalize schema qualifier to `analytics` on the AST node!
        tbl.set("db", exp.to_identifier("analytics"))
        referenced_views.add(table_name)
        alias = (tbl.alias or table_name).lower()
        referenced_alias_to_view[alias] = table_name

    if not referenced_views:
        return SqlValidationResult(False, None, "no_dataset_referenced", "Query must reference at least one allowlisted workspace dataset view.")

    # Collect SELECT aliases and CTE output column names so ORDER BY / HAVING / outer SELECT can reference them
    select_aliases = {a.alias.lower() for a in stmt.find_all(exp.Alias) if a.alias}
    all_allowed_cols = set().union(*(normalized_views[v] for v in referenced_views))

    for col in stmt.find_all(exp.Column):
        col_name = (col.name or "").strip().lower()
        tbl_qual = (col.table or "").strip().lower()
        if not col_name:
            return SqlValidationResult(False, None, "unresolved_column", "Empty or unresolved column identifier.")
        if tbl_qual:
            if tbl_qual in cte_names:
                continue
            target_view = referenced_alias_to_view.get(tbl_qual)
            if target_view is None:
                return SqlValidationResult(False, None, "unresolved_column", f"Unknown table qualifier '{tbl_qual}'.")
            if col_name not in normalized_views[target_view]:
                return SqlValidationResult(
                    False,
                    None,
                    "non_allowlisted_column",
                    f"Column '{tbl_qual}.{col_name}' is not in view '{target_view}'.",
                )
        else:
            if col_name not in all_allowed_cols and col_name not in select_aliases:
                return SqlValidationResult(
                    False,
                    None,
                    "non_allowlisted_column",
                    f"Column '{col_name}' is not an allowlisted column of the referenced dataset(s).",
                )

    # Enforce/clamp top-level LIMIT <= max_rows
    existing_limit = stmt.args.get("limit")
    if existing_limit is None:
        stmt = stmt.limit(max_rows)
    else:
        lim_expr = existing_limit.expression
        if isinstance(lim_expr, exp.Literal) and lim_expr.is_int:
            lim_val = int(lim_expr.this)
            if lim_val <= 0 or lim_val > max_rows:
                stmt.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
        else:
            return SqlValidationResult(False, None, "unbounded_limit", "LIMIT must be a positive integer constant.")

    # Regenerate clean PostgreSQL SQL strictly from the validated AST!
    regenerated_sql = stmt.sql(dialect="postgres")
    return SqlValidationResult(True, regenerated_sql, None, None)
