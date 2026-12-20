#!/usr/bin/env python3
"""Offline GraphQL SDL breaking-change gate.

Compares an OLD and a NEW GraphQL schema (SDL) and reports direction-aware
breaking changes: output positions (object/interface fields) and input
positions (arguments, input fields) have opposite variance, so tightening
one is safe while tightening the other breaks clients. Read-only, stdlib
only, no network, no API keys, never writes files.

Exit codes: check 0 PASS / 2 PASS_WITH_WARNINGS (including any waived
finding) / 3 FAIL / 1 input error. report/validate/fingerprint/template:
0 on success, 1 on input error.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field as dc_field

MAX_BYTES = 5 * 1024 * 1024
MAX_TOKENS = 200_000
MAX_TYPES = 5_000
MAX_MEMBERS = 2_000          # fields/args/enum values/union members per type
MAX_NAME_LEN = 128
MAX_TYPE_DEPTH = 20          # nested list/non-null wrappers
MAX_VALUE_DEPTH = 32         # nested list/object default values
MAX_WAIVER_DAYS_CAP = 180

BUILTIN_SCALARS = {"String", "Int", "Float", "Boolean", "ID"}
LOCATIONS = {
    "QUERY", "MUTATION", "SUBSCRIPTION", "FIELD", "FRAGMENT_DEFINITION",
    "FRAGMENT_SPREAD", "INLINE_FRAGMENT", "VARIABLE_DEFINITION", "SCHEMA",
    "SCALAR", "OBJECT", "FIELD_DEFINITION", "ARGUMENT_DEFINITION",
    "INTERFACE", "UNION", "ENUM", "ENUM_VALUE", "INPUT_OBJECT",
    "INPUT_FIELD_DEFINITION",
}
NON_WAIVABLE = {
    "policy-weakening", "type-kind-changed", "schema-root-removed",
    "schema-root-changed", "waiver-expired", "waiver-too-long",
    "waiver-self-approved", "waiver-unused", "waiver-non-waivable",
}
SEVERITY_RANK = {"info": 0, "warn": 1, "fail": 2}
MISSING = object()  # sentinel: no default value declared


class InputError(Exception):
    """Clean, user-facing input error (exit 1, never a traceback)."""


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------
# TypeRef: ("named", name) | ("list", inner) | ("nonnull", inner)
# Value:   ("int", int) | ("float", float) | ("string", str) |
#          ("bool", bool) | ("enum", name) | ("null", None) |
#          ("list", [Value...]) | ("object", {name: Value})

@dataclass
class AppliedDirective:
    name: str
    args: dict = dc_field(default_factory=dict)  # name -> Value


@dataclass
class Arg:
    name: str
    type: tuple
    default: object = MISSING
    directives: list = dc_field(default_factory=list)


@dataclass
class Field:
    name: str
    type: tuple
    args: dict = dc_field(default_factory=dict)  # name -> Arg
    directives: list = dc_field(default_factory=list)


@dataclass
class EnumValue:
    name: str
    directives: list = dc_field(default_factory=list)


@dataclass
class TypeDef:
    kind: str  # object|interface|input|enum|union|scalar
    name: str
    fields: dict = dc_field(default_factory=dict)       # object/interface/input
    enum_values: dict = dc_field(default_factory=dict)  # enum
    union_members: list = dc_field(default_factory=list)
    interfaces: list = dc_field(default_factory=list)
    directives: list = dc_field(default_factory=list)


@dataclass
class DirectiveDef:
    name: str
    args: dict = dc_field(default_factory=dict)
    locations: list = dc_field(default_factory=list)
    repeatable: bool = False


@dataclass
class Schema:
    types: dict = dc_field(default_factory=dict)        # name -> TypeDef
    directives: dict = dc_field(default_factory=dict)   # user-defined only
    roots: dict = dc_field(default_factory=dict)        # query/mutation/subscription -> type name
    schema_directives: list = dc_field(default_factory=list)
    has_schema_def: bool = False

    def directive_def(self, name):
        if name in self.directives:
            return self.directives[name]
        return BUILTIN_DIRECTIVES.get(name)

    def kind_of(self, name):
        if name in BUILTIN_SCALARS:
            return "scalar"
        t = self.types.get(name)
        return t.kind if t else None


def _builtin_directives():
    s = ("named", "String")
    b = ("named", "Boolean")
    return {
        "include": DirectiveDef("include", {"if": Arg("if", ("nonnull", b))},
                                ["FIELD", "FRAGMENT_SPREAD", "INLINE_FRAGMENT"]),
        "skip": DirectiveDef("skip", {"if": Arg("if", ("nonnull", b))},
                             ["FIELD", "FRAGMENT_SPREAD", "INLINE_FRAGMENT"]),
        "deprecated": DirectiveDef(
            "deprecated",
            {"reason": Arg("reason", s, ("string", "No longer supported"))},
            ["FIELD_DEFINITION", "ARGUMENT_DEFINITION",
             "INPUT_FIELD_DEFINITION", "ENUM_VALUE"]),
        "specifiedBy": DirectiveDef(
            "specifiedBy", {"url": Arg("url", ("nonnull", s))}, ["SCALAR"]),
        "oneOf": DirectiveDef("oneOf", {}, ["INPUT_OBJECT"]),
    }


BUILTIN_DIRECTIVES = _builtin_directives()


def render_type(t):
    if t[0] == "named":
        return t[1]
    if t[0] == "list":
        return "[" + render_type(t[1]) + "]"
    return render_type(t[1]) + "!"


def named_type(t):
    while t[0] != "named":
        t = t[1]
    return t[1]


def is_required(arg):
    """An input value is required iff Non-Null and without a default."""
    return arg.type[0] == "nonnull" and arg.default is MISSING


def deprecated(directives):
    return any(d.name == "deprecated" for d in directives)


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------
@dataclass
class Token:
    kind: str   # NAME INT FLOAT STRING PUNCT EOF
    value: str
    line: int
    col: int


_NAME_START = re.compile(r"[_A-Za-z]")
_NAME_CHAR = re.compile(r"[_0-9A-Za-z]")
_ESCAPES = {'"': '"', "/": "/", "\\": "\\", "b": "\b", "f": "\f",
            "n": "\n", "r": "\r", "t": "\t"}


def _check_no_surrogates(text, what):
    for ch in text:
        if 0xD800 <= ord(ch) <= 0xDFFF:
            raise InputError(f"{what}: lone surrogate character is not allowed")


def tokenize(text):
    _check_no_surrogates(text, "schema")
    tokens = []
    i, line, col, n = 0, 1, 1, len(text)

    def err(msg):
        raise InputError(f"schema line {line} col {col}: {msg}")

    while i < n:
        ch = text[i]
        if ch in " \t,":
            i += 1
            col += 1
            continue
        if ch == "\ufeff" and i == 0:
            i += 1
            continue
        if ch in "\r\n":
            if ch == "\r" and i + 1 < n and text[i + 1] == "\n":
                i += 1
            i += 1
            line += 1
            col = 1
            continue
        if ch == "#":
            while i < n and text[i] not in "\r\n":
                i += 1
                col += 1
            continue
        start_col = col
        if _NAME_START.match(ch):
            j = i
            while j < n and _NAME_CHAR.match(text[j]):
                j += 1
            word = text[i:j]
            if len(word) > MAX_NAME_LEN:
                err(f"name longer than {MAX_NAME_LEN} characters")
            tokens.append(Token("NAME", word, line, start_col))
            col += j - i
            i = j
            continue
        if ch.isdigit() or ch == "-":
            j = i
            if text[j] == "-":
                j += 1
            if j >= n or not text[j].isdigit():
                err("malformed number")
            if text[j] == "0":
                j += 1
                if j < n and text[j].isdigit():
                    err("integer with leading zero")
            else:
                while j < n and text[j].isdigit():
                    j += 1
            is_float = False
            if j < n and text[j] == ".":
                is_float = True
                j += 1
                if j >= n or not text[j].isdigit():
                    err("malformed float: digit required after '.'")
                while j < n and text[j].isdigit():
                    j += 1
            if j < n and text[j] in "eE":
                is_float = True
                j += 1
                if j < n and text[j] in "+-":
                    j += 1
                if j >= n or not text[j].isdigit():
                    err("malformed float: digit required in exponent")
                while j < n and text[j].isdigit():
                    j += 1
            if j < n and (_NAME_START.match(text[j]) or text[j] == "."):
                err("malformed number")
            tokens.append(Token("FLOAT" if is_float else "INT", text[i:j], line, start_col))
            col += j - i
            i = j
            continue
        if ch == '"':
            if text.startswith('"""', i):
                end = text.find('"""', i + 3)
                # allow escaped \""" inside
                while end != -1 and end > i + 3 and text[end - 1] == "\\":
                    end = text.find('"""', end + 3)
                if end == -1:
                    err("unterminated block string")
                raw = text[i + 3:end].replace('\\"""', '"""')
                value = _dedent_block_string(raw)
                tokens.append(Token("STRING", value, line, start_col))
                consumed = text[i:end + 3]
                line += consumed.count("\n")
                col = len(consumed.rsplit("\n", 1)[-1]) + 1 if "\n" in consumed else col + len(consumed)
                i = end + 3
                continue
            j = i + 1
            out = []
            while True:
                if j >= n or text[j] in "\r\n":
                    err("unterminated string")
                c = text[j]
                if c == '"':
                    j += 1
                    break
                if c == "\\":
                    if j + 1 >= n:
                        err("unterminated escape")
                    e = text[j + 1]
                    if e in _ESCAPES:
                        out.append(_ESCAPES[e])
                        j += 2
                    elif e == "u" and j + 2 < n and text[j + 2] == "{":
                        # Variable-length escape \u{...} (current GraphQL spec).
                        end = text.find("}", j + 3)
                        if end == -1:
                            err("unterminated \\u{...} escape")
                        hexpart = text[j + 3:end]
                        if not hexpart or not all(
                                c in "0123456789abcdefABCDEF" for c in hexpart):
                            err("malformed \\u{...} escape")
                        digits = hexpart.lstrip("0") or "0"
                        if len(digits) > 6:
                            err("\\u{...} escape is out of range (above U+10FFFF)")
                        code = int(digits, 16)
                        if code > 0x10FFFF:
                            err("\\u{...} escape is out of range (above U+10FFFF)")
                        if 0xD800 <= code <= 0xDFFF:
                            err("lone surrogate in \\u{...} escape")
                        out.append(chr(code))
                        j = end + 1
                    elif e == "u":
                        hexpart = text[j + 2:j + 6]
                        if len(hexpart) != 4 or not all(c in "0123456789abcdefABCDEF" for c in hexpart):
                            err("malformed \\u escape")
                        code = int(hexpart, 16)
                        if 0xD800 <= code <= 0xDBFF:
                            # high surrogate: require a following low surrogate
                            if text[j + 6:j + 8] == "\\u":
                                hex2 = text[j + 8:j + 12]
                                if len(hex2) == 4 and all(c in "0123456789abcdefABCDEF" for c in hex2):
                                    code2 = int(hex2, 16)
                                    if 0xDC00 <= code2 <= 0xDFFF:
                                        out.append(chr(0x10000 + ((code - 0xD800) << 10) + (code2 - 0xDC00)))
                                        j += 12
                                        continue
                            err("lone surrogate in \\u escape")
                        if 0xDC00 <= code <= 0xDFFF:
                            err("lone surrogate in \\u escape")
                        out.append(chr(code))
                        j += 6
                    else:
                        err(f"invalid escape '\\{e}'")
                elif ord(c) < 0x20 and c != "\t":
                    err("control character in string")
                else:
                    out.append(c)
                    j += 1
            tokens.append(Token("STRING", "".join(out), line, start_col))
            col += j - i
            i = j
            continue
        if text.startswith("...", i):
            err("fragment spreads ('...') are not valid in a schema definition")
        if ch in "!$():=@[]{}|&":
            tokens.append(Token("PUNCT", ch, line, start_col))
            i += 1
            col += 1
            continue
        err(f"unexpected character {ch!r}")
    tokens.append(Token("EOF", "", line, col))
    if len(tokens) > MAX_TOKENS:
        raise InputError(f"schema: more than {MAX_TOKENS} tokens")
    return tokens


def _dedent_block_string(raw):
    lines = raw.split("\n")
    # GraphQL block-string dedent: common indent of non-first lines
    indent = None
    for ln in lines[1:]:
        stripped = ln.lstrip(" \t")
        if stripped:
            cur = len(ln) - len(stripped)
            indent = cur if indent is None else min(indent, cur)
    if indent:
        lines = [lines[0]] + [ln[indent:] if len(ln) >= indent else ln.lstrip(" \t")
                               for ln in lines[1:]]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------
class Parser:
    def __init__(self, tokens, label):
        self.toks = tokens
        self.pos = 0
        self.label = label

    def peek(self):
        return self.toks[self.pos]

    def next(self):
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def err(self, msg, tok=None):
        t = tok or self.peek()
        raise InputError(f"{self.label} schema line {t.line} col {t.col}: {msg}")

    def expect_punct(self, p):
        t = self.next()
        if t.kind != "PUNCT" or t.value != p:
            self.err(f"expected '{p}', found {t.value!r}", t)

    def skip_punct(self, p):
        t = self.peek()
        if t.kind == "PUNCT" and t.value == p:
            self.pos += 1
            return True
        return False

    def expect_name(self, what="name"):
        t = self.next()
        if t.kind != "NAME":
            self.err(f"expected {what}, found {t.value!r}", t)
        return t.value

    def skip_description(self):
        if self.peek().kind == "STRING":
            self.next()
            return True
        return False

    # -- values & types ----------------------------------------------------
    def parse_value(self, depth=0):
        if depth > MAX_VALUE_DEPTH:
            self.err(f"default value nested deeper than {MAX_VALUE_DEPTH}")
        t = self.next()
        if t.kind == "INT":
            return ("int", int(t.value))
        if t.kind == "FLOAT":
            return ("float", float(t.value))
        if t.kind == "STRING":
            return ("string", t.value)
        if t.kind == "NAME":
            if t.value == "true":
                return ("bool", True)
            if t.value == "false":
                return ("bool", False)
            if t.value == "null":
                return ("null", None)
            return ("enum", t.value)
        if t.kind == "PUNCT" and t.value == "$":
            self.err("variables are not allowed in constant (default/directive) values", t)
        if t.kind == "PUNCT" and t.value == "[":
            items = []
            while not self.skip_punct("]"):
                items.append(self.parse_value(depth + 1))
                if len(items) > MAX_MEMBERS:
                    self.err("list value too large")
            return ("list", items)
        if t.kind == "PUNCT" and t.value == "{":
            obj = {}
            while not self.skip_punct("}"):
                name = self.expect_name("input field name")
                if name in obj:
                    self.err(f"duplicate field '{name}' in input object value")
                self.expect_punct(":")
                obj[name] = self.parse_value(depth + 1)
                if len(obj) > MAX_MEMBERS:
                    self.err("object value too large")
            return ("object", obj)
        self.err(f"expected a constant value, found {t.value!r}", t)

    def parse_type(self, depth=0):
        if depth > MAX_TYPE_DEPTH:
            self.err(f"type wrappers nested deeper than {MAX_TYPE_DEPTH}")
        if self.skip_punct("["):
            inner = self.parse_type(depth + 1)
            self.expect_punct("]")
            t = ("list", inner)
        else:
            t = ("named", self.expect_name("type name"))
        if self.skip_punct("!"):
            t = ("nonnull", t)
        return t

    def parse_directives(self):
        dirs = []
        while self.skip_punct("@"):
            name = self.expect_name("directive name")
            args = {}
            if self.skip_punct("("):
                if self.peek().value == ")":
                    self.err(f"directive @{name} has empty argument list")
                while not self.skip_punct(")"):
                    aname = self.expect_name("argument name")
                    if aname in args:
                        self.err(f"duplicate argument '{aname}' on directive @{name}")
                    self.expect_punct(":")
                    args[aname] = self.parse_value()
            dirs.append(AppliedDirective(name, args))
        return dirs

    def parse_args_def(self):
        """'(' name: Type (= default)? directives ... ')' — non-empty."""
        self.expect_punct("(")
        if self.peek().value == ")":
            self.err("empty argument definition list")
        args = {}
        while not self.skip_punct(")"):
            self.skip_description()
            name = self.expect_name("argument name")
            if name in args:
                self.err(f"duplicate argument '{name}'")
            self.expect_punct(":")
            typ = self.parse_type()
            default = MISSING
            if self.skip_punct("="):
                default = self.parse_value()
            dirs = self.parse_directives()
            args[name] = Arg(name, typ, default, dirs)
            if len(args) > MAX_MEMBERS:
                self.err("too many arguments")
        return args

    def parse_fields(self, kind):
        """'{' field... '}' non-empty. kind: object|interface|input."""
        self.expect_punct("{")
        if self.peek().value == "}":
            self.err(f"empty {kind} definition: at least one field is required")
        fields = {}
        while not self.skip_punct("}"):
            self.skip_description()
            name = self.expect_name("field name")
            if name in fields:
                self.err(f"duplicate field '{name}'")
            args = {}
            if kind != "input" and self.peek().value == "(":
                args = self.parse_args_def()
            self.expect_punct(":")
            typ = self.parse_type()
            default = MISSING
            if kind == "input" and self.skip_punct("="):
                default = self.parse_value()
            dirs = self.parse_directives()
            if kind == "input":
                # input fields reuse Arg shape (name/type/default/directives)
                fields[name] = Arg(name, typ, default, dirs)
            else:
                fields[name] = Field(name, typ, args, dirs)
            if len(fields) > MAX_MEMBERS:
                self.err("too many fields")
        return fields

    def parse_implements(self):
        if not (self.peek().kind == "NAME" and self.peek().value == "implements"):
            return []
        self.next()
        self.skip_punct("&")
        ifaces = [self.expect_name("interface name")]
        while self.skip_punct("&"):
            ifaces.append(self.expect_name("interface name"))
        if len(set(ifaces)) != len(ifaces):
            self.err("duplicate interface in 'implements' list")
        return ifaces

    def parse_union_members(self):
        self.expect_punct("=")
        self.skip_punct("|")
        members = [self.expect_name("union member type name")]
        while self.skip_punct("|"):
            members.append(self.expect_name("union member type name"))
        if len(set(members)) != len(members):
            self.err("duplicate union member")
        if len(members) > MAX_MEMBERS:
            self.err("too many union members")
        return members

    def parse_schema_roots(self):
        self.expect_punct("{")
        if self.peek().value == "}":
            self.err("empty schema definition")
        roots = {}
        while not self.skip_punct("}"):
            op = self.expect_name("operation type (query/mutation/subscription)")
            if op not in ("query", "mutation", "subscription"):
                self.err(f"unknown schema operation '{op}'")
            if op in roots:
                self.err(f"duplicate schema root '{op}'")
            self.expect_punct(":")
            roots[op] = self.expect_name("root type name")
        return roots


def _check_reserved(name, what, label):
    if name.startswith("__"):
        raise InputError(f"{label} schema: {what} name '{name}' is reserved "
                         "(names beginning with '__' belong to introspection)")


def parse_schema(text, label=""):
    """Parse + merge extensions + validate. Raises InputError."""
    label = label or "input"
    if isinstance(text, bytes):
        if len(text) > MAX_BYTES:
            raise InputError(f"{label} schema: larger than {MAX_BYTES} bytes")
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError:
            raise InputError(f"{label} schema: not valid UTF-8")
    if len(text.encode("utf-8", "surrogatepass")) > MAX_BYTES:
        raise InputError(f"{label} schema: larger than {MAX_BYTES} bytes")
    p = Parser(tokenize(text), label)
    schema = Schema()
    extensions = []  # (kind, name, payload dict)

    while p.peek().kind != "EOF":
        had_desc = p.skip_description()
        kw_tok = p.next()
        if kw_tok.kind != "NAME":
            p.err(f"expected a definition, found {kw_tok.value!r}", kw_tok)
        kw = kw_tok.value
        if kw == "extend":
            if had_desc:
                p.err("extensions cannot have a description", kw_tok)
            _parse_extension(p, extensions)
            continue
        if kw in ("type", "interface", "input"):
            kind = {"type": "object", "interface": "interface", "input": "input"}[kw]
            name = p.expect_name("type name")
            ifaces = p.parse_implements() if kind != "input" else []
            dirs = p.parse_directives()
            if p.peek().value != "{":
                p.err(f"{kw} {name} must define fields in '{{ ... }}'")
            fields = p.parse_fields(kind)
            _add_type(schema, TypeDef(kind, name, fields=fields,
                                      interfaces=ifaces, directives=dirs), label)
        elif kw == "enum":
            name = p.expect_name("enum name")
            dirs = p.parse_directives()
            if p.peek().value != "{":
                p.err(f"enum {name} must define values in '{{ ... }}'")
            p.expect_punct("{")
            if p.peek().value == "}":
                p.err(f"empty enum {name}: at least one value is required")
            values = {}
            while not p.skip_punct("}"):
                p.skip_description()
                vname = p.expect_name("enum value")
                if vname in ("true", "false", "null"):
                    p.err(f"enum value '{vname}' is reserved")
                if vname in values:
                    p.err(f"duplicate enum value '{vname}'")
                values[vname] = EnumValue(vname, p.parse_directives())
                if len(values) > MAX_MEMBERS:
                    p.err("too many enum values")
            _add_type(schema, TypeDef("enum", name, enum_values=values,
                                      directives=dirs), label)
        elif kw == "union":
            name = p.expect_name("union name")
            dirs = p.parse_directives()
            if p.peek().value != "=":
                p.err(f"union {name} must list members with '='")
            members = p.parse_union_members()
            _add_type(schema, TypeDef("union", name, union_members=members,
                                      directives=dirs), label)
        elif kw == "scalar":
            name = p.expect_name("scalar name")
            dirs = p.parse_directives()
            _add_type(schema, TypeDef("scalar", name, directives=dirs), label)
        elif kw == "directive":
            p.expect_punct("@")
            name = p.expect_name("directive name")
            _check_reserved(name, "directive", label)
            if name in BUILTIN_DIRECTIVES:
                raise InputError(f"{label} schema: directive @{name} is built-in "
                                 "and must not be redefined")
            if name in schema.directives:
                raise InputError(f"{label} schema: duplicate directive definition @{name}")
            args = p.parse_args_def() if p.peek().value == "(" else {}
            repeatable = False
            if p.peek().kind == "NAME" and p.peek().value == "repeatable":
                p.next()
                repeatable = True
            on_tok = p.next()
            if not (on_tok.kind == "NAME" and on_tok.value == "on"):
                p.err("expected 'on' in directive definition", on_tok)
            p.skip_punct("|")
            locations = [p.expect_name("directive location")]
            while p.skip_punct("|"):
                locations.append(p.expect_name("directive location"))
            if len(set(locations)) != len(locations):
                p.err(f"duplicate location in directive @{name} definition")
            schema.directives[name] = DirectiveDef(name, args, locations, repeatable)
        elif kw == "schema":
            if schema.has_schema_def:
                raise InputError(f"{label} schema: duplicate schema definition")
            schema.has_schema_def = True
            schema.schema_directives = p.parse_directives()
            schema.roots = p.parse_schema_roots()
        else:
            p.err(f"unknown definition keyword '{kw}' (expected type/input/"
                  "interface/enum/union/scalar/directive/schema/extend)", kw_tok)
        if len(schema.types) > MAX_TYPES:
            raise InputError(f"{label} schema: more than {MAX_TYPES} types")

    if not schema.types and not schema.has_schema_def:
        raise InputError(f"{label} schema: empty document, no definitions")
    _apply_extensions(schema, extensions, label)
    if schema.has_schema_def and "query" not in schema.roots:
        raise InputError(f"{label} schema: schema definition must declare a "
                         "query root operation type")
    _resolve_roots(schema)
    validate_schema(schema, label)
    return schema


def _add_type(schema, tdef, label):
    _check_reserved(tdef.name, "type", label)
    if tdef.name in BUILTIN_SCALARS:
        raise InputError(f"{label} schema: built-in scalar {tdef.name} must not "
                         "be redefined")
    if tdef.name in schema.types:
        raise InputError(f"{label} schema: duplicate type definition '{tdef.name}'")
    schema.types[tdef.name] = tdef


def _parse_extension(p, extensions):
    kw_tok = p.next()
    if kw_tok.kind != "NAME":
        p.err("expected a definition kind after 'extend'", kw_tok)
    kw = kw_tok.value
    if kw in ("type", "interface", "input"):
        kind = {"type": "object", "interface": "interface", "input": "input"}[kw]
        name = p.expect_name("type name")
        ifaces = p.parse_implements() if kind != "input" else []
        dirs = p.parse_directives()
        fields = p.parse_fields(kind) if p.peek().value == "{" else {}
        if not ifaces and not dirs and not fields:
            p.err(f"extend {kw} {name} adds nothing")
        extensions.append((kind, name, {"interfaces": ifaces, "directives": dirs,
                                        "fields": fields}))
    elif kw == "enum":
        name = p.expect_name("enum name")
        dirs = p.parse_directives()
        values = {}
        if p.peek().value == "{":
            p.expect_punct("{")
            if p.peek().value == "}":
                p.err("empty enum extension")
            while not p.skip_punct("}"):
                p.skip_description()
                vname = p.expect_name("enum value")
                if vname in ("true", "false", "null"):
                    p.err(f"enum value '{vname}' is reserved")
                if vname in values:
                    p.err(f"duplicate enum value '{vname}'")
                values[vname] = EnumValue(vname, p.parse_directives())
        if not dirs and not values:
            p.err(f"extend enum {name} adds nothing")
        extensions.append(("enum", name, {"directives": dirs, "enum_values": values}))
    elif kw == "union":
        name = p.expect_name("union name")
        dirs = p.parse_directives()
        members = p.parse_union_members() if p.peek().value == "=" else []
        if not dirs and not members:
            p.err(f"extend union {name} adds nothing")
        extensions.append(("union", name, {"directives": dirs, "union_members": members}))
    elif kw == "scalar":
        name = p.expect_name("scalar name")
        dirs = p.parse_directives()
        if not dirs:
            p.err(f"extend scalar {name} adds nothing")
        extensions.append(("scalar", name, {"directives": dirs}))
    elif kw == "schema":
        dirs = p.parse_directives()
        roots = p.parse_schema_roots() if p.peek().value == "{" else {}
        if not dirs and not roots:
            p.err("extend schema adds nothing")
        extensions.append(("schema", "", {"directives": dirs, "roots": roots}))
    else:
        p.err(f"cannot extend '{kw}'", kw_tok)


def _apply_extensions(schema, extensions, label):
    for kind, name, payload in extensions:
        if kind == "schema":
            if not schema.has_schema_def:
                raise InputError(f"{label} schema: 'extend schema' without a "
                                 "schema definition")
            schema.schema_directives.extend(payload["directives"])
            for op, root in payload["roots"].items():
                if op in schema.roots:
                    raise InputError(f"{label} schema: schema extension redefines "
                                     f"root '{op}'")
                schema.roots[op] = root
            continue
        tdef = schema.types.get(name)
        if tdef is None:
            raise InputError(f"{label} schema: extension of undefined type '{name}'")
        if tdef.kind != kind:
            raise InputError(f"{label} schema: extension kind mismatch for "
                             f"'{name}' (defined as {tdef.kind}, extended as {kind})")
        tdef.directives.extend(payload.get("directives", []))
        for iface in payload.get("interfaces", []):
            if iface in tdef.interfaces:
                raise InputError(f"{label} schema: duplicate interface '{iface}' "
                                 f"on type '{name}'")
            tdef.interfaces.append(iface)
        for fname, f in payload.get("fields", {}).items():
            if fname in tdef.fields:
                raise InputError(f"{label} schema: duplicate field '{name}.{fname}' "
                                 "(already defined, possibly via extension)")
            tdef.fields[fname] = f
        for vname, v in payload.get("enum_values", {}).items():
            if vname in tdef.enum_values:
                raise InputError(f"{label} schema: duplicate enum value "
                                 f"'{name}.{vname}'")
            tdef.enum_values[vname] = v
        for member in payload.get("union_members", []):
            if member in tdef.union_members:
                raise InputError(f"{label} schema: duplicate union member "
                                 f"'{member}' in '{name}'")
            tdef.union_members.append(member)


def _resolve_roots(schema):
    if schema.has_schema_def:
        return
    for op, conventional in (("query", "Query"), ("mutation", "Mutation"),
                             ("subscription", "Subscription")):
        t = schema.types.get(conventional)
        if t is not None and t.kind == "object":
            schema.roots[op] = conventional


# --------------------------------------------------------------------------
# Self-consistency validation
# --------------------------------------------------------------------------
OUTPUT_KINDS = {"object", "interface", "union", "enum", "scalar"}
INPUT_KINDS = {"input", "enum", "scalar"}
TYPE_LOCATION = {"object": "OBJECT", "interface": "INTERFACE",
                 "input": "INPUT_OBJECT", "enum": "ENUM",
                 "union": "UNION", "scalar": "SCALAR"}


def _validate_value(schema, value, tref, ctx, label):
    """Check a constant value literal against a type reference."""
    def err(msg):
        raise InputError(f"{label} schema: {ctx}: {msg}")
    if tref[0] == "nonnull":
        if value[0] == "null":
            err(f"null is not allowed for non-null type {render_type(tref)}")
        _validate_value(schema, value, tref[1], ctx, label)
        return
    if value[0] == "null":
        return
    if tref[0] == "list":
        items = value[1] if value[0] == "list" else [value]  # single-value coercion
        for item in items:
            _validate_value(schema, item, tref[1], ctx, label)
        return
    name = tref[1]
    kind = schema.kind_of(name)
    if kind is None:
        err(f"unknown type '{name}'")
    if name == "Int":
        if value[0] != "int" or not (-2**31 <= value[1] <= 2**31 - 1):
            err(f"value is not a valid 32-bit Int for {render_type(tref)}")
    elif name == "Float":
        if value[0] not in ("int", "float"):
            err("value is not a valid Float")
    elif name == "String":
        if value[0] != "string":
            err("value is not a valid String")
    elif name == "Boolean":
        if value[0] != "bool":
            err("value is not a valid Boolean")
    elif name == "ID":
        if value[0] not in ("string", "int"):
            err("value is not a valid ID (string or int)")
    elif kind == "scalar":
        pass  # custom scalar: any constant literal is accepted
    elif kind == "enum":
        if value[0] != "enum" or value[1] not in schema.types[name].enum_values:
            err(f"value is not a member of enum {name}")
    elif kind == "input":
        if value[0] != "object":
            err(f"value for input type {name} must be an object literal")
        idef = schema.types[name]
        for fname, fval in value[1].items():
            if fname not in idef.fields:
                err(f"unknown field '{fname}' for input type {name}")
            _validate_value(schema, fval, idef.fields[fname].type,
                            f"{ctx}.{fname}", label)
        for fname, fdef in idef.fields.items():
            if is_required(fdef) and fname not in value[1]:
                err(f"missing required field '{fname}' for input type {name}")
        if any(d.name == "oneOf" for d in idef.directives):
            present = [k for k, v in value[1].items() if v[0] != "null"]
            if len(present) != 1:
                err(f"@oneOf input {name} requires exactly one non-null field")
    else:
        err(f"type {name} ({kind}) cannot be used as an input type")


def _validate_applied(schema, directives, location, ctx, label):
    seen = {}
    for d in directives:
        ddef = schema.directive_def(d.name)
        if ddef is None:
            raise InputError(f"{label} schema: {ctx}: unknown directive @{d.name} "
                             "(define it or remove the application)")
        if location not in ddef.locations:
            raise InputError(f"{label} schema: {ctx}: directive @{d.name} is not "
                             f"allowed on {location} (allowed: "
                             f"{', '.join(sorted(ddef.locations))})")
        if d.name in seen and not ddef.repeatable:
            raise InputError(f"{label} schema: {ctx}: directive @{d.name} is not "
                             "repeatable but is applied more than once")
        seen[d.name] = True
        for aname, aval in d.args.items():
            if aname not in ddef.args:
                raise InputError(f"{label} schema: {ctx}: unknown argument "
                                 f"'{aname}' on directive @{d.name}")
            _validate_value(schema, aval, ddef.args[aname].type,
                            f"{ctx} @{d.name}({aname}:)", label)
        for aname, adef in ddef.args.items():
            if is_required(adef) and aname not in d.args:
                raise InputError(f"{label} schema: {ctx}: directive @{d.name} "
                                 f"is missing required argument '{aname}'")


def _validate_arg(schema, arg, ctx, label):
    _check_reserved(arg.name, "argument", label)
    kind = schema.kind_of(named_type(arg.type))
    if kind is None:
        raise InputError(f"{label} schema: {ctx}: unknown type "
                         f"'{named_type(arg.type)}'")
    if kind not in INPUT_KINDS:
        raise InputError(f"{label} schema: {ctx}: type {render_type(arg.type)} "
                         f"({kind}) cannot be used in an input position")
    if arg.default is not MISSING:
        _validate_value(schema, arg.default, arg.type, f"{ctx} default", label)
    _validate_applied(schema, arg.directives, "ARGUMENT_DEFINITION", ctx, label)


def _output_subtype(schema, iface_t, impl_t):
    """Covariance: may impl_t stand where iface_t is promised?"""
    if iface_t[0] == "nonnull":
        return impl_t[0] == "nonnull" and _output_subtype(schema, iface_t[1], impl_t[1])
    if impl_t[0] == "nonnull":
        return _output_subtype(schema, iface_t, impl_t[1])
    if iface_t[0] == "list" or impl_t[0] == "list":
        return (iface_t[0] == "list" and impl_t[0] == "list"
                and _output_subtype(schema, iface_t[1], impl_t[1]))
    a, b = iface_t[1], impl_t[1]
    if a == b:
        return True
    ka, kb = schema.kind_of(a), schema.kind_of(b)
    if ka == "interface" and kb in ("object", "interface"):
        return a in _all_interfaces(schema, b)
    if ka == "union" and kb == "object":
        return b in schema.types[a].union_members
    return False


def _all_interfaces(schema, type_name, _seen=None):
    """Transitive interfaces implemented by a type."""
    seen = _seen if _seen is not None else set()
    t = schema.types.get(type_name)
    if t is None:
        return seen
    for iface in t.interfaces:
        if iface not in seen:
            seen.add(iface)
            _all_interfaces(schema, iface, seen)
    return seen


def validate_schema(schema, label):
    # Directive definitions
    for ddef in schema.directives.values():
        for loc in ddef.locations:
            if loc not in LOCATIONS:
                raise InputError(f"{label} schema: directive @{ddef.name}: "
                                 f"unknown location '{loc}'")
        for arg in ddef.args.values():
            _validate_arg(schema, arg, f"@{ddef.name}({arg.name}:)", label)
    _validate_applied(schema, schema.schema_directives, "SCHEMA", "schema", label)

    for t in schema.types.values():
        _validate_applied(schema, t.directives, TYPE_LOCATION[t.kind], t.name, label)
        if t.kind in ("object", "interface"):
            for iface in t.interfaces:
                ik = schema.kind_of(iface)
                if ik is None:
                    raise InputError(f"{label} schema: {t.name} implements "
                                     f"unknown type '{iface}'")
                if ik != "interface":
                    raise InputError(f"{label} schema: {t.name} implements "
                                     f"'{iface}' which is a {ik}, not an interface")
                if iface == t.name:
                    raise InputError(f"{label} schema: {t.name} implements itself")
            for fname, f in t.fields.items():
                _check_reserved(fname, "field", label)
                kind = schema.kind_of(named_type(f.type))
                if kind is None:
                    raise InputError(f"{label} schema: {t.name}.{fname}: unknown "
                                     f"type '{named_type(f.type)}'")
                if kind not in OUTPUT_KINDS:
                    raise InputError(f"{label} schema: {t.name}.{fname}: type "
                                     f"{render_type(f.type)} ({kind}) cannot be "
                                     "used in an output position")
                for arg in f.args.values():
                    _validate_arg(schema, arg, f"{t.name}.{fname}({arg.name}:)", label)
                _validate_applied(schema, f.directives, "FIELD_DEFINITION",
                                  f"{t.name}.{fname}", label)
            # interface conformance (incl. transitive declaration)
            transitive = _all_interfaces(schema, t.name)
            if t.name in transitive:
                raise InputError(f"{label} schema: interface {t.name} implements "
                                 "itself through an interface-implementation "
                                 "cycle; interface cycles are not allowed")
            missing_decl = transitive - set(t.interfaces)
            if missing_decl:
                raise InputError(f"{label} schema: {t.name} must explicitly "
                                 f"declare transitive interface(s): "
                                 f"{', '.join(sorted(missing_decl))}")
            for iface in transitive:
                idef = schema.types[iface]
                for fname, ifield in idef.fields.items():
                    if fname not in t.fields:
                        raise InputError(f"{label} schema: {t.name} implements "
                                         f"{iface} but is missing field '{fname}'")
                    impl = t.fields[fname]
                    if not _output_subtype(schema, ifield.type, impl.type):
                        raise InputError(
                            f"{label} schema: {t.name}.{fname} type "
                            f"{render_type(impl.type)} is not a valid subtype of "
                            f"interface field {iface}.{fname}: "
                            f"{render_type(ifield.type)}")
                    for aname, iarg in ifield.args.items():
                        if aname not in impl.args:
                            raise InputError(
                                f"{label} schema: {t.name}.{fname} is missing "
                                f"argument '{aname}' required by {iface}.{fname}")
                        if not input_compatible(iarg.type, impl.args[aname].type):
                            raise InputError(
                                f"{label} schema: {t.name}.{fname}({aname}:) type "
                                f"{render_type(impl.args[aname].type)} does not "
                                f"accept interface argument type "
                                f"{render_type(iarg.type)}")
                    for aname, impl_arg in impl.args.items():
                        if aname not in ifield.args and is_required(impl_arg):
                            raise InputError(
                                f"{label} schema: {t.name}.{fname}({aname}:) is "
                                f"required but not declared on {iface}.{fname}; "
                                "additional implementer arguments must be optional")
        elif t.kind == "input":
            one_of = any(d.name == "oneOf" for d in t.directives)
            for fname, f in t.fields.items():
                _check_reserved(fname, "input field", label)
                kind = schema.kind_of(named_type(f.type))
                if kind is None:
                    raise InputError(f"{label} schema: {t.name}.{fname}: unknown "
                                     f"type '{named_type(f.type)}'")
                if kind not in INPUT_KINDS:
                    raise InputError(f"{label} schema: {t.name}.{fname}: type "
                                     f"{render_type(f.type)} ({kind}) cannot be "
                                     "used in an input position")
                if f.default is not MISSING:
                    _validate_value(schema, f.default, f.type,
                                    f"{t.name}.{fname} default", label)
                _validate_applied(schema, f.directives, "INPUT_FIELD_DEFINITION",
                                  f"{t.name}.{fname}", label)
                if one_of and (f.type[0] == "nonnull" or f.default is not MISSING):
                    raise InputError(f"{label} schema: @oneOf input {t.name}: field "
                                     f"'{fname}' must be nullable and have no default")
        elif t.kind == "enum":
            for v in t.enum_values.values():
                _check_reserved(v.name, "enum value", label)
                _validate_applied(schema, v.directives, "ENUM_VALUE",
                                  f"{t.name}.{v.name}", label)
        elif t.kind == "union":
            for member in t.union_members:
                kind = schema.kind_of(member)
                if kind is None:
                    raise InputError(f"{label} schema: union {t.name} member "
                                     f"'{member}' is not defined")
                if kind != "object":
                    raise InputError(f"{label} schema: union {t.name} member "
                                     f"'{member}' is a {kind}, not an object type")
    # interface-implements-interface cycles
    for t in schema.types.values():
        if t.kind == "interface" and t.name in _all_interfaces(schema, t.name):
            raise InputError(f"{label} schema: interface {t.name} implements "
                             "itself through a cycle")
    # required input-object cycles (singular Non-Null chain can never be built)
    for t in schema.types.values():
        if t.kind != "input":
            continue
        stack, seen = [t.name], set()
        while stack:
            cur = stack.pop()
            if cur == t.name and seen:
                raise InputError(f"{label} schema: input {t.name} has a cycle of "
                                 "required (Non-Null, non-list) fields and can "
                                 "never be constructed")
            if cur in seen:
                continue
            seen.add(cur)
            cdef = schema.types.get(cur)
            if cdef is None or cdef.kind != "input":
                continue
            for f in cdef.fields.values():
                if f.type[0] == "nonnull" and f.type[1][0] == "named" \
                        and f.default is MISSING:
                    stack.append(f.type[1][1])
    # roots
    for op, root in schema.roots.items():
        kind = schema.kind_of(root)
        if kind is None:
            raise InputError(f"{label} schema: schema root {op}: unknown type "
                             f"'{root}'")
        if kind != "object":
            raise InputError(f"{label} schema: schema root {op}: '{root}' is a "
                             f"{kind}, not an object type")


# --------------------------------------------------------------------------
# Variance (the heart of the comparison)
# --------------------------------------------------------------------------
def output_compatible(old_t, new_t):
    """True if NEW output type still satisfies every client of OLD:
    same named type and list structure; Non-Null may only be added."""
    if old_t[0] == "nonnull":
        return new_t[0] == "nonnull" and output_compatible(old_t[1], new_t[1])
    if new_t[0] == "nonnull":
        return output_compatible(old_t, new_t[1])
    if old_t[0] == "list" or new_t[0] == "list":
        return (old_t[0] == "list" and new_t[0] == "list"
                and output_compatible(old_t[1], new_t[1]))
    return old_t[1] == new_t[1]


def input_compatible(old_t, new_t):
    """True if NEW input type accepts every value OLD clients may send:
    same named type and list structure; Non-Null may only be removed."""
    if new_t[0] == "nonnull":
        return old_t[0] == "nonnull" and input_compatible(old_t[1], new_t[1])
    if old_t[0] == "nonnull":
        return input_compatible(old_t[1], new_t)
    if old_t[0] == "list" or new_t[0] == "list":
        return (old_t[0] == "list" and new_t[0] == "list"
                and input_compatible(old_t[1], new_t[1]))
    return old_t[1] == new_t[1]


def canonical_value(v):
    if v is MISSING:
        return {"$missing": True}
    kind, val = v
    if kind == "list":
        return {"$list": [canonical_value(x) for x in val]}
    if kind == "object":
        return {"$object": {k: canonical_value(val[k]) for k in sorted(val)}}
    if kind == "float":
        return {"$float": repr(val + 0.0)}  # -0.0 normalizes to 0.0
    return {f"${kind}": val}


def normalized_value(schema, value, tref):
    """Canonical form of a constant under GraphQL input coercion for its
    declared type, so semantically identical defaults compare (and
    fingerprint) equal: a single value coerces to a one-element list,
    an int literal is a Float, -0.0 is 0.0, an int literal is an ID
    string, and omitted input-object fields take their declared defaults.
    Custom scalars keep their literal kind (their coercion is unknown)."""
    if value is MISSING:
        return {"$missing": True}
    if tref[0] == "nonnull":
        return normalized_value(schema, value, tref[1])
    if value[0] == "null":
        return {"$null": None}
    if tref[0] == "list":
        items = value[1] if value[0] == "list" else [value]
        return {"$list": [normalized_value(schema, x, tref[1]) for x in items]}
    name = tref[1]
    if name == "Float" and value[0] in ("int", "float"):
        try:
            return {"$float": repr(float(value[1]) + 0.0)}
        except OverflowError:  # int literal too large for a double
            return {"$float": str(value[1])}
    if name == "ID" and value[0] == "int":
        return {"$string": str(value[1])}
    if value[0] == "object" and schema is not None:
        idef = schema.types.get(name)
        if idef is not None and idef.kind == "input":
            out = {}
            for fname, fdef in idef.fields.items():
                if fname in value[1]:
                    out[fname] = normalized_value(schema, value[1][fname],
                                                  fdef.type)
                elif fdef.default is not MISSING:
                    out[fname] = normalized_value(schema, fdef.default,
                                                  fdef.type)
            for fname, fval in value[1].items():
                if fname not in idef.fields:  # unreachable after validation
                    out[fname] = canonical_value(fval)
            return {"$object": {k: out[k] for k in sorted(out)}}
    return canonical_value(value)


def values_equal(a, b):
    return canonical_value(a) == canonical_value(b)


def render_value(v):
    if v is MISSING:
        return "<no default>"
    kind, val = v
    if kind == "null":
        return "null"
    if kind == "bool":
        return "true" if val else "false"
    if kind == "string":
        return json.dumps(val, ensure_ascii=False)
    if kind == "list":
        return "[" + ", ".join(render_value(x) for x in val) + "]"
    if kind == "object":
        return "{" + ", ".join(f"{k}: {render_value(val[k])}" for k in sorted(val)) + "}"
    return str(val)


# --------------------------------------------------------------------------
# Policy + waivers
# --------------------------------------------------------------------------
POLICY_KEYS = {"as_of", "enum_addition_severity", "union_addition_severity",
               "interface_field_addition_severity", "max_waiver_days",
               "require_deprecation_before_removal", "waivers"}
WAIVER_KEYS = {"code", "path", "requester", "approver", "reason", "expires"}


@dataclass
class Policy:
    as_of: datetime.date = dc_field(default_factory=datetime.date.today)
    enum_addition_severity: str = "warn"
    union_addition_severity: str = "warn"
    interface_field_addition_severity: str = "warn"
    max_waiver_days: int = MAX_WAIVER_DAYS_CAP
    require_deprecation_before_removal: bool = False
    waivers: list = dc_field(default_factory=list)
    weakening: list = dc_field(default_factory=list)  # messages


def _parse_date(value, ctx):
    if not isinstance(value, str):
        raise InputError(f"policy: {ctx} must be a 'YYYY-MM-DD' string")
    try:
        d = datetime.date.fromisoformat(value)
    except ValueError:
        raise InputError(f"policy: {ctx} '{value}' is not a valid YYYY-MM-DD date")
    if not (2000 <= d.year <= 2100):
        raise InputError(f"policy: {ctx} year must be between 2000 and 2100")
    return d


def _check_json_clean(obj, ctx="policy"):
    if isinstance(obj, str):
        _check_no_surrogates(obj, ctx)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _check_json_clean(k, ctx)
            _check_json_clean(v, ctx)
    elif isinstance(obj, list):
        for v in obj:
            _check_json_clean(v, ctx)


def load_policy(raw, as_of_override=None):
    """raw: dict or None. Raises InputError on malformed policy."""
    pol = Policy()
    if raw is None:
        if as_of_override:
            pol.as_of = _parse_date(as_of_override, "--as-of")
        return pol
    if not isinstance(raw, dict):
        raise InputError("policy: top level must be a JSON object")
    _check_json_clean(raw)
    for key, value in raw.items():
        if key not in POLICY_KEYS:
            raise InputError(f"policy: unknown key '{key}' (allowed: "
                             f"{', '.join(sorted(POLICY_KEYS))})")
        if value is None:
            raise InputError(f"policy: '{key}' must not be null; omit the key instead")
    if "as_of" in raw:
        pol.as_of = _parse_date(raw["as_of"], "as_of")
    if as_of_override:
        pol.as_of = _parse_date(as_of_override, "--as-of")
    for key in ("enum_addition_severity", "union_addition_severity",
                "interface_field_addition_severity"):
        if key in raw:
            v = raw[key]
            if not isinstance(v, str):
                raise InputError(f"policy: {key} must be a string")
            if v in ("info", "off", "none", "ignore"):
                pol.weakening.append((key,
                    f"{key}='{v}' is below the hard floor 'warn'; clamped to 'warn'"))
                v = "warn"
            elif v not in ("warn", "fail"):
                raise InputError(f"policy: {key} must be 'warn' or 'fail' "
                                 "(hard floor: it cannot be lowered below 'warn')")
            setattr(pol, key, v)
    if "max_waiver_days" in raw:
        v = raw["max_waiver_days"]
        if isinstance(v, bool) or not isinstance(v, int):
            raise InputError("policy: max_waiver_days must be an integer")
        if v < 1:
            raise InputError("policy: max_waiver_days must be at least 1")
        if v > MAX_WAIVER_DAYS_CAP:
            pol.weakening.append(("max_waiver_days",
                f"max_waiver_days={v} exceeds the hard cap "
                f"{MAX_WAIVER_DAYS_CAP}; clamped"))
            v = MAX_WAIVER_DAYS_CAP
        pol.max_waiver_days = v
    if "require_deprecation_before_removal" in raw:
        v = raw["require_deprecation_before_removal"]
        if not isinstance(v, bool):
            raise InputError("policy: require_deprecation_before_removal must be "
                             "a boolean")
        pol.require_deprecation_before_removal = v
    if "waivers" in raw:
        if not isinstance(raw["waivers"], list):
            raise InputError("policy: waivers must be a list")
        seen = set()
        for i, w in enumerate(raw["waivers"]):
            ctx = f"waivers[{i}]"
            if not isinstance(w, dict):
                raise InputError(f"policy: {ctx} must be an object")
            for key, value in w.items():
                if key not in WAIVER_KEYS:
                    raise InputError(f"policy: {ctx}: unknown key '{key}'")
                if value is None:
                    raise InputError(f"policy: {ctx}.{key} must not be null")
            missing = WAIVER_KEYS - set(w)
            if missing:
                raise InputError(f"policy: {ctx} is missing: "
                                 f"{', '.join(sorted(missing))}")
            for key in ("code", "path", "requester", "approver", "reason"):
                if not isinstance(w[key], str) or not w[key].strip():
                    raise InputError(f"policy: {ctx}.{key} must be a non-empty string")
                if len(w[key]) > 500:
                    raise InputError(f"policy: {ctx}.{key} is longer than 500 characters")
            expires = _parse_date(w["expires"], f"{ctx}.expires")
            key = (w["code"], w["path"])
            if key in seen:
                raise InputError(f"policy: duplicate waiver for {w['code']} at "
                                 f"{w['path']}")
            seen.add(key)
            pol.waivers.append({**w, "expires_date": expires, "status": "pending"})
    return pol


def parse_policy_json(text):
    if len(text.encode("utf-8", "surrogatepass")) > MAX_BYTES:
        raise InputError("policy: larger than 5 MB")

    def no_dupes(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise InputError(f"policy: duplicate JSON key '{k}'")
            obj[k] = v
        return obj

    def bad_constant(c):
        raise InputError(f"policy: invalid JSON constant '{c}'")

    try:
        return json.loads(text, object_pairs_hook=no_dupes,
                          parse_constant=bad_constant)
    except InputError:
        raise
    except (json.JSONDecodeError, RecursionError) as e:
        raise InputError(f"policy: invalid JSON ({e.__class__.__name__})")


# --------------------------------------------------------------------------
# Comparison
# --------------------------------------------------------------------------
REMEDIATION = {
    "type-removed": "Restore the type, or ship a new major schema version.",
    "type-kind-changed": "Restore the original kind; a kind change breaks every client of the type.",
    "field-removed": "Restore the field (deprecate first, remove in a major version).",
    "field-type-changed": "Restore a compatible output type (same named type/list shape; Non-Null may only be added).",
    "interface-removed-from-type": "Restore the interface implementation.",
    "interface-field-added": "Confirm every implementer (including federated/external ones) provides the new field.",
    "arg-removed": "Restore the argument; clients may still send it.",
    "arg-added-required": "Make the new argument optional (nullable or give it a default).",
    "arg-type-changed": "Restore a compatible input type (same named type/list shape; Non-Null may only be removed).",
    "input-field-removed": "Restore the input field; clients may still send it.",
    "input-field-added-required": "Make the new input field optional (nullable or give it a default).",
    "input-field-type-changed": "Restore a compatible input type (same named type/list shape; Non-Null may only be removed).",
    "enum-value-removed": "Restore the enum value.",
    "enum-value-added": "Check clients with exhaustive handling of this enum before shipping.",
    "union-member-removed": "Restore the union member.",
    "union-member-added": "Check clients with exhaustive handling of this union before shipping.",
    "directive-removed": "Restore the directive definition.",
    "directive-location-removed": "Restore the removed directive location(s).",
    "directive-repeatable-removed": "Restore 'repeatable' on the directive.",
    "schema-root-removed": "Restore the schema root operation type.",
    "schema-root-changed": "Restore the original root type for this operation.",
    "policy-weakening": "Remove the weakening policy value; hard floors cannot be lowered.",
    "oneof-added": "Remove @oneOf, or ship a new major schema version: payloads setting more than one field now break.",
    "arg-default-removed": "Restore the default, or make the argument nullable: omitting clients must not become required senders.",
    "input-field-default-removed": "Restore the default, or make the input field nullable: omitting clients must not become required senders.",
}

# Every finding code the gate can emit (used to keep code segments readable
# in masked paths; anything else in a path is treated as an identifier).
KNOWN_CODES = frozenset(REMEDIATION) | {
    "type-added", "field-added", "field-type-tightened",
    "interface-added-to-type", "interface-field-added",
    "field-deprecated", "field-undeprecated",
    "field-deprecation-reason-changed", "scalar-specified-by-changed",
    "applied-directive-changed", "oneof-removed",
    "arg-added-optional", "arg-type-loosened", "arg-default-added",
    "arg-default-changed", "arg-deprecated", "arg-undeprecated",
    "arg-deprecation-reason-changed",
    "input-field-added-optional", "input-field-type-loosened",
    "input-field-default-added", "input-field-default-changed",
    "input-field-deprecated", "input-field-undeprecated",
    "input-field-deprecation-reason-changed",
    "enum-value-added", "enum-value-deprecated", "enum-value-undeprecated",
    "enum-value-deprecation-reason-changed", "union-member-added",
    "directive-added", "directive-location-added",
    "directive-repeatable-added", "schema-root-added",
    "waiver-expired", "waiver-too-long", "waiver-self-approved",
    "waiver-unused", "waiver-non-waivable",
}


@dataclass
class Finding:
    code: str
    severity: str  # fail|warn|info
    path: str
    message: str
    waived: bool = False


def _canon_applied_args(schema, directive):
    """Applied-directive arguments in coerced canonical form: values are
    normalized against the directive definition's argument types and
    omitted arguments take their declared defaults, so @d and
    @d(x: <default>) — or @d(w: 1) vs @d(w: 1.0) for a Float argument —
    are the same application."""
    ddef = schema.directive_def(directive.name) if schema is not None else None
    out = {}
    if ddef is not None:
        for aname, adef in ddef.args.items():
            if aname in directive.args:
                out[aname] = normalized_value(schema, directive.args[aname],
                                              adef.type)
            elif adef.default is not MISSING:
                out[aname] = normalized_value(schema, adef.default, adef.type)
    for aname, aval in directive.args.items():
        if aname not in out:  # unknown directive/arg: unreachable post-validation
            out[aname] = canonical_value(aval)
    return {k: out[k] for k in sorted(out)}


class Compare:
    def __init__(self, old, new, policy):
        self.old, self.new, self.pol = old, new, policy
        self.findings = []
        self.counts = {"fields_compared": 0, "args_compared": 0,
                       "input_fields_compared": 0, "enum_values_compared": 0,
                       "union_members_compared": 0, "directives_compared": 0}

    def add(self, code, severity, path, message):
        self.findings.append(Finding(code, severity, path, message))

    def removal_severity(self, was_deprecated):
        """Deprecation grace: only when policy requires deprecation before
        removal does removing an already-deprecated element drop to WARN.
        Otherwise every removal is FAIL (waivable)."""
        if was_deprecated and self.pol.require_deprecation_before_removal:
            return "warn"
        return "fail"

    # -- shared input-value comparison (args, input fields, directive args)
    def compare_input_value(self, old_a, new_a, path, prefix):
        """prefix: 'arg' or 'input-field'."""
        if old_a.type != new_a.type:
            if input_compatible(old_a.type, new_a.type):
                self.add(f"{prefix}-type-loosened", "info", path,
                         f"type loosened {render_type(old_a.type)} -> "
                         f"{render_type(new_a.type)} (safe: accepts strictly more)")
            else:
                self.add(f"{prefix}-type-changed", "fail", path,
                         f"type changed {render_type(old_a.type)} -> "
                         f"{render_type(new_a.type)} (input position: tightening "
                         "Non-Null, renaming, or reshaping lists breaks senders)")
        od, nd = old_a.default, new_a.default
        if od is MISSING and nd is not MISSING:
            self.add(f"{prefix}-default-added", "warn", path,
                     f"default added: {render_value(nd)} (omitting clients now "
                     "get this value instead of null/absent)")
        elif od is not MISSING and nd is MISSING:
            if new_a.type[0] == "nonnull":
                self.add(f"{prefix}-default-removed", "fail", path,
                         f"default {render_value(od)} removed from a Non-Null "
                         "input: it just became required for every client")
            else:
                self.add(f"{prefix}-default-removed", "warn", path,
                         f"default {render_value(od)} removed (omitting clients "
                         "now send null/absent)")
        elif od is not MISSING and nd is not MISSING and \
                normalized_value(self.old, od, old_a.type) != \
                normalized_value(self.new, nd, new_a.type):
            self.add(f"{prefix}-default-changed", "warn", path,
                     f"default changed {render_value(od)} -> {render_value(nd)} "
                     "(behavior change for omitting clients)")
        self.compare_deprecation(old_a.directives, new_a.directives, path,
                                 f"{prefix}-deprecated", f"{prefix}-undeprecated")
        self.compare_applied(old_a.directives, new_a.directives, path)

    @staticmethod
    def _deprecation_reason(dirs):
        """Effective @deprecated reason (the built-in default fills in)."""
        for d in dirs:
            if d.name == "deprecated":
                reason = d.args.get("reason", ("string", "No longer supported"))
                return render_value(reason)
        return None

    def compare_deprecation(self, old_dirs, new_dirs, path, added_code, removed_code):
        if not deprecated(old_dirs) and deprecated(new_dirs):
            self.add(added_code, "warn", path,
                     f"newly deprecated (reason: "
                     f"{self._deprecation_reason(new_dirs)}); clients must "
                     "migrate before it can be removed")
        elif deprecated(old_dirs) and not deprecated(new_dirs):
            self.add(removed_code, "info", path, "deprecation removed")
        elif deprecated(old_dirs) and deprecated(new_dirs) and \
                self._deprecation_reason(old_dirs) != \
                self._deprecation_reason(new_dirs):
            reason_code = added_code.replace(
                "-deprecated", "-deprecation-reason-changed")
            self.add(reason_code, "info", path,
                     f"@deprecated reason changed "
                     f"{self._deprecation_reason(old_dirs)} -> "
                     f"{self._deprecation_reason(new_dirs)}")

    def compare_applied(self, old_dirs, new_dirs, path):
        """Custom applied-directive changes (federation @key etc. can be
        load-bearing), one finding per directive name at
        '<element>.@<directive>' so a waiver names exactly one directive.
        All applications of that directive are compared as a multiset.
        @deprecated/@specifiedBy/@oneOf are handled separately."""
        def canon(schema, dirs):
            out = {}
            for d in dirs:
                if d.name in ("deprecated", "specifiedBy", "oneOf"):
                    continue
                out.setdefault(d.name, []).append(
                    _canon_applied_args(schema, d))
            return {k: sorted(v, key=lambda x: json.dumps(x, sort_keys=True))
                    for k, v in out.items()}
        o, n = canon(self.old, old_dirs), canon(self.new, new_dirs)
        for name in sorted(set(o) | set(n)):
            if o.get(name) != n.get(name):
                if name not in n:
                    msg = f"applied directive @{name} removed"
                elif name not in o:
                    msg = f"applied directive @{name} added"
                else:
                    msg = f"applied directive @{name} arguments changed"
                self.add("applied-directive-changed", "warn",
                         f"{path}.@{name}", msg)

    def compare_args(self, old_args, new_args, owner_path):
        for name in sorted(set(old_args) | set(new_args)):
            path = f"{owner_path}({name}:)"
            if name not in new_args:
                self.add("arg-removed",
                         self.removal_severity(deprecated(old_args[name].directives)),
                         path, f"argument '{name}' removed; clients may still send it")
            elif name not in old_args:
                if is_required(new_args[name]):
                    self.add("arg-added-required", "fail", path,
                             f"required argument '{name}: "
                             f"{render_type(new_args[name].type)}' added; existing "
                             "queries do not send it")
                else:
                    self.add("arg-added-optional", "info", path,
                             f"optional argument '{name}' added (safe)")
            else:
                self.counts["args_compared"] += 1
                self.compare_input_value(old_args[name], new_args[name], path, "arg")

    def run(self):
        old, new, pol = self.old, self.new, self.pol
        for key, msg in pol.weakening:
            self.add("policy-weakening", "fail", f"policy.{key}", msg)
        self.compare_applied(old.schema_directives, new.schema_directives, "schema")
        self._compare_roots()
        enum_positions = self._enum_positions()
        for name in sorted(set(old.types) | set(new.types)):
            if name not in new.types:
                self.add("type-removed", "fail", name,
                         f"{old.types[name].kind} type '{name}' removed")
                continue
            if name not in old.types:
                self.add("type-added", "info", name,
                         f"{new.types[name].kind} type '{name}' added (safe)")
                continue
            ot, nt = old.types[name], new.types[name]
            if ot.kind != nt.kind:
                self.add("type-kind-changed", "fail", name,
                         f"type '{name}' changed kind {ot.kind} -> {nt.kind}")
                continue
            self.compare_applied(ot.directives, nt.directives, name)
            if ot.kind in ("object", "interface"):
                self._compare_output_fields(ot, nt)
                for iface in sorted(set(ot.interfaces) - set(nt.interfaces)):
                    self.add("interface-removed-from-type", "fail",
                             f"{name}.{iface}",
                             f"'{name}' no longer implements interface '{iface}'")
                for iface in sorted(set(nt.interfaces) - set(ot.interfaces)):
                    self.add("interface-added-to-type", "info",
                             f"{name}.{iface}",
                             f"'{name}' now implements interface '{iface}' (safe)")
            elif ot.kind == "input":
                old_oneof = any(d.name == "oneOf" for d in ot.directives)
                new_oneof = any(d.name == "oneOf" for d in nt.directives)
                if new_oneof and not old_oneof:
                    self.add("oneof-added", "fail", f"{name}.@oneOf",
                             f"@oneOf added to existing input '{name}': "
                             "payloads setting more than one field (or none) "
                             "that were valid before now break")
                elif old_oneof and not new_oneof:
                    self.add("oneof-removed", "info", f"{name}.@oneOf",
                             f"@oneOf removed from input '{name}' (safe: "
                             "strictly more payloads are accepted)")
                self._compare_input_fields(ot, nt)
            elif ot.kind == "enum":
                self._compare_enum(ot, nt, enum_positions.get(name, set()))
            elif ot.kind == "union":
                self.counts["union_members_compared"] += len(
                    set(ot.union_members) & set(nt.union_members))
                for m in sorted(set(ot.union_members) - set(nt.union_members)):
                    self.add("union-member-removed", "fail", f"{name}.{m}",
                             f"union member '{m}' removed from '{name}'")
                for m in sorted(set(nt.union_members) - set(ot.union_members)):
                    self.add("union-member-added", pol.union_addition_severity,
                             f"{name}.{m}",
                             f"union member '{m}' added to '{name}' (exhaustive "
                             "clients may not handle it)")
            elif ot.kind == "scalar":
                def spec_url(t):
                    for d in t.directives:
                        if d.name == "specifiedBy" and "url" in d.args:
                            return render_value(d.args["url"])
                    return None
                if spec_url(ot) != spec_url(nt):
                    self.add("scalar-specified-by-changed", "warn", name,
                             f"@specifiedBy URL changed {spec_url(ot)} -> "
                             f"{spec_url(nt)}")
        self._compare_directives()
        return self.findings

    def _compare_roots(self):
        for op in ("query", "mutation", "subscription"):
            o, n = self.old.roots.get(op), self.new.roots.get(op)
            path = f"schema.{op}"
            if o and not n:
                self.add("schema-root-removed", "fail", path,
                         f"schema root {op} ('{o}') removed")
            elif o and n and o != n:
                self.add("schema-root-changed", "fail", path,
                         f"schema root {op} changed '{o}' -> '{n}'")
            elif n and not o:
                self.add("schema-root-added", "info", path,
                         f"schema root {op} ('{n}') added (safe)")

    def _enum_positions(self):
        positions = {}
        for schema in (self.old, self.new):
            for t in schema.types.values():
                if t.kind in ("object", "interface"):
                    for f in t.fields.values():
                        positions.setdefault(named_type(f.type), set()).add("output")
                        for a in f.args.values():
                            positions.setdefault(named_type(a.type), set()).add("input")
                elif t.kind == "input":
                    for f in t.fields.values():
                        positions.setdefault(named_type(f.type), set()).add("input")
            for d in schema.directives.values():
                for a in d.args.values():
                    positions.setdefault(named_type(a.type), set()).add("input")
        return positions

    def _compare_output_fields(self, ot, nt):
        for fname in sorted(set(ot.fields) | set(nt.fields)):
            path = f"{ot.name}.{fname}"
            if fname not in nt.fields:
                self.add("field-removed",
                         self.removal_severity(deprecated(ot.fields[fname].directives)),
                         path, f"field '{path}' removed")
                continue
            if fname not in ot.fields:
                if ot.kind == "interface":
                    self.add("interface-field-added",
                             self.pol.interface_field_addition_severity, path,
                             f"field '{path}' added to interface; every "
                             "implementer (including external/federated ones) "
                             "must now provide it")
                else:
                    self.add("field-added", "info", path,
                             f"field '{path}' added (safe)")
                continue
            self.counts["fields_compared"] += 1
            of, nf = ot.fields[fname], nt.fields[fname]
            if of.type != nf.type:
                if output_compatible(of.type, nf.type):
                    self.add("field-type-tightened", "info", path,
                             f"output type tightened {render_type(of.type)} -> "
                             f"{render_type(nf.type)} (safe: stronger guarantee)")
                else:
                    self.add("field-type-changed", "fail", path,
                             f"output type changed {render_type(of.type)} -> "
                             f"{render_type(nf.type)} (loosening Non-Null, "
                             "renaming, or reshaping lists breaks clients)")
            self.compare_args(of.args, nf.args, path)
            self.compare_deprecation(of.directives, nf.directives, path,
                                     "field-deprecated", "field-undeprecated")
            self.compare_applied(of.directives, nf.directives, path)

    def _compare_input_fields(self, ot, nt):
        for fname in sorted(set(ot.fields) | set(nt.fields)):
            path = f"{ot.name}.{fname}"
            if fname not in nt.fields:
                self.add("input-field-removed",
                         self.removal_severity(deprecated(ot.fields[fname].directives)),
                         path, f"input field '{path}' removed; clients may still "
                         "send it")
            elif fname not in ot.fields:
                if is_required(nt.fields[fname]):
                    self.add("input-field-added-required", "fail", path,
                             f"required input field '{path}: "
                             f"{render_type(nt.fields[fname].type)}' added; "
                             "existing payloads do not send it")
                else:
                    self.add("input-field-added-optional", "info", path,
                             f"optional input field '{path}' added (safe)")
            else:
                self.counts["input_fields_compared"] += 1
                self.compare_input_value(ot.fields[fname], nt.fields[fname],
                                         path, "input-field")

    def _compare_enum(self, ot, nt, positions):
        self.counts["enum_values_compared"] += len(
            set(ot.enum_values) & set(nt.enum_values))
        for v in sorted(set(ot.enum_values) - set(nt.enum_values)):
            self.add("enum-value-removed",
                     self.removal_severity(deprecated(ot.enum_values[v].directives)),
                     f"{ot.name}.{v}", f"enum value '{ot.name}.{v}' removed")
        for v in sorted(set(nt.enum_values) - set(ot.enum_values)):
            if positions == {"input"}:
                self.add("enum-value-added", "info", f"{ot.name}.{v}",
                         f"enum value '{ot.name}.{v}' added to an input-only "
                         "enum (safe: senders may use it, nobody must handle it)")
            else:
                self.add("enum-value-added", self.pol.enum_addition_severity,
                         f"{ot.name}.{v}",
                         f"enum value '{ot.name}.{v}' added (exhaustive clients "
                         "may not handle it)")
        for v in sorted(set(ot.enum_values) & set(nt.enum_values)):
            self.compare_deprecation(ot.enum_values[v].directives,
                                     nt.enum_values[v].directives,
                                     f"{ot.name}.{v}", "enum-value-deprecated",
                                     "enum-value-undeprecated")
            self.compare_applied(ot.enum_values[v].directives,
                                 nt.enum_values[v].directives, f"{ot.name}.{v}")

    def _compare_directives(self):
        old, new = self.old, self.new
        for name in sorted(set(old.directives) | set(new.directives)):
            path = f"@{name}"
            if name not in new.directives:
                self.add("directive-removed", "fail", path,
                         f"directive @{name} definition removed")
                continue
            if name not in old.directives:
                self.add("directive-added", "info", path,
                         f"directive @{name} definition added (safe)")
                continue
            self.counts["directives_compared"] += 1
            od, nd = old.directives[name], new.directives[name]
            for loc in sorted(set(od.locations) - set(nd.locations)):
                self.add("directive-location-removed", "fail", f"{path}.{loc}",
                         f"directive @{name} location {loc} removed")
            for loc in sorted(set(nd.locations) - set(od.locations)):
                self.add("directive-location-added", "info", f"{path}.{loc}",
                         f"directive @{name} location {loc} added (safe)")
            if od.repeatable and not nd.repeatable:
                self.add("directive-repeatable-removed", "fail", path,
                         f"directive @{name} is no longer repeatable")
            elif nd.repeatable and not od.repeatable:
                self.add("directive-repeatable-added", "info", path,
                         f"directive @{name} is now repeatable (safe)")
            self.compare_args(od.args, nd.args, path)


def _norm_person(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def apply_waivers(findings, policy):
    """Mutates findings (waived flag) and appends waiver-integrity warnings."""
    extra = []
    for w in policy.waivers:
        code, path = w["code"], w["path"]
        # Integrity findings name their target as '<path>#<code>' so two
        # rejected waivers at the same path stay individually identifiable.
        wpath = f"{path}#{code}"
        if _norm_person(w["requester"]) == _norm_person(w["approver"]):
            w["status"] = "rejected-self-approved"
            extra.append(Finding("waiver-self-approved", "warn", wpath,
                                 f"waiver for {code} at {path} is self-approved "
                                 "(requester == approver); not applied"))
            continue
        if w["expires_date"] <= policy.as_of:
            w["status"] = "rejected-expired"
            extra.append(Finding("waiver-expired", "warn", wpath,
                                 f"waiver for {code} at {path} expired "
                                 f"{w['expires']} (as of {policy.as_of}); the "
                                 "finding stands"))
            continue
        if (w["expires_date"] - policy.as_of).days > policy.max_waiver_days:
            w["status"] = "rejected-too-long"
            extra.append(Finding("waiver-too-long", "warn", wpath,
                                 f"waiver for {code} at {path} runs past the "
                                 f"{policy.max_waiver_days}-day cap; not applied"))
            continue
        if code in NON_WAIVABLE:
            w["status"] = "rejected-non-waivable"
            extra.append(Finding("waiver-non-waivable", "warn", wpath,
                                 f"{code} can never be waived; waiver not applied"))
            continue
        matched = [f for f in findings
                   if f.code == code and f.path == path and f.severity in ("fail", "warn")]
        if not matched:
            w["status"] = "rejected-unused"
            extra.append(Finding("waiver-unused", "warn", wpath,
                                 f"waiver for {code} at {path} matches no "
                                 "fail/warn finding; remove it"))
            continue
        for f in matched:
            f.waived = True
        w["status"] = "applied"
    findings.extend(extra)
    return findings


# --------------------------------------------------------------------------
# Fingerprint (order-insensitive canonical form; descriptions excluded)
# --------------------------------------------------------------------------
def _canon_directives(schema, dirs):
    items = [{"name": d.name, "args": _canon_applied_args(schema, d)}
             for d in dirs]
    return sorted(items, key=lambda x: json.dumps(x, sort_keys=True))


def _canon_arg(schema, a):
    # Defaults fingerprint in coerced form (see normalized_value), so
    # [Int] = 1 and [Int] = [1], Float = 1 and Float = 1.0, and
    # -0.0 and 0.0 fingerprint identically.
    return {"type": render_type(a.type),
            "default": normalized_value(schema, a.default, a.type),
            "directives": _canon_directives(schema, a.directives)}


def canonical_schema(schema):
    types = {}
    for name, t in schema.types.items():
        entry = {"kind": t.kind, "directives": _canon_directives(schema, t.directives)}
        if t.kind in ("object", "interface"):
            entry["interfaces"] = sorted(t.interfaces)
            entry["fields"] = {
                fn: {"type": render_type(f.type),
                     "args": {an: _canon_arg(schema, a) for an, a in sorted(f.args.items())},
                     "directives": _canon_directives(schema, f.directives)}
                for fn, f in sorted(t.fields.items())}
        elif t.kind == "input":
            entry["fields"] = {fn: _canon_arg(schema, f)
                               for fn, f in sorted(t.fields.items())}
        elif t.kind == "enum":
            entry["values"] = {vn: _canon_directives(schema, v.directives)
                               for vn, v in sorted(t.enum_values.items())}
        elif t.kind == "union":
            entry["members"] = sorted(t.union_members)
        types[name] = entry
    return {
        "types": types,
        "directives": {name: {"args": {an: _canon_arg(schema, a)
                                       for an, a in sorted(d.args.items())},
                              "locations": sorted(d.locations),
                              "repeatable": d.repeatable}
                       for name, d in sorted(schema.directives.items())},
        "roots": dict(sorted(schema.roots.items())),
        "schema_directives": _canon_directives(schema, schema.schema_directives),
    }


def fingerprint_schema(schema, policy_raw=None):
    payload = {"schema": canonical_schema(schema)}
    if policy_raw is not None:
        payload["policy"] = policy_raw
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------
def schema_stats(schema):
    kinds = {}
    for t in schema.types.values():
        kinds[t.kind] = kinds.get(t.kind, 0) + 1
    return {
        "types": len(schema.types),
        "types_by_kind": dict(sorted(kinds.items())),
        "output_fields": sum(len(t.fields) for t in schema.types.values()
                             if t.kind in ("object", "interface")),
        "input_fields": sum(len(t.fields) for t in schema.types.values()
                            if t.kind == "input"),
        "enum_values": sum(len(t.enum_values) for t in schema.types.values()),
        "directive_definitions": len(schema.directives),
    }


def evaluate(old_text, new_text, policy_raw=None, as_of_override=None):
    """Full gate. Returns report dict. Raises InputError."""
    old = parse_schema(old_text, "old")
    new = parse_schema(new_text, "new")
    policy = load_policy(policy_raw, as_of_override)
    cmp_ = Compare(old, new, policy)
    findings = apply_waivers(cmp_.run(), policy)
    findings.sort(key=lambda f: (-SEVERITY_RANK[f.severity], f.path, f.code))
    unwaived_fail = sum(1 for f in findings if f.severity == "fail" and not f.waived)
    unwaived_warn = sum(1 for f in findings if f.severity == "warn" and not f.waived)
    waived = sum(1 for f in findings if f.waived)
    if unwaived_fail:
        verdict, exit_code = "FAIL", 3
    elif unwaived_warn or waived:
        verdict, exit_code = "PASS_WITH_WARNINGS", 2
    else:
        verdict, exit_code = "PASS", 0
    return {
        "verdict": verdict,
        "exit_code": exit_code,
        "as_of": policy.as_of.isoformat(),
        "summary": {
            "old": schema_stats(old),
            "new": schema_stats(new),
            **cmp_.counts,
            "findings": len(findings),
            "fail": sum(1 for f in findings if f.severity == "fail"),
            "warn": sum(1 for f in findings if f.severity == "warn"),
            "info": sum(1 for f in findings if f.severity == "info"),
            "waived": waived,
            "unwaived_fail": unwaived_fail,
            "unwaived_warn": unwaived_warn,
        },
        "findings": [{
            "code": f.code, "severity": f.severity, "path": f.path,
            "message": f.message, "waived": f.waived,
            "remediation": REMEDIATION.get(f.code, "") if f.severity in ("fail", "warn") else "",
        } for f in findings],
        "waivers": [{
            "code": w["code"], "path": w["path"], "requester": w["requester"],
            "approver": w["approver"], "reason": w["reason"],
            "expires": w["expires"], "status": w["status"],
        } for w in policy.waivers],
        "fingerprints": {
            "old": fingerprint_schema(old),
            "new": fingerprint_schema(new),
            "policy": hashlib.sha256(json.dumps(policy_raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest() if policy_raw is not None else None,
        },
    }


def mask_report(report, salt):
    if not salt:
        raise InputError("--masked requires a salt (--salt or GRAPHQL_GUARD_SALT); "
                         "unsalted masking is refused")

    def pseudo(text):
        return "id-" + hashlib.sha256(
            (salt + "\0" + text).encode("utf-8")).hexdigest()[:10]

    # Position-aware masking: a segment stays readable only in a truly
    # structural position, decided by the finding/waiver code and the
    # segment's place in the path -- never by its value alone. A user type
    # literally named `policy`/`schema`, a field named `query`, an argument
    # named like a policy key, or a custom directive named like a built-in
    # location is still pseudonymized. Readable positions: `schema.<op>`
    # for schema-root findings, `policy.<key>` for policy-weakening,
    # the location in `@<directive>.<LOCATION>` for directive-location
    # findings, built-in directive names after `@`, and the target code
    # after `#` in a waiver-integrity path.
    def mask_path(path, code=None):
        if "#" in path:
            base, _, tail = path.rpartition("#")
            if tail in KNOWN_CODES:
                return mask_path(base, tail) + "#" + tail
            return mask_path(base, code) + "#" + pseudo(tail)
        if code == "policy-weakening":
            head, dot, key = path.partition(".")
            if head == "policy" and dot and key in POLICY_KEYS:
                return path
        if code in ("schema-root-removed", "schema-root-changed",
                    "schema-root-added"):
            if path in ("schema.query", "schema.mutation",
                        "schema.subscription"):
                return path
        parts = re.split(r"([.():@])", path)
        out = []
        prev = ""
        for i, part in enumerate(parts):
            if part in (".", "(", ")", ":", "@", ""):
                out.append(part)
            elif prev == "@" and part in BUILTIN_DIRECTIVES:
                out.append(part)  # built-in directive name, not user-chosen
            elif (code in ("directive-location-removed",
                           "directive-location-added")
                  and path.startswith("@") and prev == "."
                  and part in LOCATIONS):
                out.append(part)  # directive location position
            else:
                out.append(pseudo(part))
            if part:
                prev = part
        return "".join(out)

    masked = json.loads(json.dumps(report))
    # Salt fingerprints too: an unsalted schema/policy fingerprint would
    # let anyone confirm a candidate schema against the masked report.
    # Same salted value for equal fingerprints, so old==new stays visible.
    for key, value in masked.get("fingerprints", {}).items():
        if value:
            masked["fingerprints"][key] = hashlib.sha256(
                (salt + "\0fingerprint\0" + value).encode("utf-8")
            ).hexdigest()
    for f in masked["findings"]:
        f["path"] = mask_path(f["path"], f["code"])
        f["message"] = f["code"]
        f["remediation"] = ""
    for w in masked["waivers"]:
        w["path"] = mask_path(w["path"], w["code"])
        w["requester"] = pseudo(w["requester"])
        w["approver"] = pseudo(w["approver"])
        w["reason"] = pseudo(w["reason"])
    return masked


def render_text(report):
    s = report["summary"]
    lines = [
        f"VERDICT: {report['verdict']} (exit {report['exit_code']}, as of {report['as_of']})",
        f"old: {s['old']['types']} types, {s['old']['output_fields']} output fields, "
        f"{s['old']['input_fields']} input fields, {s['old']['enum_values']} enum values",
        f"new: {s['new']['types']} types, {s['new']['output_fields']} output fields, "
        f"{s['new']['input_fields']} input fields, {s['new']['enum_values']} enum values",
        f"compared: {s['fields_compared']} fields, {s['args_compared']} args, "
        f"{s['input_fields_compared']} input fields, {s['enum_values_compared']} "
        f"enum values, {s['union_members_compared']} union members, "
        f"{s['directives_compared']} directive definitions",
        f"findings: {s['findings']} ({s['fail']} fail, {s['warn']} warn, "
        f"{s['info']} info; {s['waived']} waived)",
        f"fingerprint old: {report['fingerprints']['old']}",
        f"fingerprint new: {report['fingerprints']['new']}",
    ]
    if report["findings"]:
        lines.append("")
        for f in report["findings"]:
            tag = f["severity"].upper() + (" (waived)" if f["waived"] else "")
            lines.append(f"[{tag}] {f['code']} {f['path']}: {f['message']}")
            if f["remediation"]:
                lines.append(f"    fix: {f['remediation']}")
    if report["waivers"]:
        lines.append("")
        for w in report["waivers"]:
            lines.append(f"waiver {w['status']}: {w['code']} at {w['path']} "
                         f"(requester {w['requester']}, approver {w['approver']}, "
                         f"expires {w['expires']})")
    return "\n".join(lines) + "\n"


POLICY_TEMPLATE = {
    "as_of": "2026-01-01",
    "enum_addition_severity": "warn",
    "union_addition_severity": "warn",
    "interface_field_addition_severity": "warn",
    "max_waiver_days": 180,
    "require_deprecation_before_removal": False,
    "waivers": [],
}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise InputError(f"usage error: {message}")


def _read_file(path, what):
    try:
        with open(path, "rb") as fh:
            data = fh.read(MAX_BYTES + 1)
    except OSError as e:
        raise InputError(f"cannot read {what} file '{path}': {e.strerror or e}")
    if len(data) > MAX_BYTES:
        raise InputError(f"{what} file '{path}' is larger than 5 MB")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError(f"{what} file '{path}' is not valid UTF-8")


def main(argv=None):
    parser = _Parser(prog="graphql_guard.py",
                     description="Offline GraphQL SDL breaking-change gate")
    sub = parser.add_subparsers(dest="cmd")
    for name in ("check", "report"):
        sp = sub.add_parser(name)
        sp.add_argument("old")
        sp.add_argument("new")
        sp.add_argument("--policy")
        sp.add_argument("--format", choices=("text", "json"), default="text")
        sp.add_argument("--json", action="store_true", help="alias for --format json")
        sp.add_argument("--masked", action="store_true")
        sp.add_argument("--salt")
        sp.add_argument("--as-of")
    sp = sub.add_parser("validate")
    sp.add_argument("schema")
    sp = sub.add_parser("fingerprint")
    sp.add_argument("schema")
    sp.add_argument("--policy")
    sub.add_parser("template")
    try:
        args = parser.parse_args(argv)
        if not args.cmd:
            raise InputError("usage error: a subcommand is required "
                             "(check|report|validate|fingerprint|template)")
        if args.cmd == "template":
            print(json.dumps(POLICY_TEMPLATE, indent=2))
            return 0
        if args.cmd == "validate":
            schema = parse_schema(_read_file(args.schema, "schema"), "input")
            stats = schema_stats(schema)
            print(f"VALID: {stats['types']} types "
                  f"({', '.join(f'{k}={v}' for k, v in stats['types_by_kind'].items())}), "
                  f"roots: {', '.join(f'{k}={v}' for k, v in sorted(schema.roots.items())) or 'none'}")
            return 0
        if args.cmd == "fingerprint":
            schema = parse_schema(_read_file(args.schema, "schema"), "input")
            policy_raw = None
            if args.policy:
                policy_raw = parse_policy_json(_read_file(args.policy, "policy"))
                load_policy(policy_raw)  # validate policy too
            print(fingerprint_schema(schema, policy_raw))
            return 0
        # check / report
        policy_raw = None
        if args.policy:
            policy_raw = parse_policy_json(_read_file(args.policy, "policy"))
        report = evaluate(_read_file(args.old, "old schema"),
                          _read_file(args.new, "new schema"),
                          policy_raw, as_of_override=args.as_of)
        if args.masked:
            report = mask_report(report, args.salt or os.environ.get("GRAPHQL_GUARD_SALT"))
        if args.json or args.format == "json":
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            sys.stdout.write(render_text(report))
        return report["exit_code"] if args.cmd == "check" else 0
    except InputError as e:
        # __main__ calls main() with argv=None: fall back to sys.argv so
        # masked mode suppresses error details on the real CLI too.
        effective_argv = sys.argv[1:] if argv is None else argv
        masked = "--masked" in effective_argv
        print(f"INPUT ERROR: {'invalid input (details suppressed in masked mode)' if masked else e}",
              file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 1


if __name__ == "__main__":
    sys.exit(main())
