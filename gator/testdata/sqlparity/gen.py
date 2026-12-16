#!/usr/bin/env python3
"""Generates the SQL-parity fixtures for the gator engine.

Builds a three-level relational model in SQLite
(customer -> loan -> payment, plus loan -> dpd_hist), exports the same data as
nested JSON, runs each query in SQL, and writes the expected rows next to the
equivalent gator DSL. The Go test (sqlparity_test.go) executes every DSL against
data.json and compares with the SQL results.

Run:  python3 gen.py        (deterministic, no external dependencies)

Money is stored as integer cents so SQLite's SUM/MIN/MAX are exact; AVG is
derived from the exact SQL SUM and COUNT because SQLite's AVG is floating point.
Expected values are written as exact fractions "p/q" (money divided by 100).
"""
import json
import os
import random
import re
import sqlite3
from decimal import Decimal
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
REF = "2026-04-30"  # fixed reference date for window operators
rnd = random.Random(20261216)

DEPTS = ["IT", "Finance", "Risk", "Marketing", "Ops"]
CITIES = ["Jakarta", "Bandung", "Surabaya", "Medan", None]
SEGMENTS = ["retail", "sme", "corporate", None]
PRODUCTS = ["credit card", "personal loan", "mortgage", "auto", "paylater"]
STATUSES = ["active", "closed", "written_off"]


def cents(lo, hi):
    return rnd.randint(lo, hi)


def money_token(c):
    return "@@%s@@" % (Decimal(c) / 100).quantize(Decimal("0.01"))


def date_between(y0, m0, y1, m1):
    y = rnd.randint(y0, y1)
    m = rnd.randint(1, 12)
    if y == y0:
        m = max(m, m0)
    if y == y1:
        m = min(m, m1)
    return "%04d-%02d-%02d" % (y, m, rnd.randint(1, 28))


# ----------------------------------------------------------------- fixture
customers = []
loan_id = 0
for cid in range(1, 61):
    c = {
        "id": cid,
        "name": "cust%02d" % cid,
        "dept": rnd.choice(DEPTS),
        "city": rnd.choice(CITIES),
        "segment": rnd.choice(SEGMENTS),
        "salary_c": None if rnd.random() < 0.12 else cents(800000, 9000000),
        "loans": [],
    }
    n_loans = rnd.choice([0, 0, 1, 1, 2, 3, 4, 6])
    if cid == 1:
        n_loans = 0  # guaranteed customer without loans
    for _ in range(n_loans):
        loan_id += 1
        hist_len = rnd.choice([0, 3, 6, 12, 24])
        hist = []
        for _i in range(hist_len):
            r = rnd.random()
            hist.append(None if r < 0.08 else rnd.choice([0, 0, 0, 5, 12, 31, 45, 95, 130, 190]))
        pays = []
        for _p in range(rnd.choice([0, 0, 1, 2, 3, 5])):
            pays.append({"pay_date": date_between(2025, 1, 2026, 4), "amount_c": cents(10000, 900000)})
        c["loans"].append({
            "id": loan_id,
            "product_type": rnd.choice(PRODUCTS),
            "status": rnd.choice(STATUSES),
            "open_date": date_between(2023, 1, 2026, 4),
            "limit_c": cents(1000000, 90000000),
            "outstanding_c": None if rnd.random() < 0.1 else cents(0, 80000000),
            "dpd_hist": hist,
            "payments": pays,
        })
    customers.append(c)

# a few deliberate edge cases
customers[1]["loans"] = []                                   # loans: [] (empty)
customers[2]["loans"] = [{                                   # all loans filtered out by status
    "id": 9001, "product_type": "auto", "status": "closed", "open_date": "2024-02-10",
    "limit_c": 5000000, "outstanding_c": 0, "dpd_hist": [0, 0, 0], "payments": []}]
customers[3]["loans"] = [{                                   # all-NULL outstanding, one payment
    "id": 9002, "product_type": "paylater", "status": "active", "open_date": "2026-03-15",
    "limit_c": 1000000, "outstanding_c": None, "dpd_hist": [None, None, 7],
    "payments": [{"pay_date": "2026-04-01", "amount_c": 12345}]}]
customers[4]["loans"] = [{                                   # negative and zero values
    "id": 9003, "product_type": "credit card", "status": "active", "open_date": "2025-12-31",
    "limit_c": 2000000, "outstanding_c": -2500, "dpd_hist": [0], "payments": [
        {"pay_date": "2026-01-02", "amount_c": 0}, {"pay_date": "2026-01-03", "amount_c": -100}]}]
customers[5]["salary_c"] = 0
customers[6]["salary_c"] = None

# ------------------------------------------------------------------- SQLite
db = sqlite3.connect(":memory:")
db.executescript("""
CREATE TABLE customer(id INTEGER PRIMARY KEY, name TEXT, dept TEXT, city TEXT, segment TEXT, salary_c INTEGER);
CREATE TABLE loan(id INTEGER PRIMARY KEY, customer_id INTEGER, product_type TEXT, status TEXT,
                  open_date TEXT, limit_c INTEGER, outstanding_c INTEGER);
CREATE TABLE payment(id INTEGER PRIMARY KEY AUTOINCREMENT, loan_id INTEGER, pay_date TEXT, amount_c INTEGER);
CREATE TABLE dpd_hist(loan_id INTEGER, idx INTEGER, dpd INTEGER);
""")
for c in customers:
    db.execute("INSERT INTO customer VALUES (?,?,?,?,?,?)",
               (c["id"], c["name"], c["dept"], c["city"], c["segment"], c["salary_c"]))
    for l in c["loans"]:
        db.execute("INSERT INTO loan VALUES (?,?,?,?,?,?,?)",
                   (l["id"], c["id"], l["product_type"], l["status"], l["open_date"], l["limit_c"], l["outstanding_c"]))
        for i, v in enumerate(l["dpd_hist"]):
            db.execute("INSERT INTO dpd_hist VALUES (?,?,?)", (l["id"], i, v))
        for p in l["payments"]:
            db.execute("INSERT INTO payment(loan_id,pay_date,amount_c) VALUES (?,?,?)", (l["id"], p["pay_date"], p["amount_c"]))

# ----------------------------------------------------------------- JSON export
def export():
    out = []
    for c in customers:
        rec = {"id": c["id"], "name": c["name"], "dept": c["dept"], "city": c["city"], "segment": c["segment"]}
        if c["salary_c"] is not None or c["id"] % 2:
            rec["salary"] = None if c["salary_c"] is None else money_token(c["salary_c"])
        # alternate "loans": [] and an absent key for customers without loans
        if c["loans"] or c["id"] % 2:
            rec["loans"] = []
            for l in c["loans"]:
                lj = {"id": l["id"], "product_type": l["product_type"], "status": l["status"],
                      "open_date": l["open_date"], "limit": money_token(l["limit_c"]),
                      "dpd_hist": l["dpd_hist"],
                      "payments": [{"pay_date": p["pay_date"], "amount": money_token(p["amount_c"])} for p in l["payments"]]}
                if l["outstanding_c"] is not None or l["id"] % 2:
                    lj["outstanding"] = None if l["outstanding_c"] is None else money_token(l["outstanding_c"])
                rec["loans"].append(lj)
        out.append(rec)
    text = json.dumps(out, indent=1)
    return re.sub(r'"@@(-?[0-9.]+)@@"', r"\1", text)


# ---------------------------------------------------------------- case helpers
cases = []


def fr(v, money):
    """SQL scalar -> exact fraction string (None stays None)."""
    if v is None:
        return None
    f = Fraction(v)
    if money:
        f = f / 100
    return "%d/%d" % (f.numerator, f.denominator)


def q(sql, params=()):
    cur = db.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def add(name, dsl, rows, group_cols=(), money_cols=(), plain_cols=(), note="", known=""):
    """rows: SQL result rows (dict). Aggregates listed in money_cols are cents."""
    exp = []
    for r in rows:
        e = {}
        for g in group_cols:
            e[g[0]] = r[g[1]]
        for alias in money_cols:
            e[alias] = fr(r[alias], True)
        for alias in plain_cols:
            e[alias] = fr(r[alias], False)
        exp.append(e)
    cases.append({"name": name, "dsl": dsl, "group_cols": [g[0] for g in group_cols],
                  "expected": exp, "note": note, "known_divergence": known})


def agg(field, op, alias, **params):
    a = {"field": field, "op": op, "alias": alias}
    if params:
        a["params"] = params
    return a


def avg_rows(rows, s, c, alias):
    for r in rows:
        r[alias] = None if not r[c] else Fraction(r[s], r[c])
        # r[alias] is already a Fraction of cents
    return rows


# ============================= 1. parent-only aggregation (no arrays) ==========
rows = q("""SELECT dept, SUM(salary_c) s, COUNT(salary_c) c, MIN(salary_c) mn, MAX(salary_c) mx,
                   COUNT(*) n, COUNT(DISTINCT city) dc, COUNT(city) cc
            FROM customer GROUP BY dept""")
for r in rows:
    r["avg_sal"] = None if not r["c"] else Fraction(r["s"], r["c"])
    r["tot_sal"], r["min_sal"], r["max_sal"], r["n_rows"], r["d_city"], r["n_city"] = r["s"], r["mn"], r["mx"], r["n"], r["dc"], r["cc"]
add("parent/group-by-dept",
    {"groupBy": ["dept"], "aggregations": [
        agg("salary", "sum", "tot_sal"), agg("salary", "avg", "avg_sal"), agg("salary", "min", "min_sal"),
        agg("salary", "max", "max_sal"), agg("name", "count_rows", "n_rows"),
        agg("city", "count_distinct", "d_city"), agg("city", "count", "n_city")]},
    rows, [("dept", "dept")], ["tot_sal", "avg_sal", "min_sal", "max_sal"], ["n_rows", "d_city", "n_city"],
    note="SUM/AVG/MIN/MAX ignore NULL salary; COUNT(col) ignores NULL; count_distinct ignores NULL")

rows = q("SELECT SUM(salary_c) tot, COUNT(*) n, MAX(salary_c) mx FROM customer")
add("parent/no-group", {"aggregations": [agg("salary", "sum", "tot"), agg("id", "count", "n"), agg("salary", "max", "mx")]},
    rows, [], ["tot", "mx"], ["n"])

rows = q("SELECT SUM(salary_c) tot, MAX(salary_c) mx, COUNT(salary_c) n FROM customer WHERE dept='NoSuchDept'")
add("parent/empty-set-no-group",
    {"where": {"dept": {"$eq": "NoSuchDept"}}, "aggregations": [agg("salary", "sum", "tot"), agg("salary", "max", "mx"), agg("salary", "count", "n")]},
    rows, [], ["tot", "mx"], ["n"],
    note="SQL: SUM/MAX over zero rows is NULL, COUNT is 0 (a single row is still returned)")

# ============================= 2. WHERE operators =============================
def where_case(name, where, sql_where, params=(), known="", note=""):
    rows = q("SELECT dept, COUNT(*) n, SUM(salary_c) s FROM customer WHERE %s GROUP BY dept" % sql_where, params)
    for r in rows:
        r["tot"] = r["s"]
    add(name, {"where": where, "groupBy": ["dept"], "aggregations": [agg("id", "count_rows", "n"), agg("salary", "sum", "tot")]},
        rows, [("dept", "dept")], ["tot"], ["n"], known=known, note=note)

where_case("where/eq", {"dept": {"$eq": "IT"}}, "dept = 'IT'")
where_case("where/in", {"dept": {"$in": ["IT", "Risk"]}}, "dept IN ('IT','Risk')")
where_case("where/gte-lt-and", {"salary": {"$gte": 20000, "$lt": 60000}}, "salary_c >= 2000000 AND salary_c < 6000000")
where_case("where/between", {"salary": {"$between": [15000, 50000]}}, "salary_c BETWEEN 1500000 AND 5000000")
where_case("where/contains", {"name": {"$contains": "cust1"}}, "name LIKE '%cust1%'")
where_case("where/null", {"city": {"$null": True}}, "city IS NULL")
where_case("where/notnull", {"city": {"$notnull": True}}, "city IS NOT NULL")
where_case("where/multi-field", {"dept": {"$eq": "IT"}, "city": {"$eq": "Jakarta"}}, "dept='IT' AND city='Jakarta'")
where_case("where/ne-excludes-null", {"city": {"$ne": "Jakarta"}}, "city <> 'Jakarta'",
           known="SQL: NULL <> 'Jakarta' is UNKNOWN so NULL rows are excluded; gator $ne keeps null/missing rows",
           note="three-valued logic")
where_case("where/nin-excludes-null", {"city": {"$nin": ["Jakarta", "Bandung"]}}, "city NOT IN ('Jakarta','Bandung')",
           known="SQL: NULL NOT IN (...) is UNKNOWN so NULL rows are excluded; gator $nin keeps null/missing rows",
           note="three-valued logic")
where_case("where/gt-null-salary", {"salary": {"$gt": 0}}, "salary_c > 0", note="NULL salary and salary 0 are not > 0")

# ============================= 3. standard mode: per customer over loans ======
base = """FROM customer c LEFT JOIN loan l ON l.customer_id = c.id %s GROUP BY c.name"""
rows = q("""SELECT c.name name, SUM(l.outstanding_c) s, COUNT(l.outstanding_c) cn, MIN(l.outstanding_c) mn,
                   MAX(l.outstanding_c) mx, COUNT(l.id) n_loans, COUNT(DISTINCT l.product_type) n_prod,
                   COUNT(l.id) rows_ FROM customer c LEFT JOIN loan l ON l.customer_id=c.id GROUP BY c.name""")
for r in rows:
    r["tot_os"], r["min_os"], r["max_os"] = r["s"], r["mn"], r["mx"]
    r["avg_os"] = None if not r["cn"] else Fraction(r["s"], r["cn"])
    r["cnt_os"] = r["cn"]
add("loans/per-customer-all-ops",
    {"groupBy": ["name"], "aggregations": [
        agg("loans.outstanding", "sum", "tot_os"), agg("loans.outstanding", "avg", "avg_os"),
        agg("loans.outstanding", "min", "min_os"), agg("loans.outstanding", "max", "max_os"),
        agg("loans.outstanding", "count", "cnt_os"), agg("loans.id", "count", "n_loans"),
        agg("loans.product_type", "count_distinct", "n_prod")]},
    rows, [("name", "name")], ["tot_os", "avg_os", "min_os", "max_os"], ["cnt_os", "n_loans", "n_prod"],
    note="LEFT JOIN semantics: customers without loans stay; SUM/MIN/MAX/AVG NULL, COUNT 0; NULL outstanding ignored")

rows = q("""SELECT c.dept dept, SUM(l.outstanding_c) s, COUNT(l.outstanding_c) cn, COUNT(l.id) n
            FROM customer c LEFT JOIN loan l ON l.customer_id=c.id GROUP BY c.dept""")
for r in rows:
    r["tot_os"] = r["s"]
    r["avg_os"] = None if not r["cn"] else Fraction(r["s"], r["cn"])
    r["n_loans"] = r["n"]
add("loans/weighted-avg-by-dept",
    {"groupBy": ["dept"], "aggregations": [agg("loans.outstanding", "avg", "avg_os"), agg("loans.outstanding", "sum", "tot_os"), agg("loans.id", "count", "n_loans")]},
    rows, [("dept", "dept")], ["tot_os", "avg_os"], ["n_loans"],
    note="AVG is over all loans of the group (weighted), not mean of per-customer means")

rows = q("""SELECT SUM(l.outstanding_c) tot, COUNT(l.id) n FROM customer c LEFT JOIN loan l ON l.customer_id=c.id""")
add("loans/global-no-group", {"aggregations": [agg("loans.outstanding", "sum", "tot"), agg("loans.id", "count", "n")]},
    rows, [], ["tot"], ["n"])

# mixed parent + array aggregates in one query: parent measures are counted once per customer
dept_sal = {r["dept"]: r for r in q("SELECT dept, SUM(salary_c) s, COUNT(salary_c) c FROM customer GROUP BY dept")}
dept_loans = q("""SELECT c.dept dept, SUM(l.outstanding_c) s FROM customer c LEFT JOIN loan l ON l.customer_id=c.id GROUP BY c.dept""")
rows = []
for r in dept_loans:
    rows.append({"dept": r["dept"], "tot_sal": dept_sal[r["dept"]]["s"], "tot_os": r["s"]})
add("mixed/parent-and-array-in-standard-mode",
    {"groupBy": ["dept"], "aggregations": [agg("salary", "sum", "tot_sal"), agg("loans.outstanding", "sum", "tot_os")]},
    rows, [("dept", "dept")], ["tot_sal", "tot_os"], [],
    note="salary is summed once per customer (not once per loan)")

# ============================= 4. explode mode (group by array field) =========
def explode_sql(extra_on="", where=""):
    return q("""SELECT c.name name, l.product_type product_type, SUM(l.outstanding_c) s, COUNT(l.outstanding_c) cn,
                       MIN(l.outstanding_c) mn, MAX(l.outstanding_c) mx, COUNT(l.id) n
                FROM customer c LEFT JOIN loan l ON l.customer_id=c.id %s %s
                GROUP BY c.name, l.product_type""" % (extra_on, where))

rows = explode_sql()
for r in rows:
    r["tot_os"], r["min_os"], r["max_os"] = r["s"], r["mn"], r["mx"]
    r["avg_os"] = None if not r["cn"] else Fraction(r["s"], r["cn"])
    r["n_loans"] = r["n"]
add("explode/customer-x-product-with-ghost-rows",
    {"groupBy": ["name", "loans.product_type"], "aggregations": [
        agg("loans.outstanding", "sum", "tot_os"), agg("loans.outstanding", "avg", "avg_os"),
        agg("loans.outstanding", "min", "min_os"), agg("loans.outstanding", "max", "max_os"),
        agg("loans.id", "count", "n_loans")]},
    rows, [("name", "name"), ("loans.product_type", "product_type")], ["tot_os", "avg_os", "min_os", "max_os"], ["n_loans"],
    note="ghost rows = LEFT JOIN: a customer without loans yields (name, NULL) with NULL sums and COUNT 0")

# parent measure inside explode mode: counted once per (customer) not per loan
sal = {r["name"]: r["salary_c"] for r in q("SELECT name, salary_c FROM customer")}
rows = explode_sql()
for r in rows:
    r["salary"] = sal[r["name"]]
    r["tot_os"] = r["s"]
add("explode/parent-measure-counted-once",
    {"groupBy": ["name", "loans.product_type"], "aggregations": [agg("salary", "sum", "salary"), agg("loans.outstanding", "sum", "tot_os")]},
    rows, [("name", "name"), ("loans.product_type", "product_type")], ["salary", "tot_os"], [],
    note="salary of the customer, once per output group, even when the group holds several loans")

# explode by product only (across customers) with parent measure: SQL counts each customer once per product group
rows = q("""SELECT l.product_type product_type, SUM(l.outstanding_c) s, COUNT(l.id) n,
                   (SELECT SUM(salary_c) FROM customer cc WHERE
                       (l.product_type IS NOT NULL AND cc.id IN (SELECT customer_id FROM loan l2 WHERE l2.product_type = l.product_type))
                    OR (l.product_type IS NULL AND NOT EXISTS (SELECT 1 FROM loan l3 WHERE l3.customer_id = cc.id))) sal
            FROM customer c LEFT JOIN loan l ON l.customer_id=c.id GROUP BY l.product_type""")
for r in rows:
    r["tot_os"], r["n_loans"], r["salary"] = r["s"], r["n"], r["sal"]
add("explode/product-only-parent-measure-distinct-customers",
    {"groupBy": ["loans.product_type"], "aggregations": [agg("loans.outstanding", "sum", "tot_os"), agg("loans.id", "count", "n_loans"), agg("salary", "sum", "salary")]},
    rows, [("loans.product_type", "product_type")], ["tot_os", "salary"], ["n_loans"],
    note="expected: each customer's salary once per product group (distinct customers)")

# count_rows over an array field while exploding: ghost rows (parents without elements) hold no element
rows = q("""SELECT l.product_type product_type, COUNT(l.id) n, SUM(l.outstanding_c) s
            FROM customer c LEFT JOIN loan l ON l.customer_id=c.id GROUP BY l.product_type""")
for r in rows:
    r["n_rows"], r["tot_os"] = r["n"], r["s"]
add("explode/count-rows-ignores-ghost-rows",
    {"groupBy": ["loans.product_type"], "aggregations": [agg("loans.outstanding", "count_rows", "n_rows"), agg("loans.outstanding", "sum", "tot_os")]},
    rows, [("loans.product_type", "product_type")], ["tot_os"], ["n_rows"],
    note="the NULL-product group holds only ghost rows: count_rows = 0 elements, sum = NULL")

# explode with parent-level group column that is NOT unique per customer (dept)
sal_rows = q("""SELECT dept, product_type, SUM(salary_c) sal, SUM(os) s FROM (
                  SELECT c.id cid, c.dept dept, c.salary_c salary_c, l.product_type product_type, SUM(l.outstanding_c) os
                  FROM customer c LEFT JOIN loan l ON l.customer_id=c.id GROUP BY c.id, l.product_type)
                GROUP BY dept, product_type""")
for r in sal_rows:
    r["salary"], r["tot_os"] = r["sal"], r["s"]
add("explode/dept-x-product-parent-measure",
    {"groupBy": ["dept", "loans.product_type"], "aggregations": [agg("salary", "sum", "salary"), agg("loans.outstanding", "sum", "tot_os")]},
    sal_rows, [("dept", "dept"), ("loans.product_type", "product_type")], ["salary", "tot_os"], [],
    note="several customers of one dept: each customer's salary once per (dept, product) group")

# ============================= 5. localFilter (LEFT JOIN ... ON) ==============
rows = explode_sql("AND l.status = 'active'")
for r in rows:
    r["tot_os"], r["n_loans"] = r["s"], r["n"]
add("localfilter/active-explode-ghost-when-all-filtered",
    {"localFilter": {"loans": {"loans.status": {"$eq": "active"}}}, "groupBy": ["name", "loans.product_type"],
     "aggregations": [agg("loans.outstanding", "sum", "tot_os"), agg("loans.id", "count", "n_loans")]},
    rows, [("name", "name"), ("loans.product_type", "product_type")], ["tot_os"], ["n_loans"],
    note="filter in the ON clause: customers whose loans are all filtered out still appear (ghost row)")

rows = q("""SELECT c.name name, SUM(l.outstanding_c) s, COUNT(l.id) n FROM customer c
            LEFT JOIN loan l ON l.customer_id=c.id AND l.status='active' AND l.outstanding_c > 1000000 GROUP BY c.name""")
for r in rows:
    r["tot_os"], r["n_loans"] = r["s"], r["n"]
add("localfilter/two-conditions-standard",
    {"localFilter": {"loans": {"loans.status": {"$eq": "active"}, "loans.outstanding": {"$gt": 10000}}}, "groupBy": ["name"],
     "aggregations": [agg("loans.outstanding", "sum", "tot_os"), agg("loans.id", "count", "n_loans")]},
    rows, [("name", "name")], ["tot_os"], ["n_loans"])

rows = q("""SELECT c.dept dept, SUM(l.outstanding_c) s, COUNT(l.id) n FROM customer c
            LEFT JOIN loan l ON l.customer_id=c.id AND l.status IN ('active','closed') GROUP BY c.dept""")
for r in rows:
    r["tot_os"], r["n_loans"] = r["s"], r["n"]
add("localfilter/in-list", {"localFilter": {"loans": {"loans.status": {"$in": ["active", "closed"]}}}, "groupBy": ["dept"],
                            "aggregations": [agg("loans.outstanding", "sum", "tot_os"), agg("loans.id", "count", "n_loans")]},
    rows, [("dept", "dept")], ["tot_os"], ["n_loans"])

# auto-routing of a WHERE on an array field -> element-level filter (LEFT JOIN ON), parent where stays WHERE
rows = q("""SELECT c.dept dept, SUM(l.outstanding_c) s, COUNT(l.id) n FROM customer c
            LEFT JOIN loan l ON l.customer_id=c.id AND l.status='active' WHERE c.dept IN ('IT','Risk') GROUP BY c.dept""")
for r in rows:
    r["tot_os"], r["n_loans"] = r["s"], r["n"]
add("filtermode/auto-routes-array-where-to-local-filter",
    {"where": {"loans.status": {"$eq": "active"}, "dept": {"$in": ["IT", "Risk"]}}, "groupBy": ["dept"],
     "aggregations": [agg("loans.outstanding", "sum", "tot_os"), agg("loans.id", "count", "n_loans")]},
    rows, [("dept", "dept")], ["tot_os"], ["n_loans"],
    note="default (auto) mode: WHERE on loans.* becomes an element filter, dept stays a parent WHERE")

# ============================= 6. three levels: customer -> loan -> payment ===
pay_base = """FROM customer c LEFT JOIN loan l ON l.customer_id=c.id %s LEFT JOIN payment p ON p.loan_id=l.id %s"""
rows = q("""SELECT c.name name, SUM(p.amount_c) s, COUNT(p.id) cn, MIN(p.amount_c) mn, MAX(p.amount_c) mx
            """ + pay_base % ("", "") + " GROUP BY c.name")
for r in rows:
    r["tot_pay"], r["min_pay"], r["max_pay"], r["n_pay"] = r["s"], r["mn"], r["mx"], r["cn"]
    r["avg_pay"] = None if not r["cn"] else Fraction(r["s"], r["cn"])
add("nested/payments-per-customer",
    {"groupBy": ["name"], "aggregations": [
        agg("loans.payments.amount", "sum", "tot_pay"), agg("loans.payments.amount", "avg", "avg_pay"),
        agg("loans.payments.amount", "min", "min_pay"), agg("loans.payments.amount", "max", "max_pay"),
        agg("loans.payments.amount", "count", "n_pay")]},
    rows, [("name", "name")], ["tot_pay", "avg_pay", "min_pay", "max_pay"], ["n_pay"],
    note="two nested arrays: loans[].payments[]; empty/absent arrays at either level give NULL / 0")

rows = q("""SELECT c.dept dept, SUM(p.amount_c) s, COUNT(p.id) cn FROM customer c LEFT JOIN loan l ON l.customer_id=c.id
            LEFT JOIN payment p ON p.loan_id=l.id GROUP BY c.dept""")
for r in rows:
    r["tot_pay"], r["n_pay"] = r["s"], r["cn"]
    r["avg_pay"] = None if not r["cn"] else Fraction(r["s"], r["cn"])
add("nested/payments-weighted-avg-by-dept",
    {"groupBy": ["dept"], "aggregations": [agg("loans.payments.amount", "sum", "tot_pay"), agg("loans.payments.amount", "avg", "avg_pay"), agg("loans.payments.amount", "count", "n_pay")]},
    rows, [("dept", "dept")], ["tot_pay", "avg_pay"], ["n_pay"])

rows = q("""SELECT c.name name, SUM(p.amount_c) s, COUNT(p.id) cn
            FROM customer c LEFT JOIN loan l ON l.customer_id=c.id AND l.status='active'
            LEFT JOIN payment p ON p.loan_id=l.id GROUP BY c.name""")
for r in rows:
    r["tot_pay"], r["n_pay"] = r["s"], r["cn"]
add("nested/payments-of-active-loans-only",
    {"localFilter": {"loans": {"loans.status": {"$eq": "active"}}}, "groupBy": ["name"],
     "aggregations": [agg("loans.payments.amount", "sum", "tot_pay"), agg("loans.payments.amount", "count", "n_pay")]},
    rows, [("name", "name")], ["tot_pay"], ["n_pay"],
    note="a filter on the outer array also restricts the inner array")

rows = q("""SELECT c.name name, l.product_type product_type, SUM(p.amount_c) s, COUNT(p.id) cn
            FROM customer c LEFT JOIN loan l ON l.customer_id=c.id LEFT JOIN payment p ON p.loan_id=l.id
            GROUP BY c.name, l.product_type""")
for r in rows:
    r["tot_pay"], r["n_pay"] = r["s"], r["cn"]
add("nested/explode-loans-aggregate-payments",
    {"groupBy": ["name", "loans.product_type"], "aggregations": [agg("loans.payments.amount", "sum", "tot_pay"), agg("loans.payments.amount", "count", "n_pay")]},
    rows, [("name", "name"), ("loans.product_type", "product_type")], ["tot_pay"], ["n_pay"],
    note="group by an outer array field while aggregating the inner array")

rows = q("""SELECT c.name name, SUM(p.amount_c) s, COUNT(p.id) cn
            FROM customer c LEFT JOIN loan l ON l.customer_id=c.id
            LEFT JOIN payment p ON p.loan_id=l.id AND p.amount_c > 100000 GROUP BY c.name""")
for r in rows:
    r["tot_pay"], r["n_pay"] = r["s"], r["cn"]
add("nested/local-filter-on-inner-array",
    {"localFilter": {"loans.payments": {"loans.payments.amount": {"$gt": 1000}}}, "groupBy": ["name"],
     "aggregations": [agg("loans.payments.amount", "sum", "tot_pay"), agg("loans.payments.amount", "count", "n_pay")]},
    rows, [("name", "name")], ["tot_pay"], ["n_pay"])

# ============================= 7. history / window operators ==================
def hist_rows(n, expr):
    """per-customer value from dpd_hist restricted to the last n positions of each loan."""
    return q("""SELECT c.name name, %s FROM customer c LEFT JOIN loan l ON l.customer_id=c.id
                LEFT JOIN dpd_hist h ON h.loan_id=l.id
                  AND h.idx > (SELECT MAX(idx) FROM dpd_hist x WHERE x.loan_id=h.loan_id) - %d
                GROUP BY c.name""" % (expr, n))

rows = hist_rows(6, "MAX(h.dpd) w6, MIN(h.dpd) m6, SUM(h.dpd) s6")
for r in rows:
    r["worst6"], r["min6"], r["sum6"] = r["w6"], r["m6"], r["s6"]
add("window/worst-min-sum-last-6",
    {"groupBy": ["name"], "aggregations": [
        agg("loans.dpd_hist", "worst_last_n", "worst6", n=6), agg("loans.dpd_hist", "min_last_n", "min6", n=6),
        agg("loans.dpd_hist", "sum_last_n", "sum6", n=6)]},
    rows, [("name", "name")], [], ["worst6", "min6", "sum6"],
    note="window = last N positions of each loan's history; NULL history values are ignored; "
         "customers without history get NULL")

rows = hist_rows(3, "MAX(h.dpd) w3")
for r in rows:
    r["worst3"] = r["w3"]
add("window/worst-last-3", {"groupBy": ["name"], "aggregations": [agg("loans.dpd_hist", "worst_last_n", "worst3", n=3)]},
    rows, [("name", "name")], [], ["worst3"])

rows = hist_rows(24, "MAX(h.dpd) w")
for r in rows:
    r["worst_all"] = r["w"]
add("window/n-larger-than-history", {"groupBy": ["name"], "aggregations": [agg("loans.dpd_hist", "worst_last_n", "worst_all", n=24)]},
    rows, [("name", "name")], [], ["worst_all"], note="N larger than the history uses the whole history")

# ever_has_last_n / count_last_n: per loan "has value >= 31 within the last 3", then aggregated over the loans
rows = q("""SELECT c.name name,
              COALESCE(MAX(hit), 0) ever, COALESCE(SUM(hit), 0) cnt
            FROM customer c LEFT JOIN (
              SELECT l.id lid, l.customer_id cid,
                     MAX(CASE WHEN h.dpd >= 31 THEN 1 ELSE 0 END) hit
              FROM loan l JOIN dpd_hist h ON h.loan_id=l.id
                AND h.idx > (SELECT MAX(idx) FROM dpd_hist x WHERE x.loan_id=h.loan_id) - 3
              GROUP BY l.id) t ON t.cid=c.id GROUP BY c.name""")
for r in rows:
    r["ever_bad"], r["n_bad"] = r["ever"], r["cnt"]
add("window/ever-has-and-count-last-n",
    {"groupBy": ["name"], "aggregations": [
        agg("loans.dpd_hist", "ever_has_last_n", "ever_bad", n=3, value=31, comparator="$gte"),
        agg("loans.dpd_hist", "count_last_n", "n_bad", n=3, value=31, comparator="$gte")]},
    rows, [("name", "name")], [], ["ever_bad", "n_bad"],
    note="ever_has = 1 if any loan has a matching value in its last N; count_last_n = number of such loans")

rows = q("""SELECT c.name name, COUNT(l.id) n_new FROM customer c LEFT JOIN loan l ON l.customer_id=c.id
            AND l.open_date >= '2025-10-30' AND l.open_date <= '2026-04-30' GROUP BY c.name""")
add("window/count-date-last-n-6-months",
    {"groupBy": ["name"], "aggregations": [agg("loans.open_date", "count_date_last_n", "n_new", n=6, unit="month", ref_date=REF)]},
    rows, [("name", "name")], [], ["n_new"], note="loans opened within 6 months before 2026-04-30 (inclusive)")

rows = q("""SELECT c.name name, MAX(l.outstanding_c) mx, SUM(l.outstanding_c) s FROM customer c LEFT JOIN loan l ON l.customer_id=c.id
            AND l.open_date >= '2025-04-30' AND l.open_date <= '2026-04-30' GROUP BY c.name""")
for r in rows:
    r["max_recent"], r["sum_recent"] = r["mx"], r["s"]
add("window/date-field-on-max-and-sum",
    {"groupBy": ["name"], "aggregations": [
        agg("loans.outstanding", "max", "max_recent", date_field="open_date", n=12, unit="month", ref_date=REF),
        agg("loans.outstanding", "sum", "sum_recent", date_field="open_date", n=12, unit="month", ref_date=REF)]},
    rows, [("name", "name")], ["max_recent", "sum_recent"], [],
    note="date_field restricts which array elements enter the aggregate (12 months before 2026-04-30)")

# ============================= 8. counting flavours ===========================
rows = q("""SELECT c.name name, COUNT(l.id) rows_, COUNT(l.outstanding_c) os_, COUNT(l.id) loans_
            FROM customer c LEFT JOIN loan l ON l.customer_id=c.id GROUP BY c.name""")
for r in rows:
    r["n_rows"], r["n_os"], r["n_loans"] = r["rows_"], r["os_"], r["loans_"]
add("count/count-vs-count-rows",
    {"groupBy": ["name"], "aggregations": [agg("loans.outstanding", "count_rows", "n_rows"), agg("loans.outstanding", "count", "n_os"), agg("loans.id", "count", "n_loans")]},
    rows, [("name", "name")], [], ["n_rows", "n_os", "n_loans"],
    note="count_rows = number of array elements even when the field is NULL (COUNT of the element key); "
         "count = COUNT(col), ignoring NULL. A customer without loans has 0 elements (SQL COUNT(*) over the "
         "LEFT JOIN would report 1 for the ghost row, which is not a loan)")

# ============================= 9. combinations ================================
rows = q("""SELECT c.name name, l.product_type product_type, MAX(h.dpd) w3 FROM customer c LEFT JOIN loan l ON l.customer_id=c.id
            LEFT JOIN dpd_hist h ON h.loan_id=l.id AND h.idx > (SELECT MAX(idx) FROM dpd_hist x WHERE x.loan_id=h.loan_id) - 3
            GROUP BY c.name, l.product_type""")
for r in rows:
    r["worst3"] = r["w3"]
add("combo/explode-with-window-op",
    {"groupBy": ["name", "loans.product_type"], "aggregations": [agg("loans.dpd_hist", "worst_last_n", "worst3", n=3)]},
    rows, [("name", "name"), ("loans.product_type", "product_type")], [], ["worst3"])

rows = q("""SELECT c.name name, SUM(p.amount_c) s, COUNT(p.id) cn FROM customer c
            LEFT JOIN loan l ON l.customer_id=c.id LEFT JOIN payment p ON p.loan_id=l.id AND p.amount_c > 100000 GROUP BY c.name""")
for r in rows:
    r["tot_pay"], r["n_pay"] = r["s"], r["cn"]
add("filtermode/auto-routes-nested-array-where",
    {"where": {"loans.payments.amount": {"$gt": 1000}}, "groupBy": ["name"],
     "aggregations": [agg("loans.payments.amount", "sum", "tot_pay"), agg("loans.payments.amount", "count", "n_pay")]},
    rows, [("name", "name")], ["tot_pay"], ["n_pay"], note="WHERE on an inner-array field is routed to an inner-array element filter")

rows = q("""SELECT c.name name, SUM(p.amount_c) s, COUNT(p.id) cn FROM customer c
            LEFT JOIN loan l ON l.customer_id=c.id AND l.status='active' LEFT JOIN payment p ON p.loan_id=l.id AND p.amount_c > 100000 GROUP BY c.name""")
for r in rows:
    r["tot_pay"], r["n_pay"] = r["s"], r["cn"]
add("combo/filters-on-both-levels",
    {"localFilter": {"loans": {"loans.status": {"$eq": "active"}}, "loans.payments": {"loans.payments.amount": {"$gt": 1000}}}, "groupBy": ["name"],
     "aggregations": [agg("loans.payments.amount", "sum", "tot_pay"), agg("loans.payments.amount", "count", "n_pay")]},
    rows, [("name", "name")], ["tot_pay"], ["n_pay"])

rows = q("""SELECT c.dept dept, COUNT(DISTINCT l.product_type) kinds, COUNT(l.id) n, MAX(l.outstanding_c) mx
            FROM customer c LEFT JOIN loan l ON l.customer_id=c.id AND l.status != 'written_off'
            WHERE c.segment IS NOT NULL AND c.salary_c >= 1000000 GROUP BY c.dept""")
for r in rows:
    r["n_kinds"], r["n_loans"], r["max_os"] = r["kinds"], r["n"], r["mx"]
add("combo/where-localfilter-group-all-ops",
    {"where": {"segment": {"$notnull": True}, "salary": {"$gte": 10000}, "loans.status": {"$ne": "written_off"}}, "groupBy": ["dept"],
     "aggregations": [agg("loans.product_type", "count_distinct", "n_kinds"), agg("loans.id", "count", "n_loans"), agg("loans.outstanding", "max", "max_os")]},
    rows, [("dept", "dept")], ["max_os"], ["n_kinds", "n_loans"],
    note="parent WHERE + auto-routed loan filter ($ne on a non-null column behaves like SQL)")

# =============================================================================
with open(os.path.join(HERE, "data.json"), "w") as f:
    f.write(export() + "\n")
with open(os.path.join(HERE, "cases.json"), "w") as f:
    json.dump({"reference_date": REF, "cases": cases}, f, indent=1)
    f.write("\n")
print("customers=%d loans=%d payments=%d cases=%d" % (
    len(customers), db.execute("select count(*) from loan").fetchone()[0],
    db.execute("select count(*) from payment").fetchone()[0], len(cases)))
