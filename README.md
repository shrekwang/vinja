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
query when the selected profile changes. Visual SQL execution still uses the
existing semicolon splitter, so use single-statement execution for SQL containing
embedded semicolons (for example, function bodies).

截图
=============

编译

![jie tu](https://raw.github.com/shrekwang/vinja/master/doc/meta/compile.jpg)

调试

![jie tu](https://raw.github.com/shrekwang/vinja/master/doc/meta/jdb-print2.jpg)
