# -*- coding: utf-8 -*-
"""factors/alpha191/parser.py — Alpha191 公式语言解析器（公式文字 → 表达式树）

定位：把国泰君安 Alpha191 研报的公式文字（如 `-1*CORR(RANK(DELTA(LOG(VOLUME),1)),RANK(((CLOSE-OPEN)/OPEN)),6)`）
      解析成表达式树，交给 engine.py 求值。公式是**数据**，不是代码 → 191 条公式全部放在
      config/alpha191_factors.yaml，本解析器只负责把它们变成可执行树。

★ 语言（GTJA 短周期价量因子公式语言的子集）：
  叶子：NUMBER（数值）/ IDENT（字段或函数名）
  函数：NAME(arg, arg, ...)
  运算：+ - * / ^（幂，右结合）；一元 - +；比较 = != > < >= <=；逻辑 & && | || AND OR；三目 cond?A:B
  优先级（低→高）：三目 < 或 < 与 < 比较 < 加减 < 乘除 < 一元 < 幂 < 原子
  ★逐元素写法：兼容 DolphinDB 转录本的 `./` `.*` `.+` `.-` `.^`（等价 `/` `*` `+` `-` `^`）
  ★不做窗口冒号语法：研报/转录本里 `STD(CLOSE:20)` 这类写法只在 alpha023 出现过一次，
    已在目录层规范化为 `STD(CLOSE,20)`（与 alpha160/174 的逗号写法一致），
    避免与三目运算符 `?:` 的冒号产生歧义。

★ 非法公式一律抛 FormulaError（不静默降级）：解析失败必须显式暴露，避免"算出来是错的"。

用法：
  from factors.alpha191.parser import parse, FormulaError
  tree = parse("-1*RANK(DELTA(CLOSE,1))")
"""
import re

__all__ = ["parse", "FormulaError", "tokenize"]


class FormulaError(ValueError):
    """公式非法（词法/语法/括号不平衡）"""


# ---- 词法 ----
# ★逐元素写法：DolphinDB 转录用 `./` `.*` `.+` `.-` 表示矩阵逐元素运算，等价于 `/` `*` `+` `-`
_TOKEN_RE = re.compile(r"""
    (?P<num>\d+\.\d+|\d+)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>\.\||\./|\.\*|\.\+|\.-|\.\^|\|\||&&|>=|<=|!=|==|[=<>+\-*/^(),?:&|])
  | (?P<space>\s+)
""", re.VERBOSE)

# 逐元素写法 → 标准运算符（token 归一）
_DOT_OPS = {"./": "/", ".*": "*", ".+": "+", ".-": "-", ".^": "^", ".||": "||"}

# 逻辑关键字 → 运算符
_KEYWORD_OPS = {"AND": "&&", "OR": "||", "NOT": "!"}


def tokenize(s: str):
    """公式字符串 → token 列表；遇到无法识别的字符直接报错（不跳过）"""
    toks, i, n = [], 0, len(s)
    while i < n:
        m = _TOKEN_RE.match(s, i)
        if not m:
            raise FormulaError(f"非法字符 {s[i]!r}（位置 {i}）：{s[max(0, i - 20):i + 20]!r}")
        i = m.end()
        if m.lastgroup == "space":
            continue
        val = m.group()
        if m.lastgroup == "ident":
            up = val.upper()
            toks.append(("op", _KEYWORD_OPS[up]) if up in _KEYWORD_OPS else ("ident", up))
        elif m.lastgroup == "num":
            toks.append(("num", float(val)))
        else:
            toks.append(("op", _DOT_OPS.get(val, val)))
    return toks


class _Parser:
    def __init__(self, toks, src):
        self.toks = toks
        self.i = 0
        self.src = src

    # ---- 基础 ----
    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def next(self):
        t = self.peek()
        self.i += 1
        return t

    def accept_op(self, *ops):
        k, v = self.peek()
        if k == "op" and v in ops:
            self.i += 1
            return v
        return None

    def expect_op(self, op):
        if self.accept_op(op) is None:
            raise FormulaError(f"期望 {op!r}，实际 {self.peek()[1]!r}：{self.src}")

    # ---- 文法 ----
    def parse_expr(self):
        c = self.parse_or()
        if self.accept_op("?"):
            a = self.parse_expr()
            self.expect_op(":")
            b = self.parse_expr()
            return ("ternary", c, a, b)
        return c

    def parse_or(self):
        node = self.parse_and()
        while self.accept_op("||"):
            node = ("bin", "||", node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_cmp()
        while self.accept_op("&&", "&"):
            node = ("bin", "&&", node, self.parse_cmp())
        return node

    def parse_cmp(self):
        node = self.parse_add()
        while True:
            op = self.accept_op("=", "==", "!=", ">", "<", ">=", "<=")
            if not op:
                return node
            node = ("bin", "=" if op == "==" else op, node, self.parse_add())

    def parse_add(self):
        node = self.parse_mul()
        while True:
            op = self.accept_op("+", "-")
            if not op:
                return node
            node = ("bin", op, node, self.parse_mul())

    def parse_mul(self):
        node = self.parse_unary()
        while True:
            op = self.accept_op("*", "/")
            if not op:
                return node
            node = ("bin", op, node, self.parse_unary())

    def parse_unary(self):
        op = self.accept_op("-", "+")
        if op:
            x = self.parse_unary()
            return ("un", op, x)
        return self.parse_pow()

    def parse_pow(self):
        base = self.parse_atom()
        if self.accept_op("^"):
            return ("bin", "^", base, self.parse_unary())    # 幂右结合
        return base

    def parse_atom(self):
        k, v = self.next()
        if k == "num":
            return ("num", v)
        if k == "ident":
            if self.accept_op("("):
                args = []
                if not self.accept_op(")"):
                    while True:
                        args.append(self.parse_expr())
                        if self.accept_op(","):
                            continue
                        self.expect_op(")")
                        break
                return ("call", v, args)
            return ("field", v)
        if k == "op" and v == "(":
            node = self.parse_expr()
            self.expect_op(")")
            return node
        raise FormulaError(f"原子解析失败，遇到 {v!r}：{self.src}")


def parse(formula: str):
    """公式文字 → 表达式树；非法公式抛 FormulaError"""
    if not formula or not formula.strip():
        raise FormulaError("空公式")
    toks = tokenize(formula)
    if not toks:
        raise FormulaError("空公式")
    p = _Parser(toks, formula)
    tree = p.parse_expr()
    if p.i != len(toks):
        raise FormulaError(f"公式尾部有残余 token {toks[p.i:]!r}：{formula}")
    return tree


if __name__ == "__main__":
    import io
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    _p = io.open(__file__, encoding="utf-8").read()
    samples = [
        "-1*CORR(RANK(DELTA(LOG(VOLUME),1)),RANK(((CLOSE-OPEN)/OPEN)),6)",
        "SMA((CLOSE>DELAY(CLOSE,1)?STD(CLOSE,20):0),20,1)",
        "(-1*RANK(COVARIANCE(RANK(HIGH),RANK(VOLUME),5)))",
        "COUNT((CLOSE>OPEN&BANCHMARKINDEXCLOSE>BANCHMARKINDEXOPEN)OR(CLOSE<OPEN),20)/20",
        "(RANK(DELTA(VWAP,1))^TSRANK(CORR(CLOSE,MEAN(VOLUME,50),18),18))",
        "REGBETA(MEAN(CLOSE,6),SEQUENCE(6))",
        "SUM(((CLOSE-LOW)-(HIGH-CLOSE))./(HIGH-LOW).*VOLUME,6)",
    ]
    for s in samples:
        print(s, "→", parse(s))
