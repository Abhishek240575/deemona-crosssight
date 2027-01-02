"""Reads Informatica expressions: syntax, functions, argument counts and datatypes. No Claude call.

Function syntax follows Informatica's function reference, operators and literals the PowerCenter
Transformation Language Reference. A function that is not in the catalogue is reported as not
checked, never as valid or wrong: customers can add their own."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

STRING, NUMBER, DATE, BINARY = "string", "number", "date", "binary"
MAX_DEPTH = 100


class ExpressionError(ValueError):
    def __init__(self, message: str, pos: int = 0) -> None:
        super().__init__(message)
        self.pos = pos


class NotChecked(ExpressionError):
    """The expression may be fine, but this reader can't tell."""


@dataclass
class Node:
    kind: str  # string | number | name | parameter | constant | call | reference | operators | not | sign
    text: str
    pos: int
    args: list[Node] = field(default_factory=list)
    operators: list[str] = field(default_factory=list)  # between args, for kind "operators"

    def walk(self) -> Iterator[Node]:
        yield self
        for a in self.args:
            yield from a.walk()


_TOKEN = re.compile(
    r"(?P<space>\s+|--[^\n]*|//[^\n]*)|(?P<string>'[^']*')|(?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)"
    r"|(?P<reference>:[A-Za-z]+\.[A-Za-z_][\w$#]*(?:\.[A-Za-z_][\w$#]*)?)|(?P<parameter>\$\$?[A-Za-z_][\w.]*)"
    r"|(?P<name>[^\W\d][\w$#]*(?:\.[^\W\d][\w$#]*)?)|(?P<op>\|\||<>|!=|\^=|<=|>=|[=<>+\-*/%(),])")
_LEVELS = (("OR",), ("AND",), ("=", "<>", "!=", "^="), ("<", "<=", ">", ">="), ("||",), ("+", "-"), ("*", "/", "%"))
_CONSTANTS = {"NULL": None, "TRUE": NUMBER, "FALSE": NUMBER, "SYSDATE": DATE, "SESSSTARTTIME": DATE, "WORKFLOWSTARTTIME": DATE, "SYSTIMESTAMP": DATE,
              "PROC_RESULT": None, "SPOUTPUT": None,
              **dict.fromkeys(("DD_INSERT", "DD_UPDATE", "DD_DELETE", "DD_REJECT", "TC_CONTINUE_TRANSACTION", "TC_COMMIT_BEFORE", "TC_COMMIT_AFTER",
                               "TC_ROLLBACK_BEFORE", "TC_ROLLBACK_AFTER"), NUMBER)}


def _tokens(text: str) -> list[tuple[str, str, int]]:
    out, pos = [], 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if m is None:
            if text[pos] == "'":
                raise ExpressionError("A text value is opened with ' and not closed. Informatica writes an apostrophe inside text as CHR(39).", pos)
            raise ExpressionError(f"{text[pos]!r} is not allowed here.", pos)
        if m.lastgroup != "space":
            out.append((m.lastgroup, m.group(), pos))
        pos = m.end()
    return [*out, ("end", "", len(text))]


class _Parser:
    def __init__(self, text: str) -> None:
        self.tokens, self.i, self.depth = _tokens(text), 0, 0

    def take(self) -> tuple[str, str, int]:
        t = self.tokens[self.i]
        self.i += t[0] != "end"
        return t

    def expect(self, symbol: str, why: str) -> None:
        kind, text, pos = self.take()
        if text != symbol:
            raise ExpressionError(f"{why}: expected {symbol!r}, found {repr(text) if kind != 'end' else 'the end'}.", pos)

    def level(self, n: int = 0) -> Node:
        if n == len(_LEVELS):
            return self.unary()
        first = self.level(n + 1)
        args, ops = [first], []
        while (t := self.tokens[self.i])[0] in ("op", "name") and t[1].upper() in _LEVELS[n]:
            ops.append(self.take()[1].upper())
            args.append(self.level(n + 1))
        return Node("operators", ops[0], first.pos, args, ops) if ops else first

    def unary(self) -> Node:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise NotChecked("The expression is nested too deeply to check.")
        try:
            kind, text, pos = self.take()
            if text in ("+", "-") or text.upper() == "NOT":
                return Node("not" if text.upper() == "NOT" else "sign", text, pos, [self.unary()])
            if text == "(":
                inner = self.level()
                self.expect(")", "A bracket is not closed")
                return inner
            if kind in ("string", "number", "parameter"):
                return Node(kind, text, pos)
            if kind == "name" and text.upper() in ("AND", "OR"):
                raise ExpressionError(f"{text} has nothing before it.", pos)
            if kind in ("name", "reference"):
                if self.tokens[self.i][1] == "(":
                    self.take()
                    return Node("call" if kind == "name" else "reference", text, pos, self.arguments(text))
                return Node("constant" if text.upper() in _CONSTANTS else kind, text, pos)
            raise ExpressionError("The expression ends too early." if kind == "end" else f"A value is expected before {text!r}.", pos)
        finally:
            self.depth -= 1

    def arguments(self, function: str) -> list[Node]:
        if self.tokens[self.i][1] == ")":
            self.take()
            return []
        if function.upper() == "COUNT" and self.tokens[self.i][1] == "*":
            out = [Node("constant", "NULL", self.take()[2])]
        else:
            out = [self.level()]
        while self.tokens[self.i][1] == ",":
            self.take()
            out.append(self.level())
        self.expect(")", f"The arguments of {function} are not closed")
        return out


def parse(text: str) -> Node:
    p = _Parser(text)
    if p.tokens[0][0] == "end":
        raise ExpressionError("The expression is empty.")
    tree = p.level()
    kind, found, pos = p.tokens[p.i]
    if kind != "end":
        raise ExpressionError(f"{found!r} does not follow from what is before it.", pos)
    return tree


# --- functions -------------------------------------------------------------------------------------

AGGREGATES = frozenset("AVG COUNT FIRST LAST MAX MEDIAN MIN PERCENTILE STDDEV SUM VARIANCE".split())
# name: (fewest arguments, most arguments, result, arguments). Types: s text, n number, d date, b binary,
# a any. The last argument type repeats. A digit as the result means "the type of that argument".
_MANY = 10_000
_F: dict[str, tuple[int, int, str, str]] = {}
for _line in """
ABORT 1 1 a a|ABS 1 1 n n|ADD_TO_DATE 3 3 d dsn|AES_DECRYPT 2 * s a|AES_ENCRYPT 2 * b a|ASCII 1 1 n s|AVG 1 2 n na|CEIL 1 1 n n|CHOOSE 2 * s ns
CHR 1 1 s n|CHRCODE 1 1 n s|COMPRESS 1 1 b a|CONCAT 2 2 s a|CONVERT_BASE 3 3 s ann|COS 1 1 n n|COSH 1 1 n n|COUNT 1 2 n a|CRC32 1 1 n a
CUME 1 2 n na|DATE_COMPARE 2 2 n d|DATE_DIFF 3 3 n dds|DEC_BASE64 1 1 b a|DECODE 3 * 2 a|DECOMPRESS 1 2 b an|ENC_BASE64 1 1 s a|ERROR 1 1 a a
EXP 1 1 n n|FIRST 1 2 0 a|FLOOR 1 1 n n|FV 3 5 n n|GET_DATE_PART 2 2 n ds|GREATEST 1 * 0 a|IIF 2 3 1 a|IN 2 * n a|INDEXOF 2 * n a|INITCAP 1 1 s s
INSTR 2 5 n ssnnn|IS_DATE 1 2 n as|IS_NUMBER 1 1 n a|IS_SPACES 1 1 n a|ISNULL 1 1 n a|LAST 1 2 0 a|LAST_DAY 1 1 d d|LEAST 1 * 0 a|LENGTH 1 1 n s
LN 1 1 n n|LOG 2 2 n n|LOWER 1 1 s s|LPAD 2 3 s sns|LTRIM 1 2 s s|MAKE_DATE_TIME 3 7 d n|MAX 1 2 0 a|MD5 1 1 s a|MEDIAN 1 2 n na|METAPHONE 1 2 s sn
MIN 1 2 0 a|MOD 2 2 n n|MOVINGAVG 2 3 n nna|MOVINGSUM 2 3 n nna|NPER 3 5 n n|PERCENTILE 2 3 n nna|PMT 3 5 n n|POWER 2 2 n n|PV 3 5 n n|RAND 0 1 n n
RATE 3 5 n n|REG_EXTRACT 2 3 s san|REG_MATCH 2 2 n sa|REG_REPLACE 3 4 s saan|REPLACECHR 4 4 s nsaa|REPLACESTR 4 * s nsaa|REVERSE 1 1 s s
ROUND 1 2 0 a|RPAD 2 3 s sns|RTRIM 1 2 s s|SET_DATE_PART 3 3 d dsn|SETCOUNTVARIABLE 1 1 n a|SETMAXVARIABLE 2 2 1 a|SETMINVARIABLE 2 2 1 a
SETVARIABLE 2 2 1 a|SIGN 1 1 n n|SIN 1 1 n n|SINH 1 1 n n|SOUNDEX 1 1 s s|SQRT 1 1 n n|STDDEV 1 2 n na|SUBSTR 2 3 s snn|SUM 1 2 n na
SYSTIMESTAMP 0 1 d s|TAN 1 1 n n|TANH 1 1 n n|TO_BIGINT 1 2 n a|TO_CHAR 1 2 s as|TO_DATE 1 2 d as|TO_DECIMAL 1 2 n an|TO_FLOAT 1 1 n a|TO_INTEGER 1 2 n a
TRUNC 1 2 0 a|UPPER 1 1 s s|VARIANCE 1 2 n na
""".strip().replace("\n", "|").split("|"):
    _n, _lo, _hi, _r, _a = _line.split()
    _F[_n] = (int(_lo), _MANY if _hi == "*" else int(_hi), _r, _a)
_TYPE = {"s": STRING, "n": NUMBER, "d": DATE, "b": BINARY, "a": None}

# --- datatypes -------------------------------------------------------------------------------------

_TYPE_WORDS = ((DATE, ("date", "time")), (BINARY, ("binary", "raw", "blob", "image", "bytea")),
               (STRING, ("char", "string", "text", "clob", "graphic", "uniqueidentifier")),
               (NUMBER, ("number", "numeric", "decimal", "int", "double", "float", "real", "money", "serial", "bit")))


def type_of(datatype: str) -> str | None:
    """Family of a transformation or database datatype, or None when the name is not known."""
    low = datatype.lower()
    if "interval" in low:
        return None
    return next((family for family, words in _TYPE_WORDS if any(w in low for w in words)), None)


# --- date formats ----------------------------------------------------------------------------------

_DATE_PARTS = {
    "A.M.": r"[AaPp]\.[Mm]\.", "P.M.": r"[AaPp]\.[Mm]\.", "AM": "[AaPp][Mm]", "PM": "[AaPp][Mm]", "SSSSS": r"\d{1,5}", "YYYY": r"\d{4}", "HH24": r"(?:[01]?\d|2[0-3])",
    "HH12": r"(?:0?[1-9]|1[0-2])", "MONTH": "[A-Za-z]{3,9}", "MON": "[A-Za-z]{3}", "DAY": "[A-Za-z]{6,9}", "DDD": r"\d{1,3}", "YYY": r"\d{3}",
    "DD": r"(?:0?[1-9]|[12]\d|3[01])", "DY": "[A-Za-z]{3}", "HH": r"(?:0?[1-9]|1[0-2])", "MI": r"[0-5]?\d", "MM": r"(?:0?[1-9]|1[0-2])", "MS": r"\d{1,3}", "NS": r"\d{1,9}",
    "RR": r"(?:\d{2}|\d{4})", "SS": r"[0-5]?\d", "US": r"\d{1,6}", "YY": r"\d{2}", "J": r"\d+", "Y": r"\d",
}
_PART = re.compile("|".join(re.escape(p) for p in sorted(_DATE_PARTS, key=len, reverse=True)) + r"|[A-Za-z]+|[^A-Za-z]", re.IGNORECASE)


def date_format_problem(fmt: str) -> str | None:
    """What is wrong with a TO_DATE or IS_DATE format, or None."""
    parts = [p.upper() for p in _PART.findall(fmt)]
    for p in parts:
        if p[0].isalpha() and p not in _DATE_PARTS:
            return f"{p} in the date format '{fmt}' is not a date part."
    twice = next((p for p in parts if p in _DATE_PARTS and parts.count(p) > 1), None)
    if twice:
        return f"{twice} is in the date format '{fmt}' twice." + (" MM is the month; minutes are MI." if twice == "MM" else "")
    return None


def date_fits(value: str, fmt: str) -> bool:
    """Does the text have the shape the format asks for?"""
    pattern = "".join(_DATE_PARTS.get(p.upper()) or re.escape(p) for p in _PART.findall(fmt))
    return re.fullmatch(pattern, value) is not None


# --- checks ----------------------------------------------------------------------------------------


@dataclass
class Problem:
    code: str
    severity: str
    message: str


def check(text: str, types: dict[str, str | None], *, aggregator: bool = False) -> tuple[Node | None, str | None, list[Problem]]:
    """(tree, datatype family of the result, problems). `types` maps lower-case port and parameter names
    to their family; a missing name has an unknown type and is not judged here."""
    try:
        tree = parse(text)
    except NotChecked as exc:
        return None, None, [Problem("expression_not_checked", "info", str(exc))]
    except ExpressionError as exc:
        return None, None, [Problem("expression_syntax", "error", f"{exc} (character {exc.pos + 1})")]
    out: list[Problem] = []

    def add(code: str, severity: str, message: str) -> None:
        out.append(Problem(code, severity, message))

    def visit(n: Node) -> str | None:
        args = [visit(a) for a in n.args]
        if n.kind == "string":
            return None if n.text[1:-1].strip().startswith("$") else STRING
        if n.kind == "number":
            return NUMBER
        if n.kind in ("name", "parameter"):
            return types.get(n.text.lower())
        if n.kind == "constant":
            return _CONSTANTS[n.text.upper()]
        if n.kind == "reference":
            return None
        if n.kind in ("not", "sign"):
            if args[0] not in (NUMBER, None):
                add("datatype_mismatch", "warning", f"{n.text} is applied to a {args[0]}.")
            return NUMBER
        if n.kind == "operators":
            if n.operators[0] == "||":
                return STRING
            known = {a for a in args if a}
            if n.operators[0] in ("+", "-", "*", "/", "%", "AND", "OR"):
                for a in sorted(known - {NUMBER}):
                    add("datatype_mismatch", "warning", f"{n.operators[0]} is used on a {a}. Convert it to a number first."
                        if a == STRING else f"{n.operators[0]} is used on a {a}.")
            elif len(known) > 1 and len(args) == 2:
                add("datatype_mismatch", "warning", f"{n.operators[0]} compares a {args[0]} with a {args[1]}.")
            return NUMBER
        name = n.text.upper()
        spec = _F.get(name)
        if spec is None:
            add("function_not_checked", "info", f"{n.text} is not in CrossSight's function list, so its use was not checked.")
            return None
        low, high, result, wanted = spec
        if not low <= len(args) <= high:
            need = str(low) if low == high else f"at least {low}" if high == _MANY else f"{low} to {high}"
            add("function_arguments", "error", f"{name} has {len(args)} argument{'s' * (len(args) != 1)}; it takes {need}.")
            return _TYPE.get(result)
        if name in AGGREGATES and not aggregator:
            add("aggregate_misplaced", "error", f"{name} combines rows, which only an Aggregator can do.")
        for i, a in enumerate(args):
            want = _TYPE[wanted[min(i, len(wanted) - 1)]]
            # Informatica turns numbers into text by itself, so that is not reported.
            if want and a and a != want and not (want == STRING and a == NUMBER):
                add("datatype_mismatch", "warning", f"Argument {i + 1} of {name} should be a {want} and is a {a}.")
        if name in ("TO_DATE", "IS_DATE") and len(n.args) == 2 and n.args[1].kind == "string" and (p := date_format_problem(n.args[1].text[1:-1])):
            add("date_format", "warning", p)
        if name in ("DECODE", "IIF"):
            # DECODE(value, search, result, search, result, default)
            results = [*args[2::2], *([args[-1]] if len(args) % 2 == 0 else [])] if name == "DECODE" else args[1:]
            known = list(dict.fromkeys(a for a in results if a))
            if DATE in known and len(known) > 1:
                add("datatype_mismatch", "warning", f"{name} gives a {known[0]} in one case and a {known[1]} in another.")
            return known[0] if known else None
        if result.isdigit():
            return args[int(result)]
        return _TYPE[result]

    return tree, visit(tree), out
