"""Zero-dependency SQL-subset query engine for CSV files (stdlib only)."""
from .engine import (  # noqa: F401
    QueryError,
    execute_query,
    format_rows,
    parse_query,
    query_csv,
)

__version__ = "1.0.0"
