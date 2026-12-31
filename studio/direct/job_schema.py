"""Shared schema for direct video jobs."""


from typing import Any

from studio.constants import SHOT_PROPERTIES, COLUMN_FIELDS, SHORT_FIELDS, HANDOFF_REF
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord



def _direct_job_schema() -> 'JsonRecord':
    text = {'type': ['string', 'null']}
    seconds = {'type': ['number', 'null']}
    check_item = {'type': 'object', 'required': ['code', 'message'], 'properties': {
        'code': {'type': 'string'}, 'message': {'type': 'string'}, 'atSeconds': {'type': 'number'}}}
    checks = {'type': 'object', 'required': ['errors', 'warnings'], 'properties': {
        name: {'type': 'array', 'items': check_item} for name in ('errors', 'warnings')}}
    checks['properties']['warnings']['description'] = 'Nonblocking reminders. layout_bottom_gap marks >30% empty space below visible content in y=200..1500, using the rendered keyframe and edge-sampled background; it never triggers automatic rewriting.'
    checks['properties']['warnings']['examples'] = [[{'code': 'layout_bottom_gap', 'message': '画面下半截空着：主画面只占到 y=900，离字幕带还空 46.2%'}]]
    shot = {'shotId': {'type': 'string'}, 'dialogue': {'type': 'string'}, 'mainAction': text,
            'estimatedSeconds': {'type': 'number'}, 'measuredSeconds': seconds,
            'timingSource': {'enum': ['estimate', 'narration', 'proportional']},
            'status': {'enum': ['queued', 'writing', 'written', 'rendering', 'rendered', 'failed', 'interrupted']},
            'failureCode': text, 'attempts': {'type': 'integer', 'minimum': 0}, 'lastInstruction': text,
            'writingStartedAt': {'type': ['string', 'null'], 'format': 'date-time',
                                 'description': 'Latest model-writing start, including retries; retained after writing. Null before first write or when an older job did not record it.'},
            'writtenAt': text, 'renderedAt': text, 'codeChars': {'type': 'integer', 'minimum': 0},
            'posterRevision': {'type': 'integer', 'minimum': 0}, 'checks': checks}
    shot.update(SHOT_PROPERTIES)
    shot.update({key: {'type': ['string', 'null']} for key in COLUMN_FIELDS})
    shot['fromDraft'] = {'type': 'boolean'}
    shot_required = list(shot)
    shot.update({'recipe': {'type': ['object', 'null'], 'properties': {'id': {'type': 'string'}, 'name': {'type': 'string'}, 'chosenBy': {'enum': ['user', 'opus']}}},
                 'bars': {'anyOf': [{'const': 'auto'}, {'type': 'integer', 'minimum': 1, 'maximum': 8}]}, 'text': text})
    design = {'status': {'enum': ['pending', 'writing', 'done', 'failed']},
              'palette': {'type': ['object', 'null'], 'required': ['background', 'primary', 'accent', 'neutral'],
                          'properties': {k: {'type': 'string', 'pattern': '^#[0-9a-fA-F]{6}$'}
                                         for k in ('background', 'primary', 'accent', 'neutral')}},
              'typeScale': {'type': ['array', 'null'], 'minItems': 3, 'maxItems': 3, 'items': {'type': 'integer'}},
              'motionRules': text, 'banned': {'type': 'array', 'items': {'type': 'string'}}}
    design.update(SHORT_FIELDS)
    output = {'status': {'enum': ['none', 'composing', 'ready', 'failed']},
              'composedAt': {'type': ['string', 'null'], 'format': 'date-time',
                             'description': 'Latest successful composition time. Null before composition, during composition, after failure or shot rewrite, or for older jobs without a recorded time. Narration upload preserves it until recomposition.'},
              'kind': {'enum': ['silent', 'narrated', 'music']}, 'durationSeconds': seconds,
              'frames': {'type': ['integer', 'null']}, 'revision': {'type': 'integer', 'minimum': 0},
              'checks': {'type': 'object', 'required': ['playable', 'avOffsetSeconds', 'blackFrames'], 'properties': {
                  'playable': {'enum': ['pass', 'fail', 'unknown']}, 'avOffsetSeconds': seconds,
                  'blackFrames': {'enum': ['pass', 'fail', None]}}}}
    properties = {'jobId': {'type': 'string'}, 'projectId': {'type': 'string'},
                  'model': {'const': 'claude-opus-5-5'},
                  'status': {'enum': ['designing', 'writing', 'rendering', 'ready', 'composing', 'done', 'failed']},
                  'createdAt': {'type': 'string'}, 'updatedAt': {'type': 'string'}, 'failureCode': text,
                  'design': {'type': 'object', 'required': list(design), 'properties': design},
                  'shots': {'type': 'array', 'items': {'type': 'object', 'required': shot_required, 'properties': shot}},
                  'narration': {'type': 'object', 'required': ['status', 'durationSeconds'], 'properties': {
                      'status': {'enum': ['none', 'aligning', 'ready', 'invalid']}, 'durationSeconds': seconds}},
                  'output': {'type': 'object', 'required': list(output), 'properties': output}}
    properties['kind'] = {'enum': ['talk', 'promo']}
    required = list(properties)
    properties['promo'] = {'type': 'object', 'properties': {'trackId': {'type': 'string'}, 'trackTitle': {'type': 'string'}, 'bpm': seconds, 'startBar': {'type': 'integer'}, 'endBar': {'type': ['integer', 'null']}, 'seconds': seconds}}
    properties['handoff'] = {'anyOf': [HANDOFF_REF, {'type': 'null'}]}
    properties['handoffNewer'] = {'type': 'boolean'}
    return {'type': 'object', 'required': required + ['handoff', 'handoffNewer'], 'properties': properties, 'additionalProperties': False}


