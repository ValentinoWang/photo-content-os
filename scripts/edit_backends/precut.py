"""Select the automatic cuts that can be passed to a local editor."""
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord


def executable_cuts(raw: 'JsonRecord') -> 'list[JsonRecord]':
    if (not isinstance(raw, dict) or not isinstance(raw.get("suggestions"), list)
            or not all(isinstance(item, dict) for item in raw["suggestions"])):
        raise ValueError("suggestions_list_required")
    # Off-script speech may be deliberate, including repetitions. Keep it for review.
    if (raw.get("script_alignment") or {}).get("reason") == "low_alignment":
        return []
    cuts = [item for item in raw["suggestions"] if item.get("type") in {"silence", "repetition"}
            and item.get("auto_cut_allowed") is True and raw.get("auto_cut_allowed") is not False]
    for item in cuts:
        if item["type"] == "repetition" and (raw.get("precision") != "word" or item.get("precision", "word") != "word"):
            raise ValueError("repetition_requires_word_timing")
    return cuts
