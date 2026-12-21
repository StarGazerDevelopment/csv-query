import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO

from csv_query import QueryError, execute_query, format_rows, parse_query, query_csv
from csv_query.cli import main


PEOPLE = """name,age,city,salary,note
Alice,30,Paris,50000,engineer
Bob,25,London,42000,
Cara,35,Paris,62000,manager
Dan,28,London,45000,engineer
Eve,42,Berlin,,designer
Frank,35,Berlin,70000,"senior, lead"
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.people = self.write("people.csv", PEOPLE)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        return path

    def q(self, sql, source=None):
        return query_csv(sql, source)

    def q2(self, sql):
        cols, rows = execute_query(sql)
        return cols, rows

    def people_path(self):
        return self.people.replace("\\", "/")


class TestSelect(Base):
    def test_select_all_and_columns(self):
        cols, rows = self.q2(f"SELECT * FROM {self.people_path()}")
        self.assertEqual(cols, ["name", "age", "city", "salary", "note"])
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]["name"], "Alice")
        cols, rows = self.q2(f"SELECT name, salary FROM {self.people_path()}")
        self.assertEqual(cols, ["name", "salary"])
        self.assertNotIn("age", rows[0])

    def test_alias_and_expression(self):
        cols, rows = self.q2(f"SELECT name, salary AS pay, age + 1 AS next_age FROM {self.people_path()}"
                             f" WHERE name = 'Bob'")
        self.assertEqual(cols, ["name", "pay", "next_age"])
        self.assertEqual(rows[0]["pay"], "42000")
        self.assertEqual(float(rows[0]["next_age"]), 26.0)
        cols, rows = self.q2(f"SELECT name, salary * 1.1 AS raised FROM {self.people_path()} LIMIT 2")
        self.assertEqual(cols, ["name", "raised"])
        self.assertAlmostEqual(float(rows[0]["raised"]), 55000.0, places=3)
        cols, rows = self.q2(f"SELECT name label FROM {self.people_path()} LIMIT 1")
        self.assertEqual(cols, ["label"])
        self.assertEqual(rows[0]["label"], "Alice")

    def test_where_comparisons_and_precedence(self):
        p = self.people_path()
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE age >= 35")],
                         ["Cara", "Eve", "Frank"])
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE age > 30")],
                         ["Cara", "Eve", "Frank"])
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE age < 28")],
                         ["Bob"])
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE age <= 28 AND city = 'London'")],
                         ["Bob", "Dan"])
        self.assertEqual([r["name"] for r in self.q(
            f"SELECT name FROM {p} WHERE city = 'Paris' OR city = 'Berlin' AND age > 40")],
            ["Alice", "Cara", "Eve"])
        self.assertEqual([r["name"] for r in self.q(
            f"SELECT name FROM {p} WHERE NOT (city = 'Paris' OR city = 'Berlin')")],
            ["Bob", "Dan"])
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE salary != 50000 AND name = 'Bob'")],
                         ["Bob"])
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE age <> 25 AND city = 'London'")],
                         ["Dan"])

    def test_numeric_comparison(self):
        p = self.people_path()
        # 9 < 10 numerically (string comparison would say "9" > "10")
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE salary >= 9 AND name = 'Bob'")],
                         ["Bob"])
        # salary '42000' vs 50000 numeric
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE salary > 50000")],
                         ["Cara", "Frank"])

    def test_like_in_null(self):
        p = self.people_path()
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE name LIKE 'A%'")], ["Alice"])
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE name LIKE '%a%'")],
                         ["Alice", "Cara", "Dan", "Frank"])
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE name LIKE '%A%'")],
                         ["Alice", "Cara", "Dan", "Frank"])
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE name LIKE '_ob'")], ["Bob"])
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE age IN (25, 30, 99)")],
                         ["Alice", "Bob"])
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE age NOT IN (25, 30)")],
                         ["Cara", "Dan", "Eve", "Frank"])
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE note IS NULL")], ["Bob"])
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE note IS NOT NULL")],
                         ["Alice", "Cara", "Dan", "Eve", "Frank"])
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE note NOT LIKE '%engineer%'")],
                         ["Cara", "Eve", "Frank"])
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE salary IS NULL")], ["Eve"])

    def test_like_and_in_list_with_expressions(self):
        p = self.people_path()
        self.assertEqual([r["name"] for r in self.q(f"SELECT name FROM {p} WHERE age IN (25 + 3, 30)")],
                         ["Alice", "Dan"])
        self.assertEqual(self.q(f"SELECT name FROM {p} WHERE city LIKE 'paris'")[0]["name"], "Alice")

    def test_string_escape(self):
        path = self.write("q.csv", 'name,val\n"o\'neil",2\n"a,b",1\n')
        rows = self.q(f"SELECT name FROM {path} WHERE name = 'o''neil'")
        self.assertEqual([r["name"] for r in rows], ["o'neil"])
        rows = self.q(f"SELECT name FROM {path} WHERE name = 'a,b'")
        self.assertEqual([r["name"] for r in rows], ["a,b"])
        self.assertEqual(self.q(f"SELECT name FROM {path} WHERE name = 'oneil'"), [])
        quoted_path = path.replace("\\", "/")
        self.assertEqual(len(self.q(f"SELECT name FROM '{quoted_path}'")), 2)

    def test_comparison_with_boolean_and_parentheses(self):
        p = self.people_path()
        rows = self.q(f"SELECT name FROM {p} WHERE (age > 30 AND city = 'Berlin') OR name = 'Bob' ORDER BY name")
        self.assertEqual([r["name"] for r in rows], ["Bob", "Eve", "Frank"])
        rows = self.q(f"SELECT name FROM {p} WHERE age >= 30 AND (city = 'Paris' OR salary > 65000)")
        self.assertEqual([r["name"] for r in rows], ["Alice", "Cara", "Frank"])


class TestGroupOrderLimit(Base):
    def test_group_by_aggregates(self):
        p = self.people_path()
        rows = self.q(f"SELECT city, COUNT(*) AS n, AVG(salary) AS avg_sal FROM {p} GROUP BY city ORDER BY city")
        self.assertEqual([r["city"] for r in rows], ["Berlin", "London", "Paris"])
        by_city = {r["city"]: r for r in rows}
        self.assertEqual(int(by_city["Paris"]["n"]), 2)
        self.assertAlmostEqual(float(by_city["Paris"]["avg_sal"]), 56000.0)
        self.assertAlmostEqual(float(by_city["Berlin"]["avg_sal"]), 70000.0)  # Eve NULL excluded
        self.assertAlmostEqual(float(by_city["London"]["avg_sal"]), 43500.0)
        self.assertEqual(int(by_city["Berlin"]["n"]), 2)

    def test_aggregate_functions(self):
        p = self.people_path()
        rows = self.q(f"SELECT COUNT(*) AS c, COUNT(salary) AS cs, SUM(salary) AS s, MIN(age) AS mn,"
                      f" MAX(age) AS mx, COUNT(note) AS cn FROM {p}")
        row = rows[0]
        self.assertEqual(int(row["c"]), 6)
        self.assertEqual(int(row["cs"]), 5)
        self.assertEqual(float(row["s"]), 269000.0)
        self.assertEqual(float(row["mn"]), 25.0)
        self.assertEqual(float(row["mx"]), 42.0)
        self.assertEqual(int(row["cn"]), 5)

    def test_aggregate_without_rows(self):
        p = self.people_path()
        rows = self.q(f"SELECT COUNT(*) AS c, SUM(salary) AS s, AVG(salary) AS a FROM {p} WHERE age > 100")
        self.assertEqual(int(rows[0]["c"]), 0)
        self.assertIsNone(rows[0]["s"])
        self.assertIsNone(rows[0]["a"])

    def test_group_by_multiple_columns(self):
        path = self.write("steam.csv", "team,level,score\na,1,10\na,1,20\na,2,5\nb,1,7\n")
        rows = self.q(f"SELECT team, level, COUNT(*) AS n, SUM(score) AS total FROM {path}"
                      f" GROUP BY team, level ORDER BY team, level")
        self.assertEqual([(r["team"], r["level"], int(r["n"]), float(r["total"])) for r in rows],
                         [("a", "1", 2, 30.0), ("a", "2", 1, 5.0), ("b", "1", 1, 7.0)])

    def test_non_grouped_column_rejected(self):
        with self.assertRaises(QueryError):
            self.q(f"SELECT city, name FROM {self.people_path()} GROUP BY city")
        with self.assertRaises(QueryError):
            self.q(f"SELECT name, COUNT(*) FROM {self.people_path()}")

    def test_order_by(self):
        p = self.people_path()
        rows = self.q(f"SELECT name, age FROM {p} ORDER BY age DESC, name ASC")
        self.assertEqual([r["name"] for r in rows], ["Eve", "Cara", "Frank", "Alice", "Dan", "Bob"])
        rows = self.q(f"SELECT name, salary FROM {p} ORDER BY salary")
        self.assertEqual(rows[0]["name"], "Eve")  # NULL first
        self.assertEqual([r["name"] for r in rows[-2:]], ["Cara", "Frank"])
        rows = self.q(f"SELECT name, salary AS pay FROM {p} ORDER BY pay DESC LIMIT 1")
        self.assertEqual(rows[0]["name"], "Frank")
        rows = self.q(f"SELECT city, COUNT(*) AS n FROM {p} GROUP BY city ORDER BY COUNT(*) DESC")
        self.assertEqual(rows[0]["city"], "Paris")
        rows = self.q(f"SELECT city, COUNT(*) AS n FROM {p} GROUP BY city ORDER BY n DESC")
        self.assertEqual(rows[0]["city"], "Paris")

    def test_limit_offset(self):
        p = self.people_path()
        self.assertEqual(len(self.q(f"SELECT name FROM {p} LIMIT 2")), 2)
        rows = self.q(f"SELECT name FROM {p} ORDER BY name LIMIT 2 OFFSET 2")
        self.assertEqual([r["name"] for r in rows], ["Cara", "Dan"])
        rows = self.q(f"SELECT name FROM {p} ORDER BY name LIMIT 100 OFFSET 4")
        self.assertEqual([r["name"] for r in rows], ["Eve", "Frank"])

    def test_float_and_quoted_csv(self):
        rows = self.q(f"SELECT name, note FROM {self.people_path()} WHERE name = 'Frank'")
        self.assertEqual(rows[0]["note"], "senior, lead")

    def test_duplicate_output_names(self):
        cols, rows = self.q2(f"SELECT name, name FROM {self.people_path()} LIMIT 1")
        self.assertEqual(cols, ["name", "name_1"])

    def test_arithmetic_precedence(self):
        path = self.write("n.csv", "a,b\n2,3\n")
        rows = self.q(f"SELECT a + b * 2 AS x, (a + b) * 2 AS y, -a AS z, a / b AS d FROM {path}")
        self.assertEqual(float(rows[0]["x"]), 8.0)
        self.assertEqual(float(rows[0]["y"]), 10.0)
        self.assertEqual(float(rows[0]["z"]), -2.0)
        self.assertAlmostEqual(float(rows[0]["d"]), 2 / 3)


class TestErrors(Base):
    def test_bad_queries(self):
        p = self.people_path()
        cases = [
            "",
            "SELECT",
            f"SELECT name FROM",
            f"SELECT name {p}",
            f"SELECT name FROM {p} WHERE",
            f"SELECT name FROM {p} WHERE nope = 1",
            f"SELECT nope FROM {p}",
            f"SELECT name FROM {p} ORDER BY nope",
            f"SELECT name FROM {p} GROUP BY nope",
            f"SELECT name FROM {p} WHERE age = ",
            f"SELECT COUNT( FROM {p}",
            f"SELECT FOO(name) FROM {p}",
            f"SELECT name FROM {p} LIMIT -1",
            f"SELECT name FROM {p} WHERE age IN ()",
            f"SELECT name FROM {p} OFFSET 2",
            f"SELECT name FROM {p} WHERE age = 1 AND",
            f"SELECT name FROM {p} extra",
            "SELECT name FROM not_exist.csv",
            f"SELECT name FROM {p} GROUP BY city HAVING COUNT(*) > 1",
        ]
        for sql in cases:
            with self.assertRaises(QueryError, msg=sql):
                self.q(sql)

    def test_division_by_zero(self):
        path = self.write("n.csv", "a,b\n2,0\n")
        with self.assertRaises(QueryError):
            self.q(f"SELECT a / b AS d FROM {path}")

    def test_bad_csv(self):
        bad = self.write("empty.csv", "")
        with self.assertRaises(QueryError):
            self.q(f"SELECT * FROM {bad}")
        noheader = self.write("blank.csv", "\n\n")
        with self.assertRaises(QueryError):
            self.q(f"SELECT * FROM {noheader}")
        empty_names = self.write("en.csv", "a,,c\n1,2,3\n")
        with self.assertRaises(QueryError):
            self.q(f"SELECT * FROM {empty_names}")

    def test_parse_query_shape(self):
        plan = parse_query("SELECT a, COUNT(*) AS n FROM x.csv WHERE a > 1 GROUP BY a ORDER BY n DESC LIMIT 3")
        self.assertEqual(plan["source"], "x.csv")
        self.assertEqual(plan["group_by"], ["a"])
        self.assertEqual(plan["limit"], 3)
        self.assertEqual(plan["order_by"][0]["desc"], True)


class TestFormats(Base):
    def test_formats(self):
        p = self.people_path()
        cols, rows = execute_query(f"SELECT name, age FROM {p} ORDER BY name LIMIT 2")
        table = format_rows(cols, rows, "table")
        self.assertIn("name", table)
        self.assertIn("Alice", table)
        self.assertEqual(len(table.splitlines()), 4)
        csv_text = format_rows(cols, rows, "csv")
        self.assertEqual(csv_text.splitlines()[0], "name,age")
        self.assertEqual(csv_text.splitlines()[1], "Alice,30")
        json_rows = json.loads(format_rows(cols, rows, "json"))
        self.assertEqual(json_rows[0], {"name": "Alice", "age": "30"})
        md = format_rows(cols, rows, "markdown")
        self.assertIn("| name | age |", md)
        self.assertIn("| --- | --- |", md)
        with self.assertRaises(QueryError):
            format_rows(cols, rows, "yaml")

    def test_format_quoting(self):
        cols, rows = execute_query(f"SELECT name, note FROM {self.people_path()} WHERE name = 'Frank'")
        csv_text = format_rows(cols, rows, "csv")
        self.assertIn('"senior, lead"', csv_text)
        md = format_rows(cols, rows, "markdown")
        self.assertIn("senior, lead", md)
        cols2, rows2 = execute_query(f"SELECT name, note FROM {self.people_path()} WHERE name = 'Bob'")
        self.assertEqual(format_rows(cols2, rows2, "table").splitlines()[2].strip(), "Bob")


class TestCli(Base):
    def run_cli(self, argv, stdin_text=None):
        out, err = io.StringIO(), io.StringIO()
        old = sys.stdin
        if stdin_text is not None:
            sys.stdin = StringIO(stdin_text)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                rc = main(argv)
        finally:
            sys.stdin = old
        return rc, out.getvalue(), err.getvalue()

    def test_cli_formats(self):
        p = self.people_path()
        rc, out, _ = self.run_cli([f"SELECT name, age FROM {p} ORDER BY name LIMIT 3"])
        self.assertEqual(rc, 0)
        lines = out.strip().splitlines()
        self.assertEqual(lines[0].split(), ["name", "age"])
        self.assertIn("Bob", out)
        rc, out, _ = self.run_cli([f"SELECT name FROM {p} WHERE name = 'Alice'", "--format", "json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), [{"name": "Alice"}])
        rc, out, _ = self.run_cli([f"SELECT name, age FROM {p} ORDER BY name LIMIT 2", "--format", "csv"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip().splitlines(), ["name,age", "Alice,30", "Bob,25"])
        rc, out, _ = self.run_cli([f"SELECT name, age FROM {p} ORDER BY name LIMIT 2", "--format", "markdown"])
        self.assertIn("| name | age |", out)
        rc, out, _ = self.run_cli([f"SELECT city, COUNT(*) AS n FROM {p} GROUP BY city ORDER BY n DESC"])
        self.assertEqual(rc, 0)
        self.assertIn("Paris", out)

    def test_cli_stdin_and_source(self):
        rc, out, _ = self.run_cli(["SELECT * FROM - WHERE age > 40", "--format", "csv"], stdin_text=PEOPLE)
        self.assertEqual(rc, 0)
        lines = out.strip().splitlines()
        self.assertEqual(lines[0], "name,age,city,salary,note")
        self.assertEqual(lines[1], "Eve,42,Berlin,,designer")
        rc, out, _ = self.run_cli(["SELECT name FROM x WHERE age > 40", "--source", "-",
                                   "--format", "json"], stdin_text=PEOPLE)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), [{"name": "Eve"}])

    def test_cli_errors(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.run_cli(["SELECT nope FROM " + self.people_path()])[0], 2)
            self.assertEqual(self.run_cli(["not sql"])[0], 2)
            self.assertEqual(self.run_cli([f"SELECT name FROM {self.people_path()}"])[0], 0)
            self.assertEqual(self.run_cli(["SELECT name FROM missing.csv"])[0], 2)


if __name__ == "__main__":
    unittest.main()
