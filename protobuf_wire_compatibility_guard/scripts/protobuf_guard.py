#!/usr/bin/env python3
"""Protobuf wire-compatibility guard: offline OLD vs NEW .proto comparison.

Stdlib only, read-only, no network. Fail-closed: anything the parser does not
understand (editions, groups, extend blocks, unknown constructs) is a clean
input error (exit 2), never a PASS.
Exit codes: 0 pass (incl. PASS_WITH_WARNINGS / PASS_WITH_WAIVERS),
1 fail, 2 usage/input error.
"""
import argparse
import bisect
import datetime
import hashlib
import json
import math
import re
import secrets
import struct
import sys
import unicodedata
from dataclasses import dataclass, field as dc_field

MAX_FILE_BYTES = 5_000_000
MAX_TOKENS = 600_000
MAX_DEPTH = 64
MAX_FIELD_NUMBER = 536_870_911
ENUM_MAX = 2_147_483_647
ENUM_MIN = -2_147_483_648

SCALARS = {
    "double", "float", "int32", "int64", "uint32", "uint64", "sint32",
    "sint64", "fixed32", "fixed64", "sfixed32", "sfixed64", "bool",
    "string", "bytes",
}
# Wire groups. Zigzag is deliberately NOT merged with plain varint: the wire
# type matches but the decoded value differs, so crossing is breaking.
WIRE_GROUPS = {
    "varint": {"int32", "int64", "uint32", "uint64", "bool"},
    "zigzag": {"sint32", "sint64"},
    "fixed32": {"fixed32", "sfixed32", "float"},
    "fixed64": {"fixed64", "sfixed64", "double"},
    "length": {"string", "bytes"},
}
PACKABLE = SCALARS - {"string", "bytes"}
MAP_KEY_TYPES = {
    "int32", "int64", "uint32", "uint64", "sint32", "sint64", "fixed32",
    "fixed64", "sfixed32", "sfixed64", "bool", "string",
}
WELL_KNOWN = {
    "google.protobuf.Any", "google.protobuf.Timestamp",
    "google.protobuf.Duration", "google.protobuf.Struct",
    "google.protobuf.Value", "google.protobuf.ListValue",
    "google.protobuf.NullValue", "google.protobuf.Empty",
    "google.protobuf.FieldMask", "google.protobuf.SourceContext",
    "google.protobuf.Type", "google.protobuf.Enum", "google.protobuf.Api",
    "google.protobuf.DoubleValue", "google.protobuf.FloatValue",
    "google.protobuf.Int64Value", "google.protobuf.UInt64Value",
    "google.protobuf.Int32Value", "google.protobuf.UInt32Value",
    "google.protobuf.BoolValue", "google.protobuf.StringValue",
    "google.protobuf.BytesValue", "google.protobuf.DescriptorProto",
    "google.protobuf.FileDescriptorProto",
}
KEYWORDS = {
    "syntax", "edition", "package", "import", "public", "weak", "option",
    "message", "enum", "service", "rpc", "returns", "stream", "oneof",
    "map", "repeated", "optional", "required", "reserved", "to", "max",
    "extend", "extensions", "group", "true", "false",
}

# Standard (descriptor.proto) file options. Namespace/package options change
# the generated-code identity of every type, so changing one is breaking;
# the rest change codegen behaviour and warn.
FILE_OPTION_NAMESPACE = {
    "java_package", "java_outer_classname", "go_package", "objc_class_prefix",
    "csharp_namespace", "swift_prefix", "php_class_prefix", "php_namespace",
    "php_metadata_namespace", "ruby_package",
}
FILE_OPTION_STRING = FILE_OPTION_NAMESPACE
FILE_OPTION_BOOL = {
    "java_multiple_files", "java_generate_equals_and_hash",
    "java_string_check_utf8", "cc_generic_services", "java_generic_services",
    "py_generic_services", "php_generic_services", "deprecated",
    "cc_enable_arenas",
}
FILE_OPTION_ENUM = {"optimize_for": {"SPEED", "CODE_SIZE", "LITE_RUNTIME"}}
STANDARD_FILE_OPTIONS = FILE_OPTION_STRING | FILE_OPTION_BOOL | set(FILE_OPTION_ENUM)

# Standard (descriptor.proto) options per context. A bare (non-parenthesized)
# option name that is not standard *for that context* is a validation
# finding, fail-closed: protoc would reject it as unknown/misplaced, and
# silently ignoring it would hide typos like [packde = true]. Parenthesized
# custom options are parsed for syntax only and never flagged here.
FIELD_OPTION_ENUM = {
    "ctype": {"STRING", "CORD", "STRING_PIECE"},
    "jstype": {"JS_NORMAL", "JS_STRING", "JS_NUMBER"},
    "retention": {"RETENTION_UNKNOWN", "RETENTION_RUNTIME",
                  "RETENTION_SOURCE"},
}
FIELD_OPTION_BOOL = {"packed", "deprecated", "lazy", "unverified_lazy",
                     "weak", "debug_redact"}
FIELD_OPTIONS_ALLOWED = (set(FIELD_OPTION_ENUM) | FIELD_OPTION_BOOL
                         | {"json_name", "default"})
MESSAGE_OPTION_BOOL = {"deprecated", "map_entry", "message_set_wire_format",
                       "no_standard_descriptor_accessor",
                       "deprecated_legacy_json_field_conflicts"}
ENUM_OPTION_BOOL = {"allow_alias", "deprecated",
                    "deprecated_legacy_json_field_conflicts"}
ENUM_VALUE_OPTION_BOOL = {"deprecated", "debug_redact"}
SERVICE_OPTION_BOOL = {"deprecated"}
METHOD_OPTION_ENUM = {
    "idempotency_level": {"IDEMPOTENCY_UNKNOWN", "NO_SIDE_EFFECTS",
                          "IDEMPOTENT"},
}
METHOD_OPTION_BOOL = {"deprecated"}
EXTENSIONS_OPTION_ENUM = {"verification": {"DECLARATION", "UNVERIFIED"}}
EXTENSIONS_OPTIONS_ALLOWED = {"declaration", "verification"}
# Every standard option name in any context: public vocabulary, so masked
# mode does not need to pseudonymize these words themselves.
STANDARD_OPTION_NAMES = (
    STANDARD_FILE_OPTIONS | FIELD_OPTIONS_ALLOWED | MESSAGE_OPTION_BOOL
    | ENUM_OPTION_BOOL | ENUM_VALUE_OPTION_BOOL | SERVICE_OPTION_BOOL
    | set(METHOD_OPTION_ENUM) | METHOD_OPTION_BOOL
    | EXTENSIONS_OPTIONS_ALLOWED)
JSTYPE_TYPES = {"int64", "uint64", "sint64", "fixed64", "sfixed64"}
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

HARD_FLOORS = {
    "FIELD_NUMBER_REUSED", "FIELD_NUMBER_CHANGED",
    "TYPE_CHANGED_WIRE_INCOMPATIBLE", "ENUM_VALUE_NUMBER_CHANGED",
    "RESERVED_NUMBER_REUSED", "RESERVED_RANGE_REMOVED",
    "DUPLICATE_FIELD_NUMBER", "INVALID_FIELD_NUMBER",
    "DUPLICATE_ENUM_VALUE_NUMBER", "POLICY_WEAKENING",
    "WAIVER_INVALID", "MESSAGE_TYPE_CHANGED", "ENUM_TYPE_CHANGED",
}

CHECK_INFO = {}


def _info(cid, sev, cat, desc, fix):
    CHECK_INFO[cid] = {"severity": sev, "category": cat,
                       "description": desc, "remediation": fix}


# id, default severity, category, description, remediation
for _row in [
    ("SYNTAX_CHANGED", "breaking", "SOURCE", "syntax changed between proto2 and proto3", "Keep the syntax version, or migrate deliberately with a full presence/default audit."),
    ("SYNTAX_MISSING", "warning", "SOURCE", "no syntax declaration; proto2 assumed", "Add an explicit syntax declaration."),
    ("PACKAGE_CHANGED", "breaking", "SOURCE", "package renamed, added, or removed (breaks generated code and google.protobuf.Any type URLs)", "Restore the original package name."),
    ("MESSAGE_REMOVED", "breaking", "SOURCE", "message removed", "Restore the message, or keep it deprecated until all clients migrate."),
    ("ENUM_REMOVED", "breaking", "SOURCE", "enum removed", "Restore the enum, or keep it deprecated until all clients migrate."),
    ("SERVICE_REMOVED", "breaking", "SOURCE", "service removed", "Restore the service, or version the API."),
    ("MESSAGE_ADDED", "info", "SOURCE", "message added", "No action required."),
    ("ENUM_ADDED", "info", "SOURCE", "enum added", "No action required."),
    ("SERVICE_ADDED", "info", "SOURCE", "service added", "No action required."),
    ("TYPE_KIND_CHANGED", "breaking", "WIRE", "type changed kind (message <-> enum)", "Restore the original kind; introduce a new type instead."),
    ("TYPE_RENAME_CANDIDATE", "warning", "SOURCE", "a removed type and an added type have the same shape; likely a rename", "If this is a rename, generated code and Any URLs break; keep the old name or alias deliberately."),
    ("FIELD_REMOVED_UNRESERVED", "breaking", "WIRE", "field removed without reserving both its number and name", "Reserve the removed field's number and name in the new schema."),
    ("FIELD_REMOVED_RESERVED", "info", "WIRE", "field removed with number and name reserved", "No action required."),
    ("FIELD_ADDED", "info", "WIRE", "field added", "No action required."),
    ("REQUIRED_FIELD_ADDED", "breaking", "WIRE", "new required field; old writers will not set it", "Make the new field optional, or version the message."),
    ("FIELD_RENAMED", "breaking", "JSON", "field renamed (JSON name and generated accessors change)", "Restore the field name, or pin the original json_name and accept the source break."),
    ("FIELD_NUMBER_CHANGED", "breaking", "WIRE", "field kept its name but changed number", "Restore the original field number."),
    ("FIELD_NUMBER_REUSED", "breaking", "WIRE", "field number reused by a different field/type", "Never reuse a field number; pick a fresh number and reserve the old one."),
    ("RESERVED_NUMBER_REUSED", "breaking", "WIRE", "new field uses a number reserved in the old schema", "Pick a number that was never reserved."),
    ("RESERVED_NAME_REUSED", "breaking", "JSON", "new field uses a name reserved in the old schema", "Pick a name that was never reserved."),
    ("RESERVED_RANGE_REMOVED", "breaking", "WIRE", "a reserved range from the old schema is no longer reserved, enabling reuse", "Restore the reserved range."),
    ("RESERVED_NAME_REMOVED", "breaking", "JSON", "a reserved name from the old schema is no longer reserved", "Restore the reserved name."),
    ("TYPE_CHANGED_WIRE_INCOMPATIBLE", "breaking", "WIRE", "field type changed across wire groups (or plain varint <-> zigzag)", "Restore a wire-compatible type; add a new field for the new type."),
    ("TYPE_CHANGED_WIRE_COMPATIBLE", "warning", "WIRE", "field type changed within a wire group; values may narrow or reinterpret", "Confirm range/sign/reinterpretation semantics for all existing data."),
    ("MESSAGE_TYPE_CHANGED", "breaking", "WIRE", "message-typed field changed to a different message type", "Restore the original message type; add a new field instead."),
    ("ENUM_TYPE_CHANGED", "breaking", "WIRE", "enum-typed field changed to a different enum type", "Restore the original enum type; add a new field instead."),
    ("CARDINALITY_CHANGED", "breaking", "WIRE", "repeated <-> singular cardinality change", "Restore the original cardinality; add a new field for the other shape."),
    ("MAP_TYPE_CHANGED", "breaking", "WIRE", "map key/value type changed incompatibly", "Restore the original map key/value types."),
    ("MAP_ENTRY_CARDINALITY", "warning", "WIRE", "map <-> repeated entry message; wire compatible but source/JSON shape changes", "Confirm JSON and generated-code consumers accept the new shape."),
    ("PACKED_CHANGED", "warning", "WIRE", "packed encoding toggled on a repeated numeric field", "Confirm all parsers accept both encodings (standard parsers do)."),
    ("LABEL_REQUIRED_ADDED", "breaking", "WIRE", "field became required; old writers may omit it", "Keep the field optional."),
    ("LABEL_REQUIRED_REMOVED", "info", "WIRE", "required field became optional", "No action required."),
    ("PRESENCE_CHANGED", "warning", "WIRE", "explicit presence (proto3 optional) added or removed", "Confirm consumers do not rely on has-field presence semantics."),
    ("JSON_NAME_CHANGED", "breaking", "JSON", "effective json_name changed", "Pin json_name to the original value."),
    ("FIELD_ONEOF_CHANGED", "breaking", "WIRE", "field moved into, out of, or between oneofs", "Restore the original oneof membership."),
    ("ONEOF_REMOVED", "breaking", "SOURCE", "oneof removed while its fields remain", "Restore the oneof, or accept the generated-code break."),
    ("ONEOF_ADDED", "info", "SOURCE", "oneof added", "No action required."),
    ("DEFAULT_CHANGED", "warning", "SOURCE", "proto2 default value changed", "Confirm readers that rely on the old default."),
    ("DEPRECATED_CHANGED", "info", "SOURCE", "deprecated marking changed", "No action required."),
    ("ENUM_VALUE_REMOVED", "breaking", "JSON", "enum value removed without reserving number and name", "Reserve the removed value's number and name."),
    ("ENUM_VALUE_REMOVED_RESERVED", "info", "JSON", "enum value removed with number and name reserved", "No action required."),
    ("ENUM_VALUE_ADDED", "info", "JSON", "enum value added", "Confirm old readers tolerate unknown enum values."),
    ("ENUM_VALUE_RENAMED", "breaking", "JSON", "enum value renamed (JSON/text format uses the name)", "Restore the original value name."),
    ("ENUM_VALUE_NUMBER_CHANGED", "breaking", "WIRE", "enum value kept its name but changed number", "Restore the original enum value number."),
    ("ENUM_RESERVED_REMOVED", "breaking", "WIRE", "enum reserved range/name removed, enabling reuse", "Restore the enum reservation."),
    ("ENUM_RESERVED_REUSED", "breaking", "WIRE", "new enum value uses a number/name reserved in the old schema", "Pick a value number/name that was never reserved."),
    ("ALLOW_ALIAS_REMOVED", "warning", "SOURCE", "allow_alias removed from enum", "Restore allow_alias if aliases exist or are planned."),
    ("ENUM_ALIAS_ORDER_CHANGED", "warning", "SOURCE", "the first-declared (canonical) name for an enum number changed because aliases were reordered or a new alias was declared first; JSON/text rendering may use the other name", "Restore the original alias declaration order, or confirm consumers accept the new canonical name."),
    ("OPTION_CHANGED", "breaking", "SOURCE", "standard option changed; message_set_wire_format and map_entry changes are breaking, other standard options (field ctype/lazy/unverified_lazy/weak/debug_redact/retention, message/enum codegen options, enum-value debug_redact, rpc idempotency_level, extensions verification) warn", "Restore the original option value, or confirm generated-code/runtime consumers accept the change."),
    ("JSTYPE_CHANGED", "warning", "JSON", "field jstype changed; JavaScript JSON representation of 64-bit integers changes (number vs string)", "Restore the original jstype, or coordinate the JS/JSON change with consumers."),
    ("RPC_REMOVED", "breaking", "SOURCE", "rpc removed", "Restore the rpc, or version the service."),
    ("RPC_ADDED", "info", "SOURCE", "rpc added", "No action required."),
    ("RPC_RENAME_CANDIDATE", "warning", "SOURCE", "removed and added rpc have the same signature; likely a rename", "If renamed, clients break; keep the old rpc name."),
    ("RPC_TYPE_CHANGED", "breaking", "WIRE", "rpc request/response type changed", "Restore the original request/response types."),
    ("RPC_STREAMING_CHANGED", "breaking", "WIRE", "rpc streaming flag changed", "Restore the original streaming mode."),
    ("IMPORT_REMOVED", "warning", "SOURCE", "import removed", "Confirm no referenced type came from the removed import."),
    ("IMPORT_MODIFIER_CHANGED", "warning", "SOURCE", "import public/weak modifier changed (transitive visibility of imported types changes)", "Restore the original import modifier, or confirm consumers do not rely on transitive imports."),
    ("FILE_OPTION_CHANGED", "breaking", "SOURCE", "standard file option changed (generated-code namespace/package or codegen behaviour); namespace options are breaking, tuning options warn", "Restore the original file option value, or coordinate the generated-code change with all consumers."),
    ("IMPORTS_NOT_RESOLVED", "info", "SOURCE", "imports are recorded but not resolved; types from imports are checked by name only", "Run protoc/buf in CI for full import resolution."),
    ("EXTENSIONS_RANGE_REMOVED", "warning", "WIRE", "proto2 extensions range removed or shrunk", "Restore the extensions range if extensions may exist."),
    ("EXTENSIONS_NOT_ALLOWED", "breaking", "VALIDATION", "extensions declaration in proto3 (extensions ranges are proto2 only)", "Remove the extensions declaration, or use proto2 / Any / a regular field."),
    ("DUPLICATE_IMPORT", "breaking", "VALIDATION", "same import path declared more than once", "Remove the duplicate import."),
    # self-consistency
    ("DUPLICATE_TYPE", "breaking", "VALIDATION", "duplicate type definition", "Remove the duplicate definition."),
    ("DUPLICATE_FIELD_NUMBER", "breaking", "VALIDATION", "two fields share a number in one message", "Give each field a unique number."),
    ("DUPLICATE_FIELD_NAME", "breaking", "VALIDATION", "two fields share a name in one message", "Rename one field."),
    ("DUPLICATE_JSON_NAME", "breaking", "JSON", "two fields share an effective json_name", "Pin distinct json_name values."),
    ("INVALID_FIELD_NUMBER", "breaking", "VALIDATION", "field number <= 0, > 536870911, or in the protobuf-reserved 19000-19999 range", "Use a valid field number outside 19000-19999."),
    ("RESERVED_OVERLAP", "breaking", "VALIDATION", "reserved range/name overlaps a live field or another reservation", "Fix the reservation so it does not overlap live fields."),
    ("INVALID_RESERVED_RANGE", "breaking", "VALIDATION", "reserved range is empty or out of bounds", "Fix the reserved range bounds."),
    ("INVALID_MAP_KEY", "breaking", "VALIDATION", "map key type is not an integral, bool, or string type", "Use a valid map key type."),
    ("INVALID_LABEL", "breaking", "VALIDATION", "label invalid here (required in proto3, label/map/repeated inside oneof, repeated/required map)", "Fix the field label for this syntax/position."),
    ("INVALID_OPTION_VALUE", "breaking", "VALIDATION", "option invalid here: unknown or misplaced bare option, invalid option value, option on the wrong field type, default in proto3, packed on non-packable/non-repeated, default type mismatch, or duplicate option", "Fix or remove the option; custom options must be parenthesized."),
    ("INVALID_EXTENSIONS_RANGE", "breaking", "VALIDATION", "extensions range is empty or out of bounds (1..536870911); a range may span the protobuf-reserved 19000-19999 band, whose numbers are simply unusable", "Fix the extensions range bounds."),
    ("EXTENSIONS_OVERLAP", "breaking", "VALIDATION", "extensions range overlaps a live field, a reserved range, or another extensions range", "Move the extensions range so it overlaps nothing."),
    ("INVALID_MAP_ENTRY", "breaking", "VALIDATION", "map_entry = true message does not have the exact map-entry shape (singular key = 1 with a valid map key type, singular value = 2, nothing else)", "Fix the entry shape, or remove option map_entry."),
    ("INVALID_RESERVED_NAME", "breaking", "VALIDATION", "reserved name is not a valid identifier", "Reserve a valid identifier name."),
    ("MAP_ENTRY_NAME_COLLISION", "breaking", "VALIDATION", "generated map-entry type name (CamelCase field name + Entry) collides with an explicit nested type, field, oneof, or another generated map entry in the same message", "Rename the explicit type/field/oneof or the map field so the generated entry name is free."),
    ("ENUM_FIRST_VALUE_NONZERO", "breaking", "VALIDATION", "first enum value is not zero in proto3", "Make the first proto3 enum value zero."),
    ("DUPLICATE_ENUM_VALUE_NUMBER", "breaking", "VALIDATION", "duplicate enum value number without allow_alias", "Renumber, or set option allow_alias = true deliberately."),
    ("DUPLICATE_ENUM_VALUE_NAME", "breaking", "VALIDATION", "duplicate enum value name", "Rename one value."),
    ("ENUM_RESERVED_OVERLAP", "breaking", "VALIDATION", "enum reservation overlaps a live value", "Fix the enum reservation."),
    ("EMPTY_ENUM", "breaking", "VALIDATION", "enum has no values", "Add at least one value (zero in proto3)."),
    ("UNRESOLVED_TYPE", "warning", "VALIDATION", "type reference does not resolve inside this file or the well-known list", "Check the type name/import; imports are not resolved by this tool."),
    ("TYPE_KIND_MISMATCH", "breaking", "VALIDATION", "reference resolves to the wrong kind (e.g. rpc type is an enum, field type is a service)", "Reference a type of the correct kind."),
    ("POLICY_WEAKENING", "breaking", "POLICY", "policy attempts to disable/downgrade a hard-floor check or exceed waiver caps", "Remove the weakening policy entry."),
    ("WAIVER_INVALID", "breaking", "POLICY", "waiver is expired, malformed, self-approved, over the day cap, or targets a hard floor", "Fix the waiver: exact scope, independent approver, future expiry within cap."),
    ("WAIVER_UNUSED", "warning", "POLICY", "waiver matches no finding", "Remove the stale waiver."),
]:
    _info(*_row)


class InputError(Exception):
    pass


# ---------------------------------------------------------------- tokenizer
@dataclass
class Tok:
    kind: str  # ident | string | number | sym
    value: str
    line: int


_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", "'": "'", '"': '"',
            "a": "\a", "b": "\b", "f": "\f", "v": "\v", "?": "?"}


def tokenize(text):
    toks = []
    i, n, line = 0, len(text), 1
    while i < n:
        c = text[i]
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "\n":
            line += 1
            i += 1
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                raise InputError(f"unterminated comment at line {line}")
            line += text.count("\n", i, j)
            i = j + 2
            continue
        if c in "\"'":
            quote, start_line, i, buf = c, line, i + 1, []
            while True:
                if i >= n:
                    raise InputError(f"unterminated string at line {start_line}")
                ch = text[i]
                if ch == "\n":
                    raise InputError(f"unterminated string at line {start_line}")
                if ch == quote:
                    i += 1
                    break
                if ch == "\\":
                    if i + 1 >= n:
                        raise InputError(f"unterminated string at line {start_line}")
                    e = text[i + 1]
                    if e in _ESCAPES:
                        buf.append(_ESCAPES[e]); i += 2
                    elif e == "x" or e == "X":
                        j = i + 2
                        while j < n and j < i + 4 and text[j] in "0123456789abcdefABCDEF":
                            j += 1
                        if j == i + 2:
                            raise InputError(f"bad hex escape at line {line}")
                        buf.append(chr(int(text[i + 2:j], 16))); i = j
                    elif e in ("u", "U"):
                        width = 4 if e == "u" else 8
                        hexpart = text[i + 2:i + 2 + width]
                        if len(hexpart) != width or not all(
                                h in "0123456789abcdefABCDEF" for h in hexpart):
                            raise InputError(f"bad unicode escape at line {line}")
                        cp = int(hexpart, 16)
                        if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
                            raise InputError(f"bad unicode escape at line {line}")
                        buf.append(chr(cp)); i += 2 + width
                    elif e in "01234567":
                        j = i + 1
                        while j < n and j < i + 4 and text[j] in "01234567":
                            j += 1
                        buf.append(chr(int(text[i + 1:j], 8) & 0xFF)); i = j
                    else:
                        raise InputError(f"bad escape at line {line}")
                    continue
                buf.append(ch); i += 1
            toks.append(Tok("string", "".join(buf), start_line))
            continue
        if c.isascii() and (c.isalpha() or c == "_"):
            j = i + 1
            while j < n and text[j].isascii() and (text[j].isalnum() or text[j] == "_"):
                j += 1
            toks.append(Tok("ident", text[i:j], line)); i = j
            continue
        if c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            j = i
            if text.startswith(("0x", "0X"), i):
                j = i + 2
                while j < n and text[j] in "0123456789abcdefABCDEF":
                    j += 1
                if j == i + 2:
                    raise InputError(f"bad number at line {line}")
            else:
                while j < n and (text[j].isalnum() or text[j] in ".+-"):
                    # stop +/- unless exponent
                    if text[j] in "+-" and not (j > i and text[j - 1] in "eE"):
                        break
                    if text[j] == "." and j + 1 < n and not text[j + 1].isdigit():
                        break
                    j += 1
            num = text[i:j]
            if len(num) > 40:
                raise InputError(f"number literal too long at line {line}")
            toks.append(Tok("number", num, line)); i = j
            continue
        if c in "{}()[]<>=;.,:-+":
            toks.append(Tok("sym", c, line)); i += 1
            continue
        raise InputError(f"unexpected character at line {line}")
    if len(toks) > MAX_TOKENS:
        raise InputError("too many tokens")
    return toks


def parse_int_literal(s, line):
    try:
        if s.lower().startswith("0x"):
            return int(s, 16)
        if len(s) > 1 and s[0] == "0" and s.isdigit():
            return int(s, 8)
        if not re.fullmatch(r"[0-9]+", s):
            raise ValueError
        return int(s, 10)
    except ValueError:
        raise InputError(f"invalid integer literal at line {line}")


# ------------------------------------------------------------------- parser
@dataclass
class Field:
    name: str
    number: int
    type_name: str = ""          # as written (dotted) or scalar
    label: str = "singular"      # singular | optional | required | repeated
    explicit_optional: bool = False
    is_map: bool = False
    map_key: str = ""
    map_value: str = ""
    oneof: object = None
    json_name: object = None     # explicit only
    packed: object = None
    deprecated: bool = False
    default: object = None       # (kind, value) kind: number|string|ident|bool
    resolved: str = ""           # fq resolved type or scalar or unresolved guess
    duplicate_options: list = dc_field(default_factory=list)
    options: dict = dc_field(default_factory=dict)  # name -> (kind, value), all options as written
    invalid_options: list = dc_field(default_factory=list)  # (name, code, detail)

    def effective_json_name(self):
        return self.json_name if self.json_name is not None else json_name_of(self.name)


def json_name_of(name):
    out, up = [], False
    for ch in name:
        if ch == "_":
            up = True
        elif up:
            out.append(ch.upper()); up = False
        else:
            out.append(ch)
    return "".join(out)


@dataclass
class Message:
    name: str
    fq: str
    fields: list = dc_field(default_factory=list)
    reserved_ranges: list = dc_field(default_factory=list)  # (lo, hi)
    reserved_names: list = dc_field(default_factory=list)
    oneofs: list = dc_field(default_factory=list)
    extensions_ranges: list = dc_field(default_factory=list)
    deprecated: bool = False
    map_entry: object = None
    duplicate_options: list = dc_field(default_factory=list)
    options: dict = dc_field(default_factory=dict)
    invalid_options: list = dc_field(default_factory=list)
    oneof_options: dict = dc_field(default_factory=dict)  # oneof -> {name: (kind, value)}
    oneof_invalid_options: list = dc_field(default_factory=list)  # (oneof, name, code, detail)
    extensions_options: list = dc_field(default_factory=list)  # per-range option dicts


@dataclass
class Enum:
    name: str
    fq: str
    values: list = dc_field(default_factory=list)  # dicts name/number/deprecated
    reserved_ranges: list = dc_field(default_factory=list)
    reserved_names: list = dc_field(default_factory=list)
    allow_alias: bool = False
    deprecated: bool = False
    duplicate_options: list = dc_field(default_factory=list)
    options: dict = dc_field(default_factory=dict)
    invalid_options: list = dc_field(default_factory=list)


@dataclass
class Service:
    name: str
    fq: str
    rpcs: list = dc_field(default_factory=list)  # dicts
    deprecated: bool = False
    duplicate_options: list = dc_field(default_factory=list)
    options: dict = dc_field(default_factory=dict)
    invalid_options: list = dc_field(default_factory=list)


@dataclass
class Schema:
    syntax: object = None
    package: str = ""
    imports: list = dc_field(default_factory=list)
    import_modifiers: dict = dc_field(default_factory=dict)  # path -> ""|public|weak
    duplicate_imports: list = dc_field(default_factory=list)
    file_options: list = dc_field(default_factory=list)  # (name, kind, value)
    duplicate_file_options: list = dc_field(default_factory=list)
    invalid_options: list = dc_field(default_factory=list)  # file-level (name, code, detail)
    file_option_names: list = dc_field(default_factory=list)  # every option name seen at file level
    messages: dict = dc_field(default_factory=dict)
    enums: dict = dc_field(default_factory=dict)
    services: dict = dc_field(default_factory=dict)
    duplicates: list = dc_field(default_factory=list)  # fq names defined twice
    path: str = ""

    def rel(self, fq):
        if self.package and fq.startswith(self.package + "."):
            return fq[len(self.package) + 1:]
        return fq


class Parser:
    def __init__(self, toks):
        self.toks, self.pos = toks, 0

    def peek(self, off=0):
        p = self.pos + off
        return self.toks[p] if p < len(self.toks) else Tok("eof", "", self.toks[-1].line if self.toks else 1)

    def next(self):
        t = self.peek(); self.pos += 1; return t

    def expect_sym(self, sym):
        t = self.next()
        if t.kind != "sym" or t.value != sym:
            raise InputError(f"expected '{sym}' at line {t.line}")

    def accept_sym(self, sym):
        if self.peek().kind == "sym" and self.peek().value == sym:
            self.pos += 1; return True
        return False

    def expect_ident(self, what="identifier"):
        t = self.next()
        if t.kind != "ident":
            raise InputError(f"expected {what} at line {t.line}")
        return t

    def dotted_ident(self, allow_leading_dot=True):
        parts = []
        leading = False
        if allow_leading_dot and self.accept_sym("."):
            leading = True
        parts.append(self.expect_ident("type name").value)
        while self.peek().kind == "sym" and self.peek().value == "." \
                and self.peek(1).kind == "ident":
            self.pos += 1
            parts.append(self.next().value)
        return ("." if leading else "") + ".".join(parts)


_AGG_CLOSER = {"{": "}", "<": ">", "[": "]"}


def skip_aggregate(p):
    """Skip a { ... } / < ... > / [ ... ] aggregate option value.

    Bracket kinds must match: { a: < b: 1 } is an input error, not a
    silently accepted aggregate."""
    stack = [_AGG_CLOSER[p.next().value]]
    while stack:
        t = p.next()
        if t.kind == "eof":
            raise InputError(f"unterminated aggregate value at line {t.line}")
        if t.kind != "sym":
            continue
        if t.value in _AGG_CLOSER:
            stack.append(_AGG_CLOSER[t.value])
            if len(stack) > MAX_DEPTH:
                raise InputError("aggregate value nested too deeply")
        elif t.value in ("}", ">", "]"):
            if t.value != stack[-1]:
                raise InputError(
                    f"mismatched aggregate brackets at line {t.line}")
            stack.pop()


def parse_option_value(p):
    """Return (kind, value). Aggregate values return ('aggregate', None)."""
    t = p.peek()
    if t.kind == "sym" and t.value in "{<":
        skip_aggregate(p)
        return ("aggregate", None)
    if t.kind == "sym" and t.value == "[":
        # repeated custom-option value: [{a: 1}, {b: 2}] / [1, 2, 3]
        p.next()
        items = []
        if not p.accept_sym("]"):
            while True:
                items.append(parse_option_value(p))
                if p.accept_sym(","):
                    if p.accept_sym("]"):
                        break
                    continue
                p.expect_sym("]")
                break
        return ("list", items)
    if t.kind == "sym" and t.value in ("-", "+"):
        sign = p.next().value
        nt = p.next()
        if nt.kind == "number":
            return ("number", sign + nt.value if sign == "-" else nt.value)
        if nt.kind == "ident" and nt.value == "inf":
            return ("number", "-inf" if sign == "-" else "inf")
        raise InputError(f"bad option value at line {nt.line}")
    t = p.next()
    if t.kind == "string":
        # adjacent string concatenation
        val = t.value
        while p.peek().kind == "string":
            val += p.next().value
        return ("string", val)
    if t.kind == "number":
        return ("number", t.value)
    if t.kind == "ident":
        if t.value in ("true", "false"):
            return ("bool", t.value == "true")
        if t.value in ("inf", "nan"):
            return ("number", t.value)
        # dotted ident value (enum default etc.)
        name = t.value
        while p.peek().value == "." and p.peek(1).kind == "ident":
            p.pos += 1; name += "." + p.next().value
        return ("ident", name)
    raise InputError(f"bad option value at line {t.line}")


def parse_option_name(p):
    """optionName: ident | ( dotted ) [.ident]*  -> returns string."""
    if p.accept_sym("("):
        name = "(" + p.dotted_ident() + ")"
        p.expect_sym(")")
        while p.peek().value == "." and p.peek(1).kind == "ident":
            p.pos += 1; name += "." + p.next().value
        return name
    return p.dotted_ident(allow_leading_dot=False)


def parse_field_options(p):
    """Parse [ name = value, ... ] ; returns {"_all": {...}, "_duplicates": [...]}.

    Every option as written is kept under "_all" (standard, unknown bare,
    and parenthesized custom alike) so validation can flag unknown or
    misplaced bare options and masked mode can collect their names.
    Duplicate non-custom option names are recorded under "_duplicates"
    (a validation finding); repeated parenthesized custom options are
    legal for repeated custom-option fields and are not flagged."""
    all_opts = {}
    seen, duplicates = set(), []
    p.expect_sym("[")
    while True:
        name = parse_option_name(p)
        p.expect_sym("=")
        kind, val = parse_option_value(p)
        if not name.startswith("("):
            if name in seen and name not in duplicates:
                duplicates.append(name)
            seen.add(name)
        all_opts[name] = (kind, val)
        if p.accept_sym(","):
            continue
        p.expect_sym("]")
        return {"_all": all_opts, "_duplicates": duplicates}


def _option_problems(all_opts, allowed, bool_opts=(), enum_opts=None,
                     string_opts=()):
    """Validation problems for bare options in one context, as
    (name, code, detail) triples. Parenthesized custom options are
    never problems. Details never echo the option value."""
    enum_opts = enum_opts or {}
    problems = []
    for name, (kind, val) in all_opts.items():
        if name.startswith("("):
            continue
        if name not in allowed:
            problems.append((name, "unknown",
                             "unknown or misplaced bare option "
                             "(custom options must be parenthesized)"))
        elif name in bool_opts and kind != "bool":
            problems.append((name, "value", "option must be true or false"))
        elif name in enum_opts and not (
                kind == "ident" and val in enum_opts[name]):
            problems.append((name, "value",
                             "option has an invalid value; expected one of "
                             + ", ".join(sorted(enum_opts[name]))))
        elif name in string_opts and kind != "string":
            problems.append((name, "value", "option must be a string"))
    return problems


def parse_option_statement(p):
    """option name = value ;  -> (name, kind, value)"""
    p.next()  # 'option'
    name = parse_option_name(p)
    p.expect_sym("=")
    kind, val = parse_option_value(p)
    p.expect_sym(";")
    return name, kind, val


def _bool_option(name, kind, val):
    """Bool option value, or None when the value kind is wrong (the
    caller records an INVALID_OPTION_VALUE finding via _option_problems;
    a wrong-kind option value is a validation failure, not a parse error)."""
    return val if kind == "bool" else None


def _record_option(seen, duplicates, name):
    """Track duplicate standard (non-custom) option statements."""
    if name.startswith("("):
        return
    if name in seen and name not in duplicates:
        duplicates.append(name)
    seen.add(name)


def parse_reserved(p, enum=False):
    """reserved ranges/names ; -> (ranges, names)"""
    p.next()  # reserved
    ranges, names = [], []
    while True:
        t = p.peek()
        if t.kind == "string":
            names.append(p.next().value)
        elif t.kind == "ident" and t.value not in ("to", "max"):
            # proto2-style bare reserved name (also enum names)
            # Ambiguity: a bare ident followed by , or ; is a name.
            names.append(p.next().value)
        else:
            sign = -1 if p.accept_sym("-") else 1
            nt = p.next()
            if nt.kind != "number":
                raise InputError(f"bad reserved range at line {nt.line}")
            lo = sign * parse_int_literal(nt.value, nt.line)
            hi = lo
            if p.peek().kind == "ident" and p.peek().value == "to":
                p.next()
                if p.peek().kind == "ident" and p.peek().value == "max":
                    p.next()
                    hi = ENUM_MAX if enum else MAX_FIELD_NUMBER
                else:
                    sign2 = -1 if p.accept_sym("-") else 1
                    nt2 = p.next()
                    if nt2.kind != "number":
                        raise InputError(f"bad reserved range end at line {nt2.line}")
                    hi = sign2 * parse_int_literal(nt2.value, nt2.line)
            ranges.append((lo, hi))
        if p.accept_sym(","):
            continue
        p.expect_sym(";")
        return ranges, names


def parse_field(p, oneof=None):
    label, explicit_optional = "singular", False
    t = p.peek()
    if t.kind == "ident" and t.value in ("optional", "required", "repeated"):
        p.next()
        label = t.value
        explicit_optional = t.value == "optional"
    # map field
    if p.peek().kind == "ident" and p.peek().value == "map" \
            and p.peek(1).value == "<":
        p.next(); p.expect_sym("<")
        key = p.expect_ident("map key type").value
        p.expect_sym(",")
        val = p.dotted_ident()
        p.expect_sym(">")
        name = p.expect_ident("field name").value
        p.expect_sym("=")
        nt = p.next()
        if nt.kind != "number":
            raise InputError(f"expected field number at line {nt.line}")
        num = parse_int_literal(nt.value, nt.line)
        opts = parse_field_options(p) if p.peek().value == "[" else {}
        p.expect_sym(";")
        f = Field(name=name, number=num, label=label, is_map=True,
                  map_key=key, map_value=val, oneof=oneof,
                  explicit_optional=explicit_optional)
        apply_options(f, opts)
        return f
    type_name = p.dotted_ident()
    name_tok = p.next()
    if name_tok.kind != "ident":
        raise InputError(f"expected field name at line {name_tok.line}")
    p.expect_sym("=")
    sign = -1 if p.accept_sym("-") else 1
    nt = p.next()
    if nt.kind != "number":
        raise InputError(f"expected field number at line {nt.line}")
    num = sign * parse_int_literal(nt.value, nt.line)
    opts = parse_field_options(p) if p.peek().value == "[" else {}
    p.expect_sym(";")
    f = Field(name=name_tok.value, number=num, type_name=type_name,
              label=label, oneof=oneof, explicit_optional=explicit_optional)
    apply_options(f, opts)
    return f


def apply_options(f, opts):
    f.duplicate_options = list(opts.get("_duplicates", []))
    all_opts = opts.get("_all", {})
    f.options = dict(all_opts)
    f.invalid_options = _option_problems(
        all_opts, FIELD_OPTIONS_ALLOWED, bool_opts=FIELD_OPTION_BOOL,
        enum_opts=FIELD_OPTION_ENUM, string_opts=("json_name",))
    if "json_name" in all_opts and all_opts["json_name"][0] == "string":
        f.json_name = all_opts["json_name"][1]
    if "packed" in all_opts and all_opts["packed"][0] == "bool":
        f.packed = all_opts["packed"][1]
    if "deprecated" in all_opts and all_opts["deprecated"][0] == "bool":
        f.deprecated = all_opts["deprecated"][1]
    if "default" in all_opts:
        f.default = all_opts["default"]


def _effective_option(options, name, default):
    """Effective standard-option value: the written value when it has a
    usable kind, else the descriptor default (explicit default == unset)."""
    kind, val = options.get(name, (None, None))
    if isinstance(default, bool):
        return val if kind == "bool" else default
    return val if kind == "ident" else default


# Standard options compared old -> new, as (name, descriptor default,
# check, severity). OPTION_CHANGED is catalogued breaking because
# message_set_wire_format / map_entry instances break wire/source
# compatibility; the tuning instances below warn explicitly, mirroring
# FILE_OPTION_CHANGED (namespace breaking, tuning warning). Options with
# their own dedicated findings are not repeated here: packed
# (PACKED_CHANGED), json_name (JSON_NAME_CHANGED / FIELD_RENAMED),
# default (DEFAULT_CHANGED), deprecated (DEPRECATED_CHANGED), and
# allow_alias removal (ALLOW_ALIAS_REMOVED).
FIELD_OPTION_SPECS = [
    ("ctype", "STRING", "OPTION_CHANGED", "warning"),
    ("jstype", "JS_NORMAL", "JSTYPE_CHANGED", "warning"),
    ("lazy", False, "OPTION_CHANGED", "warning"),
    ("unverified_lazy", False, "OPTION_CHANGED", "warning"),
    ("weak", False, "OPTION_CHANGED", "warning"),
    ("debug_redact", False, "OPTION_CHANGED", "warning"),
    ("retention", "RETENTION_UNKNOWN", "OPTION_CHANGED", "warning"),
]
MESSAGE_OPTION_SPECS = [
    ("message_set_wire_format", False, "OPTION_CHANGED", "breaking"),
    ("map_entry", False, "OPTION_CHANGED", "breaking"),
    ("no_standard_descriptor_accessor", False, "OPTION_CHANGED", "warning"),
    ("deprecated_legacy_json_field_conflicts", False, "OPTION_CHANGED",
     "warning"),
]
ENUM_OPTION_SPECS = [
    ("deprecated_legacy_json_field_conflicts", False, "OPTION_CHANGED",
     "warning"),
]
ENUM_VALUE_OPTION_SPECS = [
    ("debug_redact", False, "OPTION_CHANGED", "warning"),
]
METHOD_OPTION_SPECS = [
    ("idempotency_level", "IDEMPOTENCY_UNKNOWN", "OPTION_CHANGED",
     "warning"),
]
EXTENSIONS_OPTION_SPECS = [
    ("verification", "DECLARATION", "OPTION_CHANGED", "warning"),
]


def _compare_standard_options(rep, base, old_opts, new_opts, specs, context):
    """Emit one finding per changed standard option. The subject
    carries the option name (public vocabulary) so each finding is
    unique and individually waivable."""
    for name, default, check, sev in specs:
        rep.tick()
        ov = _effective_option(old_opts, name, default)
        nv = _effective_option(new_opts, name, default)
        if ov != nv:
            rep.add(check, f"{base}.option_{name}",
                    f"option {name} on {context} changed {ov} -> {nv}",
                    severity=sev)


def register(schema, table, obj):
    if obj.fq in schema.messages or obj.fq in schema.enums \
            or obj.fq in schema.services:
        schema.duplicates.append(obj.fq)
        return
    table[obj.fq] = obj


def parse_message(p, schema, prefix, depth):
    if depth > MAX_DEPTH:
        raise InputError("message nesting too deep")
    p.next()  # message
    name = p.expect_ident("message name").value
    fq = f"{prefix}.{name}" if prefix else name
    msg = Message(name=name, fq=fq)
    register(schema, schema.messages, msg)
    seen_opts = set()
    p.expect_sym("{")
    while True:
        t = p.peek()
        if t.kind == "eof":
            raise InputError(f"unterminated message at line {t.line}")
        if p.accept_sym("}"):
            return
        if p.accept_sym(";"):
            continue
        if t.kind == "sym" and t.value == ".":
            msg.fields.append(parse_field(p))
            continue
        if t.kind != "ident":
            raise InputError(f"unexpected token in message at line {t.line}")
        kw = t.value
        if kw == "message":
            parse_message(p, schema, fq, depth + 1)
        elif kw == "enum":
            parse_enum(p, schema, fq, depth + 1)
        elif kw == "option":
            oname, okind, oval = parse_option_statement(p)
            _record_option(seen_opts, msg.duplicate_options, oname)
            msg.options[oname] = (okind, oval)
            msg.invalid_options += _option_problems(
                {oname: (okind, oval)}, MESSAGE_OPTION_BOOL,
                bool_opts=MESSAGE_OPTION_BOOL)
            if oname == "deprecated":
                msg.deprecated = _bool_option(oname, okind, oval) or False
            elif oname == "map_entry":
                msg.map_entry = _bool_option(oname, okind, oval)
        elif kw == "reserved":
            r, n = parse_reserved(p)
            msg.reserved_ranges += r; msg.reserved_names += n
        elif kw == "extensions":
            p.next()
            r, ext_opts = _parse_ranges_only(p)
            msg.extensions_ranges += r
            msg.extensions_options += ext_opts
        elif kw == "oneof":
            p.next()
            oname = p.expect_ident("oneof name").value
            msg.oneofs.append(oname)
            p.expect_sym("{")
            while True:
                t2 = p.peek()
                if t2.kind == "eof":
                    raise InputError(f"unterminated oneof at line {t2.line}")
                if p.accept_sym("}"):
                    break
                if p.accept_sym(";"):
                    continue
                if t2.kind == "ident" and t2.value == "option":
                    oname2, okind2, oval2 = parse_option_statement(p)
                    msg.oneof_options.setdefault(oname, {})[oname2] = \
                        (okind2, oval2)
                    # OneofOptions has no bare standard options in
                    # proto2/proto3 (only editions features / custom).
                    for prob in _option_problems(
                            {oname2: (okind2, oval2)}, set()):
                        msg.oneof_invalid_options.append((oname,) + prob)
                    continue
                if t2.kind == "sym" and t2.value == ".":
                    msg.fields.append(parse_field(p, oneof=oname)); continue
                if t2.kind == "ident" and t2.value == "group":
                    raise InputError("proto2 groups are not supported (fail-closed)")
                msg.fields.append(parse_field(p, oneof=oname))
        elif kw in ("extend", "group"):
            raise InputError(f"'{kw}' blocks are not supported (fail-closed)")
        else:
            msg.fields.append(parse_field(p))


def _parse_ranges_only(p):
    """extensions ranges; returns (ranges, per-range option dicts).
    Signed bounds parse so out-of-bounds ranges become validation
    findings instead of parse errors."""
    ranges, range_opts = [], []
    while True:
        sign = -1 if p.accept_sym("-") else 1
        nt = p.next()
        if nt.kind != "number":
            raise InputError(f"bad extensions range at line {nt.line}")
        lo = sign * parse_int_literal(nt.value, nt.line)
        hi = lo
        if p.peek().kind == "ident" and p.peek().value == "to":
            p.next()
            if p.peek().kind == "ident" and p.peek().value == "max":
                p.next(); hi = MAX_FIELD_NUMBER
            else:
                sign2 = -1 if p.accept_sym("-") else 1
                nt2 = p.next()
                if nt2.kind != "number":
                    raise InputError(f"bad extensions range at line {nt2.line}")
                hi = sign2 * parse_int_literal(nt2.value, nt2.line)
        ranges.append((lo, hi))
        opts = {}
        if p.peek().value == "[":
            parsed = parse_field_options(p)
            opts = dict(parsed["_all"])
            # declaration is a repeated ExtensionRangeOptions field;
            # repeating it is legal, other duplicates are not.
            opts["_duplicates"] = [d for d in parsed["_duplicates"]
                                   if d != "declaration"]
        range_opts.append(opts)
        if p.accept_sym(","):
            continue
        p.expect_sym(";")
        return ranges, range_opts


def parse_enum(p, schema, prefix, depth):
    if depth > MAX_DEPTH:
        raise InputError("nesting too deep")
    p.next()  # enum
    name = p.expect_ident("enum name").value
    fq = f"{prefix}.{name}" if prefix else name
    en = Enum(name=name, fq=fq)
    register(schema, schema.enums, en)
    seen_opts = set()
    p.expect_sym("{")
    while True:
        t = p.peek()
        if t.kind == "eof":
            raise InputError(f"unterminated enum at line {t.line}")
        if p.accept_sym("}"):
            return
        if p.accept_sym(";"):
            continue
        if t.kind != "ident":
            raise InputError(f"unexpected token in enum at line {t.line}")
        if t.value == "option":
            name_o, kind, val = parse_option_statement(p)
            _record_option(seen_opts, en.duplicate_options, name_o)
            en.options[name_o] = (kind, val)
            en.invalid_options += _option_problems(
                {name_o: (kind, val)}, ENUM_OPTION_BOOL,
                bool_opts=ENUM_OPTION_BOOL)
            if name_o == "allow_alias":
                en.allow_alias = _bool_option(name_o, kind, val) or False
            elif name_o == "deprecated":
                en.deprecated = _bool_option(name_o, kind, val) or False
            continue
        if t.value == "reserved":
            r, n = parse_reserved(p, enum=True)
            en.reserved_ranges += r; en.reserved_names += n
            continue
        vname = p.next().value
        p.expect_sym("=")
        sign = -1 if p.accept_sym("-") else 1
        nt = p.next()
        if nt.kind != "number":
            raise InputError(f"expected enum value number at line {nt.line}")
        num = sign * parse_int_literal(nt.value, nt.line)
        opts = parse_field_options(p) if p.peek().value == "[" else {}
        p.expect_sym(";")
        all_opts = opts.get("_all", {})
        dep = all_opts.get("deprecated", (None, False))[1] is True
        en.values.append({
            "name": vname, "number": num, "deprecated": dep,
            "duplicate_options": list(opts.get("_duplicates", [])),
            "options": dict(all_opts),
            "invalid_options": _option_problems(
                all_opts, ENUM_VALUE_OPTION_BOOL,
                bool_opts=ENUM_VALUE_OPTION_BOOL)})


def parse_service(p, schema, prefix):
    p.next()  # service
    name = p.expect_ident("service name").value
    fq = f"{prefix}.{name}" if prefix else name
    svc = Service(name=name, fq=fq)
    register(schema, schema.services, svc)
    seen_opts = set()
    p.expect_sym("{")
    while True:
        t = p.peek()
        if t.kind == "eof":
            raise InputError(f"unterminated service at line {t.line}")
        if p.accept_sym("}"):
            return
        if p.accept_sym(";"):
            continue
        if t.kind == "ident" and t.value == "option":
            oname, okind, oval = parse_option_statement(p)
            _record_option(seen_opts, svc.duplicate_options, oname)
            svc.options[oname] = (okind, oval)
            svc.invalid_options += _option_problems(
                {oname: (okind, oval)}, SERVICE_OPTION_BOOL,
                bool_opts=SERVICE_OPTION_BOOL)
            if oname == "deprecated":
                svc.deprecated = _bool_option(oname, okind, oval) or False
            continue
        if not (t.kind == "ident" and t.value == "rpc"):
            raise InputError(f"unexpected token in service at line {t.line}")
        p.next()
        rname = p.expect_ident("rpc name").value
        p.expect_sym("(")
        req_stream = False
        if p.peek().kind == "ident" and p.peek().value == "stream":
            p.next(); req_stream = True
        req = p.dotted_ident()
        p.expect_sym(")")
        rt = p.next()
        if rt.kind != "ident" or rt.value != "returns":
            raise InputError(f"expected 'returns' at line {rt.line}")
        p.expect_sym("(")
        resp_stream = False
        if p.peek().kind == "ident" and p.peek().value == "stream":
            p.next(); resp_stream = True
        resp = p.dotted_ident()
        p.expect_sym(")")
        rpc_deprecated = False
        rpc_dup_opts = []
        rpc_opts, rpc_invalid_opts = {}, []
        if p.accept_sym(";"):
            pass
        elif p.accept_sym("{"):
            rpc_seen_opts = set()
            while True:
                t2 = p.peek()
                if t2.kind == "eof":
                    raise InputError(f"unterminated rpc body at line {t2.line}")
                if p.accept_sym("}"):
                    break
                if p.accept_sym(";"):
                    continue
                if t2.kind == "ident" and t2.value == "option":
                    oname, okind, oval = parse_option_statement(p)
                    _record_option(rpc_seen_opts, rpc_dup_opts, oname)
                    rpc_opts[oname] = (okind, oval)
                    rpc_invalid_opts += _option_problems(
                        {oname: (okind, oval)},
                        METHOD_OPTION_BOOL | set(METHOD_OPTION_ENUM),
                        bool_opts=METHOD_OPTION_BOOL,
                        enum_opts=METHOD_OPTION_ENUM)
                    if oname == "deprecated":
                        rpc_deprecated = _bool_option(oname, okind, oval) \
                            or False
                    continue
                raise InputError(f"unexpected token in rpc body at line {t2.line}")
        else:
            raise InputError(f"expected ';' or '{{' after rpc at line {p.peek().line}")
        svc.rpcs.append({"name": rname, "request": req, "response": resp,
                         "request_stream": req_stream,
                         "response_stream": resp_stream,
                         "request_resolved": "", "response_resolved": "",
                         "deprecated": rpc_deprecated,
                         "duplicate_options": rpc_dup_opts,
                         "options": rpc_opts,
                         "invalid_options": rpc_invalid_opts})


def _prescan_package(toks):
    """Find a top-level package declaration wherever it appears.

    protoc applies the package to the whole file, so a package statement
    after definitions must still prefix those definitions. Best-effort:
    the main parse validates the statement properly."""
    depth = 0
    for i, t in enumerate(toks):
        if t.kind == "sym" and t.value in "{[(":
            depth += 1
            continue
        if t.kind == "sym" and t.value in "}])":
            depth -= 1
            continue
        if depth != 0 or t.kind != "ident" or t.value != "package":
            continue
        prev = toks[i - 1] if i else None
        if prev is not None and not (prev.kind == "sym"
                                     and prev.value in ";}"):
            continue
        parts, j = [], i + 1
        while j < len(toks) and toks[j].kind == "ident":
            parts.append(toks[j].value)
            if j + 2 < len(toks) and toks[j + 1].value == "." \
                    and toks[j + 2].kind == "ident":
                j += 2
                continue
            j += 1
            break
        if parts and j < len(toks) and toks[j].value == ";":
            return ".".join(parts)
    return ""


def parse_schema(text, path=""):
    if text.startswith("\ufeff"):  # UTF-8 BOM
        text = text[1:]
    toks = tokenize(text)
    p = Parser(toks)
    schema = Schema(path=path)
    schema.package = _prescan_package(toks)
    seen_syntax = False
    seen_package_stmt = False
    seen_statement = False
    seen_file_opts = set()
    while p.peek().kind != "eof":
        t = p.peek()
        if p.accept_sym(";"):
            continue
        if t.kind != "ident":
            raise InputError(f"unexpected token at line {t.line}")
        kw = t.value
        if kw == "syntax":
            if seen_syntax:
                raise InputError("duplicate syntax declaration")
            if seen_statement:
                raise InputError(
                    "syntax declaration must be the first statement")
            seen_syntax = True
            p.next(); p.expect_sym("=")
            st = p.next()
            if st.kind != "string" or st.value not in ("proto2", "proto3"):
                raise InputError(f"unsupported syntax value at line {st.line}")
            schema.syntax = st.value
            p.expect_sym(";")
        elif kw == "edition":
            raise InputError("protobuf editions are not supported (fail-closed)")
        elif kw == "package":
            if seen_package_stmt:
                raise InputError("duplicate package declaration")
            seen_package_stmt = True
            p.next()
            schema.package = p.dotted_ident(allow_leading_dot=False)
            p.expect_sym(";")
        elif kw == "import":
            p.next()
            modifier = ""
            if p.peek().kind == "ident" and p.peek().value in ("public", "weak"):
                modifier = p.next().value
            st = p.next()
            if st.kind != "string":
                raise InputError(f"expected import path string at line {st.line}")
            if st.value in schema.import_modifiers:
                schema.duplicate_imports.append(st.value)
            else:
                schema.imports.append(st.value)
                schema.import_modifiers[st.value] = modifier
            p.expect_sym(";")
        elif kw == "option":
            oname, okind, oval = parse_option_statement(p)
            schema.file_option_names.append(oname)
            if not oname.startswith("("):
                _record_option(seen_file_opts,
                               schema.duplicate_file_options, oname)
                schema.invalid_options += _option_problems(
                    {oname: (okind, oval)}, STANDARD_FILE_OPTIONS,
                    bool_opts=FILE_OPTION_BOOL, enum_opts=FILE_OPTION_ENUM,
                    string_opts=FILE_OPTION_STRING)
            if oname in STANDARD_FILE_OPTIONS:
                schema.file_options.append((oname, okind, oval))
        elif kw == "message":
            parse_message(p, schema, schema.package, 0)
        elif kw == "enum":
            parse_enum(p, schema, schema.package, 0)
        elif kw == "service":
            parse_service(p, schema, schema.package)
        elif kw in ("extend", "group"):
            raise InputError(f"'{kw}' blocks are not supported (fail-closed)")
        else:
            raise InputError(f"unsupported top-level construct at line {t.line}")
        seen_statement = True
    resolve_schema(schema)
    return schema


def _symbol_table(schema):
    """(types, non_types, namespaces) fq symbol sets for resolution.

    Non-type symbols (fields, oneofs, enum values in their enclosing
    scope, rpcs) participate in protoc name binding: a first component
    that binds to one of them shadows any outer type of the same name.
    Namespaces are package prefixes."""
    cached = getattr(schema, "_symbols", None)
    if cached is not None:
        return cached
    types = set(schema.messages) | set(schema.enums) | set(schema.services)
    non_types = set()
    for msg in schema.messages.values():
        for f in msg.fields:
            non_types.add(f"{msg.fq}.{f.name}")
        for oname in msg.oneofs:
            non_types.add(f"{msg.fq}.{oname}")
    for en in schema.enums.values():
        parent = en.fq.rpartition(".")[0]
        for v in en.values:
            non_types.add(f"{parent}.{v['name']}" if parent else v["name"])
    for svc in schema.services.values():
        for r in svc.rpcs:
            non_types.add(f"{svc.fq}.{r['name']}")
    namespaces = set()
    parts = schema.package.split(".") if schema.package else []
    for i in range(1, len(parts) + 1):
        namespaces.add(".".join(parts[:i]))
    schema._symbols = (types, non_types, namespaces)
    return schema._symbols


def resolve_type(schema, ref, scope_fq):
    """Resolve a type reference with protoc's first-component rule.

    The first component is looked up in the innermost enclosing scope,
    then outward; the first scope where it binds to *any* symbol (type,
    field, oneof, enum value, rpc, package) wins, and the remaining
    components must resolve inside that binding -- there is no fallback
    to an outer scope. So Outer{message Foo; Foo.Bar f} binds Foo to
    Outer.Foo and errors if it has no Bar, even if a top-level Foo.Bar
    exists; a field named Foo shadows an outer type Foo.

    Returns the fq type or scalar name. A reference whose first
    component binds locally but does not resolve to a type returns
    '#'+fq (provably wrong in this file: TYPE_KIND_MISMATCH). A
    reference whose first component binds nowhere returns '!'+best-guess
    fq (possibly from an import: UNRESOLVED_TYPE)."""
    if ref in SCALARS:
        return ref
    types, non_types, namespaces = _symbol_table(schema)
    if ref.startswith("."):
        cand = ref[1:]
        if cand in types or cand in WELL_KNOWN:
            return cand
        if cand in non_types:
            return "#" + cand
        # Absolute name rooted at a local type/field whose tail does not
        # exist is provably wrong; rooted at a package it may come from
        # an imported file in that package, so it stays unresolved.
        first = cand.split(".")[0]
        if first in types or first in non_types:
            return "#" + cand
        return "!" + cand
    parts = ref.split(".")
    scopes = []
    cur = scope_fq
    while cur:
        scopes.append(cur)
        cur = cur.rpartition(".")[0]
    scopes.append("")
    for sc in scopes:
        first = f"{sc}.{parts[0]}" if sc else parts[0]
        if first in types or first in non_types or first in namespaces:
            full = first + ("." + ".".join(parts[1:]) if len(parts) > 1
                            else "")
            if full in types or full in WELL_KNOWN:
                return full
            if first in namespaces and first not in types \
                    and first not in non_types:
                # package-rooted: the tail may be defined by an import
                return "!" + full
            return "#" + full
    if ref in WELL_KNOWN:
        return ref
    guess = f"{schema.package}.{ref}" if schema.package else ref
    return "!" + guess


def resolve_schema(schema):
    for msg in schema.messages.values():
        for f in msg.fields:
            if f.is_map:
                f.resolved = resolve_type(schema, f.map_value, msg.fq)
            else:
                f.resolved = resolve_type(schema, f.type_name, msg.fq)
    for svc in schema.services.values():
        for r in svc.rpcs:
            r["request_resolved"] = resolve_type(schema, r["request"], svc.fq)
            r["response_resolved"] = resolve_type(schema, r["response"], svc.fq)


def load_schema(path):
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_FILE_BYTES + 1)
    except OSError as e:
        raise InputError(f"cannot read file: {e.strerror or 'io error'}")
    if len(raw) > MAX_FILE_BYTES:
        raise InputError("file too large (over 5 MB)")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError("file is not valid UTF-8")
    if "\x00" in text:
        raise InputError("file contains NUL bytes")
    return parse_schema(text, path=path)


# ------------------------------------------------------------------ findings
class Report:
    def __init__(self):
        self.findings = []
        self.check_evaluations = 0

    def tick(self, n=1):
        self.check_evaluations += n

    def add(self, check, subject, message, severity=None, schema=None):
        info = CHECK_INFO[check]
        self.findings.append({
            "check": check,
            "severity": severity or info["severity"],
            "category": info["category"],
            "subject": subject,
            "schema": schema,
            "message": message,
            "remediation": info["remediation"],
            "hard_floor": check in HARD_FLOORS,
            "waived": False,
        })


# -------------------------------------------------------------------- policy
POLICY_KEYS = {"fail_on", "require_reserved_on_removal", "treat_rename_as",
               "unresolved_types", "max_waiver_days", "disabled_checks",
               "severity_overrides", "waivers"}
SEVERITIES = ("info", "warning", "breaking")


def _no_dup_object(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise InputError(f"duplicate key in policy JSON: {k}")
        obj[k] = v
    return obj


def load_policy(path):
    if path is None:
        return default_policy()
    try:
        with open(path, "rb") as fh:
            raw = fh.read(1_000_001)
    except OSError as e:
        raise InputError(f"cannot read policy: {e.strerror or 'io error'}")
    if len(raw) > 1_000_000:
        raise InputError("policy file too large")
    try:
        data = json.loads(raw.decode("utf-8"),
                          object_pairs_hook=_no_dup_object)
    except InputError:
        raise
    except Exception:
        raise InputError("policy is not valid JSON")
    return validate_policy(data)


def default_policy():
    return {"fail_on": "breaking", "require_reserved_on_removal": True,
            "treat_rename_as": "breaking", "unresolved_types": "warning",
            "max_waiver_days": 180, "disabled_checks": [],
            "severity_overrides": {}, "waivers": []}


def validate_policy(data):
    if not isinstance(data, dict):
        raise InputError("policy must be a JSON object")
    pol = default_policy()
    for k, v in data.items():
        if k not in POLICY_KEYS:
            raise InputError(f"unknown policy key: {k}")
        if v is None:
            raise InputError(f"policy key {k} must not be null")
        pol[k] = v
    if pol["fail_on"] not in ("breaking", "warning"):
        raise InputError("policy fail_on must be 'breaking' or 'warning'")
    if not isinstance(pol["require_reserved_on_removal"], bool):
        raise InputError("policy require_reserved_on_removal must be a boolean")
    if pol["treat_rename_as"] not in SEVERITIES:
        raise InputError("policy treat_rename_as must be a severity")
    if pol["unresolved_types"] not in ("warning", "breaking"):
        raise InputError("policy unresolved_types must be 'warning' or 'breaking'")
    mwd = pol["max_waiver_days"]
    if isinstance(mwd, bool) or not isinstance(mwd, int) or mwd < 0:
        raise InputError("policy max_waiver_days must be a non-negative integer")
    dc = pol["disabled_checks"]
    if not isinstance(dc, list) or not all(isinstance(x, str) for x in dc):
        raise InputError("policy disabled_checks must be a list of strings")
    for x in dc:
        if x not in CHECK_INFO:
            raise InputError(f"unknown check id in disabled_checks: {x}")
    so = pol["severity_overrides"]
    if not isinstance(so, dict):
        raise InputError("policy severity_overrides must be an object")
    for k, v in so.items():
        if k not in CHECK_INFO:
            raise InputError(f"unknown check id in severity_overrides: {k}")
        if v not in SEVERITIES:
            raise InputError("severity override values must be severities")
    wv = pol["waivers"]
    if not isinstance(wv, list):
        raise InputError("policy waivers must be a list")
    for w in wv:
        if not isinstance(w, dict):
            raise InputError("each waiver must be an object")
        for k in w:
            if k not in ("check", "subject", "reason", "approver",
                         "requester", "expires"):
                raise InputError(f"unknown waiver key: {k}")
            if w[k] is None or not isinstance(w[k], str):
                raise InputError(f"waiver field {k} must be a string")
    return pol


SEVERITY_RANK = {s: i for i, s in enumerate(SEVERITIES)}
RENAME_CHECKS = {"FIELD_RENAMED", "ENUM_VALUE_RENAMED"}
REMOVAL_CHECKS = {"FIELD_REMOVED_UNRESERVED", "ENUM_VALUE_REMOVED"}


def effective_base_severity(cid, pol):
    """Severity a check effectively runs at under this policy, before any
    severity override. Policy knobs that raise a check to breaking
    (unresolved_types, treat_rename_as, require_reserved_on_removal)
    count, so disabling/downgrading past them is weakening."""
    if cid == "UNRESOLVED_TYPE":
        return pol["unresolved_types"]
    if cid in RENAME_CHECKS:
        sev = pol["treat_rename_as"]
        return "warning" if sev == "info" else sev
    if cid in REMOVAL_CHECKS:
        return "breaking" if pol["require_reserved_on_removal"] else "warning"
    return CHECK_INFO[cid]["severity"]


def policy_weakening_findings(rep, pol):
    """Returns (disabled, overrides). Disabling or downgrading a check
    whose *effective* severity is breaking -- by default, by a policy
    knob, or by an escalating severity override -- is POLICY_WEAKENING
    and is not applied. Severity overrides may only escalate relative
    to the effective base severity."""
    overrides = {}
    for cid, sev in pol["severity_overrides"].items():
        base = effective_base_severity(cid, pol)
        if SEVERITY_RANK[sev] < SEVERITY_RANK[base]:
            rep.add("POLICY_WEAKENING", f"{cid}.downgrade",
                    f"policy tries to downgrade {cid} from its effective "
                    f"severity {base} to {sev}; not applied")
        else:
            overrides[cid] = sev
    disabled = set()
    for cid in pol["disabled_checks"]:
        effective = overrides.get(cid, effective_base_severity(cid, pol))
        if cid in HARD_FLOORS or cid in ("POLICY_WEAKENING", "WAIVER_INVALID"):
            rep.add("POLICY_WEAKENING", f"{cid}.disabled",
                    f"policy tries to disable hard-floor check {cid}; not applied")
        elif effective == "breaking":
            rep.add("POLICY_WEAKENING", f"{cid}.disabled",
                    f"policy tries to disable {cid}, which effectively runs "
                    f"at breaking severity under this policy; not applied")
        else:
            disabled.add(cid)
    if pol["max_waiver_days"] > 180:
        rep.add("POLICY_WEAKENING", "max_waiver_days",
                "policy max_waiver_days exceeds the 180-day hard cap; cap applied")
    if pol["treat_rename_as"] == "info":
        rep.add("POLICY_WEAKENING", "treat_rename_as",
                "policy tries to treat renames as info; warning floor applied")
    return disabled, overrides


def normalize_person(name):
    s = unicodedata.normalize("NFKC", name)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Cf")
    # alice@corp and alice (and alice@other) are the same approver for
    # self-approval purposes: compare the mailbox local part only.
    if "@" in s:
        s = s.split("@", 1)[0]
    s = s.lower()
    # fold diacritics: álice == alice, ñ == n, ü == u
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.replace("ß", "ss").replace("æ", "ae").replace("œ", "oe") \
         .replace("ø", "o").replace("đ", "d").replace("ł", "l") \
         .replace("þ", "th").replace("ð", "d")
    confusables = {"а": "a", "е": "e", "о": "o", "р": "p", "с": "c",
                   "х": "x", "у": "y", "і": "i", "ј": "j", "ѕ": "s",
                   "ο": "o", "α": "a", "ι": "i", "κ": "k",
                   "ν": "v", "ρ": "p", "τ": "t", "χ": "x", "0": "o",
                   "1": "l", "3": "e", "5": "s",
                   # dotless i, latin alpha, Armenian a, Cherokee a
                   # (lowercased form), iota-like letters
                   "ı": "i", "ɑ": "a", "ա": "a", "ꭺ": "a", "Ꭺ": "a",
                   "ɩ": "i", "ɪ": "i", "ե": "e", "օ": "o", "ո": "n"}
    s = "".join(confusables.get(ch, ch) for ch in s)
    s = re.sub(r"[\s._\-+@]+", "", s)
    return s


SUBJECT_RE = re.compile(r"^\.?[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")


STRICT_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_strict_date(value):
    """Strict YYYY-MM-DD only (20270115 and 2027-1-5 are rejected)."""
    if not isinstance(value, str) or not STRICT_DATE_RE.match(value):
        raise ValueError("not YYYY-MM-DD")
    return datetime.date.fromisoformat(value)


def apply_waivers(rep, pol, as_of):
    cap = min(pol["max_waiver_days"], 180)
    for idx, w in enumerate(pol["waivers"]):
        subject_raw = w.get("subject", "")
        subject = subject_raw.strip()
        # Never echo a malformed subject verbatim into a finding subject
        # (it may contain arbitrary text); encode it injectively. Valid
        # subjects keep their readable form.
        label = subject if SUBJECT_RE.match(subject) else (
            _encode_subject(subject) if subject else "(empty subject)")
        problems = []
        check = w.get("check", "")
        if check not in CHECK_INFO:
            problems.append("unknown check id")
        if check in HARD_FLOORS or check in ("POLICY_WEAKENING", "WAIVER_INVALID"):
            problems.append("hard-floor checks cannot be waived")
        if subject != subject_raw or not SUBJECT_RE.match(subject):
            problems.append("subject is not an exact fully-qualified name")
        if len(w.get("reason", "").strip()) < 10:
            problems.append("reason missing or too short")
        approver = normalize_person(w.get("approver", ""))
        requester = normalize_person(w.get("requester", ""))
        if not approver or not requester:
            problems.append("approver and requester are required")
        elif approver == requester:
            problems.append("approver and requester are the same person")
        expires = None
        try:
            expires = parse_strict_date(w.get("expires", ""))
        except ValueError:
            problems.append("expires is not a YYYY-MM-DD date")
        if expires is not None:
            if expires < as_of:
                problems.append("waiver is expired")
            elif (expires - as_of).days > cap:
                problems.append(f"waiver exceeds the {cap}-day cap")
        if problems:
            # Only echo the check id when it is a known catalog id; an
            # unknown value is user text and must not leak (masked mode).
            shown = check if check in CHECK_INFO else "(unknown check)"
            rep.add("WAIVER_INVALID", f"{label}.waiver_{idx}",
                    "invalid waiver for " + shown + ": " +
                    "; ".join(problems))
            continue
        # Subjects are unique per finding; a waiver waives exactly one
        # finding even if a duplicate subject ever slips through.
        matched = [f for f in rep.findings
                   if f["check"] == check and f["subject"] == subject
                   and not f["waived"] and not f["hard_floor"]]
        if not matched:
            rep.add("WAIVER_UNUSED", f"{label}.waiver_{idx}",
                    f"waiver for {check} matches no finding")
        else:
            matched[0]["waived"] = True


# --------------------------------------------------------- self-consistency
def in_ranges(num, ranges):
    return any(lo <= num <= hi for lo, hi in ranges)


def _num_part(n):
    return str(n) if n >= 0 else f"neg{-n}"


def _range_part(lo, hi):
    return f"{_num_part(lo)}_to_{_num_part(hi)}"


INT_DEFAULT_RANGES = {
    "int32": (-(2 ** 31), 2 ** 31 - 1),
    "sint32": (-(2 ** 31), 2 ** 31 - 1),
    "sfixed32": (-(2 ** 31), 2 ** 31 - 1),
    "int64": (-(2 ** 63), 2 ** 63 - 1),
    "sint64": (-(2 ** 63), 2 ** 63 - 1),
    "sfixed64": (-(2 ** 63), 2 ** 63 - 1),
    "uint32": (0, 2 ** 32 - 1),
    "fixed32": (0, 2 ** 32 - 1),
    "uint64": (0, 2 ** 64 - 1),
    "fixed64": (0, 2 ** 64 - 1),
}
FLOAT32_MAX = 3.4028234663852886e38


def parse_default_int(val):
    """Parse an integer default literal (sign, hex, octal, decimal).
    Returns int, or None if the literal is not an integer literal."""
    s = val
    sign = 1
    if s.startswith("-"):
        sign, s = -1, s[1:]
    elif s.startswith("+"):
        s = s[1:]
    try:
        if s.lower().startswith("0x"):
            if not re.fullmatch(r"0[xX][0-9a-fA-F]+", s):
                return None
            return sign * int(s, 16)
        if len(s) > 1 and s[0] == "0":
            if not re.fullmatch(r"0[0-7]+", s):
                return None
            return sign * int(s, 8)
        if not re.fullmatch(r"[0-9]+", s):
            return None
        return sign * int(s, 10)
    except ValueError:
        return None


def normalize_default(f):
    """Canonical (kind, value) for a field default, so representation
    variants (1.0 vs 1.00, 16 vs 0x10, 010 vs 8) compare equal."""
    if f.default is None:
        return None
    kind, val = f.default
    if kind != "number":
        return (kind, val)
    if val in ("inf", "-inf", "nan"):
        return ("number", val)
    iv = parse_default_int(val)
    if f.type_name in INT_DEFAULT_RANGES:
        return ("number", str(iv) if iv is not None else val)
    if f.type_name in ("float", "double"):
        try:
            fv = float(iv) if iv is not None else float(val)
        except (ValueError, OverflowError):
            return ("number", val)
        if math.isnan(fv):
            return ("number", "nan")
        if math.isinf(fv):
            return ("number", "inf" if fv > 0 else "-inf")
        if f.type_name == "float":
            fv = struct.unpack("f", struct.pack("f", fv))[0]
        return ("number", repr(fv))
    # numeric default on a non-numeric/unresolved type: canonicalize by value
    if iv is not None:
        return ("number", str(iv))
    try:
        return ("number", repr(float(val)))
    except ValueError:
        return ("number", val)


def _option_subject(base, name, code, which):
    return f"{base}.option_{_encode_subject(name)}_{code}.{which}"


def _add_invalid_options(rep, base, invalid_options, which, context):
    seen = set()
    for name, code, detail in invalid_options:
        if (name, code) in seen:
            continue
        seen.add((name, code))
        rep.tick()
        rep.add("INVALID_OPTION_VALUE",
                _option_subject(base, name, code, which),
                f"{which}: option {name} on {context}: {detail}",
                schema=which)


def _field_option_kind_problems(schema, f):
    """Standard field options applied to a field kind protoc rejects
    them on, as (name, code, detail) triples like _option_problems.
    An unresolved (possibly imported message) type is not flagged for
    lazy/weak: it cannot be proven wrong from this file alone."""
    problems = []
    if "jstype" in f.options and f.type_name not in JSTYPE_TYPES:
        problems.append(("jstype", "kind",
                         "jstype only applies to 64-bit integer fields "
                         "(int64/uint64/sint64/fixed64/sfixed64)"))
    if "ctype" in f.options and f.type_name not in ("string", "bytes"):
        problems.append(("ctype", "kind",
                         "ctype only applies to string/bytes fields"))
    message_typed = (not f.is_map and f.type_name not in SCALARS
                     and (f.resolved in schema.messages
                          or f.resolved in WELL_KNOWN))
    provably_not_message = (f.is_map or f.type_name in SCALARS
                            or f.resolved in schema.enums
                            or f.resolved in schema.services
                            or f.resolved.startswith("#"))
    for name in ("lazy", "unverified_lazy", "weak"):
        if name in f.options and not message_typed \
                and provably_not_message:
            problems.append((name, "kind",
                             f"{name} only applies to message-typed fields"))
    return problems


def _map_entry_name(field_name):
    """Generated nested entry type name for a map field, following
    protoc: CamelCase the field name (underscores dropped, the letter
    after each underscore and the first letter capitalized), then
    append Entry. attrs -> AttrsEntry, my_attrs -> MyAttrsEntry."""
    out, cap_next = [], True
    for ch in field_name:
        if ch == "_":
            cap_next = True
        elif cap_next:
            out.append(ch.upper())
            cap_next = False
        else:
            out.append(ch)
    return "".join(out) + "Entry"


def _add_duplicate_options(rep, base, duplicate_options, which, context):
    for oname in duplicate_options:
        rep.tick()
        rep.add("INVALID_OPTION_VALUE",
                _option_subject(base, oname, "duplicate", which),
                f"{which}: duplicate option {oname} on {context}",
                schema=which)


def _merged(ranges):
    merged = []
    for lo, hi in sorted(ranges):
        if lo > hi:
            continue
        if merged and lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def _in_merged(num, merged):
    i = bisect.bisect_right(merged, (num, float("inf"))) - 1
    return i >= 0 and merged[i][0] <= num <= merged[i][1]


def _ranges_overlap(a_ranges, b_ranges):
    """Overlapping (a, b) range pairs via a two-pointer sweep over the
    sorted ranges (no quadratic cross product)."""
    a, b = sorted(a_ranges), sorted(b_ranges)
    i = j = 0
    out = []
    while i < len(a) and j < len(b):
        if a[i][1] < b[j][0]:
            i += 1
        elif b[j][1] < a[i][0]:
            j += 1
        else:
            out.append((a[i], b[j]))
            if a[i][1] < b[j][1]:
                i += 1
            elif b[j][1] < a[i][1]:
                j += 1
            else:
                i += 1
                j += 1
    return out


def _map_entry_shape_problems(schema, msg):
    """Why msg is not an exact map-entry shape (empty list = exact):
    exactly singular key = 1 (valid map key type) and singular
    value = 2, default json_names, no oneof/reserved/extensions/nested
    types, no defaults or non-default field options. An explicit
    proto3 `optional` key/value has explicit presence a real map entry
    never has, so it is not exact; proto2 `optional` is the generated
    entry label and is exact."""
    problems = []
    syntax = schema.syntax or "proto2"
    if len(msg.fields) != 2:
        problems.append("it does not have exactly two fields (key and value)")
    by_num = {f.number: f for f in msg.fields}
    for num, want in ((1, "key"), (2, "value")):
        f = by_num.get(num)
        if f is None:
            problems.append(f"it has no field {num} ({want})")
            continue
        if f.name != want:
            problems.append(f"field {num} is not named {want}")
        if f.is_map or f.oneof is not None:
            problems.append(f"field {num} ({want}) is a map or in a oneof")
        if f.label not in ("singular", "optional"):
            problems.append(f"field {num} ({want}) is not singular")
        if syntax == "proto3" and f.explicit_optional:
            problems.append(
                f"field {num} ({want}) is proto3 optional (explicit "
                "presence); a map entry field has no explicit presence")
        if f.effective_json_name() != want:
            problems.append(f"field {num} ({want}) has a non-default "
                            "json_name")
        if f.default is not None or f.deprecated or f.packed is not None:
            problems.append(f"field {num} ({want}) carries a default, "
                            "deprecated, or packed option")
        extra = {k for k in f.options
                 if not k.startswith("(") and k != "json_name"}
        if extra:
            problems.append(f"field {num} ({want}) carries field options "
                            "a map entry never has")
    key_f = by_num.get(1)
    if key_f is not None and key_f.type_name not in MAP_KEY_TYPES:
        problems.append("the key field type is not a valid map key type")
    if msg.reserved_ranges or msg.reserved_names:
        problems.append("it has reserved ranges/names")
    if msg.oneofs:
        problems.append("it declares a oneof")
    if msg.extensions_ranges:
        problems.append("it declares extensions ranges")
    if msg.deprecated:
        problems.append("it is deprecated")
    parents = getattr(schema, "_nested_parents", None)
    if parents is None:
        parents = set()
        for table in (schema.messages, schema.enums, schema.services):
            for fq in table:
                parent = fq.rpartition(".")[0]
                while parent:
                    parents.add(parent)
                    parent = parent.rpartition(".")[0]
        schema._nested_parents = parents
    if msg.fq in parents:
        problems.append("it contains nested types")
    return problems


def validate_schema(rep, schema, which, pol):
    """Self-consistency validation. Every subject ends with the schema
    side (.old/.new) and carries enough distinguishing detail (field
    number, reserved range/name, rpc side) to be unique per finding, so
    one waiver waives exactly one finding."""
    syntax = schema.syntax or "proto2"
    unresolved_sev = pol["unresolved_types"]

    def subj(base):
        return f"{base}.{which}"

    if schema.syntax is None:
        rep.tick()
        rep.add("SYNTAX_MISSING", subj(schema.package or "file"),
                f"{which} schema has no syntax declaration; proto2 assumed",
                schema=which)
    dup_counts = {}
    for dup in schema.duplicates:
        rep.tick()
        dup_counts[dup] = dup_counts.get(dup, 0) + 1
        rep.add("DUPLICATE_TYPE", subj(f"{dup}.dup_{dup_counts[dup]}"),
                f"{which} schema defines {dup} more than once", schema=which)
    for path in schema.duplicate_imports:
        rep.tick()
        rep.add("DUPLICATE_IMPORT", subj(_encode_subject(path)),
                f"{which}: import {path} declared more than once",
                schema=which)
    file_base = schema.package or "file"
    _add_duplicate_options(rep, file_base, schema.duplicate_file_options,
                           which, "the file")
    _add_invalid_options(rep, file_base, schema.invalid_options, which,
                         "the file")

    # sibling-symbol scopes for enum-value / field / oneof collisions:
    # enum values live in the enclosing scope, next to sibling types.
    types_by_parent = {}
    for table in (schema.messages, schema.enums, schema.services):
        for fq, obj in table.items():
            parent = fq.rpartition(".")[0]
            types_by_parent.setdefault(parent, {})[obj.name] = fq

    for msg in schema.messages.values():
        rep.tick()
        _add_duplicate_options(rep, msg.fq, msg.duplicate_options, which,
                               f"message {msg.fq}")
        _add_invalid_options(rep, msg.fq, msg.invalid_options, which,
                             f"message {msg.fq}")
        for oname, opt_name, code, detail in msg.oneof_invalid_options:
            rep.add("INVALID_OPTION_VALUE",
                    _option_subject(f"{msg.fq}.{oname}", opt_name, code,
                                    which),
                    f"{which}: option {opt_name} on oneof {oname} in "
                    f"{msg.fq}: {detail}",
                    schema=which)
        if syntax == "proto3" and msg.extensions_ranges:
            rep.add("EXTENSIONS_NOT_ALLOWED", subj(msg.fq),
                    f"{which}: extensions declaration in proto3 message {msg.fq}",
                    schema=which)
        # extensions ranges: bounds, protobuf-reserved band, overlaps
        # with live fields / reserved ranges / other extensions ranges,
        # and per-range option validity.
        ext_merged = _merged(msg.extensions_ranges)
        for (lo, hi), ext_opts in zip(msg.extensions_ranges,
                                      msg.extensions_options
                                      + [{}] * len(msg.extensions_ranges)):
            rep.tick()
            esubj = subj(f"{msg.fq}.extensions_{_range_part(lo, hi)}")
            # A range may span the protobuf-reserved 19000-19999 band
            # (e.g. extensions 1000 to max in proto2); those numbers
            # are simply unusable as extension field numbers.
            if lo > hi or lo < 1 or hi > MAX_FIELD_NUMBER:
                rep.add("INVALID_EXTENSIONS_RANGE", esubj,
                        f"{which}: extensions range {lo} to {hi} in "
                        f"{msg.fq} is empty or out of bounds "
                        f"(1..{MAX_FIELD_NUMBER})",
                        schema=which)
            bare = {k: v for k, v in ext_opts.items()
                    if not k.startswith("_")}
            _add_invalid_options(
                rep, f"{msg.fq}.extensions_{_range_part(lo, hi)}",
                _option_problems(bare, EXTENSIONS_OPTIONS_ALLOWED,
                                 enum_opts=EXTENSIONS_OPTION_ENUM),
                which, f"extensions range {lo} to {hi} in {msg.fq}")
            _add_duplicate_options(
                rep, f"{msg.fq}.extensions_{_range_part(lo, hi)}",
                ext_opts.get("_duplicates", []), which,
                f"extensions range {lo} to {hi} in {msg.fq}")
        for f in msg.fields:
            if _in_merged(f.number, ext_merged):
                rep.add("EXTENSIONS_OVERLAP",
                        subj(f"{msg.fq}.extensions_field_"
                             f"{_num_part(f.number)}"),
                        f"{which}: extensions range in {msg.fq} overlaps "
                        f"live field {f.name} ({f.number})",
                        schema=which)
        for (elo, ehi), (rlo, rhi) in _ranges_overlap(
                msg.extensions_ranges, msg.reserved_ranges):
            rep.add("EXTENSIONS_OVERLAP",
                    subj(f"{msg.fq}.extensions_{_range_part(elo, ehi)}"
                         f"_reserved_{_range_part(rlo, rhi)}"),
                    f"{which}: extensions range {elo} to {ehi} overlaps "
                    f"reserved range {rlo} to {rhi} in {msg.fq}",
                    schema=which)
        ext_sorted = sorted(msg.extensions_ranges)
        for (lo1, hi1), (lo2, hi2) in zip(ext_sorted, ext_sorted[1:]):
            if lo2 <= hi1:
                rep.add("EXTENSIONS_OVERLAP",
                        subj(f"{msg.fq}.extensions_{_range_part(lo1, hi1)}"
                             f"_{_range_part(lo2, hi2)}"),
                        f"{which}: extensions ranges {lo1} to {hi1} and "
                        f"{lo2} to {hi2} overlap in {msg.fq}",
                        schema=which)
        if msg.map_entry is True:
            problems = _map_entry_shape_problems(schema, msg)
            if problems:
                rep.add("INVALID_MAP_ENTRY", subj(f"{msg.fq}.map_entry"),
                        f"{which}: message {msg.fq} sets map_entry = true "
                        "but " + "; ".join(problems),
                        schema=which)
        nested = types_by_parent.get(msg.fq, {})
        reserved_merged = _merged(msg.reserved_ranges)
        reserved_name_set = set(msg.reserved_names)
        oneof_set = set(msg.oneofs)
        nums, names, jsons = {}, {}, {}
        for f in msg.fields:
            rep.tick()
            fsubj = subj(f"{msg.fq}.{f.name}_{_num_part(f.number)}")
            if f.number in nums:
                rep.add("DUPLICATE_FIELD_NUMBER", fsubj,
                        f"{which}: field number {f.number} also used by {nums[f.number]} in {msg.fq}",
                        schema=which)
            nums.setdefault(f.number, f.name)
            if f.name in names:
                rep.add("DUPLICATE_FIELD_NAME", fsubj,
                        f"{which}: duplicate field name {f.name} in {msg.fq}",
                        schema=which)
            names.setdefault(f.name, f.number)
            if f.name in oneof_set:
                rep.add("DUPLICATE_FIELD_NAME", fsubj,
                        f"{which}: field {f.name} has the same name as a oneof in {msg.fq}",
                        schema=which)
            if f.name in nested:
                rep.add("DUPLICATE_FIELD_NAME", fsubj,
                        f"{which}: field {f.name} collides with nested type {nested[f.name]} in {msg.fq}",
                        schema=which)
            jn = f.effective_json_name()
            if jn in jsons and jsons[jn] != f.name:
                rep.add("DUPLICATE_JSON_NAME", fsubj,
                        f"{which}: json_name {jn} collides with field {jsons[jn]} in {msg.fq}",
                        schema=which)
            jsons.setdefault(jn, f.name)
            if f.number <= 0 or f.number > MAX_FIELD_NUMBER \
                    or 19000 <= f.number <= 19999:
                rep.add("INVALID_FIELD_NUMBER", fsubj,
                        f"{which}: field number {f.number} is invalid or protobuf-reserved",
                        schema=which)
            if _in_merged(f.number, reserved_merged):
                rep.add("RESERVED_OVERLAP", fsubj,
                        f"{which}: field {f.name} uses reserved number {f.number} in {msg.fq}",
                        schema=which)
            if f.name in reserved_name_set:
                rep.add("RESERVED_OVERLAP", fsubj,
                        f"{which}: field name {f.name} is reserved in {msg.fq}",
                        schema=which)
            if syntax == "proto3" and f.label == "required":
                rep.add("INVALID_LABEL", fsubj,
                        f"{which}: required label is not allowed in proto3",
                        schema=which)
            if syntax == "proto2" and f.label == "singular" \
                    and not f.is_map and f.oneof is None:
                rep.add("INVALID_LABEL", fsubj,
                        f"{which}: proto2 field {f.name} in {msg.fq} has no label (optional/required/repeated required)",
                        schema=which)
            if f.oneof is not None and (f.label in ("repeated", "required")
                                        or f.explicit_optional or f.is_map):
                rep.add("INVALID_LABEL", fsubj,
                        f"{which}: oneof field {f.name} must not have a label or be a map",
                        schema=which)
            if f.is_map:
                if f.label in ("repeated", "required") or f.explicit_optional:
                    rep.add("INVALID_LABEL", fsubj,
                            f"{which}: map field {f.name} must not have a label",
                            schema=which)
                if f.map_key not in MAP_KEY_TYPES:
                    rep.add("INVALID_MAP_KEY", fsubj,
                            f"{which}: map key type {f.map_key} is invalid",
                            schema=which)
            if f.packed is not None:
                packable = (not f.is_map and f.label == "repeated"
                            and (f.type_name in PACKABLE
                                 or f.resolved in schema.enums))
                if not packable:
                    rep.add("INVALID_OPTION_VALUE", fsubj,
                            f"{which}: packed=true/false only applies to repeated numeric/bool/enum fields ({f.name})",
                            schema=which)
            for oname in f.duplicate_options:
                rep.add("INVALID_OPTION_VALUE",
                        subj(f"{msg.fq}.{f.name}_{_num_part(f.number)}.option_{oname}"),
                        f"{which}: duplicate field option {oname} on field {f.name} in {msg.fq}",
                        schema=which)
            _add_invalid_options(
                rep, f"{msg.fq}.{f.name}_{_num_part(f.number)}",
                list(f.invalid_options)
                + _field_option_kind_problems(schema, f),
                which, f"field {f.name} in {msg.fq}")
            if f.default is not None:
                if syntax == "proto3":
                    rep.add("INVALID_OPTION_VALUE", fsubj,
                            f"{which}: explicit default is not allowed in proto3 ({f.name})",
                            schema=which)
                else:
                    check_default(rep, schema, msg, f, which, fsubj)
            resolved = f.resolved
            if resolved.startswith("!"):
                ref = f.map_value if f.is_map else f.type_name
                rep.add("UNRESOLVED_TYPE", fsubj,
                        f"{which}: type {resolved[1:]} (referenced as {ref}) of field {f.name} does not resolve in this file",
                        severity=unresolved_sev, schema=which)
            elif resolved in schema.services:
                rep.add("TYPE_KIND_MISMATCH", fsubj,
                        f"{which}: field {f.name} has service type {resolved}",
                        schema=which)
        for lo, hi in msg.reserved_ranges:
            rep.tick()
            if lo > hi or lo <= 0 or hi > MAX_FIELD_NUMBER:
                rep.add("INVALID_RESERVED_RANGE",
                        subj(f"{msg.fq}.reserved_{_range_part(lo, hi)}"),
                        f"{which}: reserved range {lo} to {hi} in {msg.fq} is invalid",
                        schema=which)
        rs = sorted(msg.reserved_ranges)
        for (lo1, hi1), (lo2, hi2) in zip(rs, rs[1:]):
            if lo2 <= hi1:
                rep.add("RESERVED_OVERLAP",
                        subj(f"{msg.fq}.reserved_{_range_part(lo1, hi1)}_{_range_part(lo2, hi2)}"),
                        f"{which}: reserved ranges {lo1} to {hi1} and {lo2} to {hi2} overlap in {msg.fq}",
                        schema=which)
        seen_res_names = set()
        for rname in msg.reserved_names:
            rep.tick()
            if not IDENT_RE.match(rname) and rname not in seen_res_names:
                # The name itself is not echoed (it may contain spaces
                # or be empty); the encoded subject identifies it.
                rep.add("INVALID_RESERVED_NAME",
                        subj(f"{msg.fq}.reserved_name_"
                             f"{_encode_subject(rname)}"),
                        f"{which}: reserved name in {msg.fq} is not a "
                        "valid identifier",
                        schema=which)
            if rname in seen_res_names:
                rep.add("RESERVED_OVERLAP",
                        subj(f"{msg.fq}.reserved_name_"
                             f"{_encode_subject(rname)}"),
                        f"{which}: duplicate reserved name {rname} in {msg.fq}",
                        schema=which)
            seen_res_names.add(rname)
        seen_oneofs = set()
        for oname in msg.oneofs:
            if oname in seen_oneofs:
                rep.add("DUPLICATE_FIELD_NAME", subj(f"{msg.fq}.{oname}"),
                        f"{which}: duplicate oneof name {oname} in {msg.fq}",
                        schema=which)
            seen_oneofs.add(oname)
            if oname in nested:
                rep.add("DUPLICATE_FIELD_NAME", subj(f"{msg.fq}.{oname}"),
                        f"{which}: oneof {oname} collides with nested type {nested[oname]} in {msg.fq}",
                        schema=which)
        # generated map-entry symbols live in the message scope: an
        # explicit nested type (or field/oneof/nested enum value, or
        # another map field generating the same entry name) with that
        # name is a duplicate symbol, exactly as protoc rejects it.
        nested_enum_values = set()
        for en in schema.enums.values():
            if en.fq.rpartition(".")[0] == msg.fq:
                nested_enum_values.update(v["name"] for v in en.values)
        generated_entries = {}
        for f in msg.fields:
            if not f.is_map:
                continue
            rep.tick()
            entry = _map_entry_name(f.name)
            clash = None
            if entry in nested:
                clash = f"explicit nested type {nested[entry]}"
            elif entry in generated_entries:
                clash = (f"the generated entry of map field "
                         f"{generated_entries[entry]}")
            elif entry in names:
                clash = f"field {entry}"
            elif entry in oneof_set:
                clash = f"oneof {entry}"
            elif entry in nested_enum_values:
                clash = f"nested enum value {entry}"
            generated_entries.setdefault(entry, f.name)
            if clash is not None:
                rep.add("MAP_ENTRY_NAME_COLLISION",
                        subj(f"{msg.fq}.{f.name}_{_num_part(f.number)}"
                             ".map_entry_collision"),
                        f"{which}: map field {f.name} in {msg.fq} "
                        f"generates entry type {entry}, which collides "
                        f"with {clash} in {msg.fq}",
                        schema=which)

    # enum-value scope collisions: values share the enclosing scope
    values_by_scope = {}
    for en in schema.enums.values():
        parent = en.fq.rpartition(".")[0]
        for v in en.values:
            values_by_scope.setdefault(parent, {}).setdefault(
                v["name"], []).append(en.fq)

    for en in schema.enums.values():
        rep.tick()
        parent = en.fq.rpartition(".")[0]
        for oname in en.duplicate_options:
            rep.add("INVALID_OPTION_VALUE", subj(f"{en.fq}.option_{oname}"),
                    f"{which}: duplicate option {oname} in enum {en.fq}",
                    schema=which)
        _add_invalid_options(rep, en.fq, en.invalid_options, which,
                             f"enum {en.fq}")
        if not en.values:
            rep.add("EMPTY_ENUM", subj(en.fq),
                    f"{which}: enum {en.fq} has no values", schema=which)
        if syntax == "proto3" and en.values and en.values[0]["number"] != 0:
            rep.add("ENUM_FIRST_VALUE_NONZERO",
                    subj(f"{en.fq}.{en.values[0]['name']}_{_num_part(en.values[0]['number'])}"),
                    f"{which}: first proto3 enum value must be zero in {en.fq}",
                    schema=which)
        seen_num, seen_name = {}, set()
        for v in en.values:
            rep.tick()
            vsubj = subj(f"{en.fq}.{v['name']}_{_num_part(v['number'])}")
            if v["name"] in seen_name:
                rep.add("DUPLICATE_ENUM_VALUE_NAME", vsubj,
                        f"{which}: duplicate enum value name {v['name']} in {en.fq}",
                        schema=which)
            seen_name.add(v["name"])
            # collisions in the enclosing scope (other enums' values,
            # sibling types, and -- when nested in a message -- fields
            # and oneofs of that message)
            scope_owners = values_by_scope.get(parent, {}).get(v["name"], [])
            if len(set(scope_owners)) > 1 and scope_owners[0] != en.fq:
                rep.add("DUPLICATE_ENUM_VALUE_NAME", vsubj,
                        f"{which}: enum value {v['name']} of {en.fq} collides with a value of {scope_owners[0]} in the same scope",
                        schema=which)
            sibling_types = types_by_parent.get(parent, {})
            if v["name"] in sibling_types:
                rep.add("DUPLICATE_ENUM_VALUE_NAME", vsubj,
                        f"{which}: enum value {v['name']} of {en.fq} collides with sibling type {sibling_types[v['name']]}",
                        schema=which)
            if parent in schema.messages:
                host = schema.messages[parent]
                if v["name"] in {f.name for f in host.fields} \
                        or v["name"] in host.oneofs:
                    rep.add("DUPLICATE_ENUM_VALUE_NAME", vsubj,
                            f"{which}: enum value {v['name']} of {en.fq} collides with a field/oneof of {parent}",
                            schema=which)
            if v["number"] in seen_num and not en.allow_alias:
                rep.add("DUPLICATE_ENUM_VALUE_NUMBER", vsubj,
                        f"{which}: enum value number {v['number']} duplicated in {en.fq} without allow_alias",
                        schema=which)
            seen_num.setdefault(v["number"], v["name"])
            if not (ENUM_MIN <= v["number"] <= ENUM_MAX):
                rep.add("INVALID_FIELD_NUMBER", vsubj,
                        f"{which}: enum value number out of int32 range in {en.fq}",
                        schema=which)
            if in_ranges(v["number"], en.reserved_ranges) \
                    or v["name"] in en.reserved_names:
                rep.add("ENUM_RESERVED_OVERLAP", vsubj,
                        f"{which}: enum value {v['name']} overlaps a reservation in {en.fq}",
                        schema=which)
            for oname in v.get("duplicate_options", []):
                rep.add("INVALID_OPTION_VALUE",
                        subj(f"{en.fq}.{v['name']}_{_num_part(v['number'])}.option_{oname}"),
                        f"{which}: duplicate enum value option {oname} on {v['name']} in {en.fq}",
                        schema=which)
            _add_invalid_options(
                rep, f"{en.fq}.{v['name']}_{_num_part(v['number'])}",
                v.get("invalid_options", []), which,
                f"enum value {v['name']} in {en.fq}")
        for lo, hi in en.reserved_ranges:
            rep.tick()
            if lo > hi or lo < ENUM_MIN or hi > ENUM_MAX:
                rep.add("INVALID_RESERVED_RANGE",
                        subj(f"{en.fq}.reserved_{_range_part(lo, hi)}"),
                        f"{which}: enum reserved range {lo} to {hi} in {en.fq} is invalid",
                        schema=which)
        rs = sorted(en.reserved_ranges)
        for (lo1, hi1), (lo2, hi2) in zip(rs, rs[1:]):
            if lo2 <= hi1:
                rep.add("ENUM_RESERVED_OVERLAP",
                        subj(f"{en.fq}.reserved_{_range_part(lo1, hi1)}_{_range_part(lo2, hi2)}"),
                        f"{which}: enum reserved ranges {lo1} to {hi1} and {lo2} to {hi2} overlap in {en.fq}",
                        schema=which)
        seen_res_names = set()
        for rname in en.reserved_names:
            rep.tick()
            if not IDENT_RE.match(rname) and rname not in seen_res_names:
                rep.add("INVALID_RESERVED_NAME",
                        subj(f"{en.fq}.reserved_name_"
                             f"{_encode_subject(rname)}"),
                        f"{which}: reserved name in {en.fq} is not a "
                        "valid identifier",
                        schema=which)
            if rname in seen_res_names:
                rep.add("ENUM_RESERVED_OVERLAP",
                        subj(f"{en.fq}.reserved_name_"
                             f"{_encode_subject(rname)}"),
                        f"{which}: duplicate enum reserved name {rname} in {en.fq}",
                        schema=which)
            seen_res_names.add(rname)

    for svc in schema.services.values():
        for oname in svc.duplicate_options:
            rep.add("INVALID_OPTION_VALUE", subj(f"{svc.fq}.option_{oname}"),
                    f"{which}: duplicate option {oname} in service {svc.fq}",
                    schema=which)
        _add_invalid_options(rep, svc.fq, svc.invalid_options, which,
                             f"service {svc.fq}")
        seen = {}
        for r in svc.rpcs:
            rep.tick()
            if r["name"] in seen:
                seen[r["name"]] += 1
                rep.add("DUPLICATE_FIELD_NAME",
                        subj(f"{svc.fq}.{r['name']}.dup_{seen[r['name']]}"),
                        f"{which}: duplicate rpc name {r['name']} in {svc.fq}",
                        schema=which)
            seen.setdefault(r["name"], 1)
            for oname in r.get("duplicate_options", []):
                rep.add("INVALID_OPTION_VALUE",
                        subj(f"{svc.fq}.{r['name']}.option_{oname}"),
                        f"{which}: duplicate rpc option {oname} on {r['name']} in {svc.fq}",
                        schema=which)
            _add_invalid_options(
                rep, f"{svc.fq}.{r['name']}",
                r.get("invalid_options", []), which,
                f"rpc {r['name']} in {svc.fq}")
            for side in ("request", "response"):
                res = r[f"{side}_resolved"]
                rsubj = subj(f"{svc.fq}.{r['name']}.{side}")
                if res.startswith("!"):
                    rep.add("UNRESOLVED_TYPE", rsubj,
                            f"{which}: rpc {side} type {res[1:]} (referenced as {r[side]}) does not resolve in this file",
                            severity=unresolved_sev, schema=which)
                elif res in schema.enums or res in schema.services \
                        or res in SCALARS:
                    rep.add("TYPE_KIND_MISMATCH", rsubj,
                            f"{which}: rpc {side} type {res} is not a message",
                            schema=which)


_ENCODED_SUBJECT_RE = re.compile(r"^enc0_[0-9a-f]*$")


def _encode_subject(text):
    """Encode an arbitrary string (import path, reserved name, option
    name, malformed waiver subject) as a waiver-addressable subject
    component, injectively: "a/b.proto" and "a-b.proto" encode
    differently, and no encoded form collides with a literal name.
    Valid dotted identifiers pass through unchanged (except the
    reserved enc0_<hex> shape, which encodes itself); anything else
    becomes enc0_<utf-8 hex>, which also contains no substring of the
    original, so masked reports cannot leak it through the subject."""
    if SUBJECT_RE.match(text) and not _ENCODED_SUBJECT_RE.match(text):
        return text
    return "enc0_" + text.encode("utf-8", "surrogatepass").hex()


def check_default(rep, schema, msg, f, which, fsubj=None):
    kind, val = f.default
    subj = fsubj or f"{msg.fq}.{f.name}.{which}"
    t = f.type_name
    bad = False
    if t in ("string", "bytes"):
        bad = kind != "string"
    elif t == "bool":
        bad = kind != "bool"
    elif t in INT_DEFAULT_RANGES:
        iv = parse_default_int(val) if kind == "number" else None
        lo, hi = INT_DEFAULT_RANGES[t]
        bad = iv is None or not (lo <= iv <= hi)
    elif t in ("float", "double"):
        if kind != "number":
            bad = True
        elif val in ("inf", "-inf", "nan"):
            bad = False
        else:
            iv = parse_default_int(val)
            try:
                fv = float(iv) if iv is not None else float(val)
            except (ValueError, OverflowError):
                fv = math.inf
            bad = math.isinf(fv) or math.isnan(fv)
            if t == "float" and not bad:
                # overflow to float32 infinity is invalid; literals that
                # merely round to FLOAT32_MAX are fine
                bad = math.isinf(struct.unpack(
                    "f", struct.pack("f", fv))[0])
    elif f.resolved in schema.enums:
        if kind != "ident":
            bad = True
        else:
            names = {v["name"] for v in schema.enums[f.resolved].values}
            bad = val not in names
    elif f.resolved in schema.messages or f.is_map:
        bad = True
    if f.label == "repeated":
        bad = True
    if bad:
        rep.add("INVALID_OPTION_VALUE", subj,
                f"{which}: default value does not match type/range of field {f.name} ({t}) in {msg.fq}",
                schema=which)


# ---------------------------------------------------------------- comparison
def wire_group(schema, f):
    """(group, kind) for a field's element type."""
    if f.is_map:
        return ("length", "map")
    t = f.type_name
    if t in SCALARS:
        for g, members in WIRE_GROUPS.items():
            if t in members:
                return (g, "scalar")
    res = f.resolved.lstrip("!#")
    if res in schema.enums:
        return ("varint", "enum")
    if res in schema.messages or res in WELL_KNOWN:
        return ("length", "message")
    # unresolved: guess message-like (length-delimited) but flag separately
    return ("length", "unresolved")


def rel_of(schema, fq):
    return schema.rel(fq.lstrip("!#"))


def _is_map_entry(entry_schema, entry_field, map_schema, map_field):
    """True iff entry_field is repeated <Msg> where Msg has exactly the
    map-entry shape for map_field: singular key = 1 of the map key type
    and singular value = 2 of the map value type, no oneof membership,
    default json_names."""
    res = entry_field.resolved
    if res.startswith("!") or res not in entry_schema.messages:
        return False
    entry = entry_schema.messages[res]
    if entry.map_entry is False:
        return False
    if len(entry.fields) != 2:
        return False
    by_num = {f.number: f for f in entry.fields}
    key_f, val_f = by_num.get(1), by_num.get(2)
    if key_f is None or val_f is None:
        return False
    for ef, want_name in ((key_f, "key"), (val_f, "value")):
        if ef.name != want_name or ef.is_map or ef.oneof is not None:
            return False
        if ef.label not in ("singular", "optional") or ef.label == "required":
            return False
        if ef.effective_json_name() != want_name:
            return False
    if key_f.type_name != map_field.map_key:
        return False
    # value type must match exactly (scalar name, or package-relative
    # resolved type for message/enum values)
    if map_field.map_value in SCALARS:
        return val_f.type_name == map_field.map_value
    if val_f.type_name in SCALARS:
        return False
    return rel_of(entry_schema, val_f.resolved) == \
        rel_of(map_schema, map_field.resolved) \
        and not val_f.resolved.startswith("!") \
        and not map_field.resolved.startswith("!")


def compare_field_type(rep, old_s, new_s, om, nm, of, nf):
    subj = f"{nm.fq}.{nf.name}"
    # map handling
    if of.is_map or nf.is_map:
        rep.tick()
        if of.is_map and nf.is_map:
            if of.map_key != nf.map_key:
                og = next((g for g, m in WIRE_GROUPS.items() if of.map_key in m), "?")
                ng = next((g for g, m in WIRE_GROUPS.items() if nf.map_key in m), "?")
                sev = "warning" if og == ng else "breaking"
                rep.add("MAP_TYPE_CHANGED", subj,
                        f"map key type changed {of.map_key} -> {nf.map_key} in {nm.fq}",
                        severity=sev)
            # value comparison via synthetic fields
            ov = Field(name=of.name, number=of.number, type_name=of.map_value)
            ov.resolved = of.resolved
            nv = Field(name=nf.name, number=nf.number, type_name=nf.map_value)
            nv.resolved = nf.resolved
            compare_scalar_type(rep, old_s, new_s, subj, ov, nv, map_value=True)
            return
        # map <-> non-map: only a repeated message with the exact map
        # entry shape (key = 1, value = 2, matching key/value types,
        # singular, no oneof) is wire-compatible; anything else breaks.
        map_f, other = (of, nf) if of.is_map else (nf, of)
        map_schema = old_s if of.is_map else new_s
        other_schema = new_s if of.is_map else old_s
        if other.label == "repeated" and _is_map_entry(
                other_schema, other, map_schema, map_f):
            rep.add("MAP_ENTRY_CARDINALITY", subj,
                    f"map <-> repeated entry message for field {nf.name} in {nm.fq}: wire compatible, JSON/source shape changes")
        else:
            rep.add("MAP_TYPE_CHANGED", subj,
                    f"map field {of.name} changed to/from a non-map type in {nm.fq} "
                    "that is not a repeated message with the exact map-entry "
                    "shape (key = 1, value = 2, matching types)")
        return
    compare_scalar_type(rep, old_s, new_s, subj, of, nf)


def compare_scalar_type(rep, old_s, new_s, subj, of, nf, map_value=False):
    rep.tick()
    og, okind = wire_group(old_s, of)
    ng, nkind = wire_group(new_s, nf)
    ot, nt = of.type_name, nf.type_name
    orel, nrel = rel_of(old_s, of.resolved), rel_of(new_s, nf.resolved)
    if orel == nrel and (ot == nt or okind == nkind):
        return
    if "unresolved" in (okind, nkind) and orel != nrel:
        rep.add("MESSAGE_TYPE_CHANGED", subj,
                f"type changed {orel} -> {nrel}: unresolved/imported types "
                "with different names cannot be proven compatible")
        return
    if okind in ("message", "enum") and okind == nkind and orel == nrel \
            and of.resolved.lstrip("!#") == nf.resolved.lstrip("!#") or \
            (okind in ("message", "enum") and okind == nkind and orel == nrel
             and old_s.package != new_s.package):
        return
    if okind == "enum" and nkind == "enum":
        rep.add("ENUM_TYPE_CHANGED", subj,
                f"enum type changed {orel} -> {nrel}")
        return
    if okind == "message" and nkind == "message":
        rep.add("MESSAGE_TYPE_CHANGED", subj,
                f"message type changed {orel} -> {nrel}")
        return
    if {okind, nkind} == {"message", "scalar"} and "string" in (ot, nt):
        rep.add("MESSAGE_TYPE_CHANGED", subj,
                f"message type changed {orel} -> {nrel}: message<->string "
                "breaks parsing and JSON shape")
        return
    if og != ng:
        rep.add("TYPE_CHANGED_WIRE_INCOMPATIBLE", subj,
                f"type changed {ot or orel} -> {nt or nrel}: different wire groups ({og} -> {ng})")
        return
    # same wire group, different type: warning with specifics
    detail = f"type changed {ot or orel} -> {nt or nrel} within wire group {og}"
    if {ot, nt} == {"string", "bytes"}:
        detail += "; string<->bytes changes UTF-8 validation and JSON encoding"
    elif okind == "enum" or nkind == "enum":
        detail += "; enum<->integer changes JSON name rendering and unknown-value handling"
    elif okind == "message" or nkind == "message":
        detail += "; message<->bytes changes parsing/JSON shape"
    elif ot in ("int64", "uint64", "sint64") and nt in ("int32", "uint32", "sint32"):
        detail += "; narrowing may truncate existing values"
    elif ot.startswith("uint") != nt.startswith("uint") and "int" in ot and "int" in nt:
        detail += "; sign change reinterprets large values"
    elif ot in ("float", "double") or nt in ("float", "double"):
        detail += "; float<->fixed reinterprets the same bits"
    rep.add("TYPE_CHANGED_WIRE_COMPATIBLE", subj, detail)


def ranges_covered(old_ranges, new_ranges):
    """Return list of old (lo,hi) parts not covered by new ranges."""
    uncovered = []
    merged = []
    for lo, hi in sorted(new_ranges):
        if merged and lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    for lo, hi in old_ranges:
        cur = lo
        for mlo, mhi in merged:
            if mhi < cur:
                continue
            if mlo > cur:
                uncovered.append((cur, min(hi, mlo - 1)))
            cur = max(cur, mhi + 1)
            if cur > hi:
                break
        if cur <= hi:
            uncovered.append((cur, hi))
    return uncovered


def effective_packed(schema, f):
    """Effective packed encoding: explicit option wins; otherwise proto3
    repeated packable fields are packed, everything else is not."""
    if f.packed is not None:
        return f.packed
    return (schema.syntax or "proto2") == "proto3" \
        and f.label == "repeated" \
        and (f.type_name in PACKABLE or f.resolved in schema.enums)


def compare_message(rep, old_s, new_s, om, nm, pol):
    new_by_num = {}
    new_by_name = {}
    for f in nm.fields:
        new_by_num.setdefault(f.number, f)
        new_by_name.setdefault(f.name, f)
    old_nums = {f.number for f in om.fields}
    old_names = {f.name for f in om.fields}
    matched_new = set()
    for of in om.fields:
        rep.tick()
        nf_num = new_by_num.get(of.number)
        nf_name = new_by_name.get(of.name)
        if nf_name is not None and nf_name.number != of.number:
            rep.add("FIELD_NUMBER_CHANGED", f"{nm.fq}.{of.name}",
                    f"field {of.name} in {nm.fq} changed number {of.number} -> {nf_name.number}")
            matched_new.add(id(nf_name))
            if nf_num is not None and nf_num is not nf_name:
                matched_new.add(id(nf_num))
            continue
        if nf_num is None:
            # removed
            num_res = in_ranges(of.number, nm.reserved_ranges)
            name_res = of.name in nm.reserved_names
            if num_res and name_res:
                rep.add("FIELD_REMOVED_RESERVED", f"{om.fq}.{of.name}",
                        f"field {of.name} ({of.number}) removed from {om.fq} with number and name reserved")
            else:
                sev = "breaking" if pol["require_reserved_on_removal"] else "warning"
                missing = []
                if not num_res:
                    missing.append("number")
                if not name_res:
                    missing.append("name")
                rep.add("FIELD_REMOVED_UNRESERVED", f"{om.fq}.{of.name}",
                        f"field {of.name} ({of.number}) removed from {om.fq} without reserving its {' and '.join(missing)}",
                        severity=sev)
            continue
        nf = nf_num
        matched_new.add(id(nf))
        subj = f"{nm.fq}.{nf.name}"
        if nf.name != of.name:
            # number kept, name changed: rename (or reuse if type also changed)
            type_differs = (of.is_map != nf.is_map
                            or (of.is_map and (of.map_key, rel_of(old_s, of.resolved))
                                != (nf.map_key, rel_of(new_s, nf.resolved)))
                            or (not of.is_map
                                and rel_of(old_s, of.resolved) != rel_of(new_s, nf.resolved)))
            if type_differs:
                rep.add("FIELD_NUMBER_REUSED", subj,
                        f"field number {of.number} in {nm.fq} reused: {of.name} -> {nf.name} with a different type")
            else:
                json_preserved = of.effective_json_name() == nf.effective_json_name()
                sev = pol["treat_rename_as"]
                if sev == "info":
                    sev = "warning"
                if json_preserved and sev == "breaking":
                    sev = "warning"
                rep.add("FIELD_RENAMED", subj,
                        f"field {of.name} renamed to {nf.name} in {nm.fq}"
                        + ("; json_name preserved" if json_preserved
                           else "; json_name changes too"),
                        severity=sev)
        compare_field_type(rep, old_s, new_s, om, nm, of, nf)
        # cardinality / labels
        rep.tick()
        o_rep = of.label == "repeated" or of.is_map
        n_rep = nf.label == "repeated" or nf.is_map
        if o_rep != n_rep and not (of.is_map or nf.is_map):
            rep.add("CARDINALITY_CHANGED", subj,
                    f"field {nf.name} in {nm.fq} changed repeated<->singular")
        if of.label != "required" and nf.label == "required":
            rep.add("LABEL_REQUIRED_ADDED", subj,
                    f"field {nf.name} in {nm.fq} became required")
        if of.label == "required" and nf.label != "required":
            rep.add("LABEL_REQUIRED_REMOVED", subj,
                    f"field {nf.name} in {nm.fq} is no longer required")
        # presence: proto3 explicit optional
        o_pres = of.explicit_optional or (old_s.syntax or "proto2") == "proto2"
        n_pres = nf.explicit_optional or (new_s.syntax or "proto2") == "proto2"
        if (old_s.syntax or "proto2") == (new_s.syntax or "proto2") == "proto3" \
                and of.explicit_optional != nf.explicit_optional \
                and of.oneof is None and nf.oneof is None \
                and not of.is_map and not nf.is_map \
                and of.label != "repeated" and nf.label != "repeated":
            rep.add("PRESENCE_CHANGED", subj,
                    f"field {nf.name} in {nm.fq} changed explicit presence (proto3 optional)")
        if of.label == "repeated" and nf.label == "repeated" \
                and effective_packed(old_s, of) != effective_packed(new_s, nf):
            rep.add("PACKED_CHANGED", subj,
                    f"field {nf.name} in {nm.fq} toggled packed encoding")
        # json_name (only when not already a rename finding covering it)
        if of.name == nf.name and of.effective_json_name() != nf.effective_json_name():
            rep.add("JSON_NAME_CHANGED", subj,
                    f"json_name of {nf.name} in {nm.fq} changed {of.effective_json_name()} -> {nf.effective_json_name()}")
        # oneof membership
        if of.oneof != nf.oneof:
            rep.add("FIELD_ONEOF_CHANGED", subj,
                    f"field {nf.name} in {nm.fq} moved oneof membership ({of.oneof or 'none'} -> {nf.oneof or 'none'})")
        # default / deprecated
        if normalize_default(of) != normalize_default(nf) \
                and (old_s.syntax or "proto2") == "proto2":
            rep.add("DEFAULT_CHANGED", subj,
                    f"default of field {nf.name} in {nm.fq} changed")
        if of.deprecated != nf.deprecated:
            rep.add("DEPRECATED_CHANGED", subj,
                    f"field {nf.name} in {nm.fq} deprecated marking changed")
        _compare_standard_options(
            rep, subj, of.options, nf.options, FIELD_OPTION_SPECS,
            f"field {nf.name} in {nm.fq}")
    # added fields
    for nf in nm.fields:
        if id(nf) in matched_new:
            continue
        rep.tick()
        subj = f"{nm.fq}.{nf.name}"
        if in_ranges(nf.number, om.reserved_ranges):
            rep.add("RESERVED_NUMBER_REUSED", subj,
                    f"new field {nf.name} uses number {nf.number} reserved in old {om.fq}")
        elif nf.name in om.reserved_names:
            rep.add("RESERVED_NAME_REUSED", subj,
                    f"new field {nf.name} uses a name reserved in old {om.fq}")
        elif nf.label == "required":
            rep.add("REQUIRED_FIELD_ADDED", subj,
                    f"new required field {nf.name} added to {nm.fq}")
        else:
            rep.add("FIELD_ADDED", subj,
                    f"field {nf.name} ({nf.number}) added to {nm.fq}")
    # reservations dropped
    for lo, hi in ranges_covered(om.reserved_ranges, nm.reserved_ranges):
        rep.tick()
        rep.add("RESERVED_RANGE_REMOVED",
                f"{nm.fq}.reserved_{_range_part(lo, hi)}",
                f"reserved range {lo} to {hi} in {om.fq} is no longer reserved")
    for name in om.reserved_names:
        rep.tick()
        if name not in nm.reserved_names:
            rep.add("RESERVED_NAME_REMOVED", f"{nm.fq}.reserved_name_{_encode_subject(name)}",
                    f"reserved name {name} in {om.fq} is no longer reserved")
    # oneofs removed/added
    for oname in om.oneofs:
        rep.tick()
        if oname not in nm.oneofs:
            still = [f for f in nm.fields
                     if f.name in {x.name for x in om.fields if x.oneof == oname}]
            if still:
                rep.add("ONEOF_REMOVED", f"{nm.fq}.{oname}",
                        f"oneof {oname} removed from {nm.fq} while its fields remain")
    for oname in nm.oneofs:
        if oname not in om.oneofs and not any(
                f.oneof == oname and f.name in old_names for f in nm.fields):
            rep.add("ONEOF_ADDED", f"{nm.fq}.{oname}",
                    f"oneof {oname} added to {nm.fq}")
    if om.deprecated != nm.deprecated:
        rep.add("DEPRECATED_CHANGED", nm.fq,
                f"message {nm.fq} deprecated marking changed")
    _compare_standard_options(
        rep, nm.fq, om.options, nm.options, MESSAGE_OPTION_SPECS,
        f"message {nm.fq}")
    # extensions ranges shrunk
    for lo, hi in ranges_covered(om.extensions_ranges, nm.extensions_ranges):
        rep.add("EXTENSIONS_RANGE_REMOVED",
                f"{nm.fq}.extensions_{_range_part(lo, hi)}",
                f"extensions range {lo} to {hi} shrunk in {nm.fq}")
    # Extensions verification is compared over the overlap of the old
    # and new ranges, not only over identically-spelled ranges:
    # splitting, merging, or resizing a range must not hide a
    # DECLARATION <-> UNVERIFIED change on the numbers present on
    # both sides. Non-overlapping parts keep their existing behavior
    # (shrunk parts warn as EXTENSIONS_RANGE_REMOVED above, added
    # parts are silent). Adjacent overlap segments with the same
    # old -> new values merge into one finding whose subject names
    # the maximal changed region, so each finding is unique and
    # individually waivable; an unchanged identical range keeps its
    # historical subject.
    _ver_name, _ver_default, _ver_check, _ver_sev = \
        EXTENSIONS_OPTION_SPECS[0]

    def _ext_verification_ranges(m):
        out = []
        for (lo, hi), opts in zip(m.extensions_ranges,
                                  m.extensions_options):
            if lo > hi:
                continue  # empty range: validation already flags it
            clean = {k: v for k, v in opts.items()
                     if not k.startswith("_")}
            out.append((lo, hi, _effective_option(
                clean, _ver_name, _ver_default)))
        return out

    def _verification_at(ranges, num):
        # First declared covering range wins (overlapping ranges on
        # one side are a validation finding, but comparison must
        # still be deterministic).
        for lo, hi, ver in ranges:
            if lo <= num <= hi:
                return ver
        return None

    old_ext = _ext_verification_ranges(om)
    new_ext = _ext_verification_ranges(nm)
    points = sorted({p for lo, hi, _ver in old_ext + new_ext
                     for p in (lo, hi + 1)})
    regions = []  # [lo, hi, old_verification, new_verification]
    for start, nxt in zip(points, points[1:]):
        ov = _verification_at(old_ext, start)
        nv = _verification_at(new_ext, start)
        if ov is None or nv is None:
            continue
        if regions and regions[-1][1] == start - 1 \
                and regions[-1][2:] == [ov, nv]:
            regions[-1][1] = nxt - 1
        else:
            regions.append([start, nxt - 1, ov, nv])
    for lo, hi, ov, nv in regions:
        rep.tick()
        if ov != nv:
            rep.add(_ver_check,
                    f"{nm.fq}.extensions_{_range_part(lo, hi)}"
                    f".option_{_ver_name}",
                    f"option {_ver_name} on extensions range {lo} to "
                    f"{hi} in {nm.fq} changed {ov} -> {nv}",
                    severity=_ver_sev)


def compare_enum(rep, old_s, new_s, oe, ne, pol):
    """Enum identity is by name first (aliases share a number, so a
    number-first match misreads an alias reorder as a rename), then by
    number for renames/removals of names that no longer exist."""
    new_by_name = {}
    for v in ne.values:
        new_by_name.setdefault(v["name"], v)
    old_names = {v["name"] for v in oe.values}
    new_numbers = {v["number"] for v in ne.values}
    matched = set()

    def compare_value_options(ov, nv):
        if ov.get("deprecated") != nv.get("deprecated"):
            rep.add("DEPRECATED_CHANGED", f"{ne.fq}.{nv['name']}",
                    f"enum value {nv['name']} in {ne.fq} deprecated marking changed")
        _compare_standard_options(
            rep, f"{ne.fq}.{nv['name']}", ov.get("options", {}),
            nv.get("options", {}), ENUM_VALUE_OPTION_SPECS,
            f"enum value {nv['name']} in {ne.fq}")

    def removal(ov, alias):
        # An alias removal can never be fully reserved: reserving the
        # number would overlap the surviving alias (ENUM_RESERVED_
        # OVERLAP in validation), and reserving only the name is not
        # a full reservation. It therefore stays ENUM_VALUE_REMOVED
        # (breaking under the default policy, waivable) even when
        # the removed alias name is reserved.
        if in_ranges(ov["number"], ne.reserved_ranges) \
                and ov["name"] in ne.reserved_names:
            rep.add("ENUM_VALUE_REMOVED_RESERVED", f"{oe.fq}.{ov['name']}",
                    f"enum {'alias ' if alias else 'value '}{ov['name']} removed from {oe.fq} with number and name reserved")
        else:
            sev = "breaking" if pol["require_reserved_on_removal"] else "warning"
            rep.add("ENUM_VALUE_REMOVED", f"{oe.fq}.{ov['name']}",
                    f"enum {'alias ' if alias else 'value '}{ov['name']} ({ov['number']}) removed from {oe.fq} without full reservation",
                    severity=sev)

    # pass 1: names that survive (number change, option changes)
    remaining_old = []
    for ov in oe.values:
        rep.tick()
        nv = new_by_name.get(ov["name"])
        if nv is None:
            remaining_old.append(ov)
            continue
        matched.add(id(nv))
        if nv["number"] != ov["number"]:
            rep.add("ENUM_VALUE_NUMBER_CHANGED", f"{ne.fq}.{ov['name']}",
                    f"enum value {ov['name']} in {ne.fq} changed number {ov['number']} -> {nv['number']}")
            continue
        compare_value_options(ov, nv)
    # pass 2: vanished names -- rename to a brand-new name at the same
    # number, alias removal (number lives on under a surviving name),
    # or plain removal. Each new value is claimed at most once, so
    # A=1,B=1 -> C=1 is one rename plus one alias removal, never two
    # renames to the same subject.
    for ov in remaining_old:
        rep.tick()
        cand = next((v for v in ne.values
                     if v["number"] == ov["number"]
                     and id(v) not in matched
                     and v["name"] not in old_names), None)
        if cand is not None:
            matched.add(id(cand))
            sev = pol["treat_rename_as"]
            if sev == "info":
                sev = "warning"
            rep.add("ENUM_VALUE_RENAMED", f"{ne.fq}.{cand['name']}",
                    f"enum value {ov['name']} renamed to {cand['name']} in {ne.fq}",
                    severity=sev)
            compare_value_options(ov, cand)
        elif ov["number"] in new_numbers:
            removal(ov, alias=True)
        else:
            removal(ov, alias=False)
    for nv in ne.values:
        if id(nv) in matched:
            continue
        rep.tick()
        subj = f"{ne.fq}.{nv['name']}"
        if in_ranges(nv["number"], oe.reserved_ranges) \
                or nv["name"] in oe.reserved_names:
            rep.add("ENUM_RESERVED_REUSED", subj,
                    f"new enum value {nv['name']} reuses a reservation from old {oe.fq}")
        else:
            rep.add("ENUM_VALUE_ADDED", subj,
                    f"enum value {nv['name']} ({nv['number']}) added to {ne.fq}")
    # canonical (first-declared) alias name per number: reordering
    # aliases, or prepending a new alias, changes the name JSON/text
    # rendering uses even though every name still exists.
    def canonical_names(values):
        out = {}
        for v in values:
            out.setdefault(v["number"], v["name"])
        return out
    old_canon = canonical_names(oe.values)
    new_canon = canonical_names(ne.values)
    for num in sorted(set(old_canon) & set(new_canon)):
        rep.tick()
        if old_canon[num] != new_canon[num] \
                and new_by_name.get(old_canon[num], {}).get("number") == num:
            rep.add("ENUM_ALIAS_ORDER_CHANGED",
                    f"{ne.fq}.alias_{_num_part(num)}",
                    f"canonical name for enum number {num} in {ne.fq} "
                    f"changed {old_canon[num]} -> {new_canon[num]} "
                    "because aliases were reordered or a new alias "
                    "was declared first; JSON/text rendering may use "
                    "the other name")
    for lo, hi in ranges_covered(oe.reserved_ranges, ne.reserved_ranges):
        rep.add("ENUM_RESERVED_REMOVED",
                f"{ne.fq}.reserved_{_range_part(lo, hi)}",
                f"enum reserved range {lo} to {hi} in {oe.fq} is no longer reserved")
    for name in oe.reserved_names:
        if name not in ne.reserved_names:
            rep.add("ENUM_RESERVED_REMOVED", f"{ne.fq}.reserved_name_{_encode_subject(name)}",
                    f"enum reserved name {name} in {oe.fq} is no longer reserved")
    if oe.deprecated != ne.deprecated:
        rep.add("DEPRECATED_CHANGED", ne.fq,
                f"enum {ne.fq} deprecated marking changed")
    if oe.allow_alias and not ne.allow_alias:
        rep.add("ALLOW_ALIAS_REMOVED", ne.fq,
                f"allow_alias removed from enum {ne.fq}")
    _compare_standard_options(
        rep, ne.fq, oe.options, ne.options, ENUM_OPTION_SPECS,
        f"enum {ne.fq}")


def compare_service(rep, old_s, new_s, osvc, nsvc, pol):
    if osvc.deprecated != nsvc.deprecated:
        rep.add("DEPRECATED_CHANGED", nsvc.fq,
                f"service {nsvc.fq} deprecated marking changed")
    new_by_name = {r["name"]: r for r in nsvc.rpcs}
    matched = set()
    for orpc in osvc.rpcs:
        rep.tick()
        nrpc = new_by_name.get(orpc["name"])
        if nrpc is None:
            rep.add("RPC_REMOVED", f"{osvc.fq}.{orpc['name']}",
                    f"rpc {orpc['name']} removed from {osvc.fq}")
            continue
        matched.add(id(nrpc))
        subj = f"{nsvc.fq}.{nrpc['name']}"
        if rel_of(old_s, orpc["request_resolved"]) != rel_of(new_s, nrpc["request_resolved"]) \
                or rel_of(old_s, orpc["response_resolved"]) != rel_of(new_s, nrpc["response_resolved"]):
            rep.add("RPC_TYPE_CHANGED", subj,
                    f"rpc {nrpc['name']} in {nsvc.fq} changed request/response type")
        if orpc["request_stream"] != nrpc["request_stream"] \
                or orpc["response_stream"] != nrpc["response_stream"]:
            rep.add("RPC_STREAMING_CHANGED", subj,
                    f"rpc {nrpc['name']} in {nsvc.fq} changed streaming mode")
        if orpc.get("deprecated") != nrpc.get("deprecated"):
            rep.add("DEPRECATED_CHANGED", subj,
                    f"rpc {nrpc['name']} in {nsvc.fq} deprecated marking changed")
        _compare_standard_options(
            rep, subj, orpc.get("options", {}), nrpc.get("options", {}),
            METHOD_OPTION_SPECS, f"rpc {nrpc['name']} in {nsvc.fq}")
    removed = [r for r in osvc.rpcs if r["name"] not in new_by_name]
    for nrpc in nsvc.rpcs:
        if id(nrpc) in matched:
            continue
        rep.tick()
        cand = [r for r in removed
                if rel_of(old_s, r["request_resolved"]) == rel_of(new_s, nrpc["request_resolved"])
                and rel_of(old_s, r["response_resolved"]) == rel_of(new_s, nrpc["response_resolved"])
                and r["request_stream"] == nrpc["request_stream"]
                and r["response_stream"] == nrpc["response_stream"]]
        if cand:
            rep.add("RPC_RENAME_CANDIDATE", f"{nsvc.fq}.{nrpc['name']}",
                    f"rpc {cand[0]['name']} may have been renamed to {nrpc['name']} in {nsvc.fq}")
        else:
            rep.add("RPC_ADDED", f"{nsvc.fq}.{nrpc['name']}",
                    f"rpc {nrpc['name']} added to {nsvc.fq}")


def shape_of_message(m):
    return sorted((f.number, f.type_name or f.map_key, f.label) for f in m.fields)


def shape_of_enum(e):
    return sorted(v["number"] for v in e.values)


def compare_schemas(rep, old_s, new_s, pol):
    rep.tick(3)
    if (old_s.syntax or "proto2") != (new_s.syntax or "proto2"):
        rep.add("SYNTAX_CHANGED", new_s.package or "file",
                f"syntax changed {old_s.syntax or 'proto2'} -> {new_s.syntax or 'proto2'}")
    if old_s.package != new_s.package:
        rep.add("PACKAGE_CHANGED", new_s.package or old_s.package or "file",
                f"package changed '{old_s.package or '(none)'}' -> '{new_s.package or '(none)'}'")
    # standard file options (generated-code namespace / codegen behaviour)
    old_opts = {n: (k, v) for n, k, v in old_s.file_options}
    new_opts = {n: (k, v) for n, k, v in new_s.file_options}
    for oname in sorted(set(old_opts) | set(new_opts)):
        rep.tick()
        if old_opts.get(oname) == new_opts.get(oname):
            continue
        def _fmt(opt):
            return "(unset)" if opt is None else str(opt[1])
        sev = "breaking" if oname in FILE_OPTION_NAMESPACE else "warning"
        base = f"{new_s.package}.{oname}" if new_s.package else oname
        rep.add("FILE_OPTION_CHANGED", base,
                f"file option {oname} changed {_fmt(old_opts.get(oname))} -> {_fmt(new_opts.get(oname))}",
                severity=sev)
    for imp in old_s.imports:
        rep.tick()
        if imp not in new_s.imports:
            rep.add("IMPORT_REMOVED", _encode_subject(imp),
                    f"import {imp} removed")
        elif old_s.import_modifiers.get(imp, "") != \
                new_s.import_modifiers.get(imp, ""):
            rep.add("IMPORT_MODIFIER_CHANGED", _encode_subject(imp),
                    f"import {imp} modifier changed "
                    f"'{old_s.import_modifiers.get(imp) or '(none)'}' -> "
                    f"'{new_s.import_modifiers.get(imp) or '(none)'}'")
    if old_s.imports or new_s.imports:
        rep.add("IMPORTS_NOT_RESOLVED", new_s.package or "file",
                "imports recorded but not resolved; imported types checked by name only")
    # index by relative name
    def index(table, s):
        return {s.rel(fq): obj for fq, obj in table.items()}
    om, nm_ = index(old_s.messages, old_s), index(new_s.messages, new_s)
    oe, ne = index(old_s.enums, old_s), index(new_s.enums, new_s)
    osv, nsv = index(old_s.services, old_s), index(new_s.services, new_s)
    removed_msgs = [k for k in om if k not in nm_]
    added_msgs = [k for k in nm_ if k not in om]
    for rel in sorted(set(om) | set(nm_) | set(oe) | set(ne)):
        rep.tick()
        in_om, in_nm, in_oe, in_ne = rel in om, rel in nm_, rel in oe, rel in ne
        if (in_om and in_ne) or (in_oe and in_nm):
            subj = (nm_.get(rel) or ne.get(rel)).fq
            rep.add("TYPE_KIND_CHANGED", subj,
                    f"type {rel} changed kind between message and enum")
            continue
        if in_om and in_nm:
            compare_message(rep, old_s, new_s, om[rel], nm_[rel], pol)
        elif in_om and not in_ne:
            rep.add("MESSAGE_REMOVED", om[rel].fq,
                    f"message {om[rel].fq} removed")
            cand = [a for a in added_msgs
                    if shape_of_message(nm_[a]) == shape_of_message(om[rel])
                    and om[rel].fields]
            if cand:
                rep.add("TYPE_RENAME_CANDIDATE",
                        f"{nm_[cand[0]].fq}.rename_of_{_encode_subject(rel)}",
                        f"message {om[rel].fq} may have been renamed to {nm_[cand[0]].fq} (same field shape)")
        elif in_nm and not in_oe:
            rep.add("MESSAGE_ADDED", nm_[rel].fq,
                    f"message {nm_[rel].fq} added")
        if in_oe and in_ne:
            compare_enum(rep, old_s, new_s, oe[rel], ne[rel], pol)
        elif in_oe and not in_nm:
            rep.add("ENUM_REMOVED", oe[rel].fq, f"enum {oe[rel].fq} removed")
            cand = [a for a in ne if a not in oe
                    and shape_of_enum(ne[a]) == shape_of_enum(oe[rel])
                    and oe[rel].values]
            if cand:
                rep.add("TYPE_RENAME_CANDIDATE",
                        f"{ne[cand[0]].fq}.rename_of_{_encode_subject(rel)}",
                        f"enum {oe[rel].fq} may have been renamed to {ne[cand[0]].fq} (same value numbers)")
        elif in_ne and not in_om:
            rep.add("ENUM_ADDED", ne[rel].fq, f"enum {ne[rel].fq} added")
    for rel in sorted(set(osv) | set(nsv)):
        rep.tick()
        if rel in osv and rel in nsv:
            compare_service(rep, old_s, new_s, osv[rel], nsv[rel], pol)
        elif rel in osv:
            rep.add("SERVICE_REMOVED", osv[rel].fq,
                    f"service {osv[rel].fq} removed")
            def sig(svc, s):
                return sorted((r["name"], s.rel(r["request_resolved"].lstrip("!#")),
                               s.rel(r["response_resolved"].lstrip("!#")))
                              for r in svc.rpcs)
            cand = [a for a in nsv if a not in osv
                    and sig(nsv[a], new_s) == sig(osv[rel], old_s)
                    and osv[rel].rpcs]
            if cand:
                rep.add("TYPE_RENAME_CANDIDATE",
                        f"{nsv[cand[0]].fq}.rename_of_{_encode_subject(rel)}",
                        f"service {osv[rel].fq} may have been renamed to {nsv[cand[0]].fq} (same rpc signatures)")
        else:
            rep.add("SERVICE_ADDED", nsv[rel].fq,
                    f"service {nsv[rel].fq} added")


def counts(old_s, new_s):
    def c(s):
        return {
            "messages": len(s.messages),
            "fields": sum(len(m.fields) for m in s.messages.values()),
            "enums": len(s.enums),
            "enum_values": sum(len(e.values) for e in s.enums.values()),
            "services": len(s.services),
            "rpcs": sum(len(v.rpcs) for v in s.services.values()),
        }
    common_m = len({old_s.rel(k) for k in old_s.messages}
                   & {new_s.rel(k) for k in new_s.messages}) if new_s else 0
    return {"old": c(old_s), "new": c(new_s) if new_s else None,
            "messages_compared": common_m}


# --------------------------------------------------------------- fingerprint
def _merge_ranges(ranges):
    """Merge overlapping/adjacent ranges: reserved 2 to 3, 2, 3 and
    2 to 4 written as 2, 3, 4 all canonicalize identically."""
    merged = []
    for lo, hi in sorted(ranges):
        if merged and lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return [list(r) for r in merged]


def _effective_options(options, specs):
    """{option name: effective value} for a spec list: an option
    written explicitly at its descriptor default canonicalizes the
    same as unset, and any real change changes the fingerprint."""
    return {name: _effective_option(options, name, default)
            for name, default, _check, _sev in specs}


def canonical(schema):
    msgs = []
    for m in schema.messages.values():
        fields = []
        for f in m.fields:
            nd = normalize_default(f)
            fields.append({
                "name": f.name, "number": f.number, "label": f.label,
                "explicit_optional": f.explicit_optional,
                "type": (f"map<{f.map_key},{schema.rel(f.resolved.lstrip('!#'))}>"
                         if f.is_map else schema.rel(f.resolved.lstrip("!#"))),
                # effective json_name only: pinning json_name to the
                # implicit value is not a semantic change
                "json_name": f.effective_json_name(),
                # effective packed: explicit packed=true in proto3 is
                # the implicit default, not a semantic change
                "packed": effective_packed(schema, f),
                "deprecated": f.deprecated,
                "default": list(nd) if nd else None,
                "oneof": f.oneof,
                # effective standard options (ctype/jstype/lazy/
                # unverified_lazy/weak/debug_redact/retention)
                "options": _effective_options(f.options,
                                              FIELD_OPTION_SPECS),
            })
        # extensions verification, merged per effective value so a
        # range split/merge spelling does not change the fingerprint
        ext_by_verification = {}
        for (lo, hi), opts in zip(m.extensions_ranges,
                                  m.extensions_options):
            ver = _effective_option(
                {k: v for k, v in opts.items()
                 if not k.startswith("_")},
                "verification", "DECLARATION")
            ext_by_verification.setdefault(ver, []).append((lo, hi))
        msgs.append({
            "fq": m.fq,
            "deprecated": m.deprecated,
            # effective message options (message_set_wire_format,
            # map_entry, no_standard_descriptor_accessor,
            # deprecated_legacy_json_field_conflicts)
            "options": _effective_options(m.options, MESSAGE_OPTION_SPECS),
            "fields": sorted(fields, key=lambda x: (x["number"], x["name"])),
            "reserved_ranges": _merge_ranges(m.reserved_ranges),
            "reserved_names": sorted(set(m.reserved_names)),
            "oneofs": sorted(m.oneofs),
            "extensions_ranges": _merge_ranges(m.extensions_ranges),
            "extensions_verification": {
                ver: _merge_ranges(ranges)
                for ver, ranges in sorted(ext_by_verification.items())},
        })
    # Enum values stay in declaration order: the first value and the
    # first-declared (canonical) alias name per number are semantic,
    # so reordering values or aliases changes the fingerprint even
    # though field/type reordering does not.
    enums = [{
        "fq": e.fq, "allow_alias": e.allow_alias, "deprecated": e.deprecated,
        "options": _effective_options(e.options, ENUM_OPTION_SPECS),
        "values": [{"name": v["name"], "number": v["number"],
                    "deprecated": v["deprecated"],
                    "options": _effective_options(
                        v.get("options", {}), ENUM_VALUE_OPTION_SPECS)}
                   for v in e.values],
        "reserved_ranges": _merge_ranges(e.reserved_ranges),
        "reserved_names": sorted(set(e.reserved_names)),
    } for e in schema.enums.values()]
    services = [{
        "fq": s.fq, "deprecated": s.deprecated,
        "rpcs": sorted(({"name": r["name"],
                         "request": schema.rel(r["request_resolved"].lstrip("!#")),
                         "response": schema.rel(r["response_resolved"].lstrip("!#")),
                         "request_stream": r["request_stream"],
                         "response_stream": r["response_stream"],
                         "deprecated": bool(r.get("deprecated")),
                         "options": _effective_options(
                             r.get("options", {}), METHOD_OPTION_SPECS)}
                        for r in s.rpcs), key=lambda x: x["name"]),
    } for s in schema.services.values()]
    return {
        "syntax": schema.syntax or "proto2",
        "package": schema.package,
        "imports": sorted([imp, schema.import_modifiers.get(imp, "")]
                           for imp in schema.imports),
        "file_options": sorted([n, k, str(v)]
                                for n, k, v in schema.file_options),
        "messages": sorted(msgs, key=lambda x: x["fq"]),
        "enums": sorted(enums, key=lambda x: x["fq"]),
        "services": sorted(services, key=lambda x: x["fq"]),
    }


def fingerprint(schema, salt=""):
    blob = json.dumps(canonical(schema), sort_keys=True,
                      separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256((salt + "\x00" + blob).encode()).hexdigest()


# ------------------------------------------------------------------- masking
def collect_identifiers(schemas, pol=None, paths=()):
    """Every user identifier that could appear in a report, including
    referenced-but-undefined type names (field/map/rpc types as written
    and as resolved guesses), file-option values, and waiver text."""
    idents = set()

    def add(value):
        if value is None:
            return
        text = str(value)
        if not text:
            return
        idents.add(text)
        for part in re.findall(r"[^\W]+", text, flags=re.UNICODE):
            idents.add(part)

    def add_option_names(options):
        # Standard option names are public vocabulary; unknown bare
        # and parenthesized custom names are user identifiers and
        # appear in INVALID_OPTION_VALUE subjects/messages.
        for name in options:
            bare = name.strip("()")
            if bare not in STANDARD_OPTION_NAMES:
                add(bare)

    for s in schemas:
        if s is None:
            continue
        add(s.package)
        add_option_names(s.file_option_names)
        for table in (s.messages, s.enums, s.services):
            for fq, obj in table.items():
                add(fq)
                add(obj.name)
        for dup in s.duplicates:
            add(dup)
        for m in s.messages.values():
            add_option_names(m.options)
            for oneof_opts in m.oneof_options.values():
                add_option_names(oneof_opts)
            for ext_opts in m.extensions_options:
                add_option_names(k for k in ext_opts
                                 if not k.startswith("_"))
            for oname in m.oneofs:
                add(oname)
            for rname in m.reserved_names:
                add(rname)
            for f in m.fields:
                add_option_names(f.options)
                if f.is_map:
                    add(_map_entry_name(f.name))
                add(f.name)
                add(f.effective_json_name())
                add(f.json_name)
                add(f"{m.fq}.{f.name}")
                add(f.oneof)
                if f.is_map:
                    if f.map_key not in SCALARS:
                        add(f.map_key)
                    add(f.map_value)
                elif f.type_name not in SCALARS:
                    add(f.type_name)
                resolved = f.resolved.lstrip("!#")
                if resolved not in SCALARS:
                    add(resolved)
                    add(s.rel(resolved))
                if f.default and f.default[0] in ("string", "ident"):
                    add(f.default[1])
        for e in s.enums.values():
            add_option_names(e.options)
            for rname in e.reserved_names:
                add(rname)
            for v in e.values:
                add_option_names(v.get("options", {}))
                add(v["name"])
                add(f"{e.fq}.{v['name']}")
        for svc in s.services.values():
            add_option_names(svc.options)
            for r in svc.rpcs:
                add_option_names(r.get("options", {}))
                add(r["name"])
                add(f"{svc.fq}.{r['name']}")
                for side in ("request", "response"):
                    add(r[side])
                    resolved = r[f"{side}_resolved"].lstrip("!#")
                    add(resolved)
                    add(s.rel(resolved))
        for imp in s.imports:
            add(imp)
        for _name, _kind, value in s.file_options:
            add(value)
    if pol:
        for w in pol.get("waivers", []):
            for k in ("subject", "approver", "requester", "reason"):
                add(w.get(k))
    for pth in paths:
        add(pth)
    return {i for i in idents if i}


_TOKEN_RE = re.compile(r"[^\W\d_][\w]*(?:[./-][\w]+)*", re.UNICODE)
_SEP_RE = re.compile(r"([./-])")


class Masker:
    """Single-pass token-based masking: O(text length), independent of
    how many identifiers were collected. Dotted names mask component by
    component (structure preserved); underscore-suffixed subject parts
    (reserved_name_<name>, <field>_<number>) mask the identifier span
    inside them."""

    def __init__(self, idents):
        self.salt = secrets.token_hex(16)
        self.mapping = {ident: self._pseudonym(ident) for ident in idents}

    def _pseudonym(self, ident):
        digest = hashlib.sha256(
            (self.salt + "\x00" + ident).encode()).hexdigest()[:12]
        return f"id_{digest}"

    def _mask_component(self, comp):
        if comp in self.mapping:
            return self.mapping[comp]
        if "_" not in comp:
            return comp
        parts = comp.split("_")
        out, i = [], 0
        while i < len(parts):
            matched = None
            for j in range(len(parts), i, -1):
                cand = "_".join(parts[i:j])
                if cand in self.mapping:
                    matched = (j, self.mapping[cand])
                    break
            if matched:
                out.append(matched[1])
                i = matched[0]
            else:
                out.append(parts[i])
                i += 1
        return "_".join(out)

    def _mask_token(self, token):
        if token in self.mapping and "/" not in token and "-" not in token:
            if "." in token:
                return ".".join(self._mask_component(part)
                                for part in token.split("."))
            return self.mapping[token]
        pieces = _SEP_RE.split(token)
        return "".join(piece if piece in (".", "/", "-")
                       else self._mask_component(piece)
                       for piece in pieces)

    def mask(self, text):
        if not isinstance(text, str):
            return text
        return _TOKEN_RE.sub(lambda m: self._mask_token(m.group(0)), text)

    def mask_obj(self, obj):
        if isinstance(obj, str):
            return self.mask(obj)
        if isinstance(obj, list):
            return [self.mask_obj(x) for x in obj]
        if isinstance(obj, dict):
            structural = {"severity", "category", "check", "verdict",
                          "masked", "hard_floor", "waived", "schema"}
            return {k: (v if k in structural else self.mask_obj(v))
                    for k, v in obj.items()}
        return obj


# -------------------------------------------------------------------- report
def finalize(rep, pol, as_of, disabled, overrides):
    # apply disabled (non-breaking only, enforced earlier) + escalations
    kept = []
    for f in rep.findings:
        if f["check"] in disabled:
            continue
        if f["check"] in overrides:
            f["severity"] = overrides[f["check"]]
        kept.append(f)
    rep.findings = kept
    apply_waivers(rep, pol, as_of)
    unwaived = [f for f in rep.findings if not f["waived"]]
    waived = [f for f in rep.findings if f["waived"]]
    has_breaking = any(f["severity"] == "breaking" for f in unwaived)
    has_warning = any(f["severity"] == "warning" for f in unwaived)
    if has_breaking or (pol["fail_on"] == "warning" and has_warning):
        verdict = "FAIL"
    elif waived:
        verdict = "PASS_WITH_WAIVERS"
    elif has_warning:
        verdict = "PASS_WITH_WARNINGS"
    else:
        verdict = "PASS"
    return verdict


def summary(rep):
    by_sev = {s: 0 for s in SEVERITIES}
    by_cat = {}
    for f in rep.findings:
        by_sev[f["severity"]] += 1
        by_cat[f["category"]] = by_cat.get(f["category"], 0) + 1
    return {"findings": len(rep.findings),
            "by_severity": by_sev, "by_category": by_cat,
            "waived": sum(1 for f in rep.findings if f["waived"]),
            "check_evaluations": rep.check_evaluations}


def remediation_plan(rep):
    rank = {"breaking": 0, "warning": 1, "info": 2}
    seen, plan = set(), []
    for f in sorted((x for x in rep.findings if not x["waived"]),
                    key=lambda x: (rank[x["severity"]], x["check"], x["subject"])):
        key = (f["check"], f["subject"], f["message"], f["severity"])
        if key in seen or f["severity"] == "info":
            continue
        seen.add(key)
        plan.append({"priority": len(plan) + 1, "severity": f["severity"],
                     "check": f["check"], "subject": f["subject"],
                     "action": f["remediation"]})
    return plan


def render_text(result):
    lines = [f"verdict: {result['verdict']}"]
    if result.get("old"):
        lines.append(f"old: {result['old']}")
    if result.get("new"):
        lines.append(f"new: {result['new']}")
    if result.get("file"):
        lines.append(f"file: {result['file']}")
    for k in ("fingerprint_old", "fingerprint_new", "fingerprint"):
        if result.get(k):
            lines.append(f"{k}: {result[k]}")
    c = result["counts"]
    lines.append(
        "counts: old messages={} fields={} enums={} enum_values={} "
        "services={} rpcs={}".format(
            c["old"]["messages"], c["old"]["fields"], c["old"]["enums"],
            c["old"]["enum_values"], c["old"]["services"], c["old"]["rpcs"]))
    if c.get("new"):
        lines.append(
            "counts: new messages={} fields={} enums={} enum_values={} "
            "services={} rpcs={} messages_compared={}".format(
                c["new"]["messages"], c["new"]["fields"], c["new"]["enums"],
                c["new"]["enum_values"], c["new"]["services"],
                c["new"]["rpcs"], c["messages_compared"]))
    s = result["summary"]
    lines.append(
        f"check_evaluations: {s['check_evaluations']} findings: {s['findings']} "
        f"(breaking={s['by_severity']['breaking']} "
        f"warning={s['by_severity']['warning']} "
        f"info={s['by_severity']['info']}) waived: {s['waived']}")
    if s["by_category"]:
        lines.append("by_category: " + " ".join(
            f"{k}={v}" for k, v in sorted(s["by_category"].items())))
    for f in result["findings"]:
        tag = " [waived]" if f["waived"] else ""
        hard = " [hard-floor]" if f["hard_floor"] else ""
        lines.append(f"- [{f['severity']}/{f['category']}] {f['check']} "
                     f"{f['subject']}: {f['message']}{tag}{hard}")
    if result["remediation_plan"]:
        lines.append("remediation plan:")
        for step in result["remediation_plan"]:
            lines.append(f"  {step['priority']}. [{step['severity']}] "
                         f"{step['check']} {step['subject']}: {step['action']}")
    return "\n".join(lines) + "\n"


def emit(result, fmt, masked, masker):
    if masked and masker is not None:
        result = masker.mask_obj(result)
        result["masked"] = True
    if fmt == "json":
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        sys.stdout.write(render_text(result))


# ----------------------------------------------------------------------- CLI
def parse_as_of(s):
    if s is None:
        return datetime.date.today()
    try:
        return parse_strict_date(s)
    except ValueError:
        raise InputError("--as-of must be YYYY-MM-DD")


def run_check(old_path, new_path, pol, as_of):
    old_s = load_schema(old_path)
    new_s = load_schema(new_path)
    rep = Report()
    disabled, overrides = policy_weakening_findings(rep, pol)
    validate_schema(rep, old_s, "old", pol)
    validate_schema(rep, new_s, "new", pol)
    compare_schemas(rep, old_s, new_s, pol)
    verdict = finalize(rep, pol, as_of, disabled, overrides)
    return old_s, new_s, rep, verdict


class _Parser(argparse.ArgumentParser):
    """ArgumentParser that never echoes user-supplied values in errors
    when --masked is present anywhere on the command line."""

    def __init__(self, *a, raw_argv=(), **kw):
        super().__init__(*a, **kw)
        self._raw_argv = raw_argv

    def error(self, message):
        if "--masked" in self._raw_argv:
            print("error: invalid arguments (details masked)",
                  file=sys.stderr)
            raise SystemExit(2)
        super().error(message)


def main(argv=None):
    raw = list(sys.argv[1:] if argv is None else argv)
    parser = _Parser(prog="protobuf_guard.py", raw_argv=raw)
    sub = parser.add_subparsers(
        dest="cmd",
        parser_class=lambda *a, **kw: _Parser(*a, raw_argv=raw, **kw))
    pc = sub.add_parser("check")
    pc.add_argument("old"); pc.add_argument("new")
    pc.add_argument("--policy"); pc.add_argument("--format", default="text",
                    choices=("text", "json"))
    pc.add_argument("--masked", action="store_true")
    pc.add_argument("--as-of")
    pv = sub.add_parser("validate")
    pv.add_argument("file")
    pv.add_argument("--policy"); pv.add_argument("--format", default="text",
                    choices=("text", "json"))
    pv.add_argument("--masked", action="store_true")
    pv.add_argument("--as-of")
    pf = sub.add_parser("fingerprint")
    pf.add_argument("file")
    pf.add_argument("--format", default="text", choices=("text", "json"))
    pf.add_argument("--masked", action="store_true")
    pe = sub.add_parser("explain")
    pe.add_argument("check_id")
    args = parser.parse_args(argv)
    masked = getattr(args, "masked", False)
    try:
        if args.cmd is None:
            parser.print_usage(sys.stderr)
            return 2
        if args.cmd == "explain":
            info = CHECK_INFO.get(args.check_id)
            if info is None:
                print(f"error: unknown check id {args.check_id}", file=sys.stderr)
                return 2
            print(f"{args.check_id}: severity={info['severity']} "
                  f"category={info['category']} "
                  f"hard_floor={args.check_id in HARD_FLOORS}")
            print(info["description"])
            print("remediation: " + info["remediation"])
            return 0
        if args.cmd == "fingerprint":
            schema = load_schema(args.file)
            masker = Masker(collect_identifiers([schema], paths=[args.file])) \
                if masked else None
            fp = fingerprint(schema, salt=masker.salt if masker else "")
            result = {"file": args.file, "fingerprint": fp, "masked": masked}
            if masked:
                result = masker.mask_obj(result)
            if args.format == "json":
                print(json.dumps(result, indent=2, sort_keys=True))
            else:
                print(fp)
            return 0
        pol = load_policy(args.policy)
        as_of = parse_as_of(args.as_of)
        if args.cmd == "validate":
            schema = load_schema(args.file)
            rep = Report()
            disabled, overrides = policy_weakening_findings(rep, pol)
            validate_schema(rep, schema, "new", pol)
            verdict = finalize(rep, pol, as_of, disabled, overrides)
            masker = Masker(collect_identifiers(
                [schema], pol, [args.file])) if masked else None
            result = {
                "verdict": verdict, "file": args.file,
                "fingerprint": fingerprint(
                    schema, salt=masker.salt if masker else ""),
                "counts": counts(schema, None), "summary": summary(rep),
                "findings": rep.findings,
                "remediation_plan": remediation_plan(rep),
                "masked": masked,
            }
            emit(result, args.format, masked, masker)
            return 1 if verdict == "FAIL" else 0
        # check
        old_s, new_s, rep, verdict = run_check(args.old, args.new, pol, as_of)
        masker = Masker(collect_identifiers(
            [old_s, new_s], pol, [args.old, args.new])) if masked else None
        salt = masker.salt if masker else ""
        result = {
            "verdict": verdict, "old": args.old, "new": args.new,
            "fingerprint_old": fingerprint(old_s, salt=salt),
            "fingerprint_new": fingerprint(new_s, salt=salt),
            "counts": counts(old_s, new_s), "summary": summary(rep),
            "findings": rep.findings,
            "remediation_plan": remediation_plan(rep),
            "masked": masked,
        }
        emit(result, args.format, masked, masker)
        return 1 if verdict == "FAIL" else 0
    except InputError as e:
        if masked:
            print("error: input error (details masked)", file=sys.stderr)
        else:
            print(f"error: {e}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 2


if __name__ == "__main__":
    sys.exit(main())
