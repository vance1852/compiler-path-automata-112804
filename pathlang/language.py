"""路径语言的词法与语法。

语法（行式语句，``#`` 之后为注释）::

    path   <Name> = <expr>
    zone   <Name> = <expr>
    exclude <Name> [in <Scope>]
    once   <Qualification> at <Name>

    expr   := alt
    alt    := concat ('|' concat)*
    concat := repeat (('->' | 紧邻) repeat)*
    repeat := atom ('+' | '*' | '?' | '{' INT [',' INT?] '}')?
    atom   := Name | '(' expr ')'

其中 ``*`` 允许匹配空段；``{n,m}`` 是带上下界的重复范围。名字可以前向引用、
相互引用，语义由编译器/自动机给出（见 compiler.py）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class LanguageError(ValueError):
    """带源码行列的语言错误。"""

    def __init__(self, message: str, line: int = 0, col: int = 0, source_line: str = ""):
        self.line = line
        self.col = col
        self.source_line = source_line
        prefix = f"第 {line} 行" if line else "源码"
        where = f":{col}" if col else ""
        text = f"{prefix}{where}: {message}"
        if source_line:
            text += f"\n  {source_line.rstrip()}\n  {' ' * min(col - 1, len(source_line))}^"
        super().__init__(text)


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Pos:
    line: int
    col: int


@dataclass
class Expr:
    pos: Pos | None = None


@dataclass
class Atom(Expr):
    name: str = ""
    quoted: bool = False


@dataclass
class Concat(Expr):
    parts: list[Expr] = field(default_factory=list)


@dataclass
class Alt(Expr):
    branches: list[Expr] = field(default_factory=list)


@dataclass
class Repeat(Expr):
    inner: Expr = None  # type: ignore[assignment]
    lo: int = 1
    hi: int | None = 1  # None 表示无穷


@dataclass
class PathDef:
    name: str
    expr: Expr
    line: int
    raw: str = ""


@dataclass
class ZoneDef:
    name: str
    expr: Expr
    line: int
    raw: str = ""


@dataclass
class ExcludeStmt:
    target: str
    scope: str | None
    line: int
    raw: str = ""


@dataclass
class OnceStmt:
    qualification: str
    target: str
    line: int
    raw: str = ""


@dataclass
class Document:
    statements: list[Any]
    source: str

    def paths(self) -> dict[str, PathDef]:
        return {s.name: s for s in self.statements if isinstance(s, PathDef)}

    def zones(self) -> dict[str, ZoneDef]:
        return {s.name: s for s in self.statements if isinstance(s, ZoneDef)}

    def named(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        out.update(self.zones())
        out.update(self.paths())
        return out


# ---------------------------------------------------------------------------
# 词法
# ---------------------------------------------------------------------------

KEYWORDS = {"path", "zone", "exclude", "once", "in", "at"}


@dataclass
class Token:
    kind: str
    text: str
    line: int
    col: int


def _is_ident_start(ch: str) -> bool:
    return ch.isalpha() or ch == "_" or "一" <= ch <= "鿿"


def _is_ident_part(ch: str) -> bool:
    return ch.isalnum() or ch == "_" or "一" <= ch <= "鿿"


def tokenize(source: str) -> list[Token]:
    tokens: list[Token] = []
    i = 0
    line = 1
    col = 1
    n = len(source)
    while i < n:
        ch = source[i]
        if ch == "\n":
            tokens.append(Token("NL", "\n", line, col))
            i += 1
            line += 1
            col = 1
            continue
        if ch in " \t\r":
            i += 1
            col += 1
            continue
        if ch.isdigit():
            j = i + 1
            c = col + 1
            while j < n and source[j].isdigit():
                j += 1
                c += 1
            tokens.append(Token("NUMBER", source[i:j], start_line, start_col))
            col = c
            i = j
            continue
        if ch == "#":
            while i < n and source[i] != "\n":
                i += 1
                col += 1
            continue
        start_line, start_col = line, col
        if _is_ident_start(ch):
            j = i + 1
            c = col + 1
            while j < n and _is_ident_part(source[j]):
                j += 1
                c += 1
            text = source[i:j]
            kind = "KW" if text in KEYWORDS else "IDENT"
            tokens.append(Token(kind, text, start_line, start_col))
            col = c
            i = j
            continue
        two = source[i : i + 2]
        if two == "->":
            tokens.append(Token("ARROW", "->", start_line, start_col))
            i += 2
            col += 2
            continue
        if ch in "()|+*?{},=":
            tokens.append(Token(ch, ch, start_line, start_col))
            i += 1
            col += 1
            continue
        raise LanguageError(f"无法识别的字符 {ch!r}", line, col, source.splitlines()[line - 1] if line <= len(source.splitlines()) else "")
    tokens.append(Token("EOF", "", line, col))
    return tokens


# ---------------------------------------------------------------------------
# 语法分析
# ---------------------------------------------------------------------------


class Parser:
    def __init__(self, source: str):
        self.source = source
        self.lines = source.splitlines()
        self.tokens = tokenize(source)
        self.idx = 0

    def peek(self, offset: int = 0) -> Token:
        return self.tokens[min(self.idx + offset, len(self.tokens) - 1)]

    def next(self) -> Token:
        tok = self.tokens[self.idx]
        if self.idx < len(self.tokens) - 1:
            self.idx += 1
        return tok

    def at(self, kind: str) -> bool:
        return self.peek().kind == kind or self.peek().text == kind

    def expect(self, kind: str, what: str) -> Token:
        tok = self.peek()
        if tok.kind != kind and tok.text != kind:
            self.error(f"期望 {what}，却遇到 {tok.text!r}", tok)
        return self.next()

    def error(self, message: str, tok: Token | None = None) -> None:
        tok = tok or self.peek()
        source_line = self.lines[tok.line - 1] if 1 <= tok.line <= len(self.lines) else ""
        raise LanguageError(message, tok.line, tok.col, source_line)

    def parse_document(self) -> Document:
        statements: list[Any] = []
        # 跳过开头空行
        while self.peek().kind == "NL":
            self.next()
        while self.peek().kind != "EOF":
            tok = self.peek()
            if tok.kind == "KW" and tok.text in ("path", "zone", "exclude", "once"):
                statements.append(self.parse_statement())
            elif tok.kind == "NL":
                self.next()
            else:
                self.error("语句必须以 path / zone / exclude / once 开头", tok)
            while self.peek().kind == "NL":
                self.next()
        return Document(statements=statements, source=self.source)

    def parse_statement(self) -> Any:
        kw = self.next()
        line = kw.line
        raw = self.lines[line - 1] if line <= len(self.lines) else ""
        if kw.text in ("path", "zone"):
            name_tok = self.expect("IDENT", "定义名")
            self.expect("=", "'='")
            expr = self.parse_expr()
            self.expect_nl_or_eof()
            if kw.text == "path":
                return PathDef(name=name_tok.text, expr=expr, line=line, raw=raw.strip())
            return ZoneDef(name=name_tok.text, expr=expr, line=line, raw=raw.strip())
        if kw.text == "exclude":
            target = self.expect("IDENT", "要排除的道路类/名字")
            scope = None
            if self.at("KW") and self.peek().text == "in":
                self.next()
                scope_tok = self.expect("IDENT", "排除范围名")
                scope = scope_tok.text
            self.expect_nl_or_eof()
            return ExcludeStmt(target=target.text, scope=scope, line=line, raw=raw.strip())
        # once <Qualification> at <Name>
        qual = self.expect("IDENT", "资格名")
        at_tok = self.expect("KW", "关键字 at")
        if at_tok.text != "at":
            self.error("once 声明应为 'once <资格> at <名字>'", at_tok)
        target = self.expect("IDENT", "触发名字")
        self.expect_nl_or_eof()
        return OnceStmt(qualification=qual.text, target=target.text, line=line, raw=raw.strip())

    def expect_nl_or_eof(self) -> None:
        tok = self.peek()
        if tok.kind not in ("NL", "EOF"):
            self.error(f"语句末尾出现多余记号 {tok.text!r}", tok)

    # -- 表达式 -------------------------------------------------------------

    def parse_expr(self) -> Expr:
        branches = [self.parse_concat()]
        while self.at("|"):
            self.next()
            branches.append(self.parse_concat())
        if len(branches) == 1:
            return branches[0]
        pos = branches[0].pos
        return Alt(branches=branches, pos=pos)

    def parse_concat(self) -> Expr:
        parts = [self.parse_repeat()]
        while True:
            tok = self.peek()
            if tok.kind == "ARROW":
                self.next()
                parts.append(self.parse_repeat())
            elif tok.kind in ("IDENT", "(", "KW") and tok.text not in ("path", "zone", "exclude", "once", "in", "at"):
                # 允许省略 -> 的紧邻连接（标准正则风格），但行首关键字不会进入这里。
                parts.append(self.parse_repeat())
            else:
                break
        if len(parts) == 1:
            return parts[0]
        return Concat(parts=parts, pos=parts[0].pos)

    def parse_repeat(self) -> Expr:
        atom = self.parse_atom()
        tok = self.peek()
        lo, hi = 1, 1
        has_mod = False
        if tok.text in ("+", "*", "?") and tok.kind == tok.text:
            self.next()
            has_mod = True
            if tok.text == "+":
                lo, hi = 1, None
            elif tok.text == "*":
                lo, hi = 0, None
            else:
                lo, hi = 0, 1
        elif tok.kind == "{":
            has_mod = True
            self.next()
            lo_tok = self.expect("NUMBER", "范围下界整数")
            lo = int(lo_tok.text)
            hi = lo
            if self.at(","):
                self.next()
                if self.peek().kind == "}" or self.peek().text == "}":
                    hi = None
                else:
                    hi_tok = self.expect("NUMBER", "范围上界整数")
                    hi = int(hi_tok.text)
            self.expect("}", "'}'")
            if hi is not None and hi < lo:
                self.error(f"重复范围非法：{{{lo},{hi}}} 上界小于下界", tok)
        if not has_mod:
            return atom
        return Repeat(inner=atom, lo=lo, hi=hi, pos=atom.pos)

    def parse_atom(self) -> Expr:
        tok = self.peek()
        if tok.kind == "(":
            self.next()
            expr = self.parse_expr()
            self.expect(")", "')'")
            return expr
        if tok.kind == "IDENT":
            self.next()
            return Atom(name=tok.text, pos=Pos(tok.line, tok.col))
        if tok.kind == "KW" and tok.text not in ("in", "at"):
            # 道路类名理论上都是 IDENT；KW 仅为保留字，这里给出明确错误。
            self.error(f"名字 {tok.text!r} 是保留字，不能作为区段名", tok)
        self.error(f"期望区段名或 '('，却遇到 {tok.text!r}", tok)
        raise AssertionError("unreachable")


def parse_document(source: str) -> Document:
    return Parser(source).parse_document()
