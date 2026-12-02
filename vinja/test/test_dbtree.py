import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock


REPO = Path(__file__).resolve().parents[2]


class VimDbTreeSystemTests(unittest.TestCase):
    def test_database_navigation_and_query_lifecycle(self):
        executable = os.environ.get('VINJA_TEST_VIM') or shutil.which('mvim') or shutil.which('vim')
        if not executable:
            self.skipTest('Vim is not installed')
        with tempfile.TemporaryDirectory(dir='/tmp') as home:
            result = subprocess.run(
                [executable, '-v', '-Nu', 'NONE', '-i', 'NONE', '-n', '-es', '-V1',
                 '-S', str(REPO / 'vinja/test/dbtree.vim')],
                cwd=home, env=dict(os.environ, HOME=home, VINJA_TEST_REPO=str(REPO),
                                  PYTHONDONTWRITEBYTECODE='1'),
                capture_output=True, text=True, timeout=45)
            if result.returncode == 77:
                self.skipTest('Vim has no usable Python 3 support')
            errors = Path(home, 'errors.txt')
            self.assertEqual(0, result.returncode,
                             errors.read_text() if errors.exists() else result.stdout + result.stderr)


class TreeTests(unittest.TestCase):
    def setUp(self):
        self.vim = types.ModuleType('vim')
        self.vim.current = types.SimpleNamespace(window=types.SimpleNamespace(cursor=(1, 0)))
        with mock.patch.dict(sys.modules, vim=self.vim), \
                mock.patch.object(sys, 'path', [str(REPO / 'vinja/python')] + sys.path):
            self.module = runpy.run_path(str(REPO / 'vinja/python/dbtree.py'))
        self.backend = mock.Mock()
        self.profile = dict(servertype='postgresql', con_name='server', database='app', password='secret')
        self.backend.loadConf.return_value = [self.profile]
        self.tree = self.module['DatabaseTree'](self.backend, '/unused/db.conf')
        self.tree.catalog = mock.Mock()
        self.tree.catalog.databases.return_value = ['app', 'other']
        self.tree.catalog.schemas.return_value = ['public', 'audit']
        self.tree.catalog.tables.return_value = ['a/b', 'odd.name', 'quote"', 'line\nbreak']

    def expand(self, node):
        self.assertTrue(self.tree.reload(node))
        node.expanded = True
        return node.children

    def test_construction_render_and_selection_do_not_connect(self):
        self.backend.createConn.assert_not_called()
        self.tree.lines()
        self.tree.catalog.databases.assert_not_called()
        self.vim.current.window.cursor = (2, 0)
        self.assertIs(self.tree.root.children[0], self.tree.selected())
        connection = self.tree.selected()
        databases = self.expand(connection)
        schemas = self.expand(databases[0])
        tables = self.expand(schemas[0])
        lines = self.tree.lines()
        self.assertEqual(len(lines), len(self.tree.visible_nodes))
        self.assertTrue(any(r'line\nbreak' in line for line in lines))
        for table in tables:
            self.tree.select(table)
            self.assertIs(table, self.tree.selected())
        self.tree.lines()
        self.tree.catalog.databases.assert_called_once()
        self.tree.catalog.schemas.assert_called_once()
        self.tree.catalog.tables.assert_called_once()

    def test_refresh_reuses_children_and_selection_falls_back_to_parent(self):
        connection = self.tree.root.children[0]
        database = self.expand(connection)[0]
        schema = self.expand(database)[0]
        table = self.expand(schema)[0]
        self.expand(connection)
        self.assertIs(database, connection.children[0])
        self.assertTrue(database.expanded)
        self.tree.catalog.tables.return_value = ['replacement']
        self.tree.reload(table)
        self.tree.lines()
        self.tree.select(table)
        self.assertIs(schema, self.tree.selected())

    def test_discovery_failure_keeps_configured_database_without_repeated_io(self):
        connection = self.tree.root.children[0]
        self.tree.catalog.databases.side_effect = RuntimeError('permission denied secret')
        children = self.expand(connection)
        self.assertEqual(['app'], [node.name for node in children])
        lines = self.tree.lines()
        self.assertIn('[error:', lines[1])
        self.assertNotIn('secret', '\n'.join(lines))
        self.tree.lines()
        self.tree.catalog.databases.assert_called_once()
        self.tree.catalog.databases.side_effect = None
        self.tree.reload(connection)
        self.assertIsNone(connection.error)

    def test_failed_load_keeps_old_children_and_can_retry(self):
        connection = self.tree.root.children[0]
        database = self.expand(connection)[0]
        schema = self.expand(database)[0]
        children = self.expand(schema)
        self.tree.catalog.tables.side_effect = RuntimeError('denied')
        self.assertFalse(self.tree.reload(schema))
        self.assertEqual(children, schema.children)
        self.assertIn('denied', schema.error)
        self.tree.catalog.tables.side_effect = None
        self.tree.catalog.tables.return_value = []
        self.assertTrue(self.tree.reload(schema))
        self.assertEqual([], schema.children)
        self.assertIn('[empty]', '\n'.join(self.tree.lines()))

    def test_root_refresh_replaces_changed_profiles_and_duplicate_labels_are_distinct(self):
        first = self.tree.root.children[0]
        self.backend.loadConf.return_value = [dict(self.profile, database='new'), self.profile]
        self.tree.reload(self.tree.root)
        self.assertIsNot(first, self.tree.root.children[0])
        self.assertNotEqual(*[node.key for node in self.tree.root.children])

    def test_unsupported_backend_and_missing_config_are_visible_errors(self):
        connection = self.tree.root.children[0]
        connection.profile['servertype'] = 'oracle'
        self.assertFalse(self.tree.reload(connection))
        self.assertIn('use :Dbext', connection.error)
        self.backend.loadConf.return_value = None
        self.assertFalse(self.tree.reload(self.tree.root))
        self.assertIn('db.conf', self.tree.root.error)

    def test_sqlite_profile_normalizes_paths_before_browsing_or_binding(self):
        with mock.patch.dict(os.environ, HOME='/tmp/dbtree-home'):
            self.backend.loadConf.return_value = [dict(servertype='sqlite', file='~/test.db')]
            self.tree.reload(self.tree.root)
        self.assertEqual(str(Path('/tmp/dbtree-home/test.db').resolve()),
                         self.tree.root.children[0].profile['file'])
        self.assertEqual('~/test.db', self.backend.loadConf.return_value[0]['file'])
        self.backend.loadConf.return_value = [dict(servertype='sqlite', file='relative.db')]
        self.tree.reload(self.tree.root)
        self.assertTrue(Path(self.tree.root.children[0].profile['file']).is_absolute())

    def test_sqlite_skips_database_and_schema_levels(self):
        self.backend.loadConf.return_value = [dict(servertype='sqlite', file='test.db')]
        self.tree.reload(self.tree.root)
        connection = self.tree.root.children[0]
        children = self.expand(connection)
        self.assertTrue(all(node.kind == 'table' for node in children))
        self.tree.catalog.databases.assert_not_called()
        self.tree.catalog.schemas.assert_not_called()


if __name__ == '__main__':
    unittest.main()
