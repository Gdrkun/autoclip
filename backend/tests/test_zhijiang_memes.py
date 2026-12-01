"""Offline assertions for the Zhijiang selection and replay evidence boundary."""
from datetime import date
import json
import subprocess

import pytest
import requests

from backend.pipeline.quality import to_seconds, to_srt_time
from backend.services import zhijiang_memes as memes
from backend.services.studio import store
from backend.tests.test_cli import data_dir, isolated_db  # noqa: F401
from backend.tests.test_studio import client, root, source  # noqa: F401


REPLAY = 'https://www.bilibili.com/video/BV1sw4m1a7pT/?p=2'
LINES = ['彩虹校车的报名今天开启', '来报名彩虹校车', '每辆车都会配一只会唱歌的车铃',
         '来报名彩虹校车', '主要业务其实是帮你送外卖', '等等你这是在认真招生吗']


def material(offset=0):
    return [{'start_time': to_srt_time(offset + 5 * i), 'end_time': to_srt_time(offset + 5 * i + 4), 'text': text}
            for i, text in enumerate(LINES)]


def replay_rows():
    return [{'start_sec': 5 * i, 'end_sec': 5 * i + 4, 'content': text,
             'speaker_name': memes.MEMBERS[i], 'speaker_conf': .73 if i != 2 else .45}
            for i, text in enumerate(LINES)]


@pytest.mark.parametrize('invalid', ['https://www.bilibili.com.evil.test/video/BV1sw4m1a7pT/',
                                     'https://www.bilibili.com/video/BV1sw4m1a7pT/?p=1&p=2',
                                     'http://www.bilibili.com/video/BV1sw4m1a7pT/',
                                     'https://www.bilibili.com/video/av1/',
                                     'https://b23.tv/fixture'])
def test_explicit_replay_validation(invalid):
    from backend.services.studio.models import ImportOptions
    with pytest.raises(ValueError):
        ImportOptions(zhijiang_memes=True, zhijiang_replay=invalid)
    assert ImportOptions(zhijiang_memes=True, zhijiang_replay=REPLAY + '&share_source=copy').zhijiang_replay == REPLAY
    assert 'zhijiang_memes' not in ImportOptions().model_dump()


def test_remote_speaker_is_only_a_hint_and_positions_are_from_current_subtitles():
    rows = replay_rows()
    rows.append({**rows[0], 'start_sec': 120, 'end_sec': 124})
    aligned = memes._aligned_turns(memes._local_cues(material(1)), rows)
    assert len(aligned) == 6
    assert aligned[0]['start'] == 1 and aligned[-1]['end'] == 30
    assert [row.get('speaker_hint') for row in aligned] == ['嘉然', '贝拉', None, '向晚', '心宜', '思诺']
    assert not memes._aligned_turns(memes._local_cues(material(40)), rows)
    assert not memes._aligned_turns(memes._local_cues(material()), rows[:2])


def test_replay_request_only_sends_public_identity_and_bounded_times(monkeypatch):
    calls = []

    def request(_session, url, **kwargs):
        calls.append((url, kwargs))
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({'video': {'bvid': 'BV1sw4m1a7pT', 'page': 2,
                                                  'pub_date': '2024-06-29'}, 'items': replay_rows()}).encode()
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests.Session, 'get', request)
    result, status, published = memes._fetch_replay(memes.parse_replay(REPLAY), memes._local_cues(material()), 'p')
    assert status == 'matched' and published == date(2024, 6, 29) and len(result) == len(LINES)
    assert len(calls) == 1
    url, kwargs = calls[0]
    assert url == f'{memes.API}/videos/BV1sw4m1a7pT/subtitles'
    assert kwargs['params'] == {'page': 2, 'start_sec': 0, 'end_sec': 1200, 'limit': 1000}
    assert kwargs['allow_redirects'] is False


def test_wrong_returned_part_fails_without_adding_evidence(monkeypatch):
    monkeypatch.setattr(memes, '_get_json', lambda *args: {'video': {'bvid': 'BV1sw4m1a7pT', 'page': 1},
                                                          'items': replay_rows()})
    rows, status, _ = memes._fetch_replay(memes.parse_replay(REPLAY), memes._local_cues(material()), 'p')
    assert rows == [] and status == 'unavailable'


def test_repeated_public_line_can_reference_other_replays(monkeypatch):
    calls = []

    def get_json(_session, path, params, _deadline):
        calls.append((path, params))
        return {'items': [
            {'bvid': 'BV1sw4m1a7pT', 'page': 2, 'content': '来报名彩虹校车'},
            {'bvid': 'BV1xx411c7mD', 'page': 1, 'content': '来报名彩虹校车啦', 'title': '同词的较早回放'},
            {'bvid': 'BV1xx411c7mD', 'page': 1, 'content': '来报名彩虹校车'},
            {'bvid': 'BV1ab411c7mG', 'page': 1, 'content': '词不相同的台词'},
        ]}

    monkeypatch.setattr(memes, '_get_json', get_json)
    turns = memes._aligned_turns(memes._local_cues(material()), replay_rows())
    related = memes._earlier_mentions(memes.parse_replay(REPLAY), turns, date(2024, 6, 29), 'p')
    assert calls == [('/search', {'q': '来报名彩虹校车', 'date_to': '2024-06-28', 'fuzzy': 'false', 'limit': 6})]
    assert related[0]['times'] == [5, 15]
    assert [source['bvid'] for source in related[0]['sources']] == ['BV1xx411c7mD']


def test_local_only_selection_uses_confirmed_knowledge_of_the_sixth_member(data_dir, isolated_db, monkeypatch):
    from backend.pipeline.clip_finder import find_clips
    from backend.services import creator_knowledge, creator_library
    from backend.services.studio.models import ImportOptions

    item = creator_knowledge.Knowledge(subjects='思诺', kind='meme', title='彩虹校车前情', explanation='故作正经介绍业务',
                                      triggers=['彩虹校车'], reference_id='fixture', source_title='参考样例',
                                      transcript_source='provided', status='confirmed',
                                      evidence={'start_ms': 1000, 'end_ms': 3000, 'quote': '合成参考台词'})
    monkeypatch.setattr(creator_knowledge, 'load', lambda: creator_knowledge.KnowledgeBase(items=[item]))
    monkeypatch.setattr(memes, '_fetch_replay', lambda *args: pytest.fail('Private material went online'))
    store.directory('live').mkdir(parents=True)
    store.directory('ordinary').mkdir(parents=True)
    store.write('live', {'plan': {'overrides': ImportOptions(zhijiang_memes=True).model_dump()}})
    store.write('ordinary', {})

    def choose(prompt, payload):
        assert '彩虹校车前情' in prompt and '旧梗回扣' in prompt
        assert set(payload) == {'rows'}
        return {'clips': [{'start': 0, 'end': 5, 'title': '招生结果变成外卖', 'reason': '保留招生铺垫和反应', 'score': .95}]}

    with memes.project_context('live', True), creator_library.project_context('live'):
        memes.prepare('live', material())
        clips = find_clips(material(), choose, threshold=.7)
    assert to_seconds(clips[0]['end_time']) == 29
    assert store.read('live')['zhijiang_memes']['status'] == 'local'
    assert 'zhijiang_memes' not in store.read('ordinary') and not memes.enabled()


@pytest.mark.parametrize('status', ['not_indexed', 'unavailable', 'unaligned'])
def test_replay_fallback_keeps_current_stream_selectable(status, data_dir, isolated_db, monkeypatch):
    from backend.pipeline.clip_finder import find_clips

    store.directory('p').mkdir(parents=True)
    store.write('p', {'plan': {'overrides': {'zhijiang_memes': True, 'zhijiang_replay': REPLAY}}})
    payload = (replay_rows(), 'matched', None) if status == 'unaligned' else ([], status, None)
    monkeypatch.setattr(memes, '_fetch_replay', lambda *args: payload)
    monkeypatch.setattr(memes, '_earlier_mentions', lambda *args: pytest.fail('Unaligned material supplied a query'))

    def choose(prompt, data):
        assert '允许选没有历史条目的新梗' in prompt and set(data) == {'rows'}
        return {'clips': [{'start': 0, 'end': 5, 'title': '校车原来送外卖', 'score': .9}]}

    with memes.project_context('p', True):
        entries = material(40)
        memes.prepare('p', entries)
        assert find_clips(entries, choose, threshold=.7)
    assert store.read('p')['zhijiang_memes']['status'] == status


def test_multipart_mode_and_replay_are_persisted_on_the_project(client, monkeypatch):
    from backend.services.studio import jobs
    requested = []
    monkeypatch.setattr(jobs, 'inspect_project', lambda _, options, *args, **kwargs: requested.append(options) or 'run')
    target = client.post('/studio/import', data={'auto_start': 'true', 'zhijiang_memes': 'true',
                                                 'zhijiang_replay': REPLAY},
                         files={'video': ('fixture.mp4', b'test bytes', 'video/mp4')})
    assert target.status_code == 200, target.text
    assert requested[0].auto_start and requested[0].zhijiang_memes and requested[0].zhijiang_replay == REPLAY
    from backend.core.database import SessionLocal
    from backend.models.project import Project
    with SessionLocal() as session:
        saved = session.get(Project, target.json()['project_id']).processing_config['smart_import']
    assert saved['zhijiang_memes'] and saved['zhijiang_replay'] == REPLAY


def test_invalid_multipart_replay_is_rejected_without_dispatch(client, monkeypatch):
    from backend.services.studio import jobs
    monkeypatch.setattr(jobs, 'inspect_project', lambda *args, **kwargs: pytest.fail('Invalid replay was dispatched'))
    target = client.post('/studio/import', data={'zhijiang_memes': 'true',
                                                 'zhijiang_replay': 'https://example.com/video/BV1sw4m1a7pT/'},
                         files={'video': ('fixture.mp4', b'test bytes', 'video/mp4')})
    assert target.status_code == 422 and target.json()['detail'][0]['loc'] == ['body', 'zhijiang_replay']


def test_agent_meme_mode_selects_and_renders_a_real_cut(data_dir, isolated_db, tmp_path, monkeypatch):
    from backend import mcp_server
    from backend.core import database
    from backend.services import simple_pipeline_adapter
    from backend.services.studio import intelligence, jobs
    from backend.tasks import processing
    from backend.utils.ffmpeg_utils import get_ffmpeg_path, get_ffprobe_path

    # Share the same temporary database across the eager Celery task and the Studio worker.
    monkeypatch.setattr(jobs, 'render_executor', jobs.executor)
    monkeypatch.setattr(processing, 'session_scope', database.session_scope)
    monkeypatch.setattr(simple_pipeline_adapter.SimplePipelineAdapter, '_preflight_llm', lambda *_: None)
    monkeypatch.setattr(jobs, '_posts_for', lambda *args: {})
    monkeypatch.setattr(jobs, '_complete_thought_bounds', lambda _project_id, cuts: cuts)
    monkeypatch.setattr(memes, '_fetch_replay', lambda replay, *_: (replay_rows(), 'matched', None))
    requested = []

    def chooser(prompt, payload):
        requested.append((prompt, payload))
        return {'clips': [{'start': 0, 'end': 5, 'title': '彩虹校车原来送外卖', 'reason': '招生说明突然变成送外卖', 'score': .96}]}

    monkeypatch.setattr(intelligence, 'text_json', chooser)
    source = tmp_path / 'synthetic.mp4'
    srt = source.with_suffix('.srt')
    srt.write_text('\n\n'.join(f"{i}\n{row['start_time']} --> {row['end_time']}\n{row['text']}"
                              for i, row in enumerate(material(), 1)) + '\n', encoding='utf-8')
    subprocess.run([get_ffmpeg_path(), '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=12:duration=32',
                    '-threads', '1', '-f', 'lavfi', '-i', 'sine=frequency=400:duration=32',
                    '-shortest', '-y', str(source)], check=True, capture_output=True)
    original = source.read_bytes()
    started = mcp_server.start_quick_output(str(source), ['bilibili'], srt_path=str(srt),
                                            zhijiang_memes=True, zhijiang_replay=REPLAY)
    assert started['ok'], started
    from backend.services.quick_output_runner import wait
    result = wait(started['project_id'], timeout=45, interval=.1)
    assert result['status'] == 'completed', result
    assert result['zhijiang_memes']['matched_cues'] == 6 and result['zhijiang_memes']['page'] == 2
    assert requested and '旧梗回扣' in requested[0][0] and len(requested[0][1]['replay_turns']) == 6
    assert source.read_bytes() == original
    scene = store.read(started['project_id'])['drafts'][0]['scenes'][0]
    assert scene['start'] == 0 and scene['end'] == 29 and scene['evidence'] == '招生说明突然变成送外卖'
    output = result['outputs'][0]['video_path']
    metadata = json.loads(subprocess.check_output([get_ffprobe_path(), '-v', 'error', '-show_format', '-show_streams', '-of', 'json', output]))
    assert {s['codec_type'] for s in metadata['streams']} >= {'video', 'audio'}
    assert 28.5 <= float(metadata['format']['duration']) <= 34
    subprocess.run([get_ffmpeg_path(), '-v', 'error', '-i', output, '-f', 'null', '-'], check=True, capture_output=True)
