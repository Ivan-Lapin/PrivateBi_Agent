import pytest

from app.services.sql_safety import SqlSafetyError, validate_sql

ALLOWED = {"sales.orders", "sales.customers"}


def _v(sql, dialect="postgres", allowed=ALLOWED, max_rows=10000):
    return validate_sql(sql, dialect=dialect, allowed_tables=allowed, max_rows=max_rows)


def test_select_wrapped_with_limit():
    v = _v("SELECT region, amount FROM sales.orders")
    assert v.tables == ["sales.orders"]
    assert v.final_sql.strip().endswith("LIMIT 10001")
    assert "AS _pbi_q" in v.final_sql
    assert v.root_type == "select"


def test_cte_alias_is_not_a_table():
    v = _v("WITH o AS (SELECT * FROM sales.orders) SELECT * FROM o")
    assert v.tables == ["sales.orders"]


def test_union_allowed():
    v = _v("SELECT region FROM sales.orders UNION ALL SELECT region FROM sales.customers")
    assert set(v.tables) == {"sales.orders", "sales.customers"}
    assert v.root_type == "set_operation"


@pytest.mark.parametrize("sql", [
    "SELECT * FROM sales.orders; DROP TABLE sales.orders",
    "SELECT 1; SELECT 2",
])
def test_multiple_statements_rejected(sql):
    with pytest.raises(SqlSafetyError) as e:
        _v(sql)
    assert e.value.code == "SQL_MULTIPLE_STATEMENTS"


@pytest.mark.parametrize("sql", [
    "DROP TABLE sales.orders",
    "DELETE FROM sales.orders",
    "UPDATE sales.orders SET amount = 0",
    "INSERT INTO sales.orders (order_id) VALUES (1)",
    "CREATE TABLE sales.x (id int)",
])
def test_non_select_rejected(sql):
    with pytest.raises(SqlSafetyError) as e:
        _v(sql)
    assert e.value.code in ("SQL_NOT_SELECT", "SQL_FORBIDDEN")


def test_nested_dml_in_cte_is_forbidden():
    with pytest.raises(SqlSafetyError) as e:
        _v("WITH d AS (DELETE FROM sales.orders RETURNING *) SELECT * FROM d")
    assert e.value.code in ("SQL_FORBIDDEN", "SQL_PARSE_ERROR")


def test_select_into_and_for_update_forbidden():
    for sql in ("SELECT * INTO sales.copy FROM sales.orders",
                "SELECT * FROM sales.orders FOR UPDATE"):
        with pytest.raises(SqlSafetyError) as e:
            _v(sql)
        assert e.value.code == "SQL_FORBIDDEN", sql


def test_table_outside_allowlist_rejected():
    with pytest.raises(SqlSafetyError) as e:
        _v("SELECT * FROM public.users")
    assert e.value.code == "SQL_TABLE_NOT_ALLOWED"


def test_unqualified_table_rejected():
    with pytest.raises(SqlSafetyError) as e:
        _v("SELECT * FROM orders")
    assert e.value.code == "SQL_TABLE_NOT_ALLOWED"


@pytest.mark.parametrize("sql", [
    "SELECT pg_sleep(1)",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT nextval('sales.seq')",
    "SELECT set_config('x', 'y', false)",
])
def test_forbidden_functions_rejected(sql):
    with pytest.raises(SqlSafetyError) as e:
        _v(sql)
    assert e.value.code == "SQL_FORBIDDEN"


def test_duckdb_file_functions_rejected():
    allowed = {"prodazhi_csv", "main.prodazhi_csv"}
    for sql in ("SELECT * FROM read_csv('/etc/passwd')",
                "SELECT * FROM read_parquet('/etc/passwd')"):
        with pytest.raises(SqlSafetyError) as e:
            validate_sql(sql, dialect="duckdb", allowed_tables=allowed, max_rows=100)
        assert e.value.code in ("SQL_FORBIDDEN", "SQL_TABLE_NOT_ALLOWED"), sql


def test_duckdb_table_and_quoted_literal():
    allowed = {"prodazhi_csv"}
    v = validate_sql("SELECT region, sum(amount) AS total FROM prodazhi_csv GROUP BY region",
                     dialect="duckdb", allowed_tables=allowed, max_rows=100)
    assert v.tables == ["prodazhi_csv"]
    assert "LIMIT 101" in v.final_sql
    with pytest.raises(SqlSafetyError):
        validate_sql("SELECT * FROM 'sales.csv'", dialect="duckdb",
                     allowed_tables=allowed, max_rows=100)


def test_extra_forbidden_functions():
    with pytest.raises(SqlSafetyError) as e:
        validate_sql("SELECT custom_fn(1)", dialect="postgres", allowed_tables=ALLOWED,
                     max_rows=10, extra_forbidden=frozenset({"custom_fn"}))
    assert e.value.code == "SQL_FORBIDDEN"
