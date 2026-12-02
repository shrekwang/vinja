"""Database metadata without Vim state or editor connections."""

from contextlib import closing
from pathlib import Path
import sqlite3


SUPPORTED = ("mysql", "postgresql", "sqlite")


def quote_identifier(engine, name):
    quote = "`" if engine == "mysql" else '"'
    return quote + name.replace(quote, quote * 2) + quote


def table_name(profile, table, schema=None):
    engine = profile["servertype"]
    namespace = profile.get("database") if engine == "mysql" else schema
    parts = [namespace, table] if namespace else [table]
    return ".".join(quote_identifier(engine, part) for part in parts)


def preview_sql(profile, table, schema=None):
    return "SELECT * FROM %s LIMIT 100;" % table_name(profile, table, schema)


class Catalog:
    def __init__(self, connect):
        self.connect = connect

    def query(self, profile, sql, params=None):
        profile = dict(profile)
        engine = profile["servertype"]
        if engine not in SUPPORTED:
            raise ValueError("DbTree does not support %s yet" % engine)
        if engine == "sqlite":
            if profile["file"] == ":memory:":
                raise ValueError("DbTree requires a SQLite file, not a private :memory: database")
            uri = Path(profile["file"]).expanduser().resolve().as_uri() + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=5)
        else:
            if engine == "mysql":
                profile.update(connection_timeout=5, read_timeout=10, write_timeout=10)
            else:
                profile["connect_timeout"] = 5
                profile["options"] = (profile.get("options", "") + " -c statement_timeout=10000").strip()
            conn = self.connect(profile)
        with closing(conn):
            with closing(conn.cursor()) as cursor:
                if params is None:
                    cursor.execute(sql)
                else:
                    cursor.execute(sql, params)
                columns = [item[0] for item in cursor.description]
                return columns, cursor.fetchall()

    def databases(self, profile):
        engine = profile["servertype"]
        if engine == "mysql":
            sql = "SHOW DATABASES"
        elif engine == "postgresql":
            sql = ("SELECT datname FROM pg_database WHERE NOT datistemplate "
                   "AND datallowconn AND has_database_privilege(datname, 'CONNECT') ORDER BY datname")
        else:
            raise ValueError("DbTree does not support database discovery for %s" % engine)
        return [row[0] for row in self.query(profile, sql)[1]]

    def schemas(self, profile):
        sql = ("SELECT schema_name FROM information_schema.schemata "
               "WHERE schema_name NOT IN ('pg_catalog', 'information_schema') "
               "AND schema_name !~ '^pg_toast' ORDER BY schema_name")
        return [row[0] for row in self.query(profile, sql)[1]]

    def tables(self, profile, schema=None):
        engine = profile["servertype"]
        if engine == "sqlite":
            sql = ("SELECT name FROM sqlite_master WHERE type IN ('table', 'view') "
                   "AND substr(name, 1, 7) != 'sqlite_' ORDER BY name")
            params = None
        else:
            sql = ("SELECT table_name FROM information_schema.tables "
                   "WHERE table_schema = %s ORDER BY table_name")
            params = (profile["database"] if engine == "mysql" else schema,)
        return [row[0] for row in self.query(profile, sql, params)[1]]

    def describe(self, profile, table, schema=None):
        engine = profile["servertype"]
        if engine == "sqlite":
            sql = 'SELECT name, type, "notnull", dflt_value, pk FROM pragma_table_info(?) ORDER BY cid'
            params = (table,)
        else:
            sql = ("SELECT column_name, data_type, is_nullable, column_default "
                   "FROM information_schema.columns WHERE table_schema = %s "
                   "AND table_name = %s ORDER BY ordinal_position")
            params = (profile["database"] if engine == "mysql" else schema, table)
        return self.query(profile, sql, params)
