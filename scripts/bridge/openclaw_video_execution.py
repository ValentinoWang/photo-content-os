"""Photo-owned execution adapter for the canonical Media PipelineRuntime.

Bindings are local operator configuration. Cloud descriptors cannot select a
script, Python function, command, filesystem root, or CreativeProject by title.
No scheduler, result queue, or alternate receipt store lives in this module.
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Callable, Mapping, Protocol
    from studio.project_store import ProjectStore
    from scripts.json_types import JsonRecord, JsonValue

    class RuntimeCatalog(Protocol):
        manifest: Mapping[str, JsonValue]
_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)
from atomic_write import atomic_write_text
import copy
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any
from bridge.mediapilot_port import _component

from runtime_paths import local_media_root
from bridge.openclaw_product_contract import (
    ProductContractError, _catalog_error, assert_compatible, load_snapshot, safe_workspace_ref, validate_video_handoff,
)


SCRIPTS = Path(__file__).resolve().parents[1]
if __package__ and "." in __package__:
    from ..constants import (
        PHOTO_PYTHON,
        ENTRYPOINTS,
        VIDEO_SUFFIXES,
    )
else:
    import sys as _sys
    from pathlib import Path as _Path
    _sdir = str(_Path(__file__).resolve().parents[1])
    if _sdir not in _sys.path:
        _sys.path.insert(0, _sdir)
    from constants import (
        PHOTO_PYTHON,
        ENTRYPOINTS,
        VIDEO_SUFFIXES,
    )

VIDEO_SOURCE_REQUIRED_ACTIONS = frozenset({"kdenlive", "editor"})

# This fixed driver receives local arguments on stdin. It is never a cloud
# command surface; the parent selects the allowlisted file before spawning it.
_LOCAL_DRIVER = """import importlib.util, inspect, json, sys
from pathlib import Path
request = json.load(sys.stdin)
sys.path.insert(0, str(Path(request['scripts_root']).parent))
sys.path.insert(0, str(Path(request['script']).parent))
# Shared modules import top-level constants from scripts, never from an editor.
sys.path.insert(0, request['scripts_root'])
spec = importlib.util.spec_from_file_location(request['module'], request['script'])
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
callback = getattr(module, request['function'])
kwargs = {key: Path(value['__photo_local_path__']) if isinstance(value, dict) and set(value) == {'__photo_local_path__'} else value for key, value in request['kwargs'].items()}
inspect.signature(callback).bind(**kwargs)
result = callback(**kwargs)
Path(request["result_path"]).write_text(json.dumps(result, ensure_ascii=False, allow_nan=False))
"""


# Candidate projection burns captions and measures fonts, so it shares Photo's
# interpreter boundary with composition rather than importing into Agent.
_CANDIDATE_DRIVER = """import json, sys
from pathlib import Path
request = json.load(sys.stdin)
sys.path.insert(0, str(Path(request['scripts_root']).parent))
sys.path.insert(0, request['scripts_root'])
from video_tools.video_candidate import project_candidate
result = project_candidate(native=request['native'], descriptor=request['descriptor'],
    source=Path(request['source']),
    original_hashes={Path(path): digest for path, digest in request['original_hashes'].items()},
    output_dir=Path(request['output_dir']), workspace=Path(request['workspace']))
Path(request['result_path']).write_text(json.dumps(result, ensure_ascii=False, allow_nan=False))
"""

_DIRECT_CANDIDATE_DRIVER = """import json, sys
from pathlib import Path
request = json.load(sys.stdin)
sys.path.insert(0, str(Path(request['scripts_root']).parent))
sys.path.insert(0, request['scripts_root'])
from atomic_write import atomic_write_text
from video_tools.direct_candidate import project_direct_candidate
direct = request['direct_deliver']
result = project_direct_candidate(native=request['native'], descriptor=request['descriptor'],
    source=Path(request['source']),
    original_hashes={Path(path): digest for path, digest in request['original_hashes'].items()},
    output_dir=Path(request['output_dir']), workspace=Path(request['workspace']),
    kind=direct['kind'], cues=direct.get('cues'))
atomic_write_text(Path(request['result_path']), json.dumps(result, ensure_ascii=False, allow_nan=False), encoding='utf-8')
"""


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def local_path(root: Path, ref: str) -> Path:
    value = (root / safe_workspace_ref(ref)).resolve()
    if not value.is_relative_to(root.resolve()):
        raise ProductContractError("photo_binding_rejected")
    return value


class PhotoNodeRegistry:
    """Execute fixed Photo scripts inside a caller's explicit project binding.

    Function names and kwargs come from trusted local configuration, allowing
    PA/PB/PC to publish their real Python signatures without inventing CLI flags.
    Missing scripts/functions block; there is no substitute backend.
    """

    def __init__(self, catalog: RuntimeCatalog, binding_path: Path | None, *, live: bool = False, binding_source: Callable[[], Mapping[str, JsonValue]] | None = None,
                 refine_context: Callable[..., Mapping[str, JsonValue]] | None = None) -> None:
        # ``binding_source`` returns the binding delivered for one job (installed Agent);
        # ``binding_path`` is the explicit local file used by existing tool callers.
        if (binding_path is None) == (binding_source is None):
            raise ProductContractError("photo_binding_rejected")
        self.catalog = catalog
        self.binding_source = binding_source
        self.refine_context = refine_context
        self.binding_path = binding_path.resolve() if binding_path is not None else None
        self.live = live
        self.retry_shot_id = None
        self.descriptor = None
        self.workspace_root = None
        self.image_source = None
        self.image_manifest = None

    def _binding(self) -> JsonRecord:
        data = self.binding_source() if self.binding_source is not None else json.loads(self.binding_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or set(data) != {"identity", "handoff_digest", "creative_store", "project_root", "steps", "candidate_ref", "source_refs"}:
            raise ProductContractError("photo_binding_rejected")
        store = json.loads(Path(data["creative_store"]).read_text(encoding="utf-8"))
        if store.get("schema_version") != "creative_project_store_v1":
            raise ProductContractError("photo_binding_rejected")
        projects = [p for p in store["projects"] if p.get("id") == data["identity"]["project_id"]]
        if len(projects) != 1 or type(projects[0].get("revision")) is not int or projects[0]["revision"] != data["identity"]["project_revision"]:
            raise ProductContractError("photo_binding_rejected")
        if data["identity"]["catalog_digest"] != self.catalog.manifest["catalog_digest"]:
            raise ProductContractError("catalog_digest_mismatch")
        root = Path(data["project_root"]).resolve()
        if not root.is_relative_to(local_media_root()) or not root.is_dir() or not isinstance(data["steps"], list) or not data["steps"] or not isinstance(data["source_refs"], list):
            raise ProductContractError("photo_binding_rejected")
        return data

    @staticmethod
    def _argument(value: JsonValue, *, root: Path, handoff: JsonRecord, output_root: Path, tts_path: Path | None = None) -> JsonValue:
        if value == "$handoff":
            return copy.deepcopy(handoff)
        if value == "$project_root":
            return root
        if value == "$output_root":
            return output_root
        if value == "$live":
            raise ProductContractError("photo_binding_rejected")
        if isinstance(value, dict) and set(value) == {"json_ref"}:
            return json.loads(local_path(root, value["json_ref"]).read_text(encoding="utf-8"))
        if isinstance(value, dict) and set(value) in ({"runtime_ref"}, {"runtime_path"}):
            key = next(iter(value))
            ref = value[key]
            if ref not in {"native-" + action + ".json" for action in ENTRYPOINTS}:
                raise ProductContractError("photo_binding_rejected")
            path = local_path(output_root.parent, ref)
            return path if key == "runtime_path" else json.loads(path.read_text(encoding="utf-8"))
        if value == "$tts_path":
            if tts_path is None:
                raise ProductContractError("photo_binding_rejected")
            return tts_path
        if isinstance(value, dict) and set(value) == {"local_ref"}:
            return local_path(root, value["local_ref"])
        if isinstance(value, (dict, list)):
            raise ProductContractError("photo_binding_rejected")
        return value

    def _invoke(self, step: JsonRecord, *, root: Path, handoff: JsonRecord, output_root: Path, tts_path: Path | None = None) -> JsonValue:
        if not isinstance(step, dict) or set(step) != {"action", "function", "kwargs"} or not isinstance(step["action"], str) or step["action"] not in ENTRYPOINTS:
            raise ProductContractError("photo_binding_rejected")
        script = (SCRIPTS / ENTRYPOINTS[step["action"]]).resolve()
        if not script.is_relative_to(SCRIPTS.resolve()) or not script.is_file():
            raise ProductContractError("photo_entrypoint_unavailable")
        function = step["function"]
        if not isinstance(function, str) or not function.isidentifier() or function.startswith("_") or not isinstance(step["kwargs"], dict):
            raise ProductContractError("photo_binding_rejected")
        if not PHOTO_PYTHON.is_file():
            raise ProductContractError("photo_entrypoint_unavailable")
        kwargs = {k: self._argument(v, root=root, handoff=handoff, output_root=output_root / step["action"], tts_path=tts_path) for k, v in step["kwargs"].items()}
        if step['action'] == 'suggest' and self.descriptor is not None:
            if function != 'generate_suggestions':
                raise ProductContractError('photo_binding_rejected')
            # The descriptor has already passed confirmation/digest validation.
            # Local binding text must not substitute for the confirmed script.
            kwargs['handoff'] = self.descriptor
        if step['action'] == 'shot_image':
            if function != 'create_shot_image' or self.descriptor is None or 'shotImageTask' not in self.descriptor:
                raise ProductContractError('photo_image_action_rejected')
            kwargs = {'task': self.descriptor['shotImageTask'], 'source': self.image_source,
                      'manifest_path': self.image_manifest, 'output': output_root / 'shot_image'}
        if self.descriptor is not None and step['action'] in {'compose', 'teaching_clips'}:
            from video_tools.video_derivatives import confirmed_manifest
            if function != step['action'] or not isinstance(kwargs.get('manifest_path'), Path):
                raise ProductContractError('photo_binding_rejected')
            previous_manifest = None
            if self.descriptor.get('previousJobId'):
                previous_ref = 'runs/' + hashlib.sha256(self.descriptor['previousJobId'].encode()).hexdigest()[:32]
                previous_manifest = local_path(self.workspace_root, previous_ref + '/confirmed-' + step['action'] + '.json')
            kwargs['manifest_path'] = confirmed_manifest(kwargs['manifest_path'], self.descriptor,
                self.workspace_root, output_root / ('confirmed-' + step['action'] + '.json'), teaching=step['action'] == 'teaching_clips',
                narration_path=tts_path if self.descriptor['narration'] is not None else None, previous_manifest=previous_manifest)
            if self.descriptor.get('renderShotIds'):
                kwargs['render_shot_ids'] = self.descriptor['renderShotIds']
        if self.retry_shot_id is not None and step["action"] in {"compose", 'teaching_clips'}:
            if function != step['action']:
                raise ProductContractError("photo_shot_retry_unavailable")
            kwargs["retry_shot_id"] = self.retry_shot_id
        if self.descriptor is not None and step['action'] in {'kdenlive', 'editor'} and (self.descriptor.get('renderShotIds') or (output_root / 'native-teaching_clips.json').is_file()):
            from video_tools.video_derivatives import teaching_overlays
            if function != 'render' or not (output_root / 'native-teaching_clips.json').is_file():
                raise ProductContractError('photo_plan_revision_unavailable')
            clips = json.loads((output_root / 'native-teaching_clips.json').read_text())
            kwargs['animations'] = teaching_overlays(clips, self.descriptor, kwargs['source'])
        if step['action'] in {'kdenlive', 'editor'}:
            from edit_backends.registry import BACKENDS, local_editor_choice
            if function != 'render':
                raise ProductContractError('photo_binding_rejected')
            selected = kwargs.get('backend_id', 'otio_kdenlive' if step['action'] == 'kdenlive' else None)
            if self.binding_source is not None or self.binding_path.is_file():
                frozen = self._binding()
                choice = local_editor_choice(Path(frozen['creative_store']).parent, frozen['identity']['project_id'])
                if choice:
                    if choice.get('method','external') != 'external':
                        raise ProductContractError('photo_manual_workflow_required')
                    selected = choice['editor']
            if selected not in BACKENDS:
                raise ProductContractError('photo_editor_selection_required')
            kwargs['backend_id'] = selected
            kwargs['editing_method'] = 'open_source'
            if self.refine_context is not None and selected == 'concat':
                kwargs.update(project_id=self.descriptor['identity']['photoProjectId'],
                              project_revision=self.descriptor['identity']['photoProjectRevision'])
        if step["action"] == "transcribe":
            if function != "transcribe_project":
                raise ProductContractError("photo_entrypoint_unavailable")
            kwargs["live"] = self.live
            if kwargs.get("provider_name") in {"openai_api", "dashscope", "fun_asr"} and not self.live:
                raise ProductContractError("photo_live_required")
        result_path = output_root / ("native-" + step["action"] + ".json")
        result_path.unlink(missing_ok=True)
        encoded = {k: {"__photo_local_path__": str(v)} if isinstance(v, Path) else v for k, v in kwargs.items()}
        module_name = ".".join(script.relative_to(SCRIPTS.resolve()).with_suffix("").parts)
        request = {"scripts_root": str(SCRIPTS.resolve()), "script": str(script), "module": module_name, "function": function, "kwargs": encoded, "result_path": str(result_path)}
        # Agent and router packages can use another Python ABI. The fixed Photo
        # interpreter resolves its own packages; the driver pins script paths.
        environment = {key: value for key, value in os.environ.items() if key != 'PYTHONPATH'}
        completed = subprocess.run([str(PHOTO_PYTHON), "-c", _LOCAL_DRIVER], input=json.dumps(request, ensure_ascii=False), cwd=root, env=environment, capture_output=True, text=True, timeout=1800, check=False)
        # Diagnostics can contain local paths and remain exclusively local.
        output_root.mkdir(parents=True, exist_ok=True)
        atomic_write_text(output_root / (step["action"] + ".log"), completed.stdout + completed.stderr, encoding="utf-8")
        if completed.returncode != 0:
            raise ProductContractError("photo_execution_failed")
        native = json.loads(result_path.read_text())
        if step["action"] in {"kdenlive", "editor", "compose", "teaching_clips"} and (not isinstance(native, dict) or native.get("status") not in {"candidate", "completed"}):
            raise ProductContractError("photo_execution_failed")
        return native

    def _descriptor(self, workspace: Path, input_ref: str, handoff: JsonRecord) -> JsonRecord:
        from bridge.openclaw_product_contract import video_digest
        path = local_path(workspace, input_ref).with_name("video.json")
        descriptor = json.loads(path.read_text(encoding="utf-8"))
        if descriptor.get("mxHandoff") != handoff or descriptor.get("scope") != "video_handoff_v1":
            raise ProductContractError("video_identity_rejected")
        identity = descriptor["identity"]
        pairs = {"jobId": "job_id", "publicVariantId": "work_id", "workRevision": "work_revision",
                 "photoProjectId": "project_id", "photoProjectRevision": "project_revision",
                 "catalogDigest": "catalog_digest", "confirmationRef": "confirmation_ref"}
        if any(identity[key] != handoff["identity"][value] for key, value in pairs.items()):
            raise ProductContractError("video_identity_rejected")
        frozen = {"script": descriptor["script"], "shots": descriptor["shots"], "animations": descriptor["animations"],
                  "documentRef": descriptor["documentRef"],
                  "narrationCacheKey": descriptor["narration"]["cacheKey"] if descriptor["narration"] else None}
        if descriptor.get('shotImageInputs'):
            frozen['shotImageInputs'] = descriptor['shotImageInputs']
        if descriptor.get('shotImageTask'):
            frozen['shotImageTask'] = descriptor['shotImageTask']
        elif descriptor.get('renderShotIds'):
            frozen['renderShotIds'] = descriptor['renderShotIds']
            if descriptor.get('previousJobId'):
                frozen['previousJobId'] = descriptor['previousJobId']
        if video_digest(frozen) != identity["confirmedContentDigest"] or descriptor["script"] != handoff["script"]:
            raise ProductContractError("video_identity_rejected")
        from video_tools.video_derivatives import code_bytes
        ids = [r['shot']['shotId'] for r in descriptor['shots']]
        if len(ids) != len(set(ids)) or any(not isinstance(s, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', s) for s in ids):
            raise ProductContractError('photo_shot_identity_rejected')
        for row in descriptor['shots']:
            if row.get('renderCode'):
                code_bytes(row['renderCode'])
        selected = descriptor.get('renderShotIds')
        if selected is not None and (not isinstance(selected, list) or not selected or len(set(selected)) != len(selected) or not set(selected) <= set(ids)):
            raise ProductContractError('photo_shot_revision_rejected')
        return descriptor

    def _load_direct_deliver(self, output_root: Path, binding: JsonRecord, full_descriptor: JsonRecord) -> JsonRecord | None:
        """Load and verify <run>/direct-deliver.json; returns None when absent or for shot retries."""
        if {'retryShotId', 'renderShotIds'} & full_descriptor.keys():
            return None
        manifest_path = output_root / 'direct-deliver.json'
        try:
            manifest_path.lstat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ProductContractError('photo_execution_failed') from exc
        if manifest_path.is_symlink() or not manifest_path.is_file() or manifest_path.stat().st_size > 64_000:
            raise ProductContractError('photo_execution_failed')
        try:
            data = json.loads(manifest_path.read_text(encoding='utf-8'))
        except (OSError, UnicodeError, ValueError, TypeError) as exc:
            raise ProductContractError('photo_execution_failed') from exc
        if (
            not isinstance(data, dict)
            or type(data.get('schema')) is not int
            or data.get('schema') != 1
            or not isinstance(data.get('versionId'), str)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', data['versionId'])
            or not isinstance(data.get('sha256'), str)
            or not re.fullmatch(r'[0-9a-f]{64}', data['sha256'])
            or data.get('kind') not in {'narrated', 'music', 'silent'}
            or not isinstance(data.get('path'), str)
        ):
            raise ProductContractError('photo_execution_failed')
        rel_parts = data['path'].split('/')
        if (
            data['path'].startswith('/')
            or '\\' in data['path']
            or len(rel_parts) != 2
            or rel_parts[0] != 'direct-deliver'
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', rel_parts[1])
        ):
            raise ProductContractError('photo_execution_failed')
        if self.refine_context is not None:
            from media_ops.media_project_selection import RefineRun

            expected_run = RefineRun(self.refine_context(full_descriptor['identity']))
            if (
                expected_run.directory != output_root
                or data.get('identity') != expected_run.identity
                or data.get('handoffDigest') != expected_run.handoff_digest
            ):
                raise ProductContractError('photo_execution_failed')
        else:
            record_identity = data.get('identity')
            matches_identity = (
                record_identity == full_descriptor['identity']
                or (isinstance(record_identity, dict) and record_identity.get('video_identity') == full_descriptor['identity'])
            )
            if not matches_identity or data.get('handoffDigest') != binding['handoff_digest']:
                raise ProductContractError('photo_execution_failed')
        deliver_root = (output_root / 'direct-deliver').resolve()
        video_path = output_root / rel_parts[0] / rel_parts[1]
        if video_path.is_symlink():
            raise ProductContractError('photo_execution_failed')
        resolved = video_path.resolve()
        if not resolved.is_relative_to(deliver_root) or not resolved.is_file():
            raise ProductContractError('photo_execution_failed')
        if file_sha256(resolved) != data['sha256']:
            raise ProductContractError('photo_execution_failed')
        cues = data.get('cues')
        if cues is not None and not isinstance(cues, list):
            raise ProductContractError('photo_execution_failed')
        return {'path': resolved, 'sha256': data['sha256'], 'kind': data['kind'], 'versionId': data['versionId'], 'cues': cues}

    def _extract_audio_wav(self, video: Path, output_root: Path) -> Path:
        """Extract embedded audio (including S06a's silent track) into a WAV for _candidate."""
        output_root.mkdir(parents=True, exist_ok=True)
        wav_path = output_root / 'direct-source.wav'
        tmp_path = output_root / '.direct-source.tmp.wav'
        tmp_path.unlink(missing_ok=True)
        completed = subprocess.run(
            [
                'ffmpeg', '-nostdin', '-hide_banner', '-v', 'error', '-y',
                '-i', str(video),
                '-vn', '-ac', '2', '-ar', '48000', '-c:a', 'pcm_s16le',
                '-f', 'wav',
                str(tmp_path),
            ],
            capture_output=True, text=True, timeout=300, check=False,
        )
        if completed.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            tmp_path.unlink(missing_ok=True)
            raise ProductContractError('photo_candidate_projection_missing')
        tmp_path.replace(wav_path)
        return wav_path

    def _candidate(self, binding, descriptor, root, workspace, before, native, output_root, *, direct_deliver=None):
        if not isinstance(native, dict):
            raise ProductContractError("photo_candidate_projection_missing")
        if native.get("manifest"):
            plan = json.loads(Path(native["manifest"]).read_text())
            source = next((Path(i["path"]) for i in plan["inputs"] if i["role"] == "original_video"), None)
            if source not in before:
                raise ProductContractError("photo_candidate_projection_missing")
        else:
            source = local_path(workspace, descriptor['mxHandoff']['tts_ref']) if descriptor['narration'] is not None else next((p for p in before if p.suffix.lower() == '.wav'), None)
        if direct_deliver is not None and (source is None or direct_deliver.get('kind') != 'narrated'):
            source = self._extract_audio_wav(Path(native['output']), output_root)
        if source is None:
            raise ProductContractError("photo_candidate_projection_missing")
        output_root.mkdir(parents=True, exist_ok=True)
        result_path = output_root / 'native-candidate.json'
        result_path.unlink(missing_ok=True)
        request = {'scripts_root': str(SCRIPTS.resolve()), 'native': native, 'descriptor': descriptor,
                   'source': str(source), 'original_hashes': {str(path): digest for path, digest in before.items()},
                   'output_dir': str(output_root / 'return'), 'workspace': str(workspace),
                   'result_path': str(result_path)}
        driver = _CANDIDATE_DRIVER
        if direct_deliver is not None:
            request['direct_deliver'] = {'kind': direct_deliver['kind'], 'cues': direct_deliver.get('cues')}
            driver = _DIRECT_CANDIDATE_DRIVER
        environment = {key: value for key, value in os.environ.items() if key != 'PYTHONPATH'}
        completed = subprocess.run([str(PHOTO_PYTHON), '-c', driver],
            input=json.dumps(request, ensure_ascii=False), cwd=root, env=environment,
            capture_output=True, text=True, timeout=1800, check=False)
        atomic_write_text(output_root / 'candidate.log', completed.stdout + completed.stderr, encoding='utf-8')
        if completed.returncode != 0 or not result_path.is_file():
            raise ProductContractError('photo_execution_failed')
        payload = json.loads(result_path.read_text())
        destination = local_path(root, binding["candidate_ref"])
        destination.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(destination, json.dumps(payload, ensure_ascii=True, allow_nan=False) + "\n", encoding=None)
        return payload

    def _recover_opened_refine(self, output_root, workspace, descriptor, handoff, full_descriptor, before):
        """Resume only from the original durable open evidence; never rebuild an orphan."""
        if self.refine_context is None or {'retryShotId', 'renderShotIds'} & full_descriptor.keys():
            return False
        record = output_root / 'studio-refine.json'
        project = output_root / 'editor/concat-project'
        markers = (record, project, output_root / 'studio-refine.lock', output_root / 'video-refine.json',
                   output_root / 'studio-refine-opening.json')
        if not any(path.exists() or path.is_symlink() for path in markers):
            return False
        from media_ops.media_project_selection import RefineRun

        identity = full_descriptor['identity']
        run = RefineRun(self.refine_context(identity))
        if run.directory != output_root:
            raise ProductContractError('photo_execution_failed')
        with run.locked():
            self.refine_context(identity)
            current = self._binding()
            validate_video_handoff(handoff, current['identity'], expected_handoff_digest=current['handoff_digest'])
            if (self._descriptor(workspace, str(descriptor.relative_to(workspace)), handoff) != full_descriptor
                    or before != {path: file_sha256(path) for path in before}):
                raise ProductContractError('photo_execution_failed')
            state = run.read()
            if state is None or state['opened'].get('source_sha256') not in {'sha256:' + digest for digest in before.values()}:
                raise ProductContractError('photo_execution_failed')
        return True

    def execute(self, node: JsonRecord, context: JsonRecord) -> JsonRecord:
        NodeExecutionError = _component("node_registry", "NodeExecutionError")

        if node.get("type") != "edit.handoff" or node.get("version") != "1.0.0" or node.get("outputs") != ["handoff_manifest"]:
            raise NodeExecutionError("unknown_node")
        try:
            binding = self._binding()
            workspace = Path(context["workspace_root"]).resolve()
            self.workspace_root = workspace
            inputs = context["inputs"]
            descriptor = local_path(workspace, inputs.get("workspace_ref", inputs.get("run_ref")))
            handoff = validate_video_handoff(json.loads(descriptor.read_text(encoding="utf-8")), binding["identity"], expected_handoff_digest=binding["handoff_digest"])
            full_descriptor = self._descriptor(workspace, str(descriptor.relative_to(workspace)), handoff)
            self.descriptor = full_descriptor
            tts_path = local_path(workspace, handoff["tts_ref"]) if handoff["tts_ref"] is not None else None
            if tts_path is not None and not tts_path.is_file():
                raise ProductContractError("photo_binding_rejected")
            root = Path(binding["project_root"]).resolve()
            has_video_ref = any(Path(ref).suffix.lower() in VIDEO_SUFFIXES for ref in binding["source_refs"])
            needs_video_source = any(
                isinstance(step, dict) and step.get("action") in VIDEO_SOURCE_REQUIRED_ACTIONS
                for step in binding["steps"]
            )
            sources = [local_path(root, ref) for ref in binding["source_refs"]]
            if full_descriptor['narration'] is not None:
                sources.append(tts_path)
            before = {p: file_sha256(p) for p in sources}
            output_root = local_path(workspace, context["run_ref"])
            output_root.mkdir(parents=True, exist_ok=True)
            if self._recover_opened_refine(output_root, workspace, descriptor, handoff, full_descriptor, before):
                raise NodeExecutionError("photo_waiting_manual_refine")
            opened_for_refine = False
            waiting_reason = None
            try:
                direct_deliver = self._load_direct_deliver(output_root, binding, full_descriptor)
                if direct_deliver is not None:
                    native = {"status": "candidate", "output": str(direct_deliver["path"])}
                    current = self._binding()
                    validate_video_handoff(handoff, current["identity"], expected_handoff_digest=current["handoff_digest"])
                    if (
                        before != {p: file_sha256(p) for p in sources}
                        or self._descriptor(workspace, str(descriptor.relative_to(workspace)), handoff) != full_descriptor
                        or file_sha256(direct_deliver["path"]) != direct_deliver["sha256"]
                    ):
                        raise ProductContractError("photo_execution_failed")
                    candidate = self._candidate(
                        binding, full_descriptor, root, workspace, before, native, output_root,
                        direct_deliver=direct_deliver,
                    )
                elif needs_video_source and not has_video_ref:
                    # Without selected recordings, a direct handoff waits for Studio delivery
                    # instead of building an empty edit project; non-direct handoffs reject cleanly.
                    if full_descriptor.get("line") == "direct":
                        waiting_reason = "等你在制作台做好交回来"
                    else:
                        raise ProductContractError("video_source_unavailable")
                else:
                    native = None
                    for step in binding["steps"]:
                        if (self.retry_shot_id is not None or full_descriptor.get('renderShotIds')) and step["action"] not in {'compose', 'teaching_clips', 'kdenlive', 'editor'}:
                            continue
                        returned = self._invoke(step, root=root, handoff=handoff, output_root=output_root, tts_path=tts_path)
                        if step["action"] in {"kdenlive", "editor", "compose"}:
                            native = returned
                    if native is not None and native.get('manifest') and (output_root / 'native-teaching_clips.json').is_file():
                        teaching = json.loads((output_root / 'native-teaching_clips.json').read_text())
                        native['shots'] = teaching['shots']
                        native['shot_fps'] = teaching['clips'][0]['fps']
                    # Re-read the authority after execution, before projecting a result.
                    current = self._binding()
                    validate_video_handoff(handoff, current["identity"], expected_handoff_digest=current["handoff_digest"])
                    if before != {p: file_sha256(p) for p in sources} or self._descriptor(workspace, str(descriptor.relative_to(workspace)), handoff) != full_descriptor:
                        raise ProductContractError("photo_execution_failed")
                    if (self.refine_context is not None and native and native.get('editor_backend') == 'concat'
                            and not {'retryShotId', 'renderShotIds'} & full_descriptor.keys()):
                        from media_ops.media_project_selection import RefineRun
                        from edit_backends.registry import get_backend
                        run = RefineRun(self.refine_context(full_descriptor["identity"]))
                        project = Path(native["project_dir"])
                        source = Path(native["source"])
                        identity = full_descriptor["identity"]
                        if (run.directory != output_root or source not in before or
                                (native["project_id"], native["project_revision"]) !=
                                (identity["photoProjectId"], identity["photoProjectRevision"]) or
                                project.resolve() != output_root / "editor/concat-project" or not (project / "concat.json").is_file()):
                            raise ProductContractError("photo_execution_failed")
                        with run.locked():
                            # The project may have changed while we waited for the lock.
                            self.refine_context(identity)
                            state = run.read()
                            if file_sha256(source) != before[source]:
                                raise ProductContractError("photo_execution_failed")
                            if state is not None:
                                if state["opened"].get("source_sha256") != "sha256:" + before[source]:
                                    raise ProductContractError("photo_execution_failed")
                            else:
                                backend = get_backend("concat")
                                run._begin_open()
                                try:
                                    try:
                                        opened = backend.open_for_refine(project_dir=project)
                                    except Exception:
                                        run._clear_open_intent()
                                        raise
                                finally:
                                    backend.close()
                                self.refine_context(identity)
                                if file_sha256(source) != before[source]:
                                    raise ProductContractError("photo_execution_failed")
                                run.record_opened(project, opened, "sha256:" + before[source])
                                run._clear_open_intent()
                        opened_for_refine = True
                    else:
                        candidate = self._candidate(binding, full_descriptor, root, workspace, before, native, output_root)
            except Exception as exc:
                code = getattr(exc, "code", "photo_execution_failed")
                if code not in {"photo_entrypoint_unavailable", "photo_binding_rejected", "photo_live_required", "photo_candidate_projection_missing", "video_source_unavailable"}:
                    code = "photo_execution_failed"
                candidate = {"identity": handoff["identity"], "handoff_digest": handoff["handoff_digest"], "status": "failed", "description": None, "checks": [], "subtitles": "", "preview": None, "failure_code": code}
                from video_tools.video_candidate import failed_shot_progress
                for action in ('compose', 'teaching_clips'):
                    native_path = output_root / ('native-' + action + '.json')
                    manifest_path = output_root / ('confirmed-' + action + '.json')
                    if native_path.is_file() and manifest_path.is_file():
                        failed = json.loads(native_path.read_text())
                        if failed.get('status') == 'failed':
                            facts = failed_shot_progress(failed, full_descriptor, json.loads(manifest_path.read_text())['fps'],
                                **({'output_dir': output_root, 'workspace': workspace} if action == 'compose' else {}))
                            candidate.update(progress={'shotProgress': facts['shotProgress']}, failedShotId=facts['failedShotId'])
            if waiting_reason is not None:
                from media_ops.first_cut_gate import FirstCutPending
                raise FirstCutPending(waiting_reason)
            if opened_for_refine:
                raise NodeExecutionError("photo_waiting_manual_refine")
            # This is a local artifact in the existing durable runtime. A failure
            # receipt is not a succeeded render and never enters the media library.
            artifact = output_root / "handoff_manifest.json"
            atomic_write_text(artifact, json.dumps(candidate, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
            if candidate.get("status") == "failed":
                raise NodeExecutionError(candidate["failure_code"])
            return {"handoff_manifest": {"local_path": str(artifact), "artifact_ref": str(artifact.relative_to(workspace)), "mime_type": "application/json", "size_bytes": artifact.stat().st_size, "cloud_bytes": 0}}
        except ProductContractError as exc:
            raise NodeExecutionError(exc.code) from exc
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise NodeExecutionError("photo_binding_rejected") from exc
        finally:
            self.descriptor = None


def _runtime_builder(registry_for: JsonValue, *, for_agent: bool):
    """Use the installed runtime's database, DAG and receipts unchanged."""
    PipelineRuntime = _component("pipeline_runtime", "PipelineRuntime")
    Outcome = _component("pipeline_runtime", "RuntimeOutcome")

    class PhotoRuntime(PipelineRuntime):
        def _inputs(self, inputs: JsonRecord) -> JsonRecord:
            # Agent hands the input_refs[0] descriptor in workspace_ref; the
            # existing handoff pipeline requires run_ref. Keep both identities.
            result = dict(inputs)
            if "workspace_ref" in result and "run_ref" not in result:
                result["run_ref"] = result["workspace_ref"]
            binding = self.node_registry._binding()
            result["photo_handoff_digest"] = binding["handoff_digest"]
            descriptor = local_path(self.root, result.get("workspace_ref", result.get("run_ref")))
            handoff = validate_video_handoff(json.loads(descriptor.read_text(encoding="utf-8")), binding["identity"], expected_handoff_digest=binding["handoff_digest"])
            full = self.node_registry._descriptor(self.root, str(descriptor.relative_to(self.root)), handoff)
            from bridge.openclaw_product_contract import video_digest
            result["photo_descriptor_digest"] = video_digest({k: v for k, v in full.items() if k != "retryShotId"})
            result["photo_tts_digest"] = file_sha256(local_path(self.root, handoff["tts_ref"])) if handoff["tts_ref"] is not None else None
            if full['narration'] is not None:
                audio = local_path(self.root, handoff['tts_ref'])
                meta = full['narration']['artifact']
                if meta['sha256'] != 'sha256:' + result['photo_tts_digest'] or meta['sizeBytes'] != audio.stat().st_size or meta['mimeType'] != 'audio/wav':
                    raise ProductContractError('photo_narration_digest_rejected')
            images = []
            for item in full.get('shotImageInputs', []):
                if item['shotId'] not in {r['shot']['shotId'] for r in full['shots']}:
                    raise ProductContractError('photo_image_identity_rejected')
                image = local_path(self.root, 'video-inputs/' + full['identity']['jobId'] + '/shot-images/' + item['shotId'] + '.jpg')
                from video_tools.video_derivatives import inspect_jpeg
                inspect_jpeg(image)
                digest = file_sha256(image)
                if item['artifact']['sha256'] != 'sha256:' + digest or image.stat().st_size != item['artifact']['sizeBytes'] or item['artifact']['mimeType'] != 'image/jpeg':
                    raise ProductContractError('photo_image_digest_rejected')
                images.append(digest)
            result['photo_image_digests'] = images
            project_root = Path(binding["project_root"]).resolve()
            result["photo_source_digests"] = [file_sha256(local_path(project_root, ref)) for ref in binding["source_refs"]]
            return result

        def create_run(self, pipeline_id, version, digest, *, run_ref, inputs):
            try:
                normalized = self._inputs(inputs)
                if for_agent:
                    job_id = self.node_registry._binding()["identity"]["job_id"]
                    expected_ref = "runs/" + hashlib.sha256(job_id.encode()).hexdigest()[:32]
                    if run_ref != expected_ref:
                        raise ProductContractError("video_identity_rejected")
            except (ProductContractError, OSError, ValueError, TypeError, KeyError) as exc:
                return Outcome(status="pending_manual", code=getattr(exc, "code", "photo_binding_rejected"))
            return super().create_run(pipeline_id, version, digest, run_ref=run_ref, inputs=normalized)

        def create_video_shot_image(self, run_ref, *, task, inputs):
            registry = self.node_registry
            try:
                normalized = self._inputs(inputs)
                binding = registry._binding()
                handoff = json.loads(local_path(self.root, normalized['workspace_ref']).read_text())
                descriptor = registry._descriptor(self.root, normalized['workspace_ref'], handoff)
                expected = 'runs/' + hashlib.sha256(binding['identity']['job_id'].encode()).hexdigest()[:32]
                if run_ref != expected or descriptor.get('shotImageTask') != task or task.get('shotId') not in {r['shot']['shotId'] for r in descriptor['shots']}:
                    raise ProductContractError('photo_image_identity_rejected')
                output = local_path(self.root, run_ref)
                output.mkdir(parents=True, exist_ok=True)
                root = Path(binding['project_root']).resolve()
                sources = [local_path(root, ref) for ref in binding['source_refs']]
                before = {p: file_sha256(p) for p in sources}
                registry.descriptor = descriptor; registry.workspace_root = self.root
                if task['action'] == 'source_frame':
                    videos = [p for p in sources if p.suffix.lower() in {'.mp4', '.mov', '.mkv', '.webm', '.m4v'}]
                    if len(videos) != 1:
                        raise ProductContractError('photo_source_frame_rejected')
                    registry.image_source = videos[0]
                elif task['action'] == 'code_render':
                    from video_tools.video_derivatives import confirmed_manifest
                    row = next(r for r in descriptor['shots'] if r['shot']['shotId'] == task['shotId'])
                    if not row.get('renderCode'):
                        raise ProductContractError('photo_render_code_rejected')
                    steps = [s for s in binding['steps'] if s['action'] in {'compose', 'teaching_clips'} and s['function'] == s['action']]
                    if len(steps) != 1:
                        raise ProductContractError('photo_image_action_unavailable')
                    step = steps[0]
                    manifest = registry._argument(step['kwargs']['manifest_path'], root=root, handoff=handoff, output_root=output)
                    registry.image_manifest = confirmed_manifest(manifest, descriptor, self.root,
                        output / 'confirmed-image.json', teaching=step['action'] == 'teaching_clips')
                else:
                    raise ProductContractError('photo_image_action_rejected')
                native = registry._invoke({'action': 'shot_image', 'function': 'create_shot_image', 'kwargs': {}},
                    root=root, handoff=handoff, output_root=output)
                if normalized != self._inputs(inputs) or before != {p: file_sha256(p) for p in sources}:
                    raise ProductContractError('video_identity_rejected')
                image = Path(native['image_path']).resolve()
                from video_tools.video_derivatives import inspect_jpeg
                inspect_jpeg(image)
                return {'image_ref': str(image.relative_to(self.root)), 'shotId': task['shotId']}
            except (ProductContractError, OSError, ValueError, TypeError, KeyError) as exc:
                RemoteError = _component("remote_client", "RemoteError")
                raise RemoteError(getattr(exc, 'code', 'photo_image_action_rejected')) from exc
            finally:
                registry.descriptor = None; registry.image_source = None; registry.image_manifest = None

        def render_video_revision(self, run_ref, *, shot_ids, previous_job_id, inputs):
            try:
                normalized = self._inputs(inputs)
                handoff = json.loads(local_path(self.root, normalized['workspace_ref']).read_text())
                descriptor = self.node_registry._descriptor(self.root, normalized['workspace_ref'], handoff)
                if descriptor.get('renderShotIds') != shot_ids or descriptor.get('previousJobId') != previous_job_id or not isinstance(previous_job_id, str) or not previous_job_id or previous_job_id == descriptor['identity']['jobId']:
                    raise ProductContractError('photo_shot_revision_rejected')
                previous_ref = 'runs/' + hashlib.sha256(previous_job_id.encode()).hexdigest()[:32]
                previous, _ = self._load(previous_ref)
                if previous is None or previous['status'] not in {'succeeded', 'pending_manual'}:
                    raise ProductContractError('photo_previous_run_unavailable')
                prior_inputs = json.loads(previous['inputs_json'])
                prior = json.loads(local_path(self.root, prior_inputs['workspace_ref']).with_name('video.json').read_text())
                from bridge.openclaw_product_contract import video_digest
                if prior_inputs['photo_descriptor_digest'] != video_digest({k: v for k, v in prior.items() if k != 'retryShotId'}):
                    raise ProductContractError('photo_previous_run_changed')
                keys = ('publicTenantId', 'publicContentId', 'publicVariantId', 'workRevision', 'photoProjectId', 'photoProjectRevision', 'catalogDigest')
                if prior['identity']['jobId'] != previous_job_id or any(prior['identity'][k] != descriptor['identity'][k] for k in keys) or prior['documentRef'] != descriptor['documentRef'] or prior['script'] != descriptor['script']:
                    raise ProductContractError('photo_previous_run_rejected')
                if any(prior_inputs[k] != normalized[k] for k in ('photo_tts_digest', 'photo_source_digests')):
                    raise ProductContractError('photo_previous_run_changed')
                prior_rows = {r['shot']['shotId']: r for r in prior['shots']}
                for row in descriptor['shots']:
                    if row['shot']['shotId'] not in shot_ids and prior_rows.get(row['shot']['shotId']) != row:
                        raise ProductContractError('photo_unselected_shot_changed')
                prior_animations = {a['animationId']: a for a in prior['animations'] if a['shotId'] not in shot_ids}
                current_animations = {a['animationId']: a for a in descriptor['animations'] if a['shotId'] not in shot_ids}
                if prior_animations != current_animations:
                    raise ProductContractError('photo_unselected_shot_changed')
                binding = self.node_registry._binding()
                actions = [s['action'] for s in binding['steps'] if s['action'] in {'compose', 'teaching_clips'} and s['function'] == s['action']]
                if len(actions) != 1:
                    raise ProductContractError('photo_plan_revision_unavailable')
                created = self.create_run(previous['pipeline_id'], previous['version'], previous['catalog_digest'], run_ref=run_ref, inputs=inputs)
                if created.status in {'pending_manual', 'cancelled'}:
                    return created
                run, _ = self._load(run_ref)
                if run['status'] == 'succeeded':
                    return self.execute(run_ref, inputs=inputs)
                action = actions[0]
                destination = local_path(self.root, run_ref + '/' + action)
                marker = local_path(self.root, run_ref + '/revision-origin.json')
                origin = {'previousJobId': previous_job_id, 'descriptorDigest': normalized['photo_descriptor_digest']}
                if destination.exists():
                    if not marker.is_file() or json.loads(marker.read_text()) != origin:
                        raise ProductContractError('photo_previous_run_rejected')
                else:
                    from video_tools.video_derivatives import clone_render_cache
                    clone_render_cache(local_path(self.root, previous_ref + '/' + action), destination)
                    atomic_write_text(marker, json.dumps(origin), encoding=None)
                return self.execute(run_ref, inputs=inputs)
            except (ProductContractError, OSError, ValueError, TypeError, KeyError) as exc:
                return Outcome(status='pending_manual', code=getattr(exc, 'code', 'photo_shot_revision_rejected'))

        def retry_video_shot(self, run_ref, *, shot_id, inputs):
            try:
                normalized = self._inputs(inputs)
                binding = self.node_registry._binding()
                path = local_path(self.root, normalized["workspace_ref"])
                handoff = json.loads(path.read_text())
                descriptor = self.node_registry._descriptor(self.root, normalized["workspace_ref"], handoff)
                if descriptor.get("retryShotId") != shot_id or shot_id not in {r["shot"]["shotId"] for r in descriptor["shots"]}:
                    raise ProductContractError("photo_shot_retry_rejected")
                render_steps = [s for s in binding["steps"] if s['action'] in {'compose', 'teaching_clips'} and s['function'] == s['action']]
                if len(render_steps) != 1:
                    raise ProductContractError("photo_shot_retry_unavailable")
                run, nodes = self._load(run_ref)
                if run is None or run["status"] != "pending_manual" or json.loads(run["inputs_json"]) != normalized:
                    raise ProductContractError("photo_shot_retry_rejected")
                native = json.loads(local_path(self.root, run_ref + '/native-' + render_steps[0]['action'] + '.json').read_text())
                if native.get("status") != "failed" or {s["id"] for s in native.get("shots", []) if s.get("status") == "failed"} != {shot_id}:
                    raise ProductContractError("photo_shot_retry_rejected")
                pipeline = self.catalog.resolve(run["pipeline_id"], run["version"], run["catalog_digest"])
                if len(pipeline["nodes"]) != 1 or pipeline["nodes"][0]["type"] != "edit.handoff":
                    raise ProductContractError("photo_shot_retry_unavailable")
                # Reuse the canonical run/receipt store; only this single handoff node is invalidated.
                with self._db() as db:
                    changed = db.execute("UPDATE analysis_runs SET status='created' WHERE run_ref=? AND status=?", (run_ref, run["status"]))
                    if changed.rowcount != 1:
                        raise ProductContractError("photo_shot_retry_rejected")
                    db.execute("DELETE FROM node_receipts WHERE run_ref=?", (run_ref,))
                self.node_registry.retry_shot_id = shot_id
                try:
                    return super().execute(run_ref, inputs=normalized)
                finally:
                    self.node_registry.retry_shot_id = None
            except (ProductContractError, OSError, ValueError, TypeError, KeyError) as exc:
                return Outcome(status="pending_manual", code=getattr(exc, "code", "photo_shot_retry_rejected"))

        def execute(self, run_ref, *, inputs):
            # Replay still checks today's binding and descriptor. The canonical
            # runtime stores refs, which alone do not freeze referenced content.
            try:
                normalized = self._inputs(inputs)
                binding = self.node_registry._binding()
                descriptor = local_path(self.root, normalized.get("workspace_ref", normalized.get("run_ref")))
                validate_video_handoff(json.loads(descriptor.read_text(encoding="utf-8")), binding["identity"], expected_handoff_digest=binding["handoff_digest"])
                run, _ = self._load(run_ref)
                if run is not None and json.loads(run["inputs_json"]) != normalized:
                    raise ProductContractError("video_identity_rejected")
            except (ProductContractError, OSError, ValueError, TypeError, KeyError) as exc:
                return Outcome(status="pending_manual", code=getattr(exc, "code", "photo_binding_rejected"))
            return super().execute(run_ref, inputs=normalized)

    def create(workspace, catalog):
        return PhotoRuntime(workspace, catalog=catalog, node_registry=registry_for(catalog))
    return create


def runtime_factory(binding_path: Path, *, live: bool = False, for_agent: bool = False):
    """Explicit-tool entry: the caller names a local binding file."""
    assert_compatible()
    return _runtime_builder(lambda catalog: PhotoNodeRegistry(catalog, binding_path, live=live), for_agent=for_agent)


def installed_runtime_factory(store: ProjectStore, *, device_id: str, provider: str | None = None, live: bool = False, media_root: Path | None = None):
    """Factory for the installed Agent's watch.

    A formal video job arrives with the run binding the Studio port returned; its
    binding is read from the record delivered to the selected project, so no
    binding file, environment variable or root-level video.json is consulted.
    Jobs without a run binding keep the installed Agent's default runtime.
    """
    from media_ops.media_project_selection import delivered_context, resolve_run_binding

    def create(workspace: Path, catalog: RuntimeCatalog, *, run_binding: Mapping[str, JsonValue] | None = None):
        manifest = getattr(catalog, "manifest", None)
        if not isinstance(manifest, dict) or _catalog_error(manifest, load_snapshot()):
            raise ProductContractError("catalog_mismatch", "runtime_catalog_invalid")
        # The factory is also called directly, without the watch CLI or Studio port.
        assert_compatible()
        if run_binding is None:
            runtime = _component("pipeline_runtime", "PipelineRuntime")
            registry = _component("node_registry", "NodeRegistry")
            return runtime(workspace, catalog=catalog, node_registry=registry(catalog, provider=provider))

        def source() -> JsonRecord:
            return resolve_run_binding(run_binding, store=store, device_id=device_id, media_root=media_root)

        def refine_context(identity):
            source()
            ctx = delivered_context(store, run_binding["project_id"], identity, media=media_root)
            if ctx["workspace"] != workspace.resolve() or ctx["run_record"]["job_id"] != run_binding["job_id"]:
                raise ProductContractError("photo_binding_rejected")
            return ctx

        return _runtime_builder(lambda current: PhotoNodeRegistry(current, None, live=live, binding_source=source,
                                                                  refine_context=refine_context), for_agent=True)(workspace, catalog)
    return create
