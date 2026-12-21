"""CLI for csv-query (stdlib only)."""
from __future__ import annotations

import argparse
import sys

from csv_query.engine import QueryError, execute_query, format_rows


def build_parser():
    parser = argparse.ArgumentParser(prog="csv-query", description="Query CSV files with a SQL subset.")
    parser.add_argument("sql", help="SQL query, e.g. \"SELECT a, b FROM data.csv WHERE a > 1\"")
    parser.add_argument("--format", choices=["table", "csv", "json", "markdown"], default="table")
    parser.add_argument("--eol", choices=["\n", "\r\n"], default="\n")
    parser.add_argument("--source", help="Override the FROM source (e.g. - for stdin)")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        sql = args.sql
        if args.source:
            from csv_query.engine import parse_query
            plan = parse_query(sql)
            if plan["source"] != args.source:
                # rewrite FROM clause source for convenience
                sql = sql.replace(f"FROM {plan['source']}", f"FROM {args.source}", 1)
        columns, rows = execute_query(sql)
        print(format_rows(columns, rows, fmt=args.format, eol=args.eol))
        return 0
    except (QueryError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
