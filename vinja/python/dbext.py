import vim
import os.path
import re
import sys
import logging
import difflib
import json

conn_pool = {}
conn_profiles = {}
bound_profiles = {}

MAX_ROW_COUNT = 5000


def splitStatements(sql, server_type="sqlite"):
    statements = []
    start = index = 0
    quote = None
    backslash = False
    block_depth = 0
    line_comment = False
    has_code = False
    mysql = server_type == "mysql"
    postgres = server_type == "postgresql"
    nested_comments = server_type in ("postgresql", "mssql")
    quotes = "'\"" + ("`" if server_type in ("mysql", "sqlite") else "")
    quotes += "[" if server_type in ("sqlite", "mssql") else ""
    while index < len(sql):
        char = sql[index]
        pair = sql[index:index + 2]
        if line_comment:
            if char in "\r\n":
                line_comment = False
        elif block_depth:
            if pair == "/*" and nested_comments:
                block_depth += 1
                index += 1
            elif pair == "*/":
                block_depth -= 1
                index += 1
        elif quote:
            if backslash and char == "\\":
                index += 1
            elif sql.startswith(quote, index):
                index += len(quote) - 1
                doubled = len(quote) == 1 and not (quote == "]" and server_type == "sqlite")
                if doubled and sql[index + 1:index + 2] == quote:
                    index += 1
                else:
                    quote = None
        elif (pair == "--" and (not mysql or index + 2 == len(sql)
                                or sql[index + 2].isspace() or ord(sql[index + 2]) < 32)):
            line_comment = True
            index += 1
        elif mysql and char == "#":
            line_comment = True
        elif pair == "/*":
            block_depth = 1
            if mysql and sql[index:index + 3] == "/*!":
                has_code = True
            index += 1
        elif char == ";":
            if has_code:
                statements.append(sql[start:index].strip())
            start = index + 1
            has_code = False
        else:
            if mysql and not has_code and re.match(r"DELIMITER\b", sql[index:], re.IGNORECASE):
                raise ValueError("DELIMITER directives are not supported; execute one statement at a time.")
            if not char.isspace():
                has_code = True
            if char in quotes:
                quote = "]" if char == "[" else char
                escape_string = (postgres and char == "'" and index > 0
                                 and sql[index - 1] in "eE"
                                 and (index == 1 or not re.match(r"[\w$]", sql[index - 2])))
                backslash = (mysql and char in "'\"") or escape_string
            elif postgres and char == "$" and (index == 0 or not re.match(r"[\w$]", sql[index - 1])):
                match = re.match(r"\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$", sql[index:])
                if match:
                    quote = match.group()
                    backslash = False
                    index += len(quote) - 1
        index += 1
    if has_code:
        statements.append(sql[start:].strip())
    return statements


class QueryUtil(object):

    @staticmethod
    def queryDataBases():
        bufnumber= vim.eval("bufnr('%')")
        db_profile = dbext.getDbOption()
        if db_profile == None :  
            return
        outBuffer = Dbext.getOutputBuffer()
        server_type = db_profile["servertype"]
        if server_type == "mssql":
            sql = """ SELECT name 
                FROM master.dbo.sysdatabases
                WHERE  DATABASEPROPERTYEX(name, 'Status') = 'ONLINE'
                and name not in ('master','tempdb','model','msdb') """
        elif server_type == "mysql":
            sql = " show databases "
        elif server_type == "postgresql":
            sql = "SELECT datname FROM pg_database WHERE NOT datistemplate AND datallowconn ORDER BY datname"

        columns,result = dbext.query(sql)

        if not columns :
            output(result, outBuffer)
        else :
            output(dbext.format(columns, result), outBuffer)

    @staticmethod
    def queryTables(visualMode = False):
        name = ""
        if visualMode :
            name = MiscUtil.getVisualBlock()
        columns , result = QueryUtil.queryTablesByName(name)
        outBuffer = Dbext.getOutputBuffer()
        if not columns :
            output(result, outBuffer)
        else :
            output(dbext.format(columns, result), outBuffer)

    @staticmethod
    def getAllTables():
        profile = dbext.getDbOption()
        if profile and profile["servertype"] == "postgresql":
            columns, rows = dbext.query("""
                SELECT quote_ident(c.relname) AS name
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
                  AND pg_table_is_visible(c.oid)
                  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                  AND n.nspname !~ '^pg_toast'
                UNION
                SELECT quote_ident(schema_name) FROM information_schema.schemata
                WHERE schema_name NOT IN ('pg_catalog', 'information_schema')
                  AND schema_name !~ '^pg_toast'
                ORDER BY name
            """)
            return [row[0] for row in rows] if columns else []
        if profile and profile["servertype"] == "sqlite":
            return SzDbCompletion.getTableList("main")
        if profile and profile["servertype"] == "mysql":
            columns, rows = QueryUtil.queryTablesByName("")
            names = [row[0] for row in rows] if columns else []
            columns, rows = dbext.query("SHOW DATABASES")
            if columns:
                names.extend(row[0] for row in rows)
            return ['`' + name.replace('`', '``') + '`' for name in names]
        name = ""
        columns , result = QueryUtil.queryTablesByName(name)
        tableList = []
        for dataRow in result :
            tableList.append(dataRow[0].lower())

        sql = " show databases "
        columns,result = dbext.query(sql)
        for dataRow in result :
            tableList.append(dataRow[0].lower())

        return tableList

    @staticmethod
    def queryTablesByName(name):
        bufnumber= vim.eval("bufnr('%')")
        db_profile = dbext.getDbOption()
        if db_profile == None :  
            return
        server_type = db_profile["servertype"]
        if server_type == "oracle":
            sql = """ select table_name from user_tables 
                where table_name like '%%%s%%' """ 
            sql = sql % name.upper()
        elif server_type == "mssql":
            sql = """SELECT  table_schema+'.'+table_name as table_name FROM 
                INFORMATION_SCHEMA.TABLES where table_name like '%%%s%%' order by table_name """
            sql = sql % name
        elif server_type == "mysql":
            return dbext.query(""" SELECT table_name FROM INFORMATION_SCHEMA.TABLES
                WHERE table_name LIKE %s AND table_schema = COALESCE(%s, DATABASE()) """,
                params=("%" + name + "%", db_profile.get("database")))
        elif server_type == "postgresql":
            return dbext.query("""
                SELECT quote_ident(table_schema) || '.' || quote_ident(table_name) AS table_name
                FROM information_schema.tables
                WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
                  AND table_schema !~ '^pg_toast'
                  AND table_name ILIKE %s
                ORDER BY table_schema, table_name
            """, params=("%" + name + "%",))
        elif server_type == "sqlite":
            return dbext.query(""" SELECT name AS table_name FROM sqlite_master
                WHERE type = 'table' AND name LIKE ? ORDER BY name """,
                params=("%" + name + "%",))

        columns,result = dbext.query(sql)
        return columns, result
        

    @staticmethod
    def descTable():
        bufnumber= vim.eval("bufnr('%')")
        db_profile = dbext.getDbOption()
        if db_profile == None :  
            return

        outBuffer = Dbext.getOutputBuffer()
        name = MiscUtil.getVisualBlock()
        server_type = db_profile["servertype"]
        if server_type == "oracle":
            schema = db_profile["user"]
            if name.find(".") > -1: 
                schema, name = name.split(".")
            sql = """select column_name,data_type,data_length from all_tab_columns 
                where table_name = '%s' and owner = '%s' """ % (name.upper(), schema.upper())

        elif server_type == "mssql":
            sql = """ select column_name, data_type,  character_maximum_length , is_nullable
                        from information_schema.columns
                        where table_schema+'.'+table_name = '%s';

                        select a.table_schema+'.'+a.table_name as table_name ,a.constraint_name,
                        a.column_name,b.constraint_type from 
                        information_schema.key_column_usage a, information_schema.table_constraints b 
                        where a.table_schema=b.table_schema 
                        and a.table_name=b.table_name
                        and a.constraint_name = b.constraint_name
                        and a.table_schema+'.'+a.table_name = '%s' """ % (name,name)

        elif server_type == "mysql":
            sql = " show create table %s " % name
            columns,result = dbext.query(sql)
            result = result[0][1]
            output(result,outBuffer,False)
            return

        elif server_type == "postgresql":
            columns, result = dbext.query("""
                SELECT attname AS column_name,
                       format_type(atttypid, atttypmod) AS data_type,
                       NOT attnotnull AS is_nullable,
                       pg_get_expr(d.adbin, d.adrelid) AS column_default
                FROM pg_attribute a
                LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
                WHERE a.attrelid = to_regclass(%s) AND a.attnum > 0 AND NOT a.attisdropped
                ORDER BY a.attnum
            """, params=(name,))
            output(dbext.format(columns, result) if columns else result, outBuffer)
            return

        append = False
        for index,item in enumerate(sql.split(";")):
            if item.strip() != "" :
                columns,result = dbext.query(item)
                if columns :
                    result = dbext.format(columns,result)
                if index!=0 :
                    append = True
                output(result,outBuffer,append)

    @staticmethod
    def generateSQL():

        db_profile = dbext.getDbOption()
        if db_profile == None :  
            return
        name = MiscUtil.getVisualBlock()
        outBuffer = Dbext.getOutputBuffer()
        server_type = db_profile["servertype"]

        if server_type == "postgresql":
            columns, rows = dbext.query("""
                SELECT quote_ident(n.nspname) || '.' || quote_ident(c.relname)
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE c.oid = to_regclass(%s)
            """, params=(name,))
            if not columns or not rows:
                output(rows if not columns else "Table not found: " + name, outBuffer)
                return
            name = rows[0][0]
            columns, rows, colTypes = dbext.query("SELECT * FROM %s LIMIT 1" % name, returnColType=True)
            if not columns:
                output(rows, outBuffer)
                return
            insertSql = dbext.exportToSqlInternal(name, columns, rows or [(None,) * len(columns)], colTypes)[0]
            from psycopg import sql as pgsql
            assignments = ", ".join(pgsql.Identifier(column).as_string() + " = %s" for column in columns)
            output(insertSql + "\nupdate %s set %s where <condition>;" % (name, assignments), outBuffer)
            return

        col_names = []
        values =[] 

        if server_type == "oracle":
            sql = """select column_name from user_tab_columns 
                where table_name = '%s' """ % name.upper()
            col_names = [row[0] for row in dbext.query(sql)[1]]
            sql = "select top 1 * from %s " % name
            values = [str(v)[0:30] for v in dbext.query(sql)[1][0] ]

        elif server_type == "mssql":
            sql = """select column_name, data_type,  character_maximum_length  
                        from information_schema.columns where table_schema+'.'+table_name = '%s'; """ % name

            col_names = [row[0] for row in dbext.query(sql)[1]]
            sql = "select top 1 * from %s " % name
            values = [str(v)[0:30] for v in dbext.query(sql)[1][0] ]
        elif server_type == "mysql":
            sql = """select column_name, data_type,  character_maximum_length  
                        from information_schema.columns where table_name = '%s' and table_schema=database() """ % name

            col_names = [row[0] for row in dbext.query(sql)[1]]
            sql = "select * from %s limit 1" % name 
            values = [str(v)[0:30] for v in dbext.query(sql)[1][0] ]

        params = (name, ",".join(col_names),"'" + "','".join(values) + "'")
        insertSql = "insert into %s (%s) \n values (%s) \n" % params
        params = (name, " = ?,".join(col_names) )
        updateSql = "update %s set %s where id = ?" % params
        output(insertSql + updateSql, outBuffer)

class Dbext(object):

    @staticmethod 
    def runApp():
        dbext.promptDbOption()

    @staticmethod
    def outputKey():
        if vim.eval("get(b:, 'vinja_dbtree_query', 0)") == "1":
            import dbtree
            return "_tree_" + dbtree.tab_id()
        return vim.eval("bufnr('%')")

    @staticmethod
    def getOutputBuffer():
        bufnum = Dbext.outputKey()
        bufname = "VinjaView_dbext%s" %(bufnum)
        dbext_output_buffer = None
        Dbext.createDbOutputBuffer(bufnum)
        for buffer in vim.buffers:
            if buffer.name and os.path.basename(buffer.name) == bufname:
                dbext_output_buffer = buffer
                break
        return dbext_output_buffer

    @staticmethod
    def createDbOutputBuffer(bufnum):
        vim.command("call SwitchToVinjaView('dbext%s')" %(bufnum) )
        #vim.command("noremap <buffer> a 21zh")
        #vim.command("noremap <buffer> f 21zl")
        vim.command("setlocal nostartofline")
        listwinnr = str(vim.eval("winnr('#')"))
        vim.command("exec '" + listwinnr + " wincmd w'")

    def __init__(self):
        self.dbname="none"

    def bindProfile(self, profile):
        profile = dict(profile)
        bufnum = str(vim.eval("bufnr('%')"))
        self.close_buffer(bufnum)
        bound_profiles[bufnum] = profile
        vim.command("unlet! b:connection_parameter b:profile_index")
        self.renderStatusLine(profile)

    def close_buffer(self, bufnum):
        bufnum = str(bufnum)
        conn = conn_pool.pop(bufnum, None)
        conn_profiles.pop(bufnum, None)
        bound_profiles.pop(bufnum, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                logging.warning("Could not close database connection for buffer %s", bufnum)

    def close_all(self):
        for bufnum in set(conn_pool) | set(conn_profiles) | set(bound_profiles):
            self.close_buffer(bufnum)

    def showQuery(self, sql, params=None):
        columns, result = self.query(sql, params=params)
        if columns:
            result = self.format(columns, result)
        output(result, self.getOutputBuffer(), False)

    def executeOneStatement(self, sql_type):
        if sql_type == "visual" :
            sql = MiscUtil.getVisualBlock()
        else :
            (row,col) = vim.current.window.cursor
            vim_buffer = vim.current.buffer
            sql = vim_buffer[row-1]
        outBuffer = Dbext.getOutputBuffer()
        columns,result = dbext.query(sql)
        if columns :
            result = dbext.format(columns,result)
        output(result,outBuffer,False)


    def exportResultToSQL(self):
        sql = MiscUtil.getVisualBlock()
        outBuffer = Dbext.getOutputBuffer()
        tablename = "xxxx"
        reobj = re.compile(r".*(?<=from) (\w+).*", re.IGNORECASE)
        profile = self.getDbOption()
        if profile and profile["servertype"] == "postgresql":
            identifier = r'(?:"(?:[^"]|"")+"|[a-zA-Z_][\w$]*)'
            reobj = re.compile(r'\bfrom\s+(' + identifier + r'(?:\s*\.\s*' + identifier + r')?)', re.IGNORECASE)
        match = reobj.search(sql)
        if match : 
            tablename = match.group(1)

        columns,rows, colTypes = dbext.query(sql, returnColType=True)
        if not columns:
            output(rows, outBuffer)
            return
        result = dbext.exportToSqlInternal(tablename, columns,rows, colTypes)
        output(result,outBuffer)

    def visualStatements(self):
        profile = self.getDbOption()
        if not profile:
            return []
        try:
            return splitStatements(MiscUtil.getVisualBlock(), profile["servertype"])
        except ValueError as reason:
            print(str(reason))
            return []

    def queryVisualSQL(self):
        statements = self.visualStatements()
        outBuffer = Dbext.getOutputBuffer()
        for index, item in enumerate(statements):
            columns, result = dbext.query(item)
            if columns:
                result = dbext.format(columns, result)
            output(result, outBuffer, index != 0)
            if columns is None:
                break

    def queryVisualSQLToJson(self):
        statements = self.visualStatements()
        outBuffer = Dbext.getOutputBuffer()
        rows = []
        for item in statements:
            columns, result = dbext.query(item)
            if columns is None:
                print(str(result))
                break
            if columns:
                rows = [dict(zip(columns, row)) for row in result]
        output(json.dumps(rows, indent=4, sort_keys=True, ensure_ascii=False), outBuffer, False)

    def loadConf(self,path):
        confs = []
        if not os.path.exists(path):
            print("db conf file not existed.")
            return None
        file = open(path,"r")
        try :
            for line in file:
                if line.strip() == "" : continue
                if line.strip().startswith("#") : continue
                try :
                    confs.append(eval("dict(" + line + ")"))
                except :
                    pass
            return confs
        except :
            print("db conf file content is not valid.")
            return None

    def existsConnParameter(self):
        exists = vim.eval("exists('b:connection_parameter')")
        if exists  ==  "1" :
            return True
        return False

    def promptTempOption(self):
        print("please input parameter as follows: dbtype,host,user,password,database")
        try:
            choice = vim.Function('input')('')
        except (KeyboardInterrupt, vim.error):
            return
        if isinstance(choice, bytes):
            choice = choice.decode(vim.eval("&encoding"))
        params = choice.split(",")
        if (len(params) != 5 or params[0] not in ("mysql", "mssql", "postgresql")
                or not params[1] or not params[2]):
            print("the parameter your enterd is not correct.")
            return
        profile = dict(zip(("servertype", "host", "user", "password", "database"), params))
        self.bindProfile(profile)
        vim.current.buffer.vars["connection_parameter"] = choice
        return profile

    def getTempProfile(self):
        db_profile = {}
        if self.existsConnParameter():
            try :
                params = vim.eval("b:connection_parameter").split(",")
                db_profile["servertype"] = params[0]
                db_profile["host"] = params[1]
                db_profile["user"] = params[2]
                db_profile["password"] = params[3]
                db_profile["database"] = params[4]
            except :
                print("get db temp connection parameter error")
                return {}
        return db_profile


    def renderStatusLine(self,db_profile):
        if db_profile["servertype"] == "sqlite":
            details = "File:'%s'" % db_profile["file"]
        elif db_profile["servertype"] == "oracle":
            details = "Host:'%s'  SID:'%s'" % (db_profile["host"], db_profile["sid"])
        else:
            details = "Host:'%s'  Database:'%s' Port:'%s'" % (
                db_profile.get("host", "none"), db_profile.get("database") or "none",
                db_profile.get("port") or "none")
        statusline = " Line: %l/%L:%c  " + details.replace("%", "%%")
        if hasattr(vim, "current") and hasattr(vim.current.window, "options"):
            vim.current.window.options["statusline"] = statusline
        else:
            # Older Vim stubs do not expose window options.
            literal = statusline.replace("\r", " ").replace("\n", " ").replace("'", "''")
            vim.command("let &l:statusline = '%s'" % literal)
        vim.command("redraw!")


    def promptDbOption(self):
        dbconfs = self.loadConf(os.path.join(VinjaConf.getDataHome(), "db.conf"))
        return self.selectDbOption(dbconfs)

    def selectDbOption(self, dbconfs):
        if not dbconfs:
            return
        for index, item in enumerate(dbconfs):
            if item["servertype"] == "sqlite":
                label = item["file"]
            else:
                label = "%s %s" % (item.get("host", ""),
                                    item.get("con_name", item.get("database", item.get("sid", ""))))
            print(" %s : %s " % (index, label))
        try:
            choice = vim.Function('input')('please enter a selection')
        except (KeyboardInterrupt, vim.error):
            return
        if isinstance(choice, bytes):
            choice = choice.decode(vim.eval("&encoding"))
        if not re.fullmatch(r"[0-9]+", choice) or int(choice) >= len(dbconfs):
            return
        profile = dbconfs[int(choice)]
        self.bindProfile(profile)
        vim.current.buffer.vars["profile_index"] = choice
        return dict(profile)

    def getDbOption(self):
        profile = bound_profiles.get(str(vim.eval("bufnr('%')")))
        if profile is not None:
            return dict(profile)

        if self.existsConnParameter():
            db_profile = self.getTempProfile()
            return db_profile

        dbconfs = self.loadConf(os.path.join(VinjaConf.getDataHome(),"db.conf"))
        if not dbconfs:
            return
        exists = vim.eval("exists('b:profile_index')")
        if exists == "1":
            selection = str(vim.eval("b:profile_index"))
            if not re.fullmatch(r"[0-9]+", selection) or int(selection) >= len(dbconfs):
                return
            return dbconfs[int(selection)]
        if len(dbconfs) == 1:
            return dbconfs[0]
        return self.selectDbOption(dbconfs)

    def createConn(self,profile):
        conn = None
        server_type = profile["servertype"]
        if server_type == "oracle":
            import cx_Oracle
            dns_tns = cx_Oracle.makedsn(profile["host"],1521,profile["sid"])
            conn = cx_Oracle.connect(profile["user"], profile["password"], dns_tns)
        elif server_type == "mssql":
            import pyodbc
            if profile.get("database") != None:
                conn = pyodbc.connect(driver = '{SQL Server}',server=profile["host"],\
                        database=profile["database"], uid=profile["user"],  pwd = profile["password"] )
            else :
                conn = pyodbc.connect(driver = '{SQL Server}',server=profile["host"],\
                        uid=profile["user"],  pwd = profile["password"] )
        elif server_type == "mysql":
            import mysql.connector

            config = {
                'host': profile["host"],
                'user': profile["user"],
                'password': profile["password"],
                'port': int(profile.get("port", "3306")),  # Default to 3306 if not provided
                'charset': 'utf8mb4',  # mysql.connector handles unicode well with utf8
            }
            db_name = profile.get("database")
            if db_name is not None:
                config['database'] = db_name
            for option in ("connection_timeout", "read_timeout", "write_timeout"):
                if profile.get(option) is not None:
                    config[option] = int(profile[option])
            conn = mysql.connector.connect(**config)
        elif server_type == "postgresql":
            import psycopg
            config = {
                "host": profile["host"],
                "port": int(profile.get("port", 5432)),
                "user": profile["user"],
                "password": profile["password"],
                "dbname": profile.get("database") or "postgres",
            }
            for option in ("sslmode", "options"):
                if profile.get(option) is not None:
                    config[option] = profile[option]
            if profile.get("connect_timeout") is not None:
                config["connect_timeout"] = int(profile["connect_timeout"])
            conn = psycopg.connect(**config)
        elif server_type == "sqlite":
            import sqlite3 as sqlite
            config = {}
            if profile.get("timeout") is not None:
                config["timeout"] = float(profile["timeout"])
            conn = sqlite.connect(profile["file"], **config)

        return conn

    def query(self, sql, returnColType = False, params = None):

        db_profile = self.getDbOption()
        if db_profile == None :
            return (None, "", []) if returnColType else (None, "")
        server_type = db_profile["servertype"]
        if server_type == "postgresql" and re.match(r"^\s*use\s+", sql, re.IGNORECASE):
            message = "PostgreSQL does not support USE; select a db.conf profile for the target database."
            return (None, message, []) if returnColType else (None, message)

        bufnum = str(vim.eval("bufnr('%')"))
        conn = conn_pool.get(bufnum)
        cur = None
        try :
            if conn is not None and conn_profiles.get(bufnum) != db_profile:
                conn.close()
                conn_pool.pop(bufnum, None)
                conn_profiles.pop(bufnum, None)
                conn = None
            if conn is None:
                conn = self.createConn(db_profile)
                conn_pool[bufnum] = conn
                conn_profiles[bufnum] = dict(db_profile)

            cur = conn.cursor()
            if params is None:
                cur.execute(sql)
            else:
                cur.execute(sql, params)
            columns = []
            result = []
            colTypes = []
            if cur.description:
                for desc in cur.description:
                    columns.append(desc[0])
                    colTypes.append(desc[1])
                result = cur.fetchmany(MAX_ROW_COUNT)
            else :
                result.append("affected " + str(cur.rowcount) + " rows.")
            if server_type == "mysql":
                # Closing an unbuffered cursor may read or reject unread results.
                # Drop the socket instead; never drain an arbitrarily large result.
                unread = (getattr(conn, "unread_result", False)
                          or getattr(conn, "_have_next_result", False)
                          or getattr(conn, "more_results", False)
                          or (columns and len(result) == MAX_ROW_COUNT))
                if unread:
                    cur = None
                    self.close_buffer(bufnum)
                    bound_profiles[bufnum] = dict(db_profile)
                    print("Unread MySQL results discarded after at most %s rows; connection reset to its prior binding. "
                          "Uncommitted changes may have been rolled back." % MAX_ROW_COUNT)
                    return (columns, result, colTypes) if returnColType else (columns, result)
            if server_type in ("mysql", "mssql"):
                cur.close()
                cur = None
            conn.commit()
            if server_type in ("mysql", "mssql"):
                cur = conn.cursor()
                cur.execute("SELECT DATABASE()" if server_type == "mysql" else "SELECT DB_NAME()")
                # Fetch through EOF even for the one-row MySQL metadata result.
                rows = cur.fetchmany(2)
                if len(rows) != 1:
                    raise RuntimeError("Could not determine current database")
                cur.close()
                cur = None
                profile = dict(db_profile, database=rows[0][0])
                bound_profiles[bufnum] = profile
                conn_profiles[bufnum] = dict(profile)
                self.renderStatusLine(profile)
        except Exception as reason:
            if server_type in ("mysql", "mssql"):
                if server_type == "mssql" and cur is not None:
                    try:
                        cur.close()
                    except Exception:
                        pass
                cur = None
                self.close_buffer(bufnum)
                bound_profiles[bufnum] = dict(db_profile)
            if server_type == "postgresql" and conn is not None:
                try:
                    conn.rollback()
                except Exception:
                    conn_pool.pop(bufnum, None)
                    conn_profiles.pop(bufnum, None)
                    conn.close()
            message = str(reason.args[1]) if server_type == "mssql" and len(reason.args) > 1 else str(reason)
            return (None, message, []) if returnColType else (None, message)
        finally:
            if cur is not None:
                cur.close()
        if returnColType :
            return columns,result , colTypes
        else :
            return columns,result

    def convertForDis(self, value):
        value = str(value).rstrip().replace("\n","\\n")
        value = value.replace("\r","\\r")
        value = value.replace("\t","\\t")
        #null char
        value = value.replace("\x00"," ")
        return value

    def convertForSQL(self, v, colType):
        if v == None:
            return "NULL"
        if colType in (1, 2, 3, 8,9) :
            return self.convertForDis(v) 
        else :
            return "'" + self.convertForDis(v) +  "'"

    def chunkStr(self,values,chunkSize, joinStr, padStr):
        r = ",\n".join([padStr + joinStr.join(values[i:i + chunkSize]) for i in range(0, len(values), chunkSize)])
        return r

    def exportToSqlInternal(self,tablename,columns,rows, colTypes):
        profile = self.getDbOption()
        if profile and profile["servertype"] == "postgresql":
            from psycopg import sql as pgsql
            from psycopg.types.json import Jsonb
            conn = conn_pool.get(str(vim.eval("bufnr('%')")))
            names = pgsql.SQL(", ").join(pgsql.Identifier(column) for column in columns)
            statements = []
            for row in rows:
                values = pgsql.SQL(", ").join(
                    pgsql.Literal(Jsonb(value) if value is not None and colTypes[index] in (114, 3802) else value)
                    for index, value in enumerate(row))
                statements.append(pgsql.SQL("insert into {} ({}) values ({});\n").format(
                    pgsql.SQL(tablename), names, values).as_string(conn))
            return statements
        columns = ["`"+v+"`" for v in columns]
        col_str =  self.chunkStr(columns, 15, ",", "    ")
        sqls = []
        for row in rows :
            values = [self.convertForSQL(field, colTypes[index])  for index,field in enumerate(row)]
            vals_str = self.chunkStr(values, 15, ",", "    ")  
            insertSql = "insert into %s (\n%s) \n values (\n%s); \n" % (tablename, col_str , vals_str)
            sqls.append(insertSql)
        return sqls

    def exportToJsonInternal(self,columns,rows):
        pass

    def format(self,columns,rows):
        columns = [self.convertForDis(str(column).replace("\n", "\\n").replace("\r", "\\r"))
                   for column in columns]
        result = []
        maxlens = []
        for column in columns :
            maxlens.append(0)

        resultset = [columns]
        for row in rows :
            row = [self.convertForDis(field) for field in row]
            for index,field in enumerate(row):
                if (MiscUtil.displayWidth(field)>maxlens[index]):
                    maxlens[index] = MiscUtil.displayWidth(field)
            resultset.append(row)

        for index,field in enumerate(columns):
            if (MiscUtil.displayWidth(str(field))>maxlens[index]):
                maxlens[index] = MiscUtil.displayWidth(str(field))

        headline = ""
        for item in maxlens:
            headline = headline + "+" + ("-"*item) + "--"
        headline = headline+ "+" 

        for rowindex,row in enumerate(resultset):
            line = ""
            for index,field in enumerate(row):
                line = line+ "| " + field +  (maxlens[index]+1 - MiscUtil.displayWidth(field)) * " "
            if rowindex<2: result.append(headline)
            result.append(line + "|")
        result.append(headline)

        return result

    def exit(self):
        bufnum = Dbext.outputKey()
        bufname = "VinjaView_dbext%s" %(bufnum)
        vim.command("bw! %s" %bufname)
        dbext = None

class SzDbCompletion(object):

    _sqliteIdentifier = r'(?:"(?:[^"]|"")+"|`(?:[^`]|``)+`|\[[^\]]+\]|[^\s.,;"`\[\]]+)'
    _mysqlIdentifier = r'(?:`(?:[^`]|``)+`|[^\s.,;\x27"`\[\]]+)'
    _postgresIdentifier = r'(?:"(?:[^"]|"")+"|[^\s.,;\x27"`\[\]]+)'

    @staticmethod
    def completion(findstart,base):
        if str(findstart) == "1":
            (row,col) = vim.current.window.cursor
            line = vim.current.buffer[row-1]

            index, _, _ = SzDbCompletion.completionToken(line[:col])
            cmd = "let g:SzCompletionIndex = %s" %str(index)
        else:
            result = SzDbCompletion.getCompleList(base)
            if hasattr(vim, "vars"):
                vim.vars["SzCompletionResult"] = result
                return
            # Compatibility for legacy Vim test stubs without vim.vars.
            liststr = "[" + ",".join("'" + item.replace("'", "''").replace("\n", "\\n").replace("\r", "\\r")
                                     + "'" for item in result) + "]"
            cmd = "let g:SzCompletionResult = %s" % liststr
        vim.command(cmd)

    @staticmethod
    def getCompleList(base):
        (currentCurPos,sql,valueExp,parentContext) = SzDbCompletion.getContextInfo()
        fromMatch = re.search(r"\bfrom\b", sql, flags=re.IGNORECASE)
        tableDefStartPos = fromMatch.start() if fromMatch else -1
        match = re.search(r"(\bwhere\b)|(\bgroup\b)|(\border\b)",sql,flags=re.IGNORECASE)
        if (match) :
            tableDefEndPos = match.start()
        else :
            tableDefEndPos = len(sql)

        if tableDefStartPos < 0 :
            completeType = "keyword"
        elif currentCurPos > tableDefStartPos and currentCurPos <= tableDefEndPos :
            completeType = "table"
        else :
            completeType = "column"

        if valueExp :
            completeType = "word"

        if completeType == "keyword" :
            keywords = ["select","update","from","delete","group","order","where"]
            for item in keywords :
                if item.startswith(base):
                    return [item]

        completeList = []
        if completeType == "column":
            fromText = sql[tableDefStartPos + 4 : tableDefEndPos]
            profile = dbext.getDbOption()
            engine = profile.get("servertype") if profile else None
            quoted_identifiers = engine in ("sqlite", "mysql", "postgresql")
            if quoted_identifiers:
                identifier = getattr(SzDbCompletion, "_" + engine.replace("postgresql", "postgres") + "Identifier")
                tablePattern = identifier + r'(?:\s*\.\s*' + identifier + r')?'
                fromClause = re.findall(
                    r'(?:^|,)\s*(' + tablePattern + r')(?:\s+(?:AS\s+)?(' + identifier + r'))?',
                    fromText, re.IGNORECASE)
            else:
                fromClause = fromText.split(",")
            tables = []
            contextTable = None
            for item in fromClause:
                alias = ""
                if quoted_identifiers:
                    tableDef, alias = item
                else:
                    tableDef = item.strip()
                    spaceIndex = tableDef.find(" ")
                    if spaceIndex > -1 :
                        alias = tableDef[spaceIndex + 1 :].strip()
                        tableDef = tableDef[0:spaceIndex]
                if parentContext :
                    if tableDef == parentContext or alias == parentContext:
                        contextTable = tableDef
                        break
                tables.append(tableDef)
            if contextTable :
                completeList = SzDbCompletion.getColumnList([contextTable])
            else :
                completeList = SzDbCompletion.getColumnList(tables)
        elif completeType == "table" :
            if parentContext :
                completeList = SzDbCompletion.getTableList(parentContext)
            else :
                completeList = QueryUtil.getAllTables()
        else  :
            filebufferText = "\n".join([str(line) for line in vim.current.buffer])
            outBufferText = "\n".join([str(line) for line in Dbext.getOutputBuffer()])
            bufferText = "%s\n%s" %(filebufferText, outBufferText) 
            pattern = str(r"""%s[^\s'"]*""" % base.replace("*",r"\S+") )
            matches = re.findall(pattern,bufferText)
            completeList = []
            if matches :
                for item in matches :
                    if item not in completeList :
                        completeList.append(item)
            return completeList

        profile = dbext.getDbOption()
        if profile and profile["servertype"] in ("sqlite", "postgresql", "mysql"):
            def raw_name(name):
                if len(name) > 1 and name[0] in ('"', '`') and name[-1] == name[0]:
                    return name[1:-1].replace(name[0] * 2, name[0])
                return name
            prefix = base
            if prefix[:1] in ('"', '`'):
                delimiter = prefix[0]
                prefix = prefix[1:]
                if prefix.endswith(delimiter):
                    prefix = prefix[:-1]
                prefix = prefix.replace(delimiter * 2, delimiter)
            return [item for item in completeList if raw_name(item).casefold().startswith(prefix.casefold())]
        return SzDbCompletion.filterList(completeList,base)

    @staticmethod
    def filterList(srcList,exp):
        if exp.find("*") > -1 :
            pat = re.compile("^%s$" % exp.upper().replace("*",".*"))
        else:
            pat = re.compile("^%s.*" % exp.upper() )

        result = [str(item) for item in srcList if pat.match(item.upper())]
        if result == [] :
            result = difflib.get_close_matches(exp, srcList)
        return result

    @staticmethod
    def sqliteIdentifierParts(name, server_type="sqlite"):
        identifier = (SzDbCompletion._mysqlIdentifier if server_type == "mysql"
                      else SzDbCompletion._sqliteIdentifier)
        if not re.fullmatch(identifier + r'(?:\s*\.\s*' + identifier + r')?', name.strip()):
            return []
        parts = re.findall(identifier, name.strip())
        return [part[1:-1].replace(part[0] * 2, part[0])
                if part[0] in ('"', '`', '[') else part for part in parts]

    @staticmethod
    def getColumnList(tableList):
        db_profile = dbext.getDbOption()
        if db_profile == None :  return []
        server_type = db_profile["servertype"]
        if server_type == "postgresql":
            if not tableList:
                return []
            columns, rows = dbext.query("""
                SELECT quote_ident(a.attname)
                FROM unnest(%s::text[]) WITH ORDINALITY AS t(name, position)
                JOIN pg_attribute a ON a.attrelid = to_regclass(t.name)
                WHERE a.attnum > 0 AND NOT a.attisdropped
                ORDER BY t.position, a.attnum
            """, params=(tableList,))
            return list(dict.fromkeys(row[0] for row in rows)) if columns else []
        if server_type == "sqlite":
            result = []
            for table in tableList:
                parts = SzDbCompletion.sqliteIdentifierParts(table)
                if not parts:
                    continue
                schema = parts[0] if len(parts) == 2 else None
                columns, rows = dbext.query(
                    "SELECT name FROM pragma_table_info(?, ?) ORDER BY cid",
                    params=(parts[-1], schema))
                if columns:
                    result.extend('"' + row[0].replace('"', '""') + '"' for row in rows)
            return list(dict.fromkeys(result))
        if server_type == "mysql":
            conditions, params = [], []
            for table in tableList:
                parts = SzDbCompletion.sqliteIdentifierParts(table, "mysql")
                if not parts:
                    continue
                conditions.append("(table_name = %s AND table_schema = COALESCE(%s, DATABASE()))")
                params.extend((parts[-1], parts[0] if len(parts) == 2 else db_profile.get("database")))
            if not conditions:
                return []
            columns, rows = dbext.query(
                "SELECT column_name FROM information_schema.columns WHERE " + " OR ".join(conditions)
                + " ORDER BY ordinal_position", params=tuple(params))
            return list(dict.fromkeys('`' + row[0].replace('`', '``') + '`' for row in rows)) if columns else []
        schema = db_profile["user"]

        if server_type == "oracle":
            conditions = []
            for tableName in tableList :
                if tableName.find(".") > -1: 
                    schema, tableName = tableName.split(".")
                conditions.append("( table_name = '%s' and owner = '%s' )" % ( tableName.upper(),schema.upper()) )
            conditionStr = " or ".join(conditions)
            sql = "select lower(column_name) from all_tab_columns where %s " % conditionStr 
        elif server_type == "mssql":
            tableCon = "','".join(tableList)
            tableCon = "'%s'" % tableCon
            sql = """select column_name, data_type,  character_maximum_length , is_nullable
                          from information_schema.columns
                          WHERE table_schema+'.'+table_name in (%s) """ % tableCon

        tmpcolumns,result = dbext.query(sql)
        columns = []
        for dataRow in result :
            columns.append(dataRow[0])
        return  columns

    @staticmethod
    def getTableList(schema):
        db_profile = dbext.getDbOption()
        if db_profile == None :  return []
        server_type = db_profile["servertype"]
        if server_type == "sqlite":
            parts = SzDbCompletion.sqliteIdentifierParts(schema)
            if len(parts) != 1:
                return []
            schema = '"' + parts[0].replace('"', '""') + '"'
            columns, rows = dbext.query(
                "SELECT name FROM %s.sqlite_master WHERE type IN (?, ?) ORDER BY name" % schema,
                params=("table", "view"))
            return ['"' + row[0].replace('"', '""') + '"' for row in rows] if columns else []
        if server_type == "oracle":
            sql = "select lower(table_name) from all_tables where owner = '%s'" % schema.upper()
        elif server_type == "mssql":
            sql = "SELECT lower(name) FROM sysobjects where type = 'U' "
        elif server_type == "mysql":
            parts = SzDbCompletion.sqliteIdentifierParts(schema, "mysql")
            if len(parts) != 1:
                return []
            columns, rows = dbext.query(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = %s ORDER BY table_name",
                params=(parts[0],))
            return ['`' + row[0].replace('`', '``') + '`' for row in rows] if columns else []
        elif server_type == "postgresql":
            columns, rows = dbext.query("""
                SELECT quote_ident(table_name) FROM information_schema.tables
                WHERE table_schema = (parse_ident(%s))[1]
                ORDER BY table_name
            """, params=(schema,))
            return [row[0] for row in rows] if columns else []

        tmpcolumns,result = dbext.query(sql)
        tables = []
        for dataRow in result :
            tables.append(dataRow[0])
        return  tables
        


    @staticmethod
    def completionToken(text):
        start = component = index = 0
        quote = None
        while index < len(text):
            char = text[index]
            if quote:
                if char == quote:
                    if quote != "]" and text[index + 1:index + 2] == quote:
                        index += 1
                    else:
                        quote = None
            elif char in "\"`['":
                quote = "]" if char == "[" else char
            elif char.isspace() or char in ";,()":
                start = component = index + 1
            elif char == ".":
                component = index + 1
            index += 1
        parent = text[start:component - 1] if component > start else None
        return component, parent, quote == "'"

    @staticmethod
    def getContextInfo():
        (row,col) = vim.current.window.cursor
        buffer = vim.current.buffer
        sql = "\n".join(buffer)
        currentCurPos = sum(len(line) + 1 for line in buffer[:row - 1]) + col
        profile = dbext.getDbOption()
        try:
            statements = splitStatements(sql, profile["servertype"] if profile else "sqlite")
        except ValueError:
            statements = []
        offset = 0
        for statement in statements:
            start = sql.find(statement, offset)
            end = start + len(statement)
            if start <= currentCurPos <= end:
                sql = statement
                currentCurPos -= start
                break
            offset = end + 1

        _, parentContext, valueExp = SzDbCompletion.completionToken(buffer[row-1][0:col])

        return currentCurPos, sql, valueExp, parentContext

