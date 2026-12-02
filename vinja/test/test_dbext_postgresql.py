from decimal import Decimal
from pathlib import Path
import runpy
import sys
import types
import unittest
from unittest import mock


REPO = Path(__file__).resolve().parents[2]


class PostgresqlTests(unittest.TestCase):
    def setUp(self):
        self.vim = types.ModuleType("vim")
        self.vim.eval = mock.Mock(return_value="1")
        self.vim.command = mock.Mock()
        with mock.patch.dict(sys.modules, vim=self.vim):
            module = runpy.run_path(str(REPO / "vinja/python/dbext.py"))
        self.db = module["Dbext"]()
        self.util = module["QueryUtil"]
        self.completion = module["SzDbCompletion"]
        self.scope = self.db.query.__globals__
        self.scope["dbext"] = self.db
        self.visual = mock.Mock(return_value='public."Order"')
        self.scope["MiscUtil"] = types.SimpleNamespace(displayWidth=len, getVisualBlock=self.visual)
        self.output = self.scope["output"] = mock.Mock()
        patcher = mock.patch.object(type(self.db), "getOutputBuffer", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.profile = dict(servertype="postgresql", host="localhost", user="app",
                            password="test-only", database="appdb")
        self.db.getDbOption = mock.Mock(return_value=self.profile)
        self.conn = mock.Mock()
        self.cursor = self.conn.cursor.return_value
        self.cursor.description = [("value", 23)]
        self.cursor.fetchmany.return_value = [(1,)]
        self.driver = types.ModuleType("psycopg")
        self.driver.connect = mock.Mock(return_value=self.conn)
        patcher = mock.patch.dict(sys.modules, psycopg=self.driver)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_connection_options_defaults_and_ssl(self):
        self.db.createConn(self.profile)
        self.driver.connect.assert_called_once_with(host="localhost", port=5432,
                                                   user="app", password="test-only", dbname="appdb")
        self.profile.update(port="6543", sslmode="verify-full")
        self.profile.pop("database")
        self.db.createConn(self.profile)
        self.assertEqual(6543, self.driver.connect.call_args.kwargs["port"])
        self.assertEqual("postgres", self.driver.connect.call_args.kwargs["dbname"])
        self.assertEqual("verify-full", self.driver.connect.call_args.kwargs["sslmode"])

    def test_queries_reuse_connection_return_types_and_limit_rows(self):
        self.assertEqual((["value"], [(1,)]), self.db.query("SELECT 1"))
        self.assertEqual((["value"], [(1,)], [23]), self.db.query("SELECT 1", returnColType=True))
        self.driver.connect.assert_called_once()
        self.cursor.fetchmany.assert_called_with(5000)
        self.assertEqual(2, self.conn.commit.call_count)
        self.assertEqual(2, self.cursor.close.call_count)

    def test_profile_change_closes_old_connection_and_reconnects(self):
        self.db.query("SELECT 1")
        self.profile["database"] = "otherdb"
        self.db.query("SELECT 1")
        self.conn.close.assert_called_once()
        self.assertEqual(2, self.driver.connect.call_count)
        self.assertEqual("otherdb", self.driver.connect.call_args.kwargs["dbname"])

    def test_failure_rolls_back_and_next_query_succeeds(self):
        self.cursor.execute.side_effect = [RuntimeError("syntax error"), None]
        self.assertEqual((None, "syntax error", []), self.db.query("broken", returnColType=True))
        self.conn.rollback.assert_called_once()
        self.assertEqual((["value"], [(1,)]), self.db.query("SELECT 1"))
        self.driver.connect.assert_called_once()

    def test_fetch_and_commit_failures_roll_back(self):
        for operation in (self.cursor.fetchmany, self.conn.commit):
            with self.subTest(operation=operation):
                operation.side_effect = RuntimeError("failed")
                self.assertEqual((None, "failed"), self.db.query("SELECT 1"))
                operation.side_effect = None
        self.assertEqual(2, self.conn.rollback.call_count)
        self.assertEqual(2, self.cursor.close.call_count)

    def test_failed_rollback_discards_connection(self):
        self.cursor.execute.side_effect = RuntimeError("connection lost")
        self.conn.rollback.side_effect = RuntimeError("connection lost")
        self.assertEqual((None, "connection lost"), self.db.query("SELECT 1"))
        self.assertEqual({}, self.scope["conn_pool"])
        self.assertEqual({}, self.scope["conn_profiles"])
        self.conn.close.assert_called_once()
        self.cursor.close.assert_called_once()

    def test_completion_escapes_apostrophes_for_vim(self):
        with mock.patch.object(self.completion, "getCompleList", return_value=['"owner\'s notes"']):
            self.completion.completion(0, "owner")
        self.vim.command.assert_called_once_with('let g:SzCompletionResult = [\'"owner\'\'s notes"\']')

    def test_connection_failure_is_reported(self):
        self.driver.connect.side_effect = RuntimeError("connection refused")
        self.assertEqual((None, "connection refused"), self.db.query("SELECT 1"))
        self.assertEqual({}, self.scope["conn_pool"])

    def test_use_is_rejected_without_connecting_or_changing_status(self):
        columns, message = self.db.query("  USE otherdb;")
        self.assertIsNone(columns)
        self.assertIn("select a db.conf profile", message)
        self.assertEqual("none", self.db.dbname)
        self.driver.connect.assert_not_called()
        self.vim.command.assert_not_called()

    def test_dml_reports_affected_rows(self):
        self.cursor.description = None
        self.cursor.rowcount = 3
        self.assertEqual(([], ["affected 3 rows."]), self.db.query("UPDATE users SET active = true"))
        self.conn.commit.assert_called_once()

    def test_table_listing_renders_and_parameterizes_filter(self):
        self.cursor.description = [("table_name", 25)]
        self.cursor.fetchmany.return_value = [('public."Order"',)]
        self.util.queryTables()
        self.assertIn('public."Order"', "\n".join(self.output.call_args.args[0]))
        self.util.queryTablesByName("owner's")
        sql, params = self.cursor.execute.call_args.args
        self.assertIn("ILIKE %s", sql)
        self.assertNotIn("owner's", sql)
        self.assertEqual(("%owner's%",), params)

    def test_database_listing_and_schema_completion_avoid_mysql_sql(self):
        self.util.queryDataBases()
        self.assertIn("pg_database", self.cursor.execute.call_args.args[0])
        self.cursor.fetchmany.return_value = [('"Order"',), ("public",)]
        self.assertEqual(['"Order"', "public"], self.util.getAllTables())
        sql = self.cursor.execute.call_args.args[0]
        self.assertIn("pg_table_is_visible", sql)
        self.assertNotIn("show databases", sql.lower())

    def test_table_and_column_completion_preserve_quoted_names(self):
        self.cursor.fetchmany.return_value = [('"Order"',)]
        self.assertEqual(['"Order"'], self.completion.getTableList('"My.Schema"'))
        self.assertEqual(('"My.Schema"',), self.cursor.execute.call_args.args[1])
        self.cursor.fetchmany.return_value = [('"User ID"',), ('"User ID"',), ("name",)]
        tables = ['"My.Schema"."Order"', "users"]
        self.assertEqual(['"User ID"', "name"], self.completion.getColumnList(tables))
        sql, params = self.cursor.execute.call_args.args
        self.assertIn("to_regclass(t.name)", sql)
        self.assertEqual((tables,), params)
        self.assertEqual([], self.completion.getColumnList([]))

    def test_description_uses_regclass_without_splitting_quoted_name(self):
        self.visual.return_value = 'public."odd;name"'
        self.util.descTable()
        sql, params = self.cursor.execute.call_args.args
        self.assertIn("to_regclass(%s)", sql)
        self.assertEqual(('public."odd;name"',), params)
        self.cursor.execute.assert_called_once()
        self.output.assert_called_once()

    def test_completion_errors_produce_empty_lists(self):
        self.cursor.execute.side_effect = RuntimeError("denied")
        self.assertEqual([], self.completion.getColumnList(["users"]))
        self.assertEqual([], self.completion.getTableList("public"))
        self.assertEqual([], self.util.getAllTables())


class PostgresqlExportTests(unittest.TestCase):
    def setUp(self):
        try:
            import psycopg
        except ImportError:
            self.skipTest("Psycopg 3 is required for SQL adaptation tests")
        vim = types.ModuleType("vim")
        vim.eval = mock.Mock(return_value="1")
        with mock.patch.dict(sys.modules, vim=vim):
            module = runpy.run_path(str(REPO / "vinja/python/dbext.py"))
        self.db = module["Dbext"]()
        self.util = module["QueryUtil"]
        self.scope = self.db.query.__globals__
        self.scope["dbext"] = self.db
        self.visual = mock.Mock(return_value='public."Order"')
        self.scope["MiscUtil"] = types.SimpleNamespace(getVisualBlock=self.visual)
        self.output = self.scope["output"] = mock.Mock()
        self.db.getDbOption = mock.Mock(return_value={"servertype": "postgresql"})
        patcher = mock.patch.object(type(self.db), "getOutputBuffer", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_export_uses_driver_adaptation_and_identifier_quoting(self):
        result = self.db.exportToSqlInternal('public."Order"',
            ['odd"name', "amount", "active", "missing", "data"],
            [("O'Reilly\n", Decimal("1.20"), True, None, {"name": "test"})],
            [25, 1700, 16, 25, 3802])[0]
        self.assertIn('insert into public."Order" ("odd""name"', result)
        self.assertIn("O''Reilly\n", result)
        self.assertIn("1.20, true, NULL", result)
        self.assertIn("::jsonb", result)
        self.assertNotIn("`", result)

    def test_export_entry_preserves_schema_qualified_table(self):
        self.visual.return_value = 'SELECT * FROM "My Schema"."Order"'
        self.db.query = mock.Mock(return_value=(["id"], [(1,)], [23]))
        self.db.exportResultToSQL()
        self.assertIn('insert into "My Schema"."Order"', self.output.call_args.args[0][0])

    def test_failed_export_reports_error(self):
        self.db.query = mock.Mock(return_value=(None, "syntax error", []))
        self.db.exportResultToSQL()
        self.assertEqual("syntax error", self.output.call_args.args[0])

    def test_generate_sql_handles_empty_table_and_quotes_columns(self):
        self.db.query = mock.Mock(side_effect=[
            (["name"], [('public."Order"',)]),
            (["id", "Display Name"], [], [23, 25]),
        ])
        self.util.generateSQL()
        result = self.output.call_args.args[0]
        self.assertIn('insert into public."Order" ("id", "Display Name") values (NULL, NULL)', result)
        self.assertIn('"id" = %s, "Display Name" = %s where <condition>', result)
        self.assertEqual('SELECT * FROM public."Order" LIMIT 1', self.db.query.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
