"""Install the desk once per application, before accepting requests."""
from __future__ import annotations

import logging
import pkgutil
from functools import partial
from importlib import import_module

from studio import routes
from studio.desk import approvals, device, jobs
from studio.desk.cli import command_spec
from studio.desk.editor_choice import editor_choice
from studio.desk.policy import authorize


def _install(registry):
    # These owners ship in this tree. Newly installed route modules must register too.
    owners = ["studio.routes.shell", "studio.routes.base", "studio.settings.works", "studio.settings.work_status", "studio.settings.diagnostics", "studio.settings.music_picker", "studio.routes.footage"]
    for module in pkgutil.iter_modules(routes.__path__, routes.__name__ + "."):
        if module.name not in owners and not module.name.rsplit(".", 1)[-1].startswith("_"):
            owners.append(module.name)
    for name in owners:
        before = len(registry.catalog()["operations"])
        try:
            routes.register(registry, [import_module(name).register])
            if len(registry.catalog()["operations"]) == before:
                raise ValueError("没有登记操作")
        except Exception as exc:
            raise RuntimeError(f"工作台启动失败，未能登记 {name}") from exc


def _recover(app):
    root = app.store.state_dir
    # Recovery is observational. Never start another paid attempt after a crash.
    for path in (root / "desk-jobs").glob("*.json"):
        try:
            record = jobs._read(path)
            if record and record["state"] in {"running", "stopping"}:
                jobs.show_job(app, path.stem)
        except (OSError, jobs.JobError):
            logging.getLogger(__name__).warning("任务恢复失败 %s", path.stem, exc_info=True)
    pending = approvals.list_asks(root)
    logging.getLogger(__name__).info("待确认 %d 条，无法读取 %d 条",
                                     sum(x["state"] == "pending" for x in pending),
                                     sum(x["state"] == "unreadable" for x in pending))


def boot_desk(app):
    """Resolve session and project data lazily so launcher reopens and edits are visible."""
    _install(app.registry)
    app.cli_commands = {}
    for entry in app.registry.catalog()["operations"]:
        spec = command_spec(entry)
        if spec:
            if spec["command"] in app.cli_commands:
                raise RuntimeError(f"命令重复登记 {entry['op']}")
            app.cli_commands[spec["command"]] = spec
    root = app.store.state_dir

    def pair(body):
        return device.pair_device(root, target=body.get("target"), deviceGrant=body.get("deviceGrant"))

    hooks = routes.DeskHooks(
        authorize=authorize, approval_session=lambda ctx: getattr(app.server, "desk_sessions", None),
        editor_choice=partial(editor_choice, app.store), pairing=pair,
    )
    _recover(app)
    return hooks
