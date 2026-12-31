"""JSON values accepted by the on-disk and HTTP codecs."""

from __future__ import annotations

from typing import TypeAlias, Union

JsonValue: TypeAlias = Union[None, bool, int, float, str, list["JsonValue"], tuple["JsonValue", ...], dict[str, "JsonValue"]]
JsonRecord: TypeAlias = dict[str, JsonValue]
