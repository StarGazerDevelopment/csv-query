# csv-query

Zero-dependency **SQL-subset query engine for CSV files** (Python 3.8+
stdlib only): SELECT columns and aggregates, WHERE expressions (comparisons,
AND/OR/NOT, LIKE, IN, IS [NOT] NULL), GROUP BY, ORDER BY, LIMIT — with table,
CSV and JSON output.

## Usage

```bash
python -m csv_query "SELECT name, age FROM people.csv WHERE age >= 30 ORDER BY age DESC LIMIT 5"
python -m csv_query "SELECT city, COUNT(*), AVG(salary) FROM staff.csv GROUP BY city ORDER BY city"
python -m csv_query "SELECT * FROM sales.csv WHERE product LIKE 'widget%' AND qty IN (1, 2, 3)"
python -m csv_query "SELECT name, salary, salary * 1.1 AS raised FROM staff.csv" --format table
python -m csv_query "SELECT * FROM data.csv" --json
cat data.csv | python -m csv_query "SELECT * FROM - WHERE score > 0.5" --format csv
```

```python
from csv_query import query_csv, parse_query

rows = query_csv("SELECT name, age FROM people.csv WHERE age >= 30 ORDER BY age DESC",
                 "people.csv")
# rows: list of dicts (keys = output column names)
```

## Supported SQL subset

- `SELECT` list: `*`, `col`, `col AS alias`, `expr AS alias`,
  aggregates `COUNT(*)`, `COUNT(col)`, `SUM(col)`, `AVG(col)`, `MIN(col)`,
  `MAX(col)`, and arithmetic `+ - * /` over numeric columns/literals.
- `FROM file.csv` (unquoted paths are read verbatim — Windows drive letters
  and `/` work; quote paths that contain spaces; `-` reads stdin; relative
  paths resolve against the current directory).
- `WHERE expr`: OR (lowest precedence), AND, NOT, parentheses, comparisons
  `= == != <> < <= > >=`, `LIKE 'pattern'` (`%` any run, `_` one char,
  case-insensitive), `IN (v1, v2, ...)`, `NOT IN`, `IS NULL`,
  `IS NOT NULL`, literals: numbers, `'single quoted'` (with `''` escape),
  `NULL`, `TRUE`, `FALSE`, bare column names. Identifiers and column names
  are matched case-insensitively against the header.
- `GROUP BY col[, col...]`: non-aggregated select items must be grouped
  columns (checked); output order follows first-seen group order.
- `ORDER BY col [ASC|DESC][, ...]`: works on output aliases, source columns,
  or aggregate expressions; mixed ascending/descending supported; strings
  compare lexicographically, numbers numerically.
- `LIMIT n` and `LIMIT n OFFSET m` (also `LIMIT m, n`? not supported).
- Optional trailing `;` and whitespace/newlines anywhere.

## Value semantics

- CSV fields are strings; comparisons involving two numeric-looking values
  (int/float syntax, surrounding whitespace trimmed) compare numerically, as
  do arithmetic expressions and aggregates `SUM`/`AVG`. Otherwise string
  comparison is used.
- Empty field = NULL with SQL three-valued logic in WHERE: comparisons and
  `LIKE`/`IN` with a NULL operand are unknown (row excluded); `NOT` of
  unknown is unknown; `AND`/`OR` combine unknowns per SQL rules; use
  `IS NULL` / `IS NOT NULL` to test directly. `COUNT(col)` skips empty
  fields and `SUM`/`AVG`/`MIN`/`MAX` ignore empties. NULL sorts before
  non-NULL values in ascending ORDER BY.
- `LIKE` is case-insensitive and anchored to the whole value.
- `COUNT(*)` counts rows including ones with empty fields.

## Output

- `--format table` (default): aligned text table with a header rule.
- `--format csv`: RFC-4180 CSV (quoting when needed, `\r\n` line endings
  optional via `--eol`; default `\n` for friendliness).
- `--format json`: JSON array of row objects.
- `--format markdown`: GitHub-flavoured Markdown table.
- Errors (syntax, unknown column, unknown function, bad file) print
  `error: ...` to stderr and exit 2.

## Honest scope

- This is a deliberately small SQL subset, not SQLite: no JOINs, subqueries,
  DISTINCT, HAVING, window functions, CASE, CAST, UNION, or date functions.
- The CSV loader is stdlib `csv.reader` with the header row required; no
  type inference file, no multi-line quoted header tricks beyond what
  `csv.reader` handles, and the whole file is loaded into memory.
- `ORDER BY` on mixed numeric/string values compares numerically when both
  parse as numbers and otherwise falls back to string comparison, which can
  be surprising on mixed columns.
- `GROUP BY` + non-aggregate output expressions: expressions referencing
  non-grouped columns are rejected at planning time; ordering by aggregates
  not present in the SELECT list is not supported (use an alias).
- No column header escaping for duplicate names (duplicate selection of the
  same name → last one wins in row dicts; table/CSV output keeps both
  columns).
- LIKE supports only `%` and `_` with no escape character.

## Tests

```bash
python -m unittest discover -s tests -v
```

Tests build CSVs in temp dirs and verify: projection, `*`, aliases, WHERE
with all operators and precedence (AND/OR/NOT, parentheses), LIKE / IN /
IS NULL, numeric vs string comparisons, GROUP BY with every aggregate,
ORDER BY multi-key asc/desc and alias resolution, LIMIT/OFFSET, arithmetic
expressions, NULL handling, stdin input, every output format, and error
cases (bad SQL, unknown column, non-grouped column, missing file, bad
format).

## License

MIT
