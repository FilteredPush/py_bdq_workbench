"""Reading Darwin Core data: delimited files, archives, packages and relational views."""

from .container import path_sha256
from .datapackage import read_datapackage
from .delimited import read_delimited, read_header
from .dwca import read_dwca
from .relational import (
    JoinPolicy,
    JoinPolicyError,
    RelationStats,
    View,
    build_dataset,
    load_view,
    relation_stats,
    save_view,
    suggest_view,
    view_from_yaml,
    view_to_yaml,
)
from .schema import Relationship, RowType, Schema, Table
from .source import OpenedInput, detect_format, open_input, read_schema

__all__ = [
    "JoinPolicy",
    "JoinPolicyError",
    "OpenedInput",
    "RelationStats",
    "Relationship",
    "RowType",
    "Schema",
    "Table",
    "View",
    "build_dataset",
    "detect_format",
    "load_view",
    "open_input",
    "path_sha256",
    "read_datapackage",
    "read_delimited",
    "read_dwca",
    "read_header",
    "read_schema",
    "relation_stats",
    "save_view",
    "suggest_view",
    "view_from_yaml",
    "view_to_yaml",
]
