set nocompatible
set encoding=utf-8
set hidden
if !empty($VINJA_TEST_PYTHON_DLL)
  let &pythonthreedll = $VINJA_TEST_PYTHON_DLL
endif
if !has('python3')
  cquit 77
endif
try
  execute 'source' fnameescape($VINJA_TEST_REPO . '/plugin/vinja.vim')
  py3 << EOF
import sqlite3
from pathlib import Path
home = Path(os.environ['HOME'])
for name in ('first', 'second'):
    connection = sqlite3.connect(str(home / (name + '.db')))
    connection.executescript('CREATE TABLE "odd;table" ("User ID" INTEGER); INSERT INTO "odd;table" VALUES (42);')
    connection.close()
(home / '.vinja' / 'db.conf').write_text('\n'.join(
    'servertype="sqlite", con_name="%s", file=%r' % (name, str(home / (name + '.db')))
    for name in ('first', 'second')))
EOF
  call ProjectTree($HOME)
  let project_cwd = getcwd()
  let project_workspace = t:workspace_path
  py3 project_before = get_current_tree()
  enew
  setlocal filetype=sql
  call setline(1, 'SELECT 123;')
  let original_sql = bufnr('%')
  let original_options = [&buftype, &bufhidden, &swapfile]
  DbTree
  let panel_win = win_getid()
  let panel_buf = bufnr('%')
  py3 tree = dbtree.current()
  py3 assert get_current_tree() is project_before
  py3 assert not conn_pool and not bound_profiles
  py3 assert len(tree.visible_nodes) == 3
  call assert_equal(project_cwd, getcwd())
  call assert_equal(project_workspace, t:workspace_path)
  call assert_equal('dbtree', &filetype)
  call assert_equal(0, &modifiable)

  " Expand without changing query context, then bind explicitly.
  call cursor(2, 1)
  execute "normal \<CR>"
  py3 assert tree.selected().name == 'first'
  py3 assert not conn_pool and not bound_profiles
  normal c
  call assert_equal(original_sql, bufnr('%'))
  call assert_equal('SELECT 123;', getline(1))
  call assert_equal(original_options, [&buftype, &bufhidden, &swapfile])
  py3 assert dbext.getDbOption()['file'].endswith('first.db')
  py3 dbext.showQuery('SELECT 1')
  py3 old_connection = conn_pool[str(vim.current.buffer.number)]
  let result_name = 'VinjaView_dbext_tree_' . py3eval('dbtree.tab_id()')
  let result_buf = bufnr(result_name)
  call assert_true(result_buf > 0)

  " Table open prepares SQL without executing, overwriting, or resetting pools.
  call win_gotoid(panel_win)
  call cursor(3, 1)
  normal y
  call assert_equal('"odd;table"', @")
  let windows_before_query = winnr('$')
  let sql_win = bufwinid(original_sql)
  execute "normal \<CR>"
  let query_buf = bufnr('%')
  call assert_equal(sql_win, win_getid())
  call assert_equal(windows_before_query, winnr('$'))
  call assert_true(win_screenpos(win_id2win(sql_win))[1] > win_screenpos(win_id2win(panel_win))[1])
  call assert_notequal(original_sql, query_buf)
  call assert_equal('SELECT * FROM "odd;table" LIMIT 100;', getline(1))
  call assert_equal(['SELECT 123;'], getbufline(original_sql, 1, '$'))
  call assert_equal('sql', &filetype)
  call assert_equal('hide', &bufhidden)
  py3 assert str(vim.current.buffer.number) not in conn_pool
  py3 assert conn_pool[str(vim.eval('original_sql'))] is old_connection
  call InitDbext()
  py3 assert conn_pool[str(vim.eval('original_sql'))] is old_connection

  " Explicit preview executes a semicolon-containing identifier as one statement.
  call win_gotoid(panel_win)
  normal p
  let preview_buf = bufnr('%')
  call assert_equal(sql_win, win_getid())
  call assert_equal(windows_before_query, winnr('$'))
  call assert_equal(result_buf, bufnr(result_name))
  call assert_equal(['SELECT * FROM "odd;table" LIMIT 100;'], getbufline(query_buf, 1, '$'))
  call assert_match('42', join(getbufline(result_name, 1, '$'), '\n'))
  py3 assert dbext.getDbOption()['file'].endswith('first.db')
  py3 dbext.showQuery('SELECT 987 AS replacement')
  call assert_equal(windows_before_query, winnr('$'))
  call assert_equal(result_buf, bufnr(result_name))
  call assert_match('987', join(getbufline(result_buf, 1, '$'), '\n'))
  call assert_notmatch('User ID', join(getbufline(result_buf, 1, '$'), '\n'))
  call win_gotoid(bufwinid(result_buf))
  close
  call win_gotoid(sql_win)
  py3 dbext.showQuery('SELECT 654 AS reopened')
  let result_buf = bufnr(result_name)
  call assert_equal(windows_before_query, winnr('$'))
  call assert_match('654', join(getbufline(result_buf, 1, '$'), '\n'))
  let first_tab_result = getbufline(result_buf, 1, '$')
  call win_gotoid(panel_win)
  normal d
  call assert_equal(panel_win, win_getid())
  py3 assert tree.selected().name == 'odd;table'
  let description_buf = bufnr('VinjaView_DbTreeDescription_' . py3eval('dbtree.tab_id()'))
  call assert_match('User ID', join(getbufline(description_buf, 1, '$'), '\n'))

  " Refresh, close, reopen preserve expansion and query connections.
  normal r
  py3 assert tree.selected().name == 'odd;table'
  normal q
  DbTree
  let panel_win = win_getid()
  py3 assert dbtree.current() is tree
  py3 assert tree.root.children[0].expanded
  py3 assert conn_pool[str(vim.eval('original_sql'))] is old_connection

  " A second tab has an independent tree and SQL context.
  tabnew
  let empty_editor_win = win_getid()
  DbTree
  let second_panel_win = win_getid()
  let second_tab_windows = winnr('$')
  py3 other_tree = dbtree.current(); assert other_tree is not tree
  call cursor(3, 1)
  execute "normal \<CR>"
  normal c
  let other_buf = bufnr('%')
  call assert_equal(empty_editor_win, win_getid())
  call assert_equal(second_tab_windows, winnr('$'))
  call assert_true(win_screenpos(winnr())[1] > win_screenpos(win_id2win(second_panel_win))[1])
  py3 assert dbext.getDbOption()['file'].endswith('second.db')
  py3 dbext.showQuery('SELECT 2')
  let second_result_name = 'VinjaView_dbext_tree_' . py3eval('dbtree.tab_id()')
  call assert_notequal(result_name, second_result_name)
  call assert_true(bufnr(second_result_name) > 0)
  call assert_equal(first_tab_result, getbufline(result_buf, 1, '$'))
  py3 assert bound_profiles[str(vim.eval('original_sql'))]['file'].endswith('first.db')
  tabclose!
  py3 assert other_tree not in dbtree._trees.values()
  call win_gotoid(panel_win)

  " Deleted target: binding creates a fresh SQL buffer, never retargets a random window.
  execute 'bwipeout!' preview_buf
  call cursor(2, 1)
  normal c
  call assert_equal('sql', &filetype)
  call assert_notequal(preview_buf, bufnr('%'))
  py3 assert str(vim.eval('preview_buf')) not in conn_pool
  py3 assert str(vim.eval('preview_buf')) not in bound_profiles
  py3 assert dbext.getDbOption()['file'].endswith('first.db')
  " A copied panel must never dispatch into another tab's row map.
  call win_gotoid(panel_win)
  py3 tree.select(tree.root.children[0].children[0])
  tab split
  let copied_panel_win = win_getid()
  let copied_panel_buf = bufnr('%')
  DbTree
  let local_panel_win = win_getid()
  py3 copied_tab_tree = dbtree.current(); assert copied_tab_tree is not tree
  call win_gotoid(copied_panel_win)
  py3 bindings_before = dict(bound_profiles)
  for key in ['c', 'p', 'o', 'r', 'd', 'y', 'u', 'x']
    execute 'normal ' . key
    call assert_equal(copied_panel_win, win_getid())
    call assert_equal(copied_panel_buf, bufnr('%'))
    py3 assert bound_profiles == bindings_before
  endfor
  call win_gotoid(local_panel_win)
  call cursor(3, 1)
  normal c
  py3 assert dbext.getDbOption()['file'].endswith('second.db')
  tabclose!
  call win_gotoid(panel_win)

  " Vim may reuse a buffer number for :enew: IDs alone do not validate targets.
  botright new
  setlocal filetype=sql
  let reused_buf = bufnr('%')
  py3 tree.capture_target()
  enew
  call assert_equal(reused_buf, bufnr('%'))
  setlocal filetype=python
  call setline(1, 'print("keep this buffer")')
  let reused_options = [&filetype, &buftype, &bufhidden, &swapfile, &buflisted]
  call win_gotoid(panel_win)
  call cursor(2, 1)
  normal c
  call assert_notequal(reused_buf, bufnr('%'))
  call assert_equal('sql', &filetype)
  call assert_equal(['print("keep this buffer")'], getbufline(reused_buf, 1, '$'))
  call assert_equal(reused_options, [getbufvar(reused_buf, '&filetype'), getbufvar(reused_buf, '&buftype'), getbufvar(reused_buf, '&bufhidden'), getbufvar(reused_buf, '&swapfile'), getbufvar(reused_buf, '&buflisted')])
  py3 assert str(vim.eval('reused_buf')) not in bound_profiles

  " Use real multiline buffer entries, completion globals and rendered headers.
  py3 << EOF
connection = sqlite3.connect(str(home / 'first.db'))
connection.execute('CREATE TABLE "line\nbreak" ("user\nname" TEXT)')
connection.execute('INSERT INTO "line\nbreak" VALUES (?)', ('visible',))
connection.commit()
connection.close()
EOF
  call win_gotoid(panel_win)
  call cursor(2, 1)
  normal r
  py3 tree.select(next(node for node in tree.root.children[0].children if node.name == 'line\nbreak'))
  normal p
  let multiline_buf = bufnr('%')
  call assert_equal(['SELECT * FROM "line', 'break" LIMIT 100;'], getline(1, '$'))
  call assert_match('user\\nname', join(getbufline(result_name, 1, '$'), '\n'))
  call assert_match('visible', join(getbufline(result_name, 1, '$'), '\n'))
  py3 vim.current.buffer[:] = ['SELECT a.u FROM "line', 'break" AS a;']
  call cursor(1, 11)
  py3 assert SzDbCompletion.getCompleList('u') == ['"user\nname"']
  py3 SzDbCompletion.completion(0, 'u')
  call assert_equal(["\"user\nname\""], g:SzCompletionResult)
  py3 vim.current.buffer[:] = ['SELECT * FROM li']
  call cursor(1, 16)
  py3 assert SzDbCompletion.getCompleList('li') == ['"line\nbreak"']
  py3 SzDbCompletion.completion(0, 'li')
  call assert_equal(["\"line\nbreak\""], g:SzCompletionResult)

  " Multiple visual JSON queries produce one parseable document.
  call setline(1, 'SELECT 1 AS a; SELECT 2 AS b;')
  normal! ggVG
  execute "normal \<Esc>"
  py3 dbext.queryVisualSQLToJson()
  py3 import json; assert json.loads('\n'.join(vim.buffers[int(vim.Function('bufnr')(vim.eval('result_name')))])) == [{'b': 2}]
  py3 dbext.close_all(); dbext.close_all()
  py3 assert not conn_pool and not conn_profiles and not bound_profiles
catch
  call add(v:errors, v:exception . ' at ' . v:throwpoint)
endtry
if !empty(v:errors)
  call writefile(v:errors, $HOME . '/errors.txt')
  cquit 1
endif
qa!
