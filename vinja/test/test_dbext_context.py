import contextlib
import io
import json
from pathlib import Path
import runpy
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest import mock


REPO = Path(__file__).resolve().parents[2]


def quoted(name):
    return '"' + name.replace('"', '""') + '"'


class Buffer(list):
    def __init__(self, line, variables):
        super().__init__([line])
        self.vars = variables


class SessionConnection:
    """Unbuffered MySQL / cancellable ODBC semantics, without a server."""

    def __init__(self, engine, count=1, batches=False):
        self.engine = engine
        self.count = count
        self.batches = batches
        self.database = "original"
        self.unread_result = False
        self._have_next_result = False
        self.closed = False
        self.commits = 0
        self.cursors = []
        self.metadata_error = None

    def cursor(self):
        if self.closed or (self.engine == "mysql" and (self.unread_result or self._have_next_result)):
            raise RuntimeError("Unread result found")
        cursor = SessionCursor(self)
        self.cursors.append(cursor)
        return cursor

    def commit(self):
        if self.engine == "mysql" and (self.unread_result or self._have_next_result):
            raise RuntimeError("Unread result found")
        self.commits += 1

    def close(self):
        self.closed = True


class SessionCursor:
    def __init__(self, connection):
        self.conn = connection
        self.closed = False
        self.fetch_sizes = []
        self.position = 0
        self.rowcount = 7
        self.description = None

    def execute(self, sql, params=None):
        self.sql = sql
        self.metadata = sql in ("SELECT DATABASE()", "SELECT DB_NAME()")
        if self.metadata and self.conn.metadata_error == "execute":
            raise RuntimeError("introspection failed")
        if "USE other" in sql:
            self.conn.database = "other"
        self.description = [("database" if self.metadata else "value", 23)] if sql.startswith("SELECT") else None
        self.count = (0 if self.conn.metadata_error == "empty" else 1) if self.metadata else self.conn.count
        self.conn.unread_result = bool(self.description)
        self.conn._have_next_result = self.conn.batches and not self.metadata
        self.rowcount = 1 if self.metadata else 7

    def fetchmany(self, size):
        self.fetch_sizes.append(size)
        if self.metadata and self.conn.metadata_error == "fetch":
            raise RuntimeError("introspection failed")
        end = min(self.position + size, self.count)
        rows = [(self.conn.database if self.metadata else n,) for n in range(self.position, end)]
        self.position = end
        if len(rows) < size:
            self.conn.unread_result = False
        return rows

    def fetchone(self):
        return self.fetchmany(1)[0]

    def close(self):
        if self.conn.engine == "mysql" and (self.conn.unread_result or self.conn._have_next_result):
            raise RuntimeError("Unread result found")
        self.closed = True
        self.conn.unread_result = False
        self.conn._have_next_result = False


class DbextContextTests(unittest.TestCase):
    def setUp(self):
        self.bufnum = "11"
        self.variables = {}
        self.windows = {}
        self.vim = types.ModuleType("vim")
        self.vim.vars = {}
        self.vim.eval = mock.Mock(side_effect=self.evaluate)
        self.vim.command = mock.Mock(side_effect=self.command)
        self.input = mock.Mock(return_value="0")
        self.vim.Function = mock.Mock(side_effect=lambda name: self.input if name == "input" else None)
        self.vim.error = RuntimeError
        self.vim.current = types.SimpleNamespace()
        self.select_buffer("11")
        with mock.patch.dict(sys.modules, vim=self.vim):
            module = runpy.run_path(str(REPO / "vinja/python/dbext.py"))
        self.db = module["Dbext"]()
        self.util = module["QueryUtil"]
        self.completion = module["SzDbCompletion"]
        self.scope = self.db.query.__globals__
        self.scope["dbext"] = self.db
        self.scope["MiscUtil"] = types.SimpleNamespace(displayWidth=len)
        self.scope["VinjaConf"] = types.SimpleNamespace(getDataHome=lambda: "/tmp/unused-vinja-conf")
        self.output = self.scope["output"] = mock.Mock()
        self.db.loadConf = mock.Mock(side_effect=AssertionError("Unexpected config access"))
        self.temp = tempfile.TemporaryDirectory(prefix="vinja-dbext-context-", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.db.close_all)
        self.profiles = []
        self.tables = ['first.dot"name;\n', 'second.dot"name;\n']
        self.columns = ['first.column";\n', 'second.column";\n']
        for index in range(2):
            path = Path(self.temp.name) / ("database%s.sqlite" % index)
            with sqlite3.connect(path) as conn:
                conn.execute("CREATE TABLE %s (%s TEXT)" %
                             (quoted(self.tables[index]), quoted(self.columns[index])))
                conn.execute("INSERT INTO %s VALUES (?)" % quoted(self.tables[index]),
                             ("value;%s" % index,))
                conn.execute("CREATE VIEW %s AS SELECT * FROM %s" %
                             (quoted("view%s" % index), quoted(self.tables[index])))
            conn.close()
            self.profiles.append(dict(servertype="sqlite", file=str(path)))

    def select_buffer(self, number, line=""):
        self.bufnum = str(number)
        self.variables.setdefault(self.bufnum, {})
        window = self.windows.setdefault(self.bufnum,
                                        types.SimpleNamespace(options={}, cursor=(1, 0)))
        window.cursor = (1, len(line))
        self.vim.current.window = window
        self.vim.current.buffer = Buffer(line, self.variables[self.bufnum])

    def evaluate(self, expression):
        if expression == "bufnr('%')":
            return self.bufnum
        if expression == "&encoding":
            return "utf-8"
        variables = self.variables[self.bufnum]
        if expression.startswith("exists('b:"):
            return "1" if expression[10:-2] in variables else "0"
        if expression.startswith("b:"):
            return variables[expression[2:]]
        raise AssertionError("Unexpected vim.eval: " + expression)

    def command(self, command):
        variables = self.variables[self.bufnum]
        if command.startswith("unlet"):
            for variable in command.split()[1:]:
                variables.pop(variable.removeprefix("b:"), None)
        elif command != "redraw!" and not command.startswith("let g:SzCompletionResult = "):
            raise AssertionError("Unexpected vim.command: " + command)

    def bind_sqlite(self, index, bufnum):
        self.select_buffer(bufnum)
        self.db.bindProfile(self.profiles[index])
        return self.db.query("SELECT * FROM %s" % quoted(self.tables[index]))

    def mock_connection(self, value=1):
        conn = mock.Mock(spec=["cursor", "close", "commit", "rollback"])
        cursor = mock.Mock(spec=["execute", "description", "fetchmany", "fetchone",
                                 "nextset", "close", "rowcount"])
        cursor.description = [("value", 23)]
        def execute(sql, *args):
            if sql in ("SELECT DATABASE()", "SELECT DB_NAME()"):
                cursor.fetchmany.side_effect = lambda size: [cursor.fetchone()] if cursor.fetchone.return_value else []
            else:
                cursor.fetchmany.side_effect = iter([[(value,)], []])
        cursor.execute.side_effect = execute
        cursor.fetchone.return_value = ("original",)
        cursor.nextset.return_value = None
        cursor.rowcount = 0
        conn.cursor.return_value = cursor
        return conn, cursor

    def test_bound_profiles_are_copied_on_input_and_output_and_clear_old_selection(self):
        self.variables["11"].update(connection_parameter="stale", profile_index="3")
        profile = dict(self.profiles[0])
        self.db.bindProfile(profile)
        profile["file"] = "changed-after-binding"
        returned = self.db.getDbOption()
        self.assertEqual(self.profiles[0], returned)
        returned["file"] = "changed-after-reading"
        self.assertEqual(self.profiles[0], self.db.getDbOption())
        self.assertEqual({}, self.variables["11"])
        self.assertIn(self.profiles[0]["file"], self.vim.current.window.options["statusline"])
        self.db.loadConf.assert_not_called()

    def test_query_profile_and_completion_are_isolated_by_buffer(self):
        for index, bufnum in enumerate(("11", "22")):
            self.assertEqual(([self.columns[index]], [("value;%s" % index,)]),
                             self.bind_sqlite(index, bufnum))
        self.assertIsNot(self.scope["conn_pool"]["11"], self.scope["conn_pool"]["22"])
        for index, bufnum in ((0, "11"), (1, "22"), (0, "11")):
            with self.subTest(buffer=bufnum):
                self.select_buffer(bufnum)
                self.assertEqual(self.profiles[index], self.db.getDbOption())
                self.assertEqual(sorted([quoted(self.tables[index]), quoted("view%s" % index)]),
                                 self.util.getAllTables())
                self.assertEqual([quoted(self.columns[index])],
                                 self.completion.getColumnList([quoted(self.tables[index])]))
                self.assertEqual([], self.completion.getColumnList([quoted(self.tables[1-index])]))
        self.db.loadConf.assert_not_called()

    def test_repeated_run_app_resets_only_current_connection(self):
        self.bind_sqlite(0, "11")
        self.bind_sqlite(1, "22")
        pool = self.scope["conn_pool"]
        connections = dict(pool)
        self.db.loadConf.side_effect = None
        self.db.loadConf.return_value = [self.profiles[1]]
        with contextlib.redirect_stdout(io.StringIO()):
            self.db.runApp()
            self.db.runApp()
        self.assertIs(pool, self.scope["conn_pool"])
        self.assertEqual({"11": connections["11"]}, pool)
        with self.assertRaises(sqlite3.ProgrammingError):
            connections["22"].execute("SELECT 1")
        self.assertEqual(self.profiles[1], self.db.getDbOption())
        self.assertEqual(([self.columns[1]], [("value;1",)]),
                         self.db.query("SELECT * FROM %s" % quoted(self.tables[1])))
        self.select_buffer("11")
        self.assertEqual(self.profiles[0], self.db.getDbOption())
        self.assertEqual((1,), connections["11"].execute("SELECT 1").fetchone())

    def test_switching_bound_profile_closes_only_targeted_connection(self):
        self.bind_sqlite(0, "11")
        self.bind_sqlite(1, "22")
        first, second = (self.scope["conn_pool"][key] for key in ("11", "22"))
        self.select_buffer("11")
        self.db.bindProfile(self.profiles[1])
        with self.assertRaises(sqlite3.ProgrammingError):
            first.execute("SELECT 1")
        self.assertIs(second, self.scope["conn_pool"]["22"])
        self.assertEqual((1,), second.execute("SELECT 1").fetchone())
        self.assertEqual(([self.columns[1]], [("value;1",)]),
                         self.db.query("SELECT * FROM %s" % quoted(self.tables[1])))
        self.assertIsNot(second, self.scope["conn_pool"]["11"])

    def test_query_profile_switch_closes_only_targeted_connection(self):
        self.bind_sqlite(0, "11")
        self.bind_sqlite(1, "22")
        first, second = (self.scope["conn_pool"][key] for key in ("11", "22"))
        self.select_buffer("11")
        self.scope["bound_profiles"].pop("11")
        self.db.loadConf.side_effect = None
        self.db.loadConf.return_value = [self.profiles[1]]
        self.assertEqual(([self.columns[1]], [("value;1",)]),
                         self.db.query("SELECT * FROM %s" % quoted(self.tables[1])))
        with self.assertRaises(sqlite3.ProgrammingError):
            first.execute("SELECT 1")
        self.assertIs(second, self.scope["conn_pool"]["22"])
        self.assertEqual((1,), second.execute("SELECT 1").fetchone())
        self.assertEqual(self.profiles[1], self.scope["conn_profiles"]["11"])

    def test_rebinding_identical_profile_closes_existing_connection(self):
        self.bind_sqlite(0, "11")
        conn = self.scope["conn_pool"]["11"]
        self.db.bindProfile(dict(self.profiles[0]))
        self.assertNotIn("11", self.scope["conn_pool"])
        self.assertEqual(self.profiles[0], self.db.getDbOption())
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")

    def test_close_buffer_and_close_all_are_idempotent_and_clear_all_context(self):
        conns = []
        for index, number in enumerate(("11", "22")):
            conn, _ = self.mock_connection(index)
            conns.append(conn)
            self.select_buffer(number)
            self.db.bindProfile(self.profiles[index])
            with mock.patch.object(self.db, "createConn", return_value=conn):
                self.db.query("SELECT 1")
        self.select_buffer("33")
        self.db.bindProfile(self.profiles[0])
        self.db.close_buffer(11)
        self.db.close_buffer("11")
        conns[0].close.assert_called_once_with()
        conns[1].close.assert_not_called()
        for mapping in ("conn_pool", "conn_profiles", "bound_profiles"):
            self.assertNotIn("11", self.scope[mapping])
        self.db.close_all()
        self.db.close_all()
        for conn in conns:
            conn.close.assert_called_once_with()
        for mapping in ("conn_pool", "conn_profiles", "bound_profiles"):
            self.assertEqual({}, self.scope[mapping])

    def test_close_all_continues_after_connection_close_error(self):
        first, _ = self.mock_connection()
        second, _ = self.mock_connection()
        first.close.side_effect = RuntimeError("already disconnected")
        self.scope["conn_pool"].update({"11": first, "22": second})
        self.scope["conn_profiles"].update({"11": self.profiles[0], "22": self.profiles[1]})
        self.scope["bound_profiles"].update({"11": self.profiles[0], "22": self.profiles[1]})
        with self.assertLogs(level="WARNING"):
            self.db.close_all()
        self.db.close_all()
        first.close.assert_called_once_with()
        second.close.assert_called_once_with()
        for mapping in ("conn_pool", "conn_profiles", "bound_profiles"):
            self.assertEqual({}, self.scope[mapping])

    def test_successful_quoted_use_tracks_database_only_for_current_buffer(self):
        cases = (("mysql", '`db.dot``tick;\nname`', 'db.dot`tick;\nname'),
                 ("mysql", '"db.dot""quote;name"', 'db.dot"quote;name'),
                 ("mssql", '[db.dot]]bracket;name]', 'db.dot]bracket;name'))
        for engine, identifier, database in cases:
            with self.subTest(engine=engine, identifier=identifier):
                self.db.close_all()
                profile = dict(servertype=engine, host="unused", user="app",
                               password="test-only", database="original")
                first, cursor = self.mock_connection()
                second, _ = self.mock_connection()
                with mock.patch.object(self.db, "createConn", side_effect=[first, second]) as create:
                    for number in ("11", "22"):
                        self.select_buffer(number)
                        self.db.bindProfile(profile)
                        self.db.query("SELECT 1")
                    other_status = self.windows["22"].options["statusline"]
                    self.select_buffer("11")
                    cursor.description = None
                    sql = "/* before */ USE /* database */ %s; -- after" % identifier
                    cursor.fetchone.return_value = (database,)
                    self.assertEqual(([], ["affected 0 rows."]), self.db.query(sql))
                    cursor.execute.assert_any_call(sql)
                    cursor.execute.assert_called_with(
                        "SELECT DATABASE()" if engine == "mysql" else "SELECT DB_NAME()")
                    self.assertEqual(database, self.db.getDbOption()["database"])
                    self.assertEqual(database, self.scope["conn_profiles"]["11"]["database"])
                    self.assertIn(database, self.windows["11"].options["statusline"])
                    self.db.query("SELECT 1")
                    self.assertEqual(2, create.call_count)
                    first.close.assert_not_called()
                    second.close.assert_not_called()
                    self.select_buffer("22")
                    self.assertEqual(profile, self.db.getDbOption())
                    self.assertEqual(other_status, self.windows["22"].options["statusline"])
                    self.assertEqual("original", profile["database"])

    def test_failed_use_preserves_profile_and_discards_connection_after_commit_error(self):
        for engine in ("mysql", "mssql"):
            for stage in ("execute", "commit"):
                with self.subTest(engine=engine, stage=stage):
                    self.db.close_all()
                    profile = dict(servertype=engine, database="original", host="unused")
                    self.db.bindProfile(profile)
                    conn, cursor = self.mock_connection()
                    with mock.patch.object(self.db, "createConn", return_value=conn):
                        self.db.query("SELECT 1")
                        status = self.vim.current.window.options["statusline"]
                        operation = cursor.execute if stage == "execute" else conn.commit
                        operation.side_effect = RuntimeError("USE denied")
                        self.assertEqual((None, "USE denied"), self.db.query("USE `other;db`;"))
                    self.assertEqual(profile, self.db.getDbOption())
                    self.assertNotIn(self.bufnum, self.scope["conn_pool"])
                    conn.close.assert_called_once_with()
                    self.assertEqual(status, self.vim.current.window.options["statusline"])

    def test_sqlite_completion_preserves_quoted_table_column_and_schema_names(self):
        self.bind_sqlite(0, "11")
        table, column = quoted(self.tables[0]), quoted(self.columns[0])
        self.assertEqual([column], self.completion.getColumnList([table, '"main".' + table]))
        self.assertEqual([column], self.completion.getColumnList(['"view0"']))
        self.assertEqual([], self.completion.getColumnList(["missing", "bad; DROP TABLE x"]))
        self.assertEqual([], self.completion.getTableList("bad; DROP TABLE x"))
        self.assertEqual(sorted([table, '"view0"']), self.completion.getTableList('"main"'))
        self.select_buffer("11", "SELECT a. FROM %s AS a" % table)
        self.vim.current.window.cursor = (1, len("SELECT a."))
        self.assertEqual([column], self.completion.getCompleList(""))
        self.select_buffer("11", "SELECT * FROM ")
        self.assertEqual(sorted([table, '"view0"']), self.completion.getCompleList(""))

    def test_show_query_executes_one_statement_with_embedded_semicolons_and_params(self):
        self.bind_sqlite(0, "11")
        conn = self.scope["conn_pool"]["11"]
        statements = []
        conn.set_trace_callback(statements.append)
        sql = "SELECT %s FROM %s WHERE %s = ?;" % (
            quoted(self.columns[0]), quoted(self.tables[0]), quoted(self.columns[0]))
        output_buffer = []
        with mock.patch.object(type(self.db), "getOutputBuffer", return_value=output_buffer):
            self.db.showQuery(sql, params=("value;0",))
        self.assertEqual(1, len(statements))
        self.assertIn(quoted(self.tables[0]), statements[0])
        self.output.assert_called_once_with(
            self.db.format([self.columns[0]], [("value;0",)]), output_buffer, False)

    def test_visual_queries_preserve_destructive_sqlite_identifiers(self):
        self.bind_sqlite(0, "11")
        conn = self.scope["conn_pool"]["11"]
        name = 'missing; DROP TABLE victim; -- "quoted"'
        conn.execute('CREATE TABLE victim (value TEXT)')
        conn.execute('CREATE TABLE %s (value TEXT)' % quoted(name))
        conn.execute('INSERT INTO %s VALUES (?)' % quoted(name), ("safe",))
        conn.commit()
        for method in (self.db.queryVisualSQL, self.db.queryVisualSQLToJson):
            with self.subTest(method=method.__name__):
                statements = []
                conn.set_trace_callback(statements.append)
                self.scope["MiscUtil"].getVisualBlock = lambda: 'SELECT * FROM %s;' % quoted(name)
                self.output.reset_mock()
                with mock.patch.object(type(self.db), "getOutputBuffer", return_value=[]):
                    method()
                self.assertEqual(1, len(statements))
                self.assertIn(quoted(name), statements[0])
                self.assertIn("safe", str(self.output.call_args))
                self.assertEqual([], conn.execute('SELECT * FROM victim').fetchall())

    def test_visual_multiple_statements_stop_at_error(self):
        self.bind_sqlite(0, "11")
        conn = self.scope["conn_pool"]["11"]
        for method in (self.db.queryVisualSQL, self.db.queryVisualSQLToJson):
            with self.subTest(method=method.__name__):
                self.scope["MiscUtil"].getVisualBlock = lambda: (
                    'SELECT 1; SELECT 2; SELECT * FROM missing; DROP TABLE %s;' % quoted(self.tables[0]))
                self.output.reset_mock()
                messages = io.StringIO()
                with mock.patch.object(type(self.db), "getOutputBuffer", return_value=[]), contextlib.redirect_stdout(messages):
                    method()
                if method == self.db.queryVisualSQLToJson:
                    self.output.assert_called_once()
                    self.assertEqual([{"2": 2}], json.loads(self.output.call_args.args[0]))
                    self.assertFalse(self.output.call_args.args[2])
                    self.assertIn("no such table", messages.getvalue())
                else:
                    self.assertEqual(3, self.output.call_count)
                    self.assertEqual([False, True, True], [call.args[2] for call in self.output.call_args_list])
                    self.assertIn("no such table", self.output.call_args.args[0])
                self.assertEqual(1, conn.execute('SELECT count(*) FROM %s' % quoted(self.tables[0])).fetchone()[0])

    def test_statement_splitter_quotes_comments_and_dollar_strings(self):
        cases = [
            ("SELECT 'a;''b'; SELECT 2", ["SELECT 'a;''b'", "SELECT 2"]),
            ('SELECT "a;""b"; SELECT 2', ['SELECT "a;""b"', 'SELECT 2']),
            ('SELECT `a;``b`; SELECT 2', ['SELECT `a;``b`', 'SELECT 2']),
            ('SELECT [a;]]b]; SELECT 2', ['SELECT [a;]]b]', 'SELECT 2']),
            ('-- ;\nSELECT 1; /* ; */ SELECT 2;', ['-- ;\nSELECT 1', '/* ; */ SELECT 2']),
            ('SELECT /* nested /* ; */ ; */ 1; SELECT 2',
             ['SELECT /* nested /* ; */ ; */ 1', 'SELECT 2']),
            ("SELECT $$a;'b$$; SELECT $tag$a;$$'b$tag$; SELECT 2",
             ["SELECT $$a;'b$$", "SELECT $tag$a;$$'b$tag$", 'SELECT 2']),
            ('SELECT foo$tag$; SELECT 2', ['SELECT foo$tag$', 'SELECT 2']),
            ('; ; -- only ;\n /* comment ; */', []),
            ("SELECT 'unterminated; DROP TABLE victim", ["SELECT 'unterminated; DROP TABLE victim"]),
            ('SELECT 1; -- trailing comment', ['SELECT 1']),
        ]
        for sql, expected in cases:
            with self.subTest(sql=sql):
                engine = "mssql" if "[a;" in sql else "mysql" if "`a;" in sql else "postgresql"
                self.assertEqual(expected, self.scope["splitStatements"](sql, engine))

    def test_invalid_prompts_preserve_binding_legacy_vars_and_connection(self):
        self.bind_sqlite(0, "11")
        conn = self.scope["conn_pool"]["11"]
        legacy = dict(profile_index="1", connection_parameter="mysql,old,user,pw,old")
        self.variables["11"].update(legacy)
        status = self.vim.current.window.options["statusline"]
        self.db.loadConf.side_effect = None
        for method, choices in ((self.db.promptDbOption, ("", "bad", "-1", "2")),
                                (self.db.promptTempOption, ("", "bad", "unknown,h,u,p,d", "mysql,,u,p,d"))):
            for choice in choices:
                with self.subTest(method=method.__name__, choice=choice):
                    self.db.loadConf.return_value = self.profiles
                    self.input.return_value = choice
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertIsNone(method())
                    self.assertEqual(self.profiles[0], self.db.getDbOption())
                    self.assertEqual(legacy, self.variables["11"])
                    self.assertIs(conn, self.scope["conn_pool"]["11"])
                    self.assertEqual(status, self.vim.current.window.options["statusline"])
        for configs in (None, []):
            self.db.loadConf.return_value = configs
            self.assertIsNone(self.db.promptDbOption())
            self.assertEqual(legacy, self.variables["11"])
            self.assertIs(conn, self.scope["conn_pool"]["11"])
            self.assertEqual(self.profiles[0], self.db.getDbOption())
        self.db.loadConf.return_value = self.profiles
        for method in (self.db.promptDbOption, self.db.promptTempOption):
            for error in (KeyboardInterrupt(), self.vim.error("cancelled")):
                self.input.side_effect = error
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertIsNone(method())
                self.assertEqual(legacy, self.variables["11"])
                self.assertIs(conn, self.scope["conn_pool"]["11"])
                self.assertEqual(self.profiles[0], self.db.getDbOption())
        self.assertEqual((1,), conn.execute('SELECT 1').fetchone())

    def test_accepted_prompts_replace_context_with_literal_buffer_values(self):
        self.bind_sqlite(0, "11")
        conn = self.scope["conn_pool"]["11"]
        self.variables["11"]["connection_parameter"] = "stale"
        self.db.loadConf.side_effect = None
        self.db.loadConf.return_value = self.profiles
        self.input.return_value = b"1"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.profiles[1], self.db.promptDbOption())
        self.assertEqual({"profile_index": "1"}, self.variables["11"])
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute('SELECT 1')
        choice = 'mysql,host,user,pw\'"|call Bad(),db\'"'
        self.input.return_value = choice.encode("utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.db.promptTempOption()
        self.assertEqual({"connection_parameter": choice}, self.variables["11"])
        self.assertEqual('db\'"', self.db.getDbOption()["database"])
        self.assertEqual('pw\'"|call Bad()', self.db.getDbOption()["password"])
        self.assertFalse(any('Bad()' in call.args[0] for call in self.vim.command.call_args_list))

    def test_get_option_invalid_selection_never_falls_back_to_another_profile(self):
        self.db.loadConf.side_effect = None
        self.db.loadConf.return_value = self.profiles
        for choice in ("", "bad", "-1", "2"):
            self.input.return_value = choice
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertIsNone(self.db.getDbOption())
                self.assertEqual((None, ""), self.db.query("SELECT 1"))
            self.assertEqual({}, self.variables["11"])
            self.assertEqual({}, self.scope["bound_profiles"])
        self.db.loadConf.return_value = [self.profiles[0]]
        self.variables["11"]["profile_index"] = "9"
        self.assertIsNone(self.db.getDbOption())
        self.assertEqual({"profile_index": "9"}, self.variables["11"])

    def test_session_introspection_uses_fresh_cursor_and_exhausts_one_row(self):
        for engine in ("mysql", "mssql"):
            with self.subTest(engine=engine):
                self.db.close_all()
                self.db.bindProfile(dict(servertype=engine, database="original", host="unused"))
                conn = SessionConnection(engine)
                with mock.patch.object(self.db, "createConn", return_value=conn) as create:
                    self.assertEqual(([], ["affected 7 rows."]), self.db.query("USE other"))
                    self.assertEqual("other", self.db.getDbOption()["database"])
                    self.assertEqual(([], ["affected 7 rows."]), self.db.query("UPDATE items SET n=1"))
                    self.assertEqual((["value"], [(0,)], [23]), self.db.query("SELECT * FROM items", True))
                create.assert_called_once()
                self.assertEqual(3, conn.commits)
                self.assertFalse(conn.closed)
                self.assertEqual([2], conn.cursors[-1].fetch_sizes)
                self.assertTrue(all(cursor.closed for cursor in conn.cursors))
                self.assertEqual("other", self.scope["conn_profiles"]["11"]["database"])

    def test_large_results_and_batches_are_not_drained(self):
        for engine in ("mysql", "mssql"):
            for count, batches in ((1000000000, False), (3, False), (1, True)):
                with self.subTest(engine=engine, count=count, batches=batches):
                    self.db.close_all()
                    profile = dict(servertype=engine, database="original", host="unused")
                    self.db.bindProfile(profile)
                    conn = SessionConnection(engine, count, batches)
                    replacement = SessionConnection(engine)
                    with mock.patch.dict(self.scope, MAX_ROW_COUNT=3), mock.patch.object(
                            self.db, "createConn", side_effect=[conn, replacement]) as create:
                        with contextlib.redirect_stdout(io.StringIO()) as messages:
                            columns, rows = self.db.query("SELECT 1; USE other" if batches else "SELECT * FROM items")
                        self.assertEqual(engine == "mysql", "connection reset" in messages.getvalue())
                        self.assertEqual(["value"], columns)
                        self.assertEqual(min(count, 3), len(rows))
                        self.assertEqual([3], conn.cursors[0].fetch_sizes)
                        if engine == "mysql":
                            self.assertTrue(conn.closed)
                            self.assertFalse(conn.cursors[0].closed)
                            self.assertEqual(1, len(conn.cursors))
                            self.assertEqual(profile, self.db.getDbOption())
                        else:
                            self.assertFalse(conn.closed)
                            self.assertTrue(conn.cursors[0].closed)
                            self.assertEqual(2, len(conn.cursors))
                        if engine == "mysql":
                            self.assertEqual((["value"], [(0,)]), self.db.query("SELECT * FROM items"))
                            self.assertEqual(profile, create.call_args.args[0])
                        else:
                            self.assertEqual("other" if batches else "original", self.db.getDbOption()["database"])
                        self.assertEqual(2 if engine == "mysql" else 1, create.call_count)

    def test_database_introspection_failure_discards_connection_without_false_status(self):
        for engine in ("mysql", "mssql"):
            for stage in ("execute", "fetch", "empty"):
                with self.subTest(engine=engine, stage=stage):
                    self.db.close_all()
                    profile = dict(servertype=engine, database="original", host="unused")
                    self.db.bindProfile(profile)
                    status = self.vim.current.window.options["statusline"]
                    conn = SessionConnection(engine)
                    conn.metadata_error = stage
                    with mock.patch.object(self.db, "createConn", return_value=conn):
                        columns, error, types_ = self.db.query("USE other", returnColType=True)
                    self.assertIsNone(columns)
                    self.assertTrue(error)
                    self.assertEqual([], types_)
                    self.assertNotIn("11", self.scope["conn_pool"])
                    self.assertNotIn("11", self.scope["conn_profiles"])
                    self.assertEqual(profile, self.db.getDbOption())
                    self.assertEqual(status, self.vim.current.window.options["statusline"])
                    self.assertTrue(conn.closed)

    def test_mysql_completion_uses_literal_qualified_components_and_parameters(self):
        self.db.bindProfile(dict(servertype="mysql", database="bound", host="unused"))
        schema, table, column = "db.dot'` space", "Table.dot'` space", "Col.dot` space"
        quote = lambda value: '`' + value.replace('`', '``') + '`'
        qualified = quote(schema) + "." + quote(table)
        with mock.patch.object(self.db, "query", return_value=(["column_name"], [(column,)])) as query:
            self.assertEqual([quote(column)], self.completion.getColumnList([qualified]))
            sql, = query.call_args.args
            self.assertNotIn(schema, sql)
            self.assertNotIn(table, sql)
            self.assertEqual((table, schema), query.call_args.kwargs["params"])
            self.assertEqual([quote(column)], self.completion.getColumnList([quote(table)]))
            self.assertEqual((table, "bound"), query.call_args.kwargs["params"])
            self.select_buffer("11", "SELECT a.Col FROM %s AS a" % qualified)
            self.vim.current.window.cursor = (1, len("SELECT a.Col"))
            self.assertEqual([quote(column)], self.completion.getCompleList("Col"))
            self.assertEqual((table, schema), query.call_args.kwargs["params"])
            query.return_value = (["table_name"], [(table,)])
            self.assertEqual([quote(table)], self.completion.getTableList(quote(schema)))
            self.assertEqual((schema,), query.call_args.kwargs["params"])
            self.assertNotIn(schema, query.call_args.args[0])
            query.reset_mock()
            self.assertEqual([], self.completion.getColumnList(["bad; DROP TABLE x"]))
            self.assertEqual([], self.completion.getTableList("bad; DROP TABLE x"))
            query.assert_not_called()

    def test_completion_filters_quoted_candidates_by_literal_raw_prefix(self):
        for engine in ("sqlite", "postgresql"):
            self.db.bindProfile(dict(servertype=engine, file="unused", host="unused"))
            self.select_buffer("11", "SELECT * FROM ord")
            candidates = ['"Order Items"', '"Order.Other"', '"Other"', '"a[b"', '"owner\'s\nnotes"']
            with mock.patch.object(self.util, "getAllTables", return_value=candidates):
                self.assertEqual(candidates[:2], self.completion.getCompleList("ord"))
                self.assertEqual(candidates[:2], self.completion.getCompleList('"ord'))
                self.assertEqual([candidates[3]], self.completion.getCompleList("a["))
                self.assertEqual([candidates[4]], self.completion.getCompleList("owner's"))
                self.assertEqual([], self.completion.getCompleList("Othre"))
            self.select_buffer("11", "SELECT ord FROM items")
            self.vim.current.window.cursor = (1, len("SELECT ord"))
            with mock.patch.object(self.completion, "getColumnList", return_value=candidates):
                self.assertEqual(candidates[:2], self.completion.getCompleList("ord"))

    def test_completion_token_does_not_split_inside_quoted_names(self):
        for token, component, parent in (
                ('`db.dot``tick space`.`Ta.ble`', '`Ta.ble`', '`db.dot``tick space`'),
                ('"db.dot"."Ta.ble"', '"Ta.ble"', '"db.dot"'),
                ('a."odd\'name"', '"odd\'name"', 'a')):
            text = "SELECT " + token
            index, context, value = self.completion.completionToken(text)
            self.assertEqual(component, text[index:])
            self.assertEqual(parent, context)
            self.assertFalse(value)

    def test_mysql_top_level_completion_preserves_case_and_quotes_names(self):
        self.db.bindProfile(dict(servertype="mysql", database="bound", host="unused"))
        with mock.patch.object(self.db, "query", side_effect=[
                (["table_name"], [("Case.dot` table",)]), (["Database"], [("Db.dot",)])]) as query:
            self.assertEqual(['`Case.dot`` table`', '`Db.dot`'], self.util.getAllTables())
            self.assertEqual(("%%", "bound"), query.call_args_list[0].kwargs["params"])

    def test_completion_assigns_literal_vim_list_without_ex_interpolation(self):
        candidates = ['"owner\'s\nnotes"', '"a\r|call Bad()"', '"a\\b"']
        with mock.patch.object(self.completion, "getCompleList", return_value=candidates):
            self.completion.completion(0, "")
        self.assertEqual(candidates, self.vim.vars["SzCompletionResult"])
        self.vim.command.assert_not_called()
        with mock.patch.object(self.completion, "getCompleList", return_value=[]):
            self.completion.completion(0, "")
        self.assertEqual([], self.vim.vars["SzCompletionResult"])

    def test_completion_preserves_physical_newlines_and_cursor_offsets(self):
        self.db.bindProfile(self.profiles[0])
        self.select_buffer("11")
        lines = ['SELECT a.first', 'FROM "first.dot""name;', '" AS a']
        self.vim.current.buffer[:] = lines
        self.vim.current.window.cursor = (1, len(lines[0]))
        position, sql, value, parent = self.completion.getContextInfo()
        self.assertEqual("\n".join(lines), sql)
        self.assertEqual(len(lines[0]), position)
        self.assertFalse(value)
        self.assertEqual("a", parent)
        self.assertEqual([quoted(self.columns[0])], self.completion.getCompleList("first"))
        self.vim.current.buffer[:] = ["SELECT", "a.first FROM %s AS a" % quoted(self.tables[0])]
        self.vim.current.window.cursor = (2, len("a.first"))
        self.assertEqual(len("SELECT\na.first"), self.completion.getContextInfo()[0])

    def test_formatted_headers_are_safe_single_vim_buffer_entries(self):
        rows = self.db.format(['column\n\rname\tend', 'trailing\n'], [(1, 2)])
        self.assertTrue(all("\n" not in line and "\r" not in line for line in rows))
        self.assertIn('column\\n\\rname\\tend', rows[1])
        self.assertIn('trailing\\n', rows[1])

    def test_splitter_obeys_engine_comment_and_escape_rules(self):
        split = self.scope["splitStatements"]
        cases = [
            ("mysql", "/*!40101 SET @x=1 */; SELECT 2", ["/*!40101 SET @x=1 */", "SELECT 2"]),
            ("mysql", "# hidden;\nSELECT 1; -- hidden;\nSELECT 2", ["# hidden;\nSELECT 1", "-- hidden;\nSELECT 2"]),
            ("mysql", "SELECT 1--2; SELECT 3", ["SELECT 1--2", "SELECT 3"]),
            ("sqlite", "SELECT 1--2; SELECT 3", ["SELECT 1--2; SELECT 3"]),
            ("mysql", r"SELECT 'a\';b'; SELECT 2", [r"SELECT 'a\';b'", "SELECT 2"]),
            ("postgresql", r"SELECT E'a\';b'; SELECT 2", [r"SELECT E'a\';b'", "SELECT 2"]),
            ("postgresql", r"SELECT 'a\'; SELECT 2", [r"SELECT 'a\'", "SELECT 2"]),
            ("sqlite", r"SELECT 'a\'; SELECT 2", [r"SELECT 'a\'", "SELECT 2"]),
            ("sqlite", "SELECT [a]]; SELECT 2", ["SELECT [a]]", "SELECT 2"]),
            ("mssql", "SELECT [a]];b]; SELECT 2", ["SELECT [a]];b]", "SELECT 2"]),
            ("sqlite", "SELECT /* outer /* inner */ 1; SELECT 2", ["SELECT /* outer /* inner */ 1", "SELECT 2"]),
            ("mysql", "SELECT /* outer /* inner */ 1; SELECT 2", ["SELECT /* outer /* inner */ 1", "SELECT 2"]),
            ("postgresql", "SELECT /* outer /* inner */ ; */ 1; SELECT 2", ["SELECT /* outer /* inner */ ; */ 1", "SELECT 2"]),
            ("mssql", "SELECT /* outer /* inner */ ; */ 1; SELECT 2", ["SELECT /* outer /* inner */ ; */ 1", "SELECT 2"]),
            ("sqlite", "SELECT $$a; SELECT 2", ["SELECT $$a", "SELECT 2"]),
            ("mysql", "SELECT [a; SELECT 2", ["SELECT [a", "SELECT 2"]),
            ("postgresql", 'SELECT $tag$a;\'b$tag$; SELECT 2', ["SELECT $tag$a;'b$tag$", "SELECT 2"]),
        ]
        for engine, sql, expected in cases:
            with self.subTest(engine=engine, sql=sql):
                self.assertEqual(expected, split(sql, engine))
        self.assertEqual([], split("/* ordinary */; # only comment", "mysql"))
        with self.assertRaisesRegex(ValueError, "DELIMITER"):
            split("SELECT 1;\nDELIMITER $$\nSELECT 2$$", "mysql")
        self.assertEqual(["SELECT 'DELIMITER $$'"], split("SELECT 'DELIMITER $$'", "mysql"))

    def test_visual_splitter_uses_selected_profile_and_rejects_delimiter_before_execution(self):
        self.db.bindProfile(dict(servertype="mysql", host="unused"))
        self.scope["MiscUtil"].getVisualBlock = lambda: "/*!40101 SET @x=1 */; SELECT 2"
        with mock.patch.object(type(self.db), "getOutputBuffer", return_value=[]), mock.patch.object(
                self.db, "query", return_value=([], ["affected 0 rows."])) as query:
            self.db.queryVisualSQL()
            self.assertEqual([mock.call("/*!40101 SET @x=1 */"), mock.call("SELECT 2")], query.call_args_list)
            query.reset_mock()
            self.scope["MiscUtil"].getVisualBlock = lambda: "SELECT 1;\nDELIMITER $$\nSELECT 2$$"
            with contextlib.redirect_stdout(io.StringIO()) as messages:
                self.db.queryVisualSQL()
            query.assert_not_called()
            self.assertIn("DELIMITER", messages.getvalue())

    def test_json_outputs_last_row_result_and_reports_errors_separately(self):
        self.bind_sqlite(0, "11")
        for sql, expected, error in (
                ("SELECT 1 AS value; SELECT 2 AS value", [{"value": 2}], False),
                ("SELECT 1 AS value; CREATE TABLE IF NOT EXISTS new_table (n)", [{"value": 1}], False),
                ("SELECT 1 AS value WHERE 0", [], False),
                ("SELECT * FROM missing; SELECT 2", [], True)):
            self.scope["MiscUtil"].getVisualBlock = lambda: sql
            self.output.reset_mock()
            with mock.patch.object(type(self.db), "getOutputBuffer", return_value=[]), contextlib.redirect_stdout(io.StringIO()) as messages:
                self.db.queryVisualSQLToJson()
            self.output.assert_called_once()
            self.assertEqual(expected, json.loads(self.output.call_args.args[0]))
            self.assertFalse(self.output.call_args.args[2])
            self.assertEqual(error, "no such table" in messages.getvalue())

    def test_driver_connectors_forward_catalog_timeout_options(self):
        mysql = types.ModuleType("mysql")
        mysql.connector = types.ModuleType("mysql.connector")
        mysql.connector.connect = mock.Mock()
        postgres = types.ModuleType("psycopg")
        postgres.connect = mock.Mock()
        profile = dict(host="unused", user="app", password="test-only", database="db")
        with mock.patch.dict(sys.modules, {"mysql": mysql, "mysql.connector": mysql.connector,
                                          "psycopg": postgres}):
            self.db.createConn(dict(profile, servertype="mysql", connection_timeout="5",
                                    read_timeout="10", write_timeout="10"))
            mysql.connector.connect.assert_called_once_with(
                host="unused", user="app", password="test-only", database="db", port=3306,
                charset="utf8mb4", connection_timeout=5, read_timeout=10, write_timeout=10)
            self.db.createConn(dict(profile, servertype="postgresql", connect_timeout="5",
                                    options="-c statement_timeout=10000"))
            postgres.connect.assert_called_once_with(
                host="unused", user="app", password="test-only", dbname="db", port=5432,
                connect_timeout=5, options="-c statement_timeout=10000")


if __name__ == "__main__":
    unittest.main()
