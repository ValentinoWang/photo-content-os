"""Local, opt-in tier adjustments for reviewed batches."""
from collections import defaultdict
from hashlib import sha256
import json

from .constants import EXAM_SIZE
from .format import require


def _stamp(book, ids):
    fields = {key: book.get(key) for key in ("people", "guests", "relations", "faceAnswers", "unclear", "events")}
    fields["samples"] = book.get("gallery", {}).get("samples")
    fields["checked"] = {key: book["photos"][key] for key in ids}
    return sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def _eligible(db, ids):
    return (isinstance(ids, list) and len(ids) == EXAM_SIZE and all(isinstance(x, str) for x in ids)
            and len(set(ids)) == EXAM_SIZE
            and all(isinstance(db["photos"].get(x), dict)
                    and db["photos"][x].get("me") in ("lead", "background", "unsure") for x in ids))


def certify(db, ids, *, errors):
    require(type(errors) is int and errors == 0 and _eligible(db, ids))
    db["exam"] = dict(roster=_stamp(db, ids), checked=ids.copy(), errors=errors)
    return {"checked": len(ids)}


def passed(db):
    exam = db.get("exam")
    return (isinstance(exam, dict) and type(exam.get("errors")) is int and exam["errors"] == 0
            and _eligible(db, exam.get("checked")) and exam.get("roster") == _stamp(db, exam["checked"]))


def _quality(sample):
    def number(value):
        return value if type(value) in (int, float) else 0
    return (number(sample.get("score")), sample["eyes"], -sample.get("tier_rank", 2),
            number(sample.get("sharpness")), -sample.get("order", 0))


def rank(db, samples, tiers, duplicates):
    if not passed(db):
        return tiers, duplicates
    result, keep = tiers.copy(), duplicates.copy()
    bursts, events, pairs = defaultdict(list), defaultdict(list), defaultdict(list)
    for key, item in samples.items():
        if item["me"]:
            events[item["event"]].append(key)
            for guest in set(item["guests"]):
                pairs[item["event"], guest].append(key)
    for key, anchor in duplicates.items():
        bursts[anchor].append(key)
    for anchor, others in bursts.items():
        if anchor not in samples or tiers[anchor] == "good":
            continue
        choices = [anchor] + [k for k in others if k in samples and samples[k]["usable"]]
        winner = max(choices, key=lambda k: samples[k]["eyes"])
        if winner != anchor:
            result[anchor], result[winner] = result[winner], result[anchor]
            del keep[winner]
            keep.update({k: winner for k in [anchor, *others] if k != winner})
    for group in pairs.values():
        if len(group) == 1 and result[group[0]] == "cut":
            result[group[0]] = "cold"
    for group in events.values():
        if not any(result[k] in ("good", "fine") for k in group):
            options = [k for k in group if samples[k]["usable"]]
            if options:
                result[max(options, key=lambda k: _quality(samples[k]))] = "fine"
    return result, keep
