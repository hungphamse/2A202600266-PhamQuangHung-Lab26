import importlib
import re
import sqlite3
from typing import Any, Dict, List, Optional, Sequence, Tuple


class ValidationError(Exception):
    """Raised when a request cannot be safely executed."""


IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SUPPORTED_OPERATORS = {"=", "!=", "<", "<=", ">", ">=", "like", "ilike", "in"}
SUPPORTED_METRICS = {"count", "avg", "sum", "min", "max"}


class DatabaseAdapter:
    """Shared query/validation logic for SQL adapters."""

    param_placeholder = "?"
    supports_returning = False

    def __init__(self) -> None:
        self._schema_cache: Dict[str, Dict[str, Any]] = {}
        self._schema_loaded = False

    def connect(self):
        raise NotImplementedError

    def list_tables(self) -> List[str]:
        raise NotImplementedError

    def get_table_schema(self, table: str) -> Dict[str, Any]:
        raise NotImplementedError

    def _quote_identifier(self, name: str) -> str:
        return f"\"{name}\""

    def _validate_identifier(self, name: str, label: str) -> None:
        if not isinstance(name, str) or not IDENTIFIER_RE.match(name):
            raise ValidationError(f"Invalid {label} name: {name}")

    def _ensure_schema_loaded(self) -> None:
        if self._schema_loaded:
            return
        self._schema_cache = {}
        for table in self.list_tables():
            self._schema_cache[table] = self.get_table_schema(table)
        self._schema_loaded = True

    def refresh_schema(self) -> None:
        self._schema_loaded = False
        self._ensure_schema_loaded()

    def _validate_table(self, table: str) -> str:
        self._validate_identifier(table, "table")
        self._ensure_schema_loaded()
        if table not in self._schema_cache:
            raise ValidationError(f"Unknown table: {table}")
        return table

    def _table_columns(self, table: str) -> List[str]:
        self._ensure_schema_loaded()
        schema = self._schema_cache[table]
        return [column["name"] for column in schema["columns"]]

    def _primary_key(self, table: str) -> Optional[str]:
        self._ensure_schema_loaded()
        schema = self._schema_cache[table]
        for column in schema["columns"]:
            if column.get("primary_key"):
                return column["name"]
        return None

    def _validate_column(self, table: str, column: str) -> str:
        self._validate_identifier(column, "column")
        if column not in self._table_columns(table):
            raise ValidationError(f"Unknown column: {column}")
        return column

    def _normalize_columns(self, table: str, columns: Optional[Sequence[str]]) -> Optional[List[str]]:
        if columns is None:
            return None
        if not isinstance(columns, (list, tuple)) or not columns:
            raise ValidationError("Columns must be a non-empty list of column names.")
        return [self._validate_column(table, column) for column in columns]

    def _normalize_filters(self, filters: Any) -> List[Dict[str, Any]]:
        if not filters:
            return []
        if isinstance(filters, dict):
            if "column" in filters:
                return [filters]
            return [
                {"column": column, "op": "=", "value": value}
                for column, value in filters.items()
            ]
        if isinstance(filters, list):
            normalized: List[Dict[str, Any]] = []
            for item in filters:
                if not isinstance(item, dict) or "column" not in item:
                    raise ValidationError("Each filter must include a 'column'.")
                normalized.append(item)
            return normalized
        raise ValidationError("Filters must be a list or object.")

    def _placeholders(self, count: int) -> str:
        return ", ".join([self.param_placeholder] * count)

    def _ilike_clause(self, column_sql: str) -> str:
        return f"LOWER({column_sql}) LIKE LOWER({self.param_placeholder})"

    def _build_where_clause(self, table: str, filters: List[Dict[str, Any]]) -> Tuple[str, List[Any]]:
        if not filters:
            return "", []

        clauses: List[str] = []
        params: List[Any] = []
        for item in filters:
            column = self._validate_column(table, item["column"])
            op = str(item.get("op", "=")).lower()
            if op not in SUPPORTED_OPERATORS:
                raise ValidationError(f"Unsupported operator: {op}")
            value = item.get("value")

            if value is None and op in {"=", "!="}:
                keyword = "IS" if op == "=" else "IS NOT"
                clauses.append(f"{self._quote_identifier(column)} {keyword} NULL")
                continue

            if op == "ilike":
                clauses.append(self._ilike_clause(self._quote_identifier(column)))
                params.append(value)
                continue

            if op == "in":
                if not isinstance(value, (list, tuple)) or not value:
                    raise ValidationError("IN operator requires a non-empty list value.")
                placeholders = self._placeholders(len(value))
                clauses.append(f"{self._quote_identifier(column)} IN ({placeholders})")
                params.extend(value)
                continue

            sql_op = op.upper() if op != "like" else "LIKE"
            clauses.append(f"{self._quote_identifier(column)} {sql_op} {self.param_placeholder}")
            params.append(value)

        return " WHERE " + " AND ".join(clauses), params

    def _validate_limit_offset(self, limit: int, offset: int) -> Tuple[int, int]:
        if not isinstance(limit, int) or limit <= 0:
            raise ValidationError("Limit must be a positive integer.")
        if not isinstance(offset, int) or offset < 0:
            raise ValidationError("Offset must be zero or a positive integer.")
        return limit, offset

    def _rows_to_dicts(self, cursor, rows: Sequence[Sequence[Any]]) -> List[Dict[str, Any]]:
        if not rows:
            return []
        columns = [desc[0] for desc in cursor.description or []]
        return [dict(zip(columns, row)) for row in rows]

    def _fetch_all(self, sql: str, params: Sequence[Any]) -> List[Dict[str, Any]]:
        conn = self.connect()
        try:
            cursor = conn.cursor()
            cursor.execute(sql, list(params))
            rows = cursor.fetchall()
            return self._rows_to_dicts(cursor, rows)
        finally:
            conn.close()

    def search(
        self,
        table: str,
        columns: Optional[Sequence[str]] = None,
        filters: Any = None,
        limit: int = 20,
        offset: int = 0,
        order_by: Optional[str] = None,
        descending: bool = False,
    ) -> Dict[str, Any]:
        table = self._validate_table(table)
        selected_columns = self._normalize_columns(table, columns)
        normalized_filters = self._normalize_filters(filters)
        limit, offset = self._validate_limit_offset(limit, offset)

        select_sql = "*"
        if selected_columns is not None:
            select_sql = ", ".join(self._quote_identifier(column) for column in selected_columns)

        where_sql, params = self._build_where_clause(table, normalized_filters)

        order_sql = ""
        if order_by:
            order_column = self._validate_column(table, order_by)
            direction = "DESC" if descending else "ASC"
            order_sql = f" ORDER BY {self._quote_identifier(order_column)} {direction}"

        sql = (
            f"SELECT {select_sql} FROM {self._quote_identifier(table)}"
            f"{where_sql}{order_sql} LIMIT {limit} OFFSET {offset}"
        )
        rows = self._fetch_all(sql, params)
        if selected_columns is None:
            selected_columns = self._table_columns(table)
        return {
            "table": table,
            "columns": selected_columns,
            "count": len(rows),
            "limit": limit,
            "offset": offset,
            "rows": rows,
        }

    def insert(self, table: str, values: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(values, dict) or not values:
            raise ValidationError("Insert values must be a non-empty object.")
        table = self._validate_table(table)
        columns = [self._validate_column(table, column) for column in values.keys()]
        placeholders = self._placeholders(len(columns))
        column_sql = ", ".join(self._quote_identifier(column) for column in columns)
        sql = (
            f"INSERT INTO {self._quote_identifier(table)} ({column_sql})"
            f" VALUES ({placeholders})"
        )

        params = [values[column] for column in columns]
        payload: Dict[str, Any] = dict(values)

        conn = self.connect()
        try:
            cursor = conn.cursor()
            if self.supports_returning:
                cursor.execute(sql + " RETURNING *", params)
                rows = cursor.fetchall()
                conn.commit()
                returned = self._rows_to_dicts(cursor, rows)
                if returned:
                    payload = returned[0]
            else:
                cursor.execute(sql, params)
                conn.commit()
                pk = self._primary_key(table)
                last_row_id = getattr(cursor, "lastrowid", None)
                if pk and pk not in payload and last_row_id is not None:
                    payload[pk] = last_row_id
        finally:
            conn.close()

        return {"table": table, "inserted": payload}

    def aggregate(
        self,
        table: str,
        metric: str,
        column: Optional[str] = None,
        filters: Any = None,
        group_by: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        if not isinstance(metric, str):
            raise ValidationError("Metric must be a string.")
        metric_key = metric.lower()
        if metric_key not in SUPPORTED_METRICS:
            raise ValidationError(f"Unsupported metric: {metric}")

        table = self._validate_table(table)
        normalized_filters = self._normalize_filters(filters)
        where_sql, params = self._build_where_clause(table, normalized_filters)

        group_columns: List[str] = []
        if group_by:
            if isinstance(group_by, str):
                group_columns = [group_by]
            elif isinstance(group_by, (list, tuple)):
                group_columns = list(group_by)
            else:
                raise ValidationError("group_by must be a column name or list of column names.")
            group_columns = [self._validate_column(table, column_name) for column_name in group_columns]

        if metric_key == "count" and column is None:
            metric_sql = "COUNT(*)"
        else:
            if not column:
                raise ValidationError("Metric requires a column.")
            metric_column = self._validate_column(table, column)
            metric_sql = f"{metric_key.upper()}({self._quote_identifier(metric_column)})"

        select_parts = [self._quote_identifier(column_name) for column_name in group_columns]
        select_parts.append(f"{metric_sql} AS value")
        select_sql = ", ".join(select_parts)

        group_sql = ""
        if group_columns:
            group_sql = " GROUP BY " + ", ".join(
                self._quote_identifier(column_name) for column_name in group_columns
            )

        sql = (
            f"SELECT {select_sql} FROM {self._quote_identifier(table)}"
            f"{where_sql}{group_sql}"
        )
        rows = self._fetch_all(sql, params)
        return {
            "table": table,
            "metric": metric_key,
            "column": column,
            "group_by": group_columns or None,
            "rows": rows,
        }

    def get_schema_snapshot(self) -> Dict[str, Any]:
        self._ensure_schema_loaded()
        return {"tables": list(self._schema_cache.values())}


class SQLiteAdapter(DatabaseAdapter):
    """SQLite implementation of DatabaseAdapter."""

    param_placeholder = "?"
    supports_returning = False

    def __init__(self, db_path: str) -> None:
        super().__init__()
        self.db_path = db_path

    def connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def list_tables(self) -> List[str]:
        sql = (
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        )
        rows = self._fetch_all(sql, [])
        return [row["name"] for row in rows]

    def get_table_schema(self, table: str) -> Dict[str, Any]:
        self._validate_identifier(table, "table")
        conn = self.connect()
        try:
            cursor = conn.cursor()
            cursor.execute(f"PRAGMA table_info({self._quote_identifier(table)})")
            rows = cursor.fetchall()
        finally:
            conn.close()

        columns: List[Dict[str, Any]] = []
        for row in rows:
            columns.append(
                {
                    "name": row[1],
                    "type": row[2],
                    "nullable": not bool(row[3]),
                    "default": row[4],
                    "primary_key": bool(row[5]),
                }
            )

        return {"table": table, "columns": columns}


class PostgresAdapter(DatabaseAdapter):
    """PostgreSQL implementation of DatabaseAdapter."""

    param_placeholder = "%s"
    supports_returning = True

    def __init__(self, dsn: str) -> None:
        super().__init__()
        self.dsn = dsn
        self._driver = self._load_driver()

    def _load_driver(self):
        try:
            module = importlib.import_module("psycopg")
            return ("psycopg", module)
        except ModuleNotFoundError:
            try:
                module = importlib.import_module("psycopg2")
                return ("psycopg2", module)
            except ModuleNotFoundError as exc:
                raise RuntimeError(
                    "PostgreSQL support requires psycopg or psycopg2."
                ) from exc

    def connect(self):
        name, module = self._driver
        if name == "psycopg":
            return module.connect(self.dsn)
        return module.connect(self.dsn)

    def _ilike_clause(self, column_sql: str) -> str:
        return f"{column_sql} ILIKE {self.param_placeholder}"

    def list_tables(self) -> List[str]:
        sql = (
            "SELECT table_name "
            "FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' "
            "ORDER BY table_name"
        )
        rows = self._fetch_all(sql, [])
        return [row["table_name"] for row in rows]

    def get_table_schema(self, table: str) -> Dict[str, Any]:
        self._validate_identifier(table, "table")
        sql = (
            "SELECT c.column_name, c.data_type, c.is_nullable, c.column_default, "
            "CASE WHEN tc.constraint_type = 'PRIMARY KEY' THEN true ELSE false END AS is_primary "
            "FROM information_schema.columns c "
            "LEFT JOIN information_schema.key_column_usage kcu "
            "  ON c.table_schema = kcu.table_schema "
            " AND c.table_name = kcu.table_name "
            " AND c.column_name = kcu.column_name "
            "LEFT JOIN information_schema.table_constraints tc "
            "  ON kcu.constraint_name = tc.constraint_name "
            " AND tc.constraint_type = 'PRIMARY KEY' "
            "WHERE c.table_schema = 'public' AND c.table_name = %s "
            "ORDER BY c.ordinal_position"
        )
        rows = self._fetch_all(sql, [table])
        columns: List[Dict[str, Any]] = []
        for row in rows:
            columns.append(
                {
                    "name": row["column_name"],
                    "type": row["data_type"],
                    "nullable": row["is_nullable"] == "YES",
                    "default": row["column_default"],
                    "primary_key": bool(row["is_primary"]),
                }
            )
        return {"table": table, "columns": columns}
