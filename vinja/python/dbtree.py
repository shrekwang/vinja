"""A tab-local database navigator; rendering never performs database I/O."""

import uuid
from pathlib import Path
import vim
from db_catalog import Catalog, SUPPORTED, preview_sql, table_name


_trees = {}


def display_name(value):
    return str(value).replace("\r", r"\r").replace("\n", r"\n").replace("\t", r"\t")


class DbNode:
    def __init__(self, kind, name, key, profile=None, parent=None, schema=None):
        self.kind = kind
        self.name = name
        self.key = key
        self.profile = profile
        self.parent = parent
        self.schema = schema
        self.children = []
        self.expanded = kind == "root"
        self.loaded = False
        self.error = None

    @property
    def container(self):
        return self.kind != "table"


class DatabaseTree:
    def __init__(self, backend, config_path):
        self.backend = backend
        self.config_path = config_path
        self.catalog = Catalog(backend.createConn)
        self.root = DbNode("root", "Connections", ())
        self.visible_nodes = []
        self.buffer = None
        self.target_bufnr = None
        self.target_winid = None
        self.reload(self.root)

    def _children(self, node):
        if node.kind == "root":
            profiles = self.backend.loadConf(self.config_path)
            if profiles is None:
                raise ValueError("Cannot read db.conf: %s" % self.config_path)
            result = []
            for index, profile in enumerate(profiles):
                profile = dict(profile)
                if profile.get("servertype") == "sqlite" and profile.get("file") != ":memory:":
                    profile["file"] = str(Path(profile["file"]).expanduser().resolve())
                name = profile.get("con_name") or profile.get("file") or profile.get("host") or str(index)
                result.append(DbNode("connection", name, (index,), dict(profile), node))
            return result
        profile = node.profile
        engine = profile["servertype"]
        if engine not in SUPPORTED:
            raise ValueError("DbTree does not support %s yet; use :Dbext" % engine)
        if node.kind == "connection" and engine != "sqlite":
            try:
                names = self.catalog.databases(profile)
            except Exception as error:
                if not profile.get("database"):
                    raise
                names = [profile["database"]]
                node.error = "Discovery failed; configured database available: %s" % error
            if profile.get("database") and profile["database"] not in names:
                names.append(profile["database"])
            return [DbNode("database", name, node.key + (name,),
                           dict(profile, database=name), node) for name in sorted(set(names))]
        if node.kind == "database" and engine == "postgresql":
            return [DbNode("schema", name, node.key + (name,), profile, node, name)
                    for name in self.catalog.schemas(profile)]
        return [DbNode("table", name, node.key + (name,), profile, node, node.schema)
                for name in self.catalog.tables(profile, node.schema)]

    def reload(self, node):
        if not node.container:
            node = node.parent
        node.error = None
        try:
            children = self._children(node)
            old = {child.key: child for child in node.children}
            node.children = [old[child.key] if child.key in old and
                             old[child.key].profile == child.profile else child
                             for child in children]
            node.loaded = True
            return True
        except Exception as error:
            node.error = str(error)
            return False

    def lines(self):
        lines = []
        self.visible_nodes = []

        def visit(node, depth):
            marker = "~ " if node.expanded else "+ "
            label = display_name(node.name)
            if node.kind == "connection":
                label += " (%s)" % display_name(node.profile.get("servertype", "unknown"))
            if node.error:
                label += " [error: %s]" % display_name(node.error)
            elif node.loaded and node.container and not node.children:
                label += " [empty]"
            if node.profile and node.profile.get("password"):
                label = label.replace(str(node.profile["password"]), "***")
            lines.append("  " * depth + (marker if node.container else "- ") + label)
            self.visible_nodes.append(node)
            if node.expanded:
                for child in node.children:
                    visit(child, depth + 1)
        visit(self.root, 0)
        return lines

    def selected(self):
        return self.visible_nodes[vim.current.window.cursor[0] - 1]

    def render(self, selected=None):
        selected = selected or (self.selected() if self.visible_nodes else self.root)
        lines = self.lines()
        self.buffer.options["modifiable"] = True
        try:
            self.buffer[:] = lines
        finally:
            self.buffer.options["modifiable"] = False
        self.select(selected)

    def select(self, node):
        while node is not None:
            for index, visible in enumerate(self.visible_nodes):
                if visible.key == node.key:
                    vim.current.window.cursor = (index + 1, 0)
                    return
            node = node.parent

    def open_selected(self):
        node = self.selected()
        if not node.container:
            self.open_query(node)
            return
        if node.expanded:
            node.expanded = False
        else:
            if not node.loaded or node.error:
                self.reload(node)
            node.expanded = True
        self.render(node)

    def refresh(self):
        node = self.selected()
        self.reload(node)
        self.render(node)

    def parent(self, collapse=False):
        node = self.selected().parent
        if node is not None:
            if collapse:
                node.expanded = False
            self.render(node)

    def sibling(self, direction):
        node = self.selected()
        if node.parent is not None:
            siblings = node.parent.children
            index = siblings.index(node) + direction
            if 0 <= index < len(siblings):
                self.select(siblings[index])

    def capture_target(self):
        if vim.eval("&filetype") == "sql":
            self.target_bufnr = vim.current.buffer.number
            self.target_winid = int(vim.eval("win_getid()"))

    def target(self, new=False):
        found = False
        if self.target_bufnr is not None:
            for window in vim.current.tabpage.windows:
                if (window.buffer.number == self.target_bufnr
                        and window.buffer.options["filetype"] in ("sql", b"sql")
                        and window.buffer.options["modifiable"]
                        and window.buffer.options["buftype"] in ("", b"", "nofile", b"nofile")):
                    winid = int(vim.Function("win_getid")(window.number))
                    if winid == self.target_winid:
                        vim.Function("win_gotoid")(winid)
                        found = True
                        break
        if found and not new:
            return
        if not found:
            panel_column = vim.current.window.col
            for window in vim.current.tabpage.windows:
                if (window.col > panel_column
                        and window.buffer.options["buftype"] in ("", b"")
                        and window.buffer.options["modifiable"]):
                    vim.current.window = window
                    found = True
                    break
        if found and vim.current.buffer.options["bufhidden"] not in (
                "wipe", b"wipe", "delete", b"delete", "unload", b"unload"):
            vim.command("hide enew")
        else:
            vim.command("belowright vnew")
        vim.command("call SetupDbextBuffer()")
        vim.command("setlocal buftype=nofile bufhidden=hide noswapfile")
        self.target_bufnr = vim.current.buffer.number
        self.target_winid = int(vim.eval("win_getid()"))

    def bind(self):
        node = self.selected()
        if node.profile is None or node.profile["servertype"] not in SUPPORTED:
            raise ValueError("Select a supported database")
        if node.profile["servertype"] != "sqlite" and node.kind == "connection":
            raise ValueError("Expand the connection and select a database")
        self.target()
        vim.command("call SetupDbextBuffer()")
        self.backend.bindProfile(node.profile)
        vim.current.buffer.vars["vinja_dbtree_query"] = 1

    def open_query(self, node=None, preview=False):
        node = node or self.selected()
        if node.kind != "table":
            raise ValueError("Select a table")
        sql = preview_sql(node.profile, node.name, node.schema)
        self.target(new=True)
        self.backend.bindProfile(node.profile)
        vim.current.buffer.vars["vinja_dbtree_query"] = 1
        vim.current.buffer[:] = sql.split("\n")
        if preview:
            self.backend.showQuery(sql)

    def describe(self):
        node = self.selected()
        if node.kind != "table":
            raise ValueError("Select a table")
        columns, rows = self.catalog.describe(node.profile, node.name, node.schema)
        winid = int(vim.eval("win_getid()"))
        try:
            vim.Function("SwitchToVinjaView")("DbTreeDescription_%s" % tab_id())
            vim.current.buffer[:] = self.backend.format(columns, rows)
        finally:
            vim.Function("win_gotoid")(winid)

    def yank(self):
        node = self.selected()
        value = table_name(node.profile, node.name, node.schema) if node.kind == "table" else node.name
        vim.Function("setreg")('"', value)


def tab_id():
    variables = vim.current.tabpage.vars
    if "vinja_dbtree_id" not in variables:
        variables["vinja_dbtree_id"] = uuid.uuid4().hex
    value = variables["vinja_dbtree_id"]
    return value.decode() if isinstance(value, bytes) else value


def current():
    return _trees.get(tab_id())


def toggle(backend, config_path):
    key = tab_id()
    tree = _trees.get(key)
    if tree is None:
        tree = _trees[key] = DatabaseTree(backend, config_path)
    tree.capture_target()
    if tree.buffer is not None and tree.buffer.valid:
        for window in vim.current.tabpage.windows:
            if window.buffer.number == tree.buffer.number:
                vim.Function("win_gotoid")(vim.Function("win_getid")(window.number))
                vim.command("close")
                return
    vim.Function("SplitLeftPanel")(32, "VinjaView_DbTree_%s" % key)
    tree.buffer = vim.current.buffer
    vim.command("setlocal filetype=dbtree")
    vim.current.window.options["statusline"] = " DbTree | Enter: open  c: bind  p: preview  d: describe  ?: help"
    vim.command("call SetupDbTreeMappings()")
    tree.render(tree.root)


def action(name):
    tree = current()
    if (tree is None or tree.buffer is None or not tree.buffer.valid
            or vim.current.buffer.number != tree.buffer.number):
        print("DbTree: this panel does not belong to the current tab; use :DbTree here.")
        return
    try:
        if name == "preview":
            tree.open_query(preview=True)
        elif name == "collapse":
            tree.parent(collapse=True)
        elif name == "next":
            tree.sibling(1)
        elif name == "previous":
            tree.sibling(-1)
        else:
            getattr(tree, name)()
    except Exception as error:
        message = str(error)
        for node in tree.root.children:
            password = node.profile.get("password")
            if password:
                message = message.replace(str(password), "***")
        print("DbTree: " + message)


def prune():
    live = set()
    for tab in vim.tabpages:
        value = tab.vars.get("vinja_dbtree_id", "")
        live.add(value.decode() if isinstance(value, bytes) else value)
    for key in list(_trees):
        if key not in live:
            del _trees[key]
