"""Fault isolation for the roughcut schema, instance, and persisted bytes."""
import copy
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from studio.roughcut import store


FILE = 'editing-presets.schema.json'
VALID = {'schema_version': 'editing_presets_store_v1', 'revision': 1, 'presets': []}


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setitem(store.SCHEMAS, FILE, copy.deepcopy(store.SCHEMAS[FILE]))
    monkeypatch.setattr(store, 'VALIDATORS', {})
    monkeypatch.setattr(store, '_diagnosed_schemas', set())
    records = store.RoughcutStore(tmp_path)
    records.presets_path.parent.mkdir(parents=True)
    records.presets_path.write_text(json.dumps(VALID))
    return records


def test_bad_schema_concurrency_and_recovery(isolated, caplog):
    schema = store.SCHEMAS[FILE]
    original = copy.deepcopy(schema['$defs']['mine_store']['properties']['presets']['items'])
    schema['$defs']['mine_store']['properties']['presets']['items'] = []
    before = isolated.presets_path.read_bytes()

    def attempt(_):
        with pytest.raises(store._SchemaContractError) as error:
            isolated.mine()
        assert error.value.code == 'preset_store_unreadable'
        assert error.value.__cause__ is not None

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(attempt, range(12)))
    assert len(caplog.records) == 1
    assert not store.VALIDATORS
    assert isolated.presets_path.read_bytes() == before
    schema['$defs']['mine_store']['properties']['presets']['items'] = original
    assert isolated.mine() == VALID
    assert len(store.VALIDATORS) == 1


def test_missing_reachable_reference_is_a_contract_failure(isolated, caplog):
    store.SCHEMAS[FILE]['$defs']['mine_store']['properties']['presets']['items'] = {'$ref': '#/$defs/missing'}
    before = isolated.presets_path.read_bytes()
    with pytest.raises(store._SchemaContractError) as error:
        isolated.mine()
    assert error.value.code == 'preset_store_unreadable'
    assert error.value.__cause__ is not None
    assert not store.VALIDATORS
    assert len(caplog.records) == 1
    assert isolated.presets_path.read_bytes() == before


def test_instance_and_truncated_file_are_not_schema_failures(isolated, caplog):
    isolated.presets_path.write_text(json.dumps({**VALID, 'revision': False}))
    before = isolated.presets_path.read_bytes()
    with pytest.raises(store.RoughcutError) as error:
        isolated.mine()
    assert type(error.value) is store.RoughcutError
    assert error.value.code == 'preset_store_unreadable'
    assert error.value.__cause__ is None
    assert isolated.presets_path.read_bytes() == before
    isolated.presets_path.write_bytes(b'{')
    with pytest.raises(store.RoughcutError) as error:
        isolated.mine()
    assert type(error.value) is store.RoughcutError
    assert error.value.code == 'preset_store_unreadable'
    assert isinstance(error.value.__cause__, json.JSONDecodeError)
    assert isolated.presets_path.read_bytes() == b'{'
    assert not caplog.records


def test_unreadable_file_preserves_bytes_and_permission_cause(isolated, monkeypatch, caplog):
    path = isolated.presets_path
    before = path.read_bytes()
    path_type = type(path)
    original = path_type.read_bytes

    def denied(self):
        if self == path:
            raise PermissionError('private file name must not be logged')
        return original(self)

    monkeypatch.setattr(path_type, 'read_bytes', denied)
    with pytest.raises(store.RoughcutError) as error:
        isolated.mine()
    assert type(error.value) is store.RoughcutError
    assert error.value.code == 'preset_store_unreadable'
    assert isinstance(error.value.__cause__, PermissionError)
    assert original(path) == before
    assert not caplog.records
