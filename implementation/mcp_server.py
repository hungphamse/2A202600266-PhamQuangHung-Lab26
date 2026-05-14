import json
import os
from pathlib import Path

from fastmcp import FastMCP

from db import PostgresAdapter, SQLiteAdapter, ValidationError
from init_db import create_database


DEFAULT_SQLITE_PATH = Path(__file__).with_name("lab.db")

# Create the server object.
mcp = FastMCP("Student Records MCP Server")


def _build_adapter():
    db_type = os.getenv("DB_TYPE", "sqlite").lower()
    if db_type in {"sqlite", "sqlite3"}:
        db_path = os.getenv("SQLITE_PATH", str(DEFAULT_SQLITE_PATH))
        create_database(db_type="sqlite", db_path=db_path)
        return SQLiteAdapter(db_path)

    if db_type in {"postgres", "postgresql"}:
        dsn = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_DSN")
        if not dsn:
            raise ValueError("PostgreSQL requires DATABASE_URL or POSTGRES_DSN.")
        return PostgresAdapter(dsn)

    raise ValueError(f"Unsupported DB_TYPE: {db_type}")


adapter = _build_adapter()


def _schema_for_table(table_name: str):
    adapter.refresh_schema()
    snapshot = adapter.get_schema_snapshot()
    for table in snapshot["tables"]:
        if table.get("table") == table_name:
            return table
    raise ValidationError(f"Unknown table: {table_name}")


@mcp.tool(name="search")
def search(table, filters=None, columns=None, limit=20, offset=0, order_by=None, descending=False):
    """Search rows with safe filtering, ordering, and pagination."""
    try:
        return adapter.search(
            table=table,
            filters=filters,
            columns=columns,
            limit=limit,
            offset=offset,
            order_by=order_by,
            descending=descending,
        )
    except ValidationError as exc:
        raise ValueError(str(exc)) from exc


@mcp.tool(name="insert")
def insert(table, values):
    """Insert a row with strict validation and parameterized SQL."""
    try:
        return adapter.insert(table=table, values=values)
    except ValidationError as exc:
        raise ValueError(str(exc)) from exc


@mcp.tool(name="aggregate")
def aggregate(table, metric, column=None, filters=None, group_by=None):
    """Run COUNT/AVG/SUM/MIN/MAX with optional filters and grouping."""
    try:
        return adapter.aggregate(
            table=table,
            metric=metric,
            column=column,
            filters=filters,
            group_by=group_by,
        )
    except ValidationError as exc:
        raise ValueError(str(exc)) from exc


@mcp.resource("schema://database")
def database_schema():
    """Return the full database schema as JSON text."""
    adapter.refresh_schema()
    return json.dumps(adapter.get_schema_snapshot(), indent=2)


@mcp.resource("schema://table/{table_name}")
def table_schema(table_name):
    """Return a single table schema as JSON text."""
    schema = _schema_for_table(table_name)
    return json.dumps(schema, indent=2)


if __name__ == "__main__":
    mcp.run(transport="stdio")
