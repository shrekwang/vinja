import vim
import os.path
import re
import sys
import logging
import difflib
import json

conn_pool = {}
conn_profiles = {}

MAX_ROW_COUNT = 5000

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
            sql = """ SELECT table_name FROM INFORMATION_SCHEMA.TABLES
            where table_name like '%%%s%%' and table_schema='%s' """ % (name, dbext.dbname)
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
            sql = """ SELECT name AS table_name FROM sqlite_master
                WHERE type = 'table' AND name LIKE '%%%s%%' ORDER BY name """ % name.replace("'", "''")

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
        global dbext
        dbext = Dbext()
        dbext.promptDbOption()

    @staticmethod
    def getOutputBuffer():
        bufnum= vim.eval("bufnr('%')")
        bufname = "VinjaView_dbext%s" %(bufnum)
        dbext_output_buffer = None
        Dbext.createDbOutputBuffer(bufnum)
        for buffer in vim.buffers:
            if buffer.name and buffer.name.find(bufname) > -1 :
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

    def queryVisualSQL(self):
        sql = MiscUtil.getVisualBlock()
        outBuffer = Dbext.getOutputBuffer()
        append = False
        for index,item in enumerate(sql.split(";")):
            if item.strip() != "" :
                columns,result = dbext.query(item)
                if columns :
                    result = dbext.format(columns,result)
                if index!=0 :
                    append = True
                output(result,outBuffer,append)

    def queryVisualSQLToJson(self):
        sql = MiscUtil.getVisualBlock()
        outBuffer = Dbext.getOutputBuffer()
        append = False
        for index,item in enumerate(sql.split(";")):
            if item.strip() != "" :
                columns,result = dbext.query(item)
                r = [dict((columns[i], value) for i, value in enumerate(row)) for row in result]
                output(json.dumps(r,indent=4, sort_keys=True,ensure_ascii=False), outBuffer, False)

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
        vim.command("let b:connection_parameter = input('')")
        if self.existsConnParameter():
            params = vim.eval("b:connection_parameter").split(",")
            if len(params) < 5 :
                vim.command("unlet b:connection_parameter")
                print("the parameter your enterd is not correct.")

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
        if db_profile["servertype"] == "sqlite" :
            strTemplate = r"setl statusline=\ Line:\ %%l/%%L:%%c\ \ File:'%s'\ "
            strValue = (db_profile["file"],)
        elif db_profile["servertype"] == "oracle" :
            strTemplate = r"setl statusline=\ Line:\ %%l/%%L:%%c\ \ Host:'%s'\ \ SID:'%s'"
            strValue = (db_profile["host"],db_profile["sid"])
        else :
            strTemplate = r"setl statusline=\ Line:\ %%l/%%L:%%c\ \ Host:'%s'\ \ Database:'%s'\ Port:'%s'"
            port="none"
            if db_profile.get("port") != None:
                port=db_profile["port"]
            strValue = (db_profile["host"],self.dbname, port)

        vim.command(strTemplate % strValue )
        vim.command("redraw!")
        return


    def promptDbOption(self):
        dbconfs = self.loadConf(os.path.join(VinjaConf.getDataHome(), "db.conf"))
        if dbconfs == None :
            return
        for index,item in enumerate(dbconfs):
            if item["servertype"] == "sqlite" :
                print(" %s : %s "  % ( str(index) , item["file"] ))
            elif item["servertype"] == "oracle" :
                print(" %s : %s %s %s " % (str(index), item["host"].ljust(16),item["sid"].ljust(12),item["user"]))
            else :
                print(" %s : %s %s " % (str(index), item["host"].ljust(16),item["con_name"]))

        vim.command("let b:profile_index = input('please enter a selection')")
        #clear temp connection parameter
        if self.existsConnParameter() :
            vim.command("unlet b:connection_parameter")

        db_profile = self.getDbOption()
        if db_profile == None :  return

        self.dbname="none"
        if db_profile.get("database") != None:
            self.dbname=db_profile["database"]
        self.renderStatusLine(db_profile)

        self.renderStatusLine(db_profile)
        return

    def getDbOption(self):

        if self.existsConnParameter():
            db_profile = self.getTempProfile()
            return db_profile

        dbconfs = self.loadConf(os.path.join(VinjaConf.getDataHome(),"db.conf"))
        if dbconfs == None : return
        if (len(dbconfs)==1) :
            db_profile = dbconfs[0]
            return db_profile

        exists = vim.eval("exists('b:profile_index')")
        if exists  ==  "1" :
            selection = vim.eval("b:profile_index")
            db_profile = dbconfs[int(selection)]
            return db_profile

        for index,item in enumerate(dbconfs):
            print(str(index) + ": " + item["host"] + ":  " + item["database"])
        vim.command("let b:profile_index = input('please enter a selection')")
        selection = vim.eval("b:profile_index")
        db_profile = dbconfs[int(selection)]

        return db_profile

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
            if profile.get("sslmode") is not None:
                config["sslmode"] = profile["sslmode"]
            conn = psycopg.connect(**config)
        elif server_type == "sqlite":
            import sqlite3 as sqlite
            conn = sqlite.connect(profile["file"])

        return conn

    def query(self, sql, returnColType = False, params = None):

        db_profile = self.getDbOption()
        if db_profile == None :
            return (None, "", []) if returnColType else (None, "")
        server_type = db_profile["servertype"]
        if server_type == "postgresql" and re.match(r"^\s*use\s+", sql, re.IGNORECASE):
            message = "PostgreSQL does not support USE; select a db.conf profile for the target database."
            return (None, message, []) if returnColType else (None, message)

        bufnum= vim.eval("bufnr('%')")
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

            if sql.strip().startswith("use "):
                self.dbname = sql[4:].strip().replace(";", "")
                self.renderStatusLine(db_profile)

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
            conn.commit()
        except Exception as reason:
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
            conn = conn_pool.get(vim.eval("bufnr('%')"))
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
        bufnum= vim.eval("bufnr('%')")
        bufname = "VinjaView_dbext%s" %(bufnum)
        vim.command("bw! %s" %bufname)
        dbext = None

class SzDbCompletion(object):

    @staticmethod
    def completion(findstart,base):
        if str(findstart) == "1":
            (row,col) = vim.current.window.cursor
            line = vim.current.buffer[row-1]

            index = 0
            for i in range(col-1,-1, -1):
                char = line[i]
                if char in " ;,.'()" :
                    index = i + 1
                    break

            cmd = "let g:SzCompletionIndex = %s" %str(index)
        else:
            result = SzDbCompletion.getCompleList(base)
            liststr = "['" + "','".join(item.replace("'", "''") for item in result) + "']"
            cmd = "let g:SzCompletionResult = %s" % liststr
        vim.command(cmd)

    @staticmethod
    def getCompleList(base):
        (currentCurPos,sql,valueExp,parentContext) = SzDbCompletion.getContextInfo()
        tableDefStartPos = sql.find("from")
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
            fromClause = sql[tableDefStartPos + 4 : tableDefEndPos].split(",")
            tables = []
            contextTable = None
            for item in fromClause:
                alias = ""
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

        result = SzDbCompletion.filterList(completeList,base)
        return result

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
        elif server_type == "mysql":
            tableCon = "','".join(tableList)
            tableCon = "'%s'" % tableCon
            conditions = []
            for tableName in tableList :
                if tableName.find(".") > -1: 
                    schema, tableName = tableName.split(".")
                    conditions.append("( table_name = '%s' and table_schema = '%s' )" % ( tableName.upper(),schema.upper()) )
                else :
                    conditions.append("( table_name = '%s' )" %  tableName.upper())
            conditionStr = " or ".join(conditions)
            sql = " SELECT lower(COLUMN_NAME) FROM information_schema.columns WHERE %s " % conditionStr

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
        if server_type == "oracle":
            sql = "select lower(table_name) from all_tables where owner = '%s'" % schema.upper()
        elif server_type == "mssql":
            sql = "SELECT lower(name) FROM sysobjects where type = 'U' "
        elif server_type == "mysql":
            sql = "select lower(table_name) from information_schema.tables where table_schema ='%s'" % schema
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
    def getContextInfo():
        (row,col) = vim.current.window.cursor
        buffer = vim.current.buffer
        startRow = 0
        endRow = len(buffer)

        for i in range(row-1,-1, -1):
            if buffer[i].strip() == "" or buffer[i].endswith(";") :
                startRow = i + 1
                break

        for i in range(row,endRow):
            if buffer[i].strip() == "" or buffer[i].endswith(";") :
                endRow = i
                break

        if endRow == 1 :
            sql = buffer[0]
        else :
            sql = " ".join(buffer[startRow:endRow])

        currentCurPos = 0
        for i in range(startRow, row-1):
            print(currentCurPos , len(buffer[i]), i)
            currentCurPos = currentCurPos + len(buffer[i])
        currentCurPos = col + currentCurPos

        currentLine = buffer[row-1][0:col]
        if currentLine.find(" ") > -1 :
            lastToken = currentLine[currentLine.rfind(" ") + 1 : ]
        else :
            lastToken = currentLine

        valueExp = False
        if lastToken.find("'") > -1 :
            valueExp = True

        parentContext = None
        if lastToken.find(".") > -1 :
            parentContext = lastToken[0:lastToken.rfind(".")]

        return currentCurPos, sql, valueExp, parentContext

