"""Bidirectional lookups for the source-scoped aliases in a reconciliation plan."""
from __future__ import annotations


from collections import Counter, defaultdict
from typing import TypedDict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from typing import Literal

    IdentityField = Literal["source", "relative_path", "legacyId", "assetId", "sha256"]


if TYPE_CHECKING or (__package__ and "." in __package__):
    from ..media import MediaIdentityError
else:
    from media import MediaIdentityError

class Alias(TypedDict, total=False):
    source: str
    legacyId: str
    legacyIds: list[str]
    relative_path: str
    assetId: str
    sha256: str
    references: dict[str, list[str]]
    reason: str


class FrozenAsset(TypedDict):
    source: str
    sha256: str


class _PlanDigest(TypedDict, total=False):
    frozenDigest: str


class ReconcilePlan(_PlanDigest):
    frozen: list[FrozenAsset]
    aliases: list[Alias]
    include: list[JsonRecord]
    exclude: list[JsonRecord]
    ambiguous: list[Alias]


def _invalid(message: str = "素材清单格式不正确。") -> MediaIdentityError:
    return MediaIdentityError(422, "manifest_invalid", message)


def _legacy_ids(alias: Alias) -> list[str]:
    return alias.get("legacyIds", [alias["legacyId"]])


def resolve_asset(aliases: list[Alias], source: str | None = None, sha256: str | None = None,
                  *, legacy_id: str | None = None, asset_id: str | None = None) -> Alias | None:
    """Return the whole alias (including old references), None for no match, or 409."""
    if not any((sha256, legacy_id, asset_id)):
        raise _invalid("缺少查找素材所需的信息。")
    found = None
    for alias in aliases:
        if source is not None and alias["source"] != source:
            continue
        if sha256 is not None and alias["sha256"] != sha256:
            continue
        if legacy_id is not None and legacy_id not in _legacy_ids(alias):
            continue
        if asset_id is not None and alias["assetId"] != asset_id:
            continue
        if found is not None:
            raise MediaIdentityError(409, "identity_ambiguous", "有多份素材符合条件，请核对来源。")
        found = alias
    return found


def _reconcile(current: list[Alias], previous: list[Alias], plan: ReconcilePlan) -> None:
    """Keep independent originals. Only infer a move for a one-to-one source + hash."""
    by_id = defaultdict(list)
    by_hash = defaultdict(list)
    for old in previous:
        for key in _legacy_ids(old):
            by_id[old["source"], key].append(old)
        by_hash[old["source"], old["sha256"]].append(old)

    counts = Counter((row["source"], row["sha256"]) for row in current)
    candidates = []
    for row in current:
        fingerprint = row["source"], row["sha256"]
        exact = by_id[row["source"], row["legacyId"]]
        matches = exact or by_hash[fingerprint]
        if (len(matches) > 1 or (matches and not exact and counts[fingerprint] > 1)
                or (exact and exact[0]["sha256"] != row["sha256"])):
            plan["ambiguous"].append({**row, "reason": "identity_ambiguous"})
            continue
        if matches:
            old = matches[0]
            row["assetId"] = old["assetId"]
            row["legacyIds"] = sorted({*_legacy_ids(old), row["legacyId"]})
            for kind, refs in row["references"].items():
                row["references"][kind] = sorted(set(refs).union(old["references"][kind]))
        candidates.append(row)

    # Two historical names may both have reappeared. Neither may claim the old id.
    claims = Counter(row["assetId"] for row in candidates)
    for row in candidates:
        if claims[row["assetId"]] > 1:
            plan["ambiguous"].append({**row, "reason": "identity_ambiguous"})
        else:
            plan["aliases"].append(row)
            fields: tuple[IdentityField, ...] = ("source", "relative_path", "legacyId", "assetId", "sha256")
            plan["include"].append({key: row[key] for key in fields})
