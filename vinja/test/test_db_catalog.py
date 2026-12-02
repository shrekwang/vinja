import builtins
from pathlib import Path
import runpy
import sqlite3
import tempfile
import unittest
from unittest import mock


REPO = Path(__file__).resolve().parents[2]
CATALOG = REPO / "vinja/python/db_catalog.py"


def quoted(name, quote='"'):
    return quote + name.replace(quote, quote * 2) + quote


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.module = runpy.run_path(str(CATALOG))
        self.connect = mock.Mock()
        self.catalog = self.module["Catalog"](self.connect)
        self.temp = tempfile.TemporaryDirectory(prefix="vinja-catalog-", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "catalog #?.sqlite"
        self.profile = {"servertype": "sqlite", "file": str(self.path)}
        self.table = 'literal.dot"quote`tick\nsemi;colon'
        self.column = 'column.dot"quote\n;'
        self.view = 'view.dot"quote\n;'
        with sqlite3.connect(self.path) as conn:
            conn.execute("CREATE TABLE %s (%s TEXT NOT NULL, id INTEGER PRIMARY KEY)" %
                         (quoted(self.table), quoted(self.column)))
            conn.executemany("INSERT INTO %s VALUES (?, ?)" % quoted(self.table),
                             [("row;%s" % i, i) for i in range(125)])
            conn.execute("CREATE VIEW %s AS SELECT * FROM %s" %
                         (quoted(self.view), quoted(self.table)))
        conn.close()

    def remote(self, engine):
        profile = dict(servertype=engine, host="unused", user="test",
                       password="test-only", database="database.'`\n;name")
        conn = mock.Mock(spec=["cursor", "close"])
        cursor = mock.Mock(spec=["execute", "description", "fetchall", "close"])
        cursor.description = [("name",)]
        cursor.fetchall.return_value = [('raw.name"\n;',)]
        conn.cursor.return_value = cursor
        self.connect.return_value = conn
        return profile, conn, cursor

    def test_import_and_sqlite_catalog_never_access_editor_or_editor_connector(self):
        original_import = builtins.__import__

        def import_without_editor(name, *args, **kwargs):
            if name in ("vim", "dbext"):
                self.fail("Catalog accessed editor module %s" % name)
            return original_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=import_without_editor):
            module = runpy.run_path(str(CATALOG))
            catalog = module["Catalog"](self.connect)
            self.assertEqual(sorted([self.table, self.view]), catalog.tables(self.profile))
            self.assertEqual(self.column, catalog.describe(self.profile, self.table)[1][0][0])
        self.connect.assert_not_called()

    def test_identifiers_are_literal_not_split_on_dots_or_statement_characters(self):
        names = ["a.b", 'a"b', "a`b", "a\nb", "a;b", "a'b", "a]; DROP TABLE x;--"]
        for engine in ("sqlite", "mysql", "postgresql"):
            quote = "`" if engine == "mysql" else '"'
            for name in names:
                with self.subTest(engine=engine, name=name):
                    self.assertEqual(quoted(name, quote),
                                     self.module["quote_identifier"](engine, name))
                    profile = dict(servertype=engine, database="db.dot`\n;")
                    schema = 'schema.dot"\n;'
                    namespace = profile["database"] if engine == "mysql" else schema
                    expected = quoted(namespace, quote) + "." + quoted(name, quote)
                    self.assertEqual(expected, self.module["table_name"](profile, name, schema))
                    self.assertEqual("SELECT * FROM %s LIMIT 100;" % expected,
                                     self.module["preview_sql"](profile, name, schema))

    def test_preview_is_bounded_to_100_rows_and_preserves_literal_table(self):
        for name in (self.table, self.view):
            with self.subTest(name=name):
                sql = self.module["preview_sql"](self.profile, name)
                columns, rows = self.catalog.query(self.profile, sql)
                self.assertEqual([self.column, "id"], columns)
                self.assertEqual(100, len(rows))
                self.assertEqual(("row;0", 0), rows[0])
                self.assertEqual(("row;99", 99), rows[-1])
        self.assertEqual(sorted([self.table, self.view]), self.catalog.tables(self.profile))

    def test_sqlite_tables_and_views_and_descriptions_return_raw_names(self):
        self.assertEqual(sorted([self.table, self.view]), self.catalog.tables(self.profile))
        for name in (self.table, self.view):
            with self.subTest(name=name):
                columns, rows = self.catalog.describe(self.profile, name)
                self.assertEqual(["name", "type", "notnull", "dflt_value", "pk"], columns)
                self.assertEqual([self.column, "id"], [row[0] for row in rows])
                self.assertEqual("TEXT", rows[0][1])
        self.assertEqual([], self.catalog.describe(self.profile, "missing';--")[1])

    def test_sqlite_catalog_does_not_hide_user_tables_resembling_internal_prefix(self):
        with sqlite3.connect(self.path) as conn:
            conn.execute('CREATE TABLE "sqliteXnotes" (id INTEGER)')
        conn.close()
        self.assertIn("sqliteXnotes", self.catalog.tables(self.profile))

    def test_sqlite_readonly_missing_file_does_not_create_database(self):
        path = Path(self.temp.name) / "missing.sqlite"
        with self.assertRaises(sqlite3.OperationalError):
            self.catalog.tables(dict(self.profile, file=str(path)))
        self.assertFalse(path.exists())
        self.connect.assert_not_called()

    def test_sqlite_private_memory_is_rejected(self):
        with mock.patch("sqlite3.connect") as connect:
            with self.assertRaisesRegex(ValueError, ":memory:"):
                self.catalog.tables(dict(self.profile, file=":memory:"))
        connect.assert_not_called()
        self.connect.assert_not_called()

    def test_sqlite_readonly_and_timeout_and_closure_on_success_and_error(self):
        original_connect = sqlite3.connect
        for sql, error in (("SELECT 1", None), ("SELECT * FROM missing", "no such table"),
                           ("CREATE TABLE forbidden (id INTEGER)", "readonly")):
            with self.subTest(sql=sql):
                connections = []
                cursors = []

                def connect(*args, **kwargs):
                    real = original_connect(*args, **kwargs)
                    cursor = mock.Mock(wraps=real.cursor())
                    wrapped = mock.Mock(wraps=real)
                    wrapped.cursor.return_value = cursor
                    # DB-API description is populated only after execute.
                    execute = cursor.execute._mock_wraps

                    def run(*args):
                        result = execute(*args)
                        cursor.description = result.description
                        return result

                    cursor.execute.side_effect = run
                    connections.append(wrapped)
                    cursors.append(cursor)
                    return wrapped

                with mock.patch("sqlite3.connect", side_effect=connect) as factory:
                    if error:
                        with self.assertRaisesRegex(sqlite3.OperationalError, error):
                            self.catalog.query(self.profile, sql)
                    else:
                        self.assertEqual((["1"], [(1,)]), self.catalog.query(self.profile, sql))
                factory.assert_called_once_with(self.path.resolve().as_uri() + "?mode=ro",
                                                uri=True, timeout=5)
                connections[0].close.assert_called_once_with()
                cursors[0].close.assert_called_once_with()

    def test_mysql_and_postgres_metadata_names_are_bound_parameters(self):
        schema, table = 'schema."\n;--', "table.'`\n;--"
        for engine in ("mysql", "postgresql"):
            with self.subTest(engine=engine):
                profile, conn, cursor = self.remote(engine)
                namespace = profile["database"] if engine == "mysql" else schema
                self.assertEqual(['raw.name"\n;'], self.catalog.tables(profile, schema))
                sql, params = cursor.execute.call_args.args
                self.assertIn("information_schema.tables", sql)
                self.assertIn("table_schema = %s", sql)
                self.assertEqual((namespace,), params)
                self.assertNotIn(namespace, sql)
                self.assertEqual((["name"], [('raw.name"\n;',)]),
                                 self.catalog.describe(profile, table, schema))
                sql, params = cursor.execute.call_args.args
                self.assertIn("information_schema.columns", sql)
                self.assertIn("table_name = %s", sql)
                self.assertIn("ORDER BY ordinal_position", sql)
                self.assertEqual((namespace, table), params)
                self.assertNotIn(namespace, sql)
                self.assertNotIn(table, sql)
                self.assertEqual(2, cursor.close.call_count)
                self.assertEqual(2, conn.close.call_count)

    def test_postgres_database_and_schema_catalogs_return_raw_names(self):
        profile, conn, cursor = self.remote("postgresql")
        self.assertEqual(['raw.name"\n;'], self.catalog.databases(profile))
        sql, = cursor.execute.call_args.args
        self.assertIn("pg_database", sql)
        self.assertIn("NOT datistemplate", sql)
        self.assertIn("datallowconn", sql)
        self.assertIn("has_database_privilege(datname, 'CONNECT')", sql)
        self.assertEqual(['raw.name"\n;'], self.catalog.schemas(profile))
        sql, = cursor.execute.call_args.args
        self.assertIn("information_schema.schemata", sql)
        self.assertIn("'pg_catalog', 'information_schema'", sql)
        self.assertIn("schema_name !~ '^pg_toast'", sql)
        self.assertIn("ORDER BY schema_name", sql)
        self.assertEqual(2, conn.close.call_count)

    def test_mysql_database_catalog_returns_raw_names(self):
        profile, conn, cursor = self.remote("mysql")
        self.assertEqual(['raw.name"\n;'], self.catalog.databases(profile))
        cursor.execute.assert_called_once_with("SHOW DATABASES")
        cursor.close.assert_called_once_with()
        conn.close.assert_called_once_with()

    def test_remote_timeout_options_are_applied_without_mutating_profile(self):
        for engine in ("mysql", "postgresql"):
            with self.subTest(engine=engine):
                profile, conn, cursor = self.remote(engine)
                profile["options"] = "-c search_path=private"
                original = dict(profile)
                self.catalog.query(profile, "SELECT 1")
                passed = self.connect.call_args.args[0]
                self.assertIsNot(profile, passed)
                self.assertEqual(original, profile)
                if engine == "mysql":
                    self.assertEqual((5, 10, 10), tuple(passed[key] for key in
                                     ("connection_timeout", "read_timeout", "write_timeout")))
                else:
                    self.assertEqual(5, passed["connect_timeout"])
                    self.assertEqual("-c search_path=private -c statement_timeout=10000",
                                     passed["options"])
                conn.close.assert_called_once_with()
                cursor.close.assert_called_once_with()

    def test_remote_resources_close_after_execute_fetch_or_cursor_failure(self):
        for engine in ("mysql", "postgresql"):
            for stage in ("cursor", "execute", "fetchall"):
                with self.subTest(engine=engine, stage=stage):
                    profile, conn, cursor = self.remote(engine)
                    operation = conn.cursor if stage == "cursor" else getattr(cursor, stage)
                    operation.side_effect = RuntimeError("catalog failed")
                    with self.assertRaisesRegex(RuntimeError, "catalog failed"):
                        self.catalog.query(profile, "SELECT %s", ("literal",))
                    conn.close.assert_called_once_with()
                    if stage == "cursor":
                        cursor.close.assert_not_called()
                    else:
                        cursor.close.assert_called_once_with()

    def test_remote_connect_failure_propagates_without_cursor_access(self):
        profile, conn, cursor = self.remote("postgresql")
        self.connect.side_effect = RuntimeError("connection timeout")
        with self.assertRaisesRegex(RuntimeError, "connection timeout"):
            self.catalog.tables(profile, "public")
        conn.cursor.assert_not_called()
        cursor.close.assert_not_called()

    def test_unsupported_engine_does_not_connect(self):
        with self.assertRaisesRegex(ValueError, "oracle"):
            self.catalog.query({"servertype": "oracle"}, "SELECT 1")
        self.connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
