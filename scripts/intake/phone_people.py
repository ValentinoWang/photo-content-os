"""Preview or send a single existing trip with local face questions."""
import argparse
import sys
from pathlib import Path
from uuid import UUID, uuid5

for root in (Path(__file__).resolve().parents[2], Path(__file__).resolve().parents[1]):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from intake import people_wire, phone_pack, phone_transfer, photos_triage
from runtime_paths import local_media_root
from studio.desk.cli import _state
from studio.desk.people import inbox, ranking, store
from studio.desk.sessions import DeskError
from studio.script_sheet.desk_port import DeskPortError


def project(path, state, batch, items, tiers, duplicates, previews, downgraded, contexts, probes):
    """Freeze the public fields and their private reverse lookup in one pack mapping."""
    assets = {lid: lid.split("/", 1)[0] for lid, row in items.items()
              if phone_pack._item_kind(row) != "video" and previews[lid][0] == "ok"
              and not row.get("isScreenshot")}

    events = {}
    for lid, asset in assets.items():
        naming, event = contexts[lid]
        activity = naming["event"]
        key = "activity:" + activity if activity else "event:" + event.get("event", "")
        # Preserve the existing lookup for a single unnamed photo.
        events[asset] = batch if len(assets) == 1 and not activity else uuid5(UUID(batch), key).hex

    def build(db):
        result = inbox.prepare(db, path, assets.values(), events=events)
        if result.get("unavailable"):
            return {"why": result["why"]}
        rows, samples = {}, {}
        for order, (lid, asset) in enumerate(assets.items()):
            row = result["items"][asset]
            people_wire.photo(row["wire"], phone_pack._item_kind(items[lid]), tiers[lid])
            if "day" not in row:
                continue
            rows[lid] = row
            faces = row["wire"]["faces"]
            item = items[lid]
            probe = probes.get(lid, {})
            sharpness = probe.get("rawSharpness")
            if sharpness is None:
                sharpness = probe.get("sharpness")
            samples[lid] = dict(event=row["event"], me=row["wire"]["presence"] == "有你",
                                guests=[f["person"] for f in faces if f.get("person") not in (None, "me")],
                                eyes=row.pop("eyes"), score=item.get("score"), sharpness=sharpness,
                                tier_rank=photos_triage._TIER_RANK_FOR_SIMILARITY.get(item.get("suggestedTier"), 2),
                                order=order, usable=lid not in downgraded and not photos_triage._has_hard_defect(item, None))
        ranked, keep = ranking.rank(db, samples, tiers, duplicates)
        db["peopleSerial"] = db.get("peopleSerial", 0) + 1
        return dict(rows=rows, serial=db["peopleSerial"], tiers=ranked, duplicates=keep)

    return store.update(state, build)[1]["data"]


def main(argv=None):
    parser = argparse.ArgumentParser(description="按趟预览或发送照片人物题")
    parser.add_argument("action", choices=("preview", "send", "receive"))
    parser.add_argument("batch")
    parser.add_argument("--trip", required=True)
    parser.add_argument("--db", type=Path)
    parser.add_argument("--media-root", type=Path)
    args = parser.parse_args(argv)
    if args.action != "receive" and not args.db:
        parser.error("预览和发送需要 --db")
    try:
        if args.action == "receive":
            from intake import phone_desk
            root = local_media_root(args.media_root)
            mapping, error = phone_pack._load_existing_mapping(
                phone_pack._pack_state_root(root), triage_batch_id=args.batch, trip_id=args.trip)
            if error or not mapping or not mapping.get("people"):
                print("本趟人物映射无法核对。" if error else "找不到本趟的人物批次。")
                return 1
            result = phone_desk.sync(media_root=root, only_batch=mapping["batchId"])
            print(result["detail"]["message"] if "detail" in result else result["message"])
            return 0 if result["ok"] else 1
        built = phone_pack.build_pack(args.batch, trip_id=args.trip, media_root=args.media_root,
                                      people_db=args.db, people_state=_state())
        if not built["ok"]:
            print(built["message"])
            return 1
        if args.action == "preview":
            for item in built["pack"]["items"]:
                people = item.get("people", {"presence": "不知道", "faces": []})
                questions = [face["question"] for face in people["faces"] if "question" in face]
                print(item["ordinal"], people["presence"], *questions)
            return 0
        sent = phone_transfer.send_pack(built, media_root=args.media_root)
        if sent.get("ok"):
            print("已发送本趟照片。")
            return 0
    except DeskPortError as exc:
        print(exc.say)
        return 1
    except (OSError, DeskError):
        pass
    print("操作未完成，请检查连接和本机名册后重试同一趟。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
