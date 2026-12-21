"""SQL-subset query engine over CSV files."""
from __future__ import annotations

import csv
import io
import re
import sys

_KEYWORDS = {"SELECT", "FROM", "WHERE", "GROUP", "BY", "ORDER", "LIMIT", "OFFSET", "AS",
             "AND", "OR", "NOT", "LIKE", "IN", "IS", "NULL", "TRUE", "FALSE", "ASC", "DESC"}
_AGGREGATES = {"COUNT", "SUM", "AVG", "MIN", "MAX"}
_TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<number>\d+(?:\.\d+)?)
  | (?P<string>'(?:[^']|'')*')
  | (?P<op><=|>=|<>|!=|==|=|<|>|\+|-|\*|/|\\|:|\(|\)|,)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_.\-]*)
""", re.VERBOSE)


class QueryError(ValueError):
    pass


# --- tokenizer ------------------------------------------------------------

class _Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind
        self.value = value
        self.pos = pos

    def __repr__(self):
        return f"Token({self.kind}, {self.value!r})"


def _tokenize(sql):
    tokens = []
    pos = 0
    while pos < len(sql):
        match = _TOKEN_RE.match(sql, pos)
        if not match:
            raise QueryError(f"unexpected character {sql[pos]!r} at position {pos}")
        kind = match.lastgroup
        text = match.group(0)
        if kind == "ws":
            pos = match.end()
            continue
        if kind == "string":
            value = text[1:-1].replace("''", "'")
            tokens.append(_Token("string", value, pos))
        elif kind == "number":
            value = float(text) if "." in text else int(text)
            tokens.append(_Token("number", value, pos))
        elif kind == "op":
            tokens.append(_Token("op", text, pos))
        else:
            upper = text.upper()
            if upper in _KEYWORDS:
                tokens.append(_Token("kw", upper, pos))
            else:
                tokens.append(_Token("ident", text, pos))
        pos = match.end()
    tokens.append(_Token("eof", None, pos))
    return tokens


# --- AST nodes (plain tuples) --------------------------------------------

class _Parser:
    def __init__(self, tokens, sql=""):
        self.tokens = tokens
        self.sql = sql
        self.pos = 0

    def peek(self):
        return self.tokens[self.pos]

    def next(self):
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def accept_kw(self, keyword):
        token = self.peek()
        if token.kind == "kw" and token.value == keyword:
            self.pos += 1
            return True
        return False

    def expect_kw(self, keyword):
        if not self.accept_kw(keyword):
            raise QueryError(f"expected {keyword}, got {self.peek().value!r}")

    def accept_op(self, op):
        token = self.peek()
        if token.kind == "op" and token.value == op:
            self.pos += 1
            return True
        return False

    def expect_op(self, op):
        if not self.accept_op(op):
            raise QueryError(f"expected {op!r}, got {self.peek().value!r}")

    def parse_select(self):
        self.expect_kw("SELECT")
        items = []
        while True:
            items.append(self.parse_select_item())
            if not self.accept_op(","):
                break
        self.expect_kw("FROM")
        source = self.parse_source()
        where = None
        group_by = []
        order_by = []
        limit = None
        offset = 0
        if self.accept_kw("WHERE"):
            where = self.parse_or()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            while True:
                token = self.next()
                if token.kind != "ident":
                    raise QueryError("expected column name in GROUP BY")
                group_by.append(token.value)
                if not self.accept_op(","):
                    break
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            order_by = self.parse_order_list()
        if self.accept_kw("LIMIT"):
            limit, offset = self.parse_limit()
        elif self.accept_kw("OFFSET"):
            raise QueryError("OFFSET requires LIMIT")
        self.accept_op(";")
        if self.peek().kind != "eof":
            raise QueryError(f"unexpected trailing token {self.peek().value!r}")
        return {"items": items, "source": source, "where": where,
                "group_by": group_by, "order_by": order_by, "limit": limit, "offset": offset}

    def parse_source(self):
        """Read the FROM source. Unquoted paths are taken verbatim from the SQL text
        (so Windows drive letters ':' and '/' work); quote paths containing spaces."""
        token = self.peek()
        if token.kind == "string":
            self.next()
            return token.value
        if token.kind == "op" and token.value == "-":
            self.next()
            return "-"
        if token.kind == "op" and token.value == "(":
            raise QueryError("subqueries are not supported")
        start = token.pos
        if start >= len(self.sql):
            raise QueryError("expected file name after FROM")
        end = start
        while end < len(self.sql) and self.sql[end] not in " \t\r\n;":
            end += 1
        source = self.sql[start:end]
        if not source:
            raise QueryError("expected file name after FROM")
        while self.pos < len(self.tokens) and self.tokens[self.pos].kind != "eof" \
                and self.tokens[self.pos].pos < end:
            self.pos += 1
        return source

    def parse_select_item(self):
        # aggregate function call?
        if self.peek().kind == "ident" and self.peek().value.upper() in _AGGREGATES:
            save = self.pos
            name = self.next().value.upper()
            if self.accept_op("("):
                if name == "COUNT" and self.accept_op("*"):
                    self.expect_op(")")
                    expr = ("agg", name, None)
                else:
                    token = self.next()
                    if token.kind != "ident":
                        raise QueryError("expected column name in aggregate")
                    self.expect_op(")")
                    expr = ("agg", name, token.value)
                alias = None
                if self.accept_kw("AS"):
                    alias = self.expect_ident("alias")
                elif self.peek().kind == "ident":
                    alias = self.next().value
                default_name = f"{name}({expr[2] if expr[2] else '*'})"
                return {"expr": expr, "name": alias or default_name, "is_star": False}
            self.pos = save
        if self.accept_op("*"):
            return {"expr": ("star",), "name": "*", "is_star": True}
        expr = self.parse_additive()
        alias = None
        if self.accept_kw("AS"):
            alias = self.expect_ident("alias")
        elif self.peek().kind == "ident":
            alias = self.next().value
        return {"expr": expr, "name": alias, "is_star": False}

    def expect_ident(self, what):
        token = self.next()
        if token.kind != "ident":
            raise QueryError(f"expected {what}, got {token.value!r}")
        return token.value

    def parse_order_list(self):
        order = []
        while True:
            # allow aggregate expressions in ORDER BY
            start = self.pos
            expr = None
            if self.peek().kind == "ident" and self.peek().value.upper() in _AGGREGATES:
                name = self.next().value.upper()
                if self.accept_op("("):
                    if name == "COUNT" and self.accept_op("*"):
                        self.expect_op(")")
                        expr = ("agg", name, None)
                    else:
                        token = self.next()
                        if token.kind != "ident":
                            raise QueryError("expected column name in aggregate")
                        self.expect_op(")")
                        expr = ("agg", name, token.value)
            if expr is None:
                self.pos = start
                expr = self.parse_additive()
            desc = False
            if self.accept_kw("DESC"):
                desc = True
            elif self.accept_kw("ASC"):
                desc = False
            order.append({"expr": expr, "desc": desc})
            if not self.accept_op(","):
                break
        return order

    def parse_limit(self):
        token = self.next()
        if token.kind != "number" or not isinstance(token.value, int) or token.value < 0:
            raise QueryError("LIMIT expects a non-negative integer")
        limit = token.value
        offset = 0
        if self.accept_kw("OFFSET"):
            token = self.next()
            if token.kind != "number" or not isinstance(token.value, int) or token.value < 0:
                raise QueryError("OFFSET expects a non-negative integer")
            offset = token.value
        return limit, offset

    def parse_or(self):
        node = self.parse_and()
        while self.accept_kw("OR"):
            node = ("or", node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_not()
        while self.accept_kw("AND"):
            node = ("and", node, self.parse_not())
        return node

    def parse_not(self):
        if self.accept_kw("NOT"):
            return ("not", self.parse_not())
        return self.parse_comparison()

    def parse_comparison(self):
        left = self.parse_additive()
        token = self.peek()
        if token.kind == "op" and token.value in ("=", "==", "!=", "<>", "<", "<=", ">", ">="):
            self.next()
            op = "=" if token.value == "==" else ("!=" if token.value == "<>" else token.value)
            right = self.parse_additive()
            return ("cmp", op, left, right)
        if self.accept_kw("LIKE"):
            right = self.parse_additive()
            return ("like", left, right)
        if self.accept_kw("NOT"):
            if self.accept_kw("LIKE"):
                return ("not", ("like", left, self.parse_additive()))
            if self.accept_kw("IN"):
                return ("not", ("in", left, self.parse_in_list()))
            raise QueryError("expected LIKE or IN after NOT")
        if self.accept_kw("IN"):
            return ("in", left, self.parse_in_list())
        if self.accept_kw("IS"):
            negate = self.accept_kw("NOT")
            self.expect_kw("NULL")
            node = ("isnull", left)
            return ("not", node) if negate else node
        return left

    def parse_in_list(self):
        self.expect_op("(")
        values = []
        if self.accept_op(")"):
            raise QueryError("IN list cannot be empty")
        while True:
            values.append(self.parse_additive())
            if not self.accept_op(","):
                break
        self.expect_op(")")
        return values

    def parse_additive(self):
        node = self.parse_multiplicative()
        while True:
            token = self.peek()
            if token.kind == "op" and token.value in ("+", "-"):
                self.next()
                node = ("arith", token.value, node, self.parse_multiplicative())
            else:
                break
        return node

    def parse_multiplicative(self):
        node = self.parse_unary()
        while True:
            token = self.peek()
            if token.kind == "op" and token.value in ("*", "/"):
                self.next()
                node = ("arith", token.value, node, self.parse_unary())
            else:
                break
        return node

    def parse_unary(self):
        if self.accept_op("-"):
            return ("neg", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        token = self.next()
        if token.kind == "number":
            return ("lit", token.value)
        if token.kind == "string":
            return ("lit", token.value)
        if token.kind == "kw" and token.value == "NULL":
            return ("lit", None)
        if token.kind == "kw" and token.value == "TRUE":
            return ("lit", True)
        if token.kind == "kw" and token.value == "FALSE":
            return ("lit", False)
        if token.kind == "op" and token.value == "(":
            node = self.parse_or()
            self.expect_op(")")
            return node
        if token.kind == "ident":
            if self.peek().kind == "op" and self.peek().value == "(":
                name = token.value.upper()
                if name not in _AGGREGATES:
                    raise QueryError(f"unknown function: {token.value}")
                self.next()
                if name == "COUNT" and self.accept_op("*"):
                    self.expect_op(")")
                    return ("agg", name, None)
                col = self.expect_ident("column name in aggregate")
                self.expect_op(")")
                return ("agg", name, col)
            return ("col", token.value)
        raise QueryError(f"unexpected token {token.value!r}")


def parse_query(sql):
    """Parse SQL text into a query plan dict."""
    if not isinstance(sql, str) or not sql.strip():
        raise QueryError("empty query")
    return _Parser(_tokenize(sql), sql).parse_select()


# --- evaluation -----------------------------------------------------------

def _to_number(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if text == "":
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _is_null(value):
    return value is None or (isinstance(value, str) and value == "")


def _compare_values(a, b):
    """Return -1/0/1 with NULL ordering (None < anything); numeric if both numeric."""
    a_null, b_null = _is_null(a), _is_null(b)
    if a_null and b_null:
        return 0
    if a_null:
        return -1
    if b_null:
        return 1
    na, nb = _to_number(a), _to_number(b)
    if na is not None and nb is not None:
        return -1 if na < nb else (1 if na > nb else 0)
    sa, sb = str(a), str(b)
    return -1 if sa < sb else (1 if sa > sb else 0)


def _like_match(value, pattern):
    if _is_null(value):
        return False
    regex = []
    for ch in str(pattern):
        if ch == "%":
            regex.append(".*")
        elif ch == "_":
            regex.append(".")
        else:
            regex.append(re.escape(ch))
    return re.fullmatch("".join(regex), str(value), re.IGNORECASE | re.DOTALL) is not None


def _resolve_column(name, headers_lower):
    key = name.lower()
    if key not in headers_lower:
        raise QueryError(f"unknown column: {name}")
    return headers_lower[key]


def _eval(node, row, headers_lower, group=None):
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "col":
        column = _resolve_column(node[1], headers_lower)
        return row.get(column, "")
    if kind == "neg":
        value = _to_number(_eval(node[1], row, headers_lower, group))
        if value is None:
            return None
        return -value
    if kind == "arith":
        _op, left_node, right_node = node[1], node[2], node[3]
        left = _to_number(_eval(left_node, row, headers_lower, group))
        right = _to_number(_eval(right_node, row, headers_lower, group))
        if left is None or right is None:
            return None
        if _op == "+":
            return left + right
        if _op == "-":
            return left - right
        if _op == "*":
            return left * right
        if _op == "/":
            if right == 0:
                raise QueryError("division by zero")
            return left / right
    if kind == "agg":
        if group is None:
            raise QueryError("aggregate function used outside aggregate context")
        name, column = node[1], node[2]
        if name == "COUNT":
            if column is None:
                return len(group)
            col = _resolve_column(column, headers_lower)
            return sum(1 for r in group if not _is_null(r.get(col, "")))
        col = _resolve_column(column, headers_lower)
        values = [r.get(col, "") for r in group if not _is_null(r.get(col, ""))]
        if name == "SUM":
            nums = [_to_number(v) for v in values]
            nums = [n for n in nums if n is not None]
            return sum(nums) if nums else None
        if name == "AVG":
            nums = [_to_number(v) for v in values]
            nums = [n for n in nums if n is not None]
            return sum(nums) / len(nums) if nums else None
        if name in ("MIN", "MAX"):
            if not values:
                return None
            best = values[0]
            for value in values[1:]:
                cmp = _compare_values(value, best)
                if (name == "MIN" and cmp < 0) or (name == "MAX" and cmp > 0):
                    best = value
            return best
    if kind == "cmp":
        op = node[1]
        left = _eval(node[2], row, headers_lower, group)
        right = _eval(node[3], row, headers_lower, group)
        # SQL three-valued logic: comparing with NULL yields None (unknown)
        if _is_null(left) or _is_null(right):
            return None
        cmp = _compare_values(left, right)
        return {"=": cmp == 0, "!=": cmp != 0, "<": cmp < 0, "<=": cmp <= 0,
                ">": cmp > 0, ">=": cmp >= 0}[op]
    if kind == "like":
        left = _eval(node[1], row, headers_lower, group)
        pattern = _eval(node[2], row, headers_lower, group)
        if _is_null(left) or _is_null(pattern):
            return None
        return _like_match(left, pattern)
    if kind == "in":
        left = _eval(node[1], row, headers_lower, group)
        if _is_null(left):
            return None
        saw_null = False
        for item in node[2]:
            value = _eval(item, row, headers_lower, group)
            if _is_null(value):
                saw_null = True
                continue
            if _compare_values(left, value) == 0:
                return True
        return None if saw_null else False
    if kind == "isnull":
        return _is_null(_eval(node[1], row, headers_lower, group))
    if kind == "not":
        value = _eval(node[1], row, headers_lower, group)
        return None if value is None else not bool(value)
    if kind == "and":
        left = _eval(node[1], row, headers_lower, group)
        right = _eval(node[2], row, headers_lower, group)
        if left is False or right is False:
            return False
        if left is None or right is None:
            return None
        return bool(left) and bool(right)
    if kind == "or":
        left = _eval(node[1], row, headers_lower, group)
        right = _eval(node[2], row, headers_lower, group)
        if left is True or right is True:
            return True
        if left is None or right is None:
            return None
        return bool(left) or bool(right)
    if kind == "star":
        return "*"
    raise QueryError(f"cannot evaluate node {kind!r}")


def _node_columns(node, out):
    kind = node[0]
    if kind == "col":
        out.add(node[1].lower())
    elif kind in ("agg",):
        if node[2] is not None:
            out.add(node[2].lower())
    elif kind == "lit":
        pass
    elif kind in ("neg", "not", "isnull"):
        _node_columns(node[1], out)
    elif kind in ("arith", "cmp"):
        _node_columns(node[2], out)
        _node_columns(node[3], out)
    elif kind in ("like", "and", "or"):
        _node_columns(node[1], out)
        _node_columns(node[2], out)
    elif kind == "in":
        _node_columns(node[1], out)
        for item in node[2]:
            _node_columns(item, out)


def _has_aggregate(node):
    kind = node[0]
    if kind == "agg":
        return True
    if kind in ("neg", "not", "isnull"):
        return _has_aggregate(node[1])
    if kind in ("arith", "cmp"):
        return _has_aggregate(node[2]) or _has_aggregate(node[3])
    if kind in ("like", "and", "or"):
        return _has_aggregate(node[1]) or _has_aggregate(node[2])
    if kind == "in":
        return _has_aggregate(node[1]) or any(_has_aggregate(item) for item in node[2])
    return False


def _load_rows(source):
    if source == "-":
        text = sys.stdin.read()
        reader = csv.reader(io.StringIO(text))
    else:
        try:
            fh = open(source, "r", encoding="utf-8-sig", newline="")
        except OSError as exc:
            raise QueryError(f"cannot read {source}: {exc}")
        reader = csv.reader(fh)
    rows = []
    header = None
    try:
        for record in reader:
            if header is None:
                header = [h.strip() for h in record]
                continue
            if not record or (len(record) == 1 and record[0] == "" and header != [""]):
                continue
            values = list(record) + [""] * (len(header) - len(record))
            rows.append(dict(zip(header, values)))
    finally:
        if source != "-":
            fh.close()
    if header is None or not header:
        raise QueryError(f"empty CSV file: {source}")
    if any(name == "" for name in header):
        raise QueryError("CSV header contains an empty column name")
    return header, rows


def execute_query(sql, source=None):
    plan = parse_query(sql)
    if source is not None and plan["source"] == "-":
        # caller already arranged stdin; allow explicit source override
        pass
    header, rows = _load_rows(plan["source"])
    headers_lower = {name.lower(): name for name in header}

    # expand star
    items = []
    stars = [item for item in plan["items"] if item["is_star"]]
    if stars:
        expanded = []
        for item in plan["items"]:
            if item["is_star"]:
                for column in header:
                    expanded.append({"expr": ("col", column), "name": column, "is_star": False})
            else:
                expanded.append(item)
        items = expanded
    else:
        items = list(plan["items"])
    for item in items:
        if item["name"] is None:
            # derive a readable name for expressions
            item["name"] = _default_name(item["expr"])

    where = plan["where"]
    if where is not None:
        filter_cols = set()
        _node_columns(where, filter_cols)
        for column in filter_cols:
            _resolve_column(column, headers_lower)
        rows = [row for row in rows if _eval(where, row, headers_lower) is True]

    group_by = plan["group_by"]
    for column in group_by:
        _resolve_column(column, headers_lower)
    aggregate_query = bool(group_by) or any(_has_aggregate(item["expr"]) for item in items)
    for order in plan["order_by"]:
        if order["expr"][0] == "col":
            name = order["expr"][1]
            if name.lower() not in headers_lower and not any(
                    item["name"] and item["name"].lower() == name.lower() for item in items):
                _resolve_column(name, headers_lower)

    if aggregate_query:
        groups = []
        if group_by:
            group_cols = [_resolve_column(column, headers_lower) for column in group_by]
            seen = {}
            for row in rows:
                key = tuple(row.get(col, "") for col in group_cols)
                if key not in seen:
                    seen[key] = []
                    groups.append(seen[key])
                seen[key].append(row)
        else:
            groups = [rows]
        # check non-aggregate columns are grouped
        group_lower = {column.lower() for column in group_by}
        for item in items:
            if _has_aggregate(item["expr"]):
                continue
            cols = set()
            _node_columns(item["expr"], cols)
            if not cols <= group_lower:
                if group_by:
                    raise QueryError(
                        f"column not in GROUP BY: {', '.join(sorted(cols - group_lower))}")
                raise QueryError(
                    f"column {', '.join(sorted(cols))} must be in GROUP BY or inside an aggregate")
        results = []
        for group in groups:
            representative = group[0] if group else {name: "" for name in header}
            values = {}
            for item in items:
                values[item["name"]] = _eval(item["expr"], representative, headers_lower,
                                             group=group if group else [])
            results.append((values, representative, group))
    else:
        results = []
        for row in rows:
            values = {}
            for item in items:
                values[item["name"]] = _eval(item["expr"], row, headers_lower)
            results.append((values, row, [row]))

    # ORDER BY
    if plan["order_by"]:
        def sort_key_for(result):
            values, representative, group = result
            keys = []
            for order in plan["order_by"]:
                expr = order["expr"]
                if expr[0] == "col":
                    name = expr[1]
                    matched = next((item["name"] for item in items
                                    if item["name"] and item["name"].lower() == name.lower()), None)
                    if matched is not None:
                        value = values.get(matched)
                    elif name.lower() in headers_lower:
                        value = representative.get(headers_lower[name.lower()], "")
                    else:
                        value = None
                else:
                    value = _eval(expr, representative, headers_lower, group=group)
                keys.append((value, order["desc"]))
            return keys

        def compare_results(a, b):
            keys_a, keys_b = sort_key_for(a), sort_key_for(b)
            for (va, desc_a), (vb, desc_b) in zip(keys_a, keys_b):
                if desc_a != desc_b:
                    raise QueryError("mixed ASC/DESC per column is not allowed in one key")
                cmp = _compare_values(va, vb)
                if cmp != 0:
                    return -cmp if desc_a else cmp
            return 0

        import functools
        results.sort(key=functools.cmp_to_key(compare_results))

    if plan["offset"]:
        results = results[plan["offset"]:]
    if plan["limit"] is not None:
        results = results[:plan["limit"]]

    names = [item["name"] for item in items]
    # de-duplicate output names deterministically
    final_names = []
    seen_names = {}
    for name in names:
        if name in seen_names:
            seen_names[name] += 1
            final_names.append(f"{name}_{seen_names[name]}")
        else:
            seen_names[name] = 0
            final_names.append(name)
    output = []
    for values, _rep, _group in results:
        row_out = {}
        for original, final in zip(names, final_names):
            row_out[final] = values.get(original)
        output.append(row_out)
    return final_names, output


def _default_name(expr):
    kind = expr[0]
    if kind == "col":
        return expr[1]
    if kind == "lit":
        return "literal"
    if kind == "agg":
        return f"{expr[1]}({expr[2] if expr[2] else '*'})"
    if kind == "arith":
        return f"expr"
    if kind == "cmp":
        return "expr"
    return "expr"


def query_csv(sql, source=None):
    _names, rows = execute_query(sql, source)
    return rows


def _format_cell(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:.6g}"
    return str(value)


def format_rows(columns, rows, fmt="table", eol="\n"):
    if fmt == "json":
        import json
        return json.dumps([{col: row[col] for col in columns} for row in rows],
                          ensure_ascii=False, indent=2)
    if fmt == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator=eol)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([_format_cell(row.get(col)) for col in columns])
        return buffer.getvalue().rstrip("\r\n")
    if fmt == "markdown":
        def esc(text):
            return str(text).replace("|", "\\|")
        lines = ["| " + " | ".join(esc(c) for c in columns) + " |",
                 "| " + " | ".join("---" for _ in columns) + " |"]
        for row in rows:
            lines.append("| " + " | ".join(esc(_format_cell(row.get(col))) for col in columns) + " |")
        return "\n".join(lines)
    if fmt == "table":
        cells = [[_format_cell(row.get(col)) for col in columns] for row in rows]
        widths = [len(str(col)) for col in columns]
        for row_cells in cells:
            for i, cell in enumerate(row_cells):
                widths[i] = max(widths[i], len(cell))
        def line(values):
            return "  ".join(str(v).ljust(widths[i]) for i, v in enumerate(values)).rstrip()
        out = [line([str(c) for c in columns]), "  ".join("-" * w for w in widths)]
        out.extend(line(row_cells) for row_cells in cells)
        return "\n".join(out)
    raise QueryError(f"unknown output format: {fmt}")
