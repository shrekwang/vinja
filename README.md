(又)一个vim java 开发环境
=============

需vim的python3支持 (Python 3.9+), 在macOS/Linux中日常应用。

Python 依赖:
```
pip install pyparsing beautifulsoup4
```

功能包括(但不限于):

    Jdext jde 功能，实现补全，编译，运行等功能
    jdb 集成的java调试功能
    shext 实现了 ls, cp, mv ,mkdir, rm 等命令
    tree 项目树, 健绑定类似于NerdTree. 可以显示引用的source jar.
    locate 用来快速定位文件, 类似于Commant-T
    dbext sql执行和结果显示
    scratch 随手写些python代码,不保存就即可用<leader>,执行 

用户手册见doc目录下的pdf文档

## PostgreSQL in Dbext

Install `psycopg[binary]` into Vim's Python 3 environment. Verify inside Vim with
`:py3 import psycopg; print(psycopg.__version__)`.

Add a profile to `~/.vinja/db.conf` (one keyword list per line):

```python
servertype="postgresql", con_name="local-pg", host="localhost", port=5432, user="app", password="your-password", database="appdb"
```

`port` defaults to 5432 and `database` defaults to `postgres`. Add `sslmode="require"`
(or another libpq SSL mode) when needed. Open `:Dbext` and select the profile.
Database/table listings, column descriptions, table/column completion, and SQL
query execution/export support PostgreSQL. Metadata lookups respect quoted names
and the connection's `search_path`. SQL generation produces an INSERT example and
an UPDATE template; replace its `%s` placeholders and `<condition>` before execution.

Each successful query is committed; failed PostgreSQL queries are rolled back so
later queries can run. To change databases, select a different connection profile;
PostgreSQL does not support `USE database`. The connection is replaced on the next
query when the selected profile changes. Visual execution splits statements using
the selected engine's quoting and comment rules and stops at the first error.
It preserves PostgreSQL dollar/E strings and MySQL executable comments. MySQL
`DELIMITER` directives are rejected before any selected statement executes.
Splitting assumes default MySQL string escaping and PostgreSQL
`standard_conforming_strings=on`; for changed session modes or procedural scripts,
use the native client or select one complete statement and execute it with `,gs`.
Visual JSON execution (`,j`) writes one valid document containing the last
successful row result; errors are reported separately in Vim messages.

## Database Tree

Run `:DbTree` to toggle a separate, tab-local database panel. It reads the same
`~/.vinja/db.conf` profiles as Dbext; no database is contacted until expansion.
Existing ProjectTree panels and working directories are unaffected.

Supported hierarchies:

- MySQL: connection profile -> databases -> tables/views.
- PostgreSQL: connection profile -> databases -> schemas -> tables/views.
- SQLite: connection profile/file -> tables/views (existing files only).

MySQL requires `mysql-connector-python>=9.2` in Vim's Python environment for
bounded socket reads/writes; PostgreSQL requires `psycopg[binary]`. SQLite uses
the standard library. Other engines still work through `:Dbext`, not DbTree.
Use distinct `con_name` values to distinguish profiles sharing a host.

```python
# One profile per line in ~/.vinja/db.conf; keep this file private.
servertype="mysql", con_name="local-mysql", host="localhost", port=3306, user="app", password="your-password", database="appdb"
servertype="sqlite", con_name="local-file", file="/absolute/path/to/existing.db"
```

| Key | Action |
| --- | --- |
| Enter / o | Expand/collapse; on a table, prepare SQL in a new query buffer |
| c | Bind the selected database (or table's database) to the target SQL buffer |
| p | Open a new query buffer and execute a preview with `LIMIT 100` |
| d | Describe the selected table's columns |
| r | Refresh the selected container; on the root, reload profiles |
| u / x | Move to parent / collapse parent |
| Ctrl-j / Ctrl-k | Next / previous sibling |
| y | Yank a table's quoted qualified name, or another node's name |
| q / ? | Close the panel / show key help |

Open DbTree from an SQL buffer to make it the target for `c`. If that buffer's
window disappears, or the buffer is no longer an editable SQL buffer, binding
creates a fresh query buffer rather than repurposing unrelated content. A panel
copied into another tab cannot dispatch actions against that tab's tree; open
that tab's own panel with `:DbTree`. Enter and `p` always create new query buffers, preserving old
SQL and its database binding. New SQL buffers use the editor window to the right
of DbTree, keeping previous buffers hidden rather than adding horizontal splits.
If no suitable editor window exists, a vertical split is created to the right.
Those buffers become the new target. All DbTree-created or bound SQL buffers
share one result panel per tab; later executions replace that panel's contents
instead of opening additional result windows. Standalone Dbext buffers retain
their per-buffer result panels. Rebinding
explicitly closes the target buffer's connection; the next query connects to the
chosen database. The SQL window's statusline shows the bound database/file.
Ordinary SQL buffers can still execute writes through Dbext; DbTree is not a
read-only database session. Use a read-only database account when appropriate.

Metadata uses short-lived connections, separate from SQL editor connections.
Expansion is synchronous, cached until refresh, with 5-second connection and
10-second remote metadata timeouts. SQLite metadata opens files read-only; private
`:memory:` databases are unsupported. SQLite filenames are normalized when profiles
are loaded. If database discovery is denied, the configured database remains
available with an error annotation. Refresh retries failed loads.

Hiding/reopening the panel preserves in-memory expansion state. Nothing is saved
to disk, and closing a tab discards its tree. SQL connections belong to buffers,
not panels: wipe an SQL buffer (`:bwipeout`) to close its connection, or exit Vim
to close all connections. Existing file-backed SQL buffers keep their normal
buffer-lifetime options when bound from DbTree. New query scratch buffers stay
hidden rather than being wiped when their windows close.

Dbext displays at most 5,000 rows per query; DbTree previews additionally use
`LIMIT 100` on the server. MySQL results that reach the cap or leave unread result
sets cause the connection to close rather than draining unlimited rows. Vim warns
that uncommitted changes may have rolled back; the next query reconnects using the
prior database binding. This also discards session variables and temporary tables.
Use explicit limits and the native client for stored procedures or batches that
combine writes with large result sets. MSSQL disposes the user cursor before
checking the current database, without a Python loop fetching discarded rows.

截图
=============

编译

![jie tu](https://raw.github.com/shrekwang/vinja/master/doc/meta/compile.jpg)

调试

![jie tu](https://raw.github.com/shrekwang/vinja/master/doc/meta/jdb-print2.jpg)
