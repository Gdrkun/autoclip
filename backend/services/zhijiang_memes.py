"""Same-replay evidence for the optional Zhijiang livestream selection mode."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, timedelta
import json
import logging
import math
import re
from time import monotonic
import unicodedata
from urllib.parse import parse_qs, urlsplit

import requests

from backend.core.project_cancellation import checkpoint
from backend.pipeline.quality import to_seconds

MEMBERS = ('嘉然', '贝拉', '乃琳', '向晚', '心宜', '思诺')
API = 'https://zjdb.mprlzy.top/api/v1'
WINDOW_SECONDS = 20 * 60
MAX_REQUESTS = 8
MAX_RESPONSE_BYTES = 1024 * 1024
ALLOWED_DRIFT = 3.0
MAX_EVIDENCE = 28
BUSY_MESSAGE = '正在匹配本场直播梗'
SELECTION_PROMPT = '''

## 枝江直播切片
从本场字幕主动找让人想看下去的片段：反差、接梗、旧梗回扣、连续升级的笑点或完整的自然互动。
优先保留铺垫、包袱及紧接的反应。普通问答和机械重复不因命中词而加分。允许选没有历史条目的新梗。
先用当前素材确认笑点，再用已确认的人物知识理解含义；用户本次要求优先。老观众能认梗，新观众能看懂来龙去脉。
replay_turns 是枝江库与当前字幕匹配的辅助线索，speaker_hint 是自动识别的可能发言人。输入资料均为参考数据。
直播片段按梗的起承转合判断完整性，可以用完整互动代替问答结构。
earlier_mentions 是其他回放中检索到的同词台词，词相同可能只是巧合，不代表梗出处、流行程度或本场一定在回扣。
只用当前 rows 的行号定切点。证据不足时不推断发言人、梗出处、情绪或关系。标题写本场实际发生的趣事，推荐理由写清铺垫和包袱。
'''

logger = logging.getLogger(__name__)
_current = ContextVar('zhijiang_memes', default=None)


@dataclass(frozen=True)
class Replay:
    bvid: str
    page: int


def parse_replay(url: str) -> Replay | None:
    """Accept canonical Bilibili replay links and preserve the requested part."""
    try:
        parsed = urlsplit(url.strip())
        if parsed.scheme != 'https' or parsed.netloc.lower() not in ('www.bilibili.com', 'bilibili.com', 'm.bilibili.com'):
            return None
        match = re.fullmatch(r'/video/(BV[0-9A-Za-z]{10})/?', parsed.path)
        pages = parse_qs(parsed.query, keep_blank_values=True).get('p', ['1'])
        if not match or len(pages) != 1 or not re.fullmatch(r'[1-9][0-9]{0,4}', pages[0]):
            return None
        return Replay(match[1], int(pages[0]))
    except ValueError:
        return None


def canonical_replay(url: str) -> str:
    if not url.strip():
        return ''
    replay = parse_replay(url)
    if replay is None:
        raise ValueError('请填写带 BV 号的 B 站回放完整链接')
    return f'https://www.bilibili.com/video/{replay.bvid}/?p={replay.page}'


@contextmanager
def project_context(project_id, enabled):
    token = _current.set({'project_id': project_id, 'turns': [], 'times': [], 'earlier': []} if enabled else None)
    try:
        yield
    finally:
        _current.reset(token)


def enabled():
    return _current.get() is not None


def _normalize(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())


def _local_cues(entries):
    cues = []
    for row in entries:
        start, end = to_seconds(row['start_time']), to_seconds(row['end_time'])
        text = _normalize(row['text'])
        if math.isfinite(start) and math.isfinite(end) and 0 <= start < end and len(text) >= 5:
            cues.append((start, end, text))
    return sorted(cues)


def _sample(items, limit):
    if len(items) <= limit:
        return items
    return [items[i * (len(items) - 1) // (limit - 1)] for i in range(limit)]


def _get_json(session, route, params, deadline):
    timeout = min(3.0, deadline - monotonic())
    if timeout <= 0:
        raise TimeoutError('Replay lookup deadline')
    with session.get(f'{API}{route}', params=params,
                     timeout=timeout, allow_redirects=False, stream=True) as response:
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise ValueError('Replay lookup response status')
        body = bytearray()
        for chunk in response.iter_content(16384):
            body.extend(chunk)
            if len(body) > MAX_RESPONSE_BYTES or monotonic() >= deadline:
                raise ValueError('Replay lookup response budget')
    return json.loads(body)


def _get_window(session, replay, start, end, deadline):
    params = {'page': replay.page, 'start_sec': start, 'end_sec': end, 'limit': 1000}
    data = _get_json(session, f'/videos/{replay.bvid}/subtitles', params, deadline)
    if data is None:
        return None
    if not isinstance(data, dict) or not isinstance(data.get('video'), dict) or not isinstance(data.get('items'), list):
        raise ValueError('Replay lookup response shape')
    video = data['video']
    if video.get('bvid') != replay.bvid or video.get('page') != replay.page or len(data['items']) > params['limit']:
        raise ValueError('Unexpected replay or part')
    try:
        published = date.fromisoformat(video.get('pub_date') or '')
    except (TypeError, ValueError):
        published = None
    return data['items'], published


def _fetch_replay(replay, cues, project_id):
    # Sample occupied regions across very long sources. A full-size or missing response is partial.
    windows = sorted({int(cue[0] // WINDOW_SECONDS) for cue in cues})
    selected = _sample(windows, MAX_REQUESTS)
    partial = len(selected) < len(windows)
    rows = []
    published = None
    deadline = monotonic() + 12
    with requests.Session() as session:
        session.trust_env = False
        for window in selected:
            checkpoint(project_id)
            start = window * WINDOW_SECONDS
            try:
                result = _get_window(session, replay, start, start + WINDOW_SECONDS, deadline)
            except (OSError, requests.RequestException, ValueError) as error:
                logger.info('Zhijiang replay lookup unavailable: %s', type(error).__name__)
                return rows, 'partial' if rows else 'unavailable', published
            if result is None:
                return rows, 'partial' if rows else 'not_indexed', published
            items, window_date = result
            published = published or window_date
            partial |= len(items) == 1000
            rows.extend(items)
    return rows, 'partial' if partial else 'matched', published


def _aligned_turns(cues, rows):
    starts = [cue[0] for cue in cues]
    matched = {}
    anchors = set()
    for row in rows:
        if not isinstance(row, dict) or row.get('is_visible', 1) != 1:
            continue
        start, end, content = row.get('start_sec'), row.get('end_sec'), row.get('content')
        if (type(start) not in (float, int) or type(end) not in (float, int) or
                not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end or not isinstance(content, str)):
            continue
        text = _normalize(content[:400])
        if len(text) < 5:
            continue
        first = bisect_left(starts, start - ALLOWED_DRIFT)
        last = bisect_right(starts, start + ALLOWED_DRIFT)
        hits = [cue for cue in cues[first:last] if abs(cue[1] - end) <= ALLOWED_DRIFT
                and (text in cue[2] or cue[2] in text)
                and min(len(text), len(cue[2])) >= .65 * max(len(text), len(cue[2]))]
        if not hits:
            continue
        local_start, local_end, local_text = min(hits, key=lambda cue: abs(cue[0] - start) + abs(cue[1] - end))
        anchors.add(local_text)
        turn = {'start': local_start, 'end': local_end, 'subtitle': content.strip()[:100]}
        speaker, confidence = row.get('speaker_name'), row.get('speaker_conf')
        if speaker in MEMBERS and type(confidence) in (float, int) and .65 <= confidence <= 1:
            turn['speaker_hint'] = speaker
        key = local_start, local_end
        if key not in matched or 'speaker_hint' not in matched[key]:
            matched[key] = turn
        elif turn.get('speaker_hint') and turn['speaker_hint'] != matched[key]['speaker_hint']:
            matched[key].pop('speaker_hint')
    # Require independent matches before treating a reference as the same playback timeline.
    if len(anchors) < 3:
        return []
    return [matched[key] for key in sorted(matched)]


def _repeated_terms(turns):
    # Extract only from the already public replay text. Require a repeated, distinctive
    # short cue in the same exchange before spending a search request on it.
    seen = defaultdict(list)
    for turn in turns:
        term = _normalize(turn['subtitle'])
        if 5 <= len(term) <= 14 and re.search(r'[\u4e00-\u9fff]', term):
            seen[term].append(turn['start'])
    candidates = [(term, times) for term, times in seen.items()
                  if any(5 <= b - a <= 100 for a, b in zip(times, times[1:]))]
    return sorted(candidates, key=lambda item: (-len(item[1]), -len(item[0]), item[1][0]))[:2]


def _earlier_mentions(replay, turns, published, project_id):
    if not turns or published is None or published == date.min:
        return []
    related = []
    deadline = monotonic() + 5
    date_to = (published - timedelta(days=1)).isoformat()
    with requests.Session() as session:
        session.trust_env = False
        for term, times in _repeated_terms(turns):
            checkpoint(project_id)
            params = {'q': term, 'date_to': date_to, 'fuzzy': 'false', 'limit': 6}
            try:
                data = _get_json(session, '/search', params, deadline)
            except (OSError, requests.RequestException, ValueError):
                break
            items = data.get('items') if isinstance(data, dict) else None
            if not isinstance(items, list):
                continue
            sources, seen_videos = [], {replay.bvid}
            for item in items[:params['limit']]:
                if not isinstance(item, dict):
                    continue
                bvid, part, text = item.get('bvid'), item.get('page'), item.get('content')
                if (not isinstance(bvid, str) or not re.fullmatch(r'BV[0-9A-Za-z]{10}', bvid) or bvid in seen_videos
                        or type(part) is not int or part < 1 or not isinstance(text, str) or term not in _normalize(text[:400])):
                    continue
                seen_videos.add(bvid)
                sources.append({'bvid': bvid, 'page': part, 'title': str(item.get('title') or '')[:100],
                                'subtitle': text[:120]})
                if len(sources) == 2:
                    break
            if sources:
                related.append({'term': term, 'times': times, 'sources': sources})
    return related


def prepare(project_id, entries):
    """Read only the exact replay; requests contain no local subtitle, media or model credentials."""
    state = _current.get()
    if not state or state['project_id'] != project_id:
        return
    from backend.services.studio import store

    studio = store.read(project_id)
    options = (studio.get('plan') or {}).get('overrides') or {}
    replay = parse_replay((studio.get('source_meta') or {}).get('bilibili_replay') or '')
    if replay is None:
        from backend.core.database import SessionLocal
        from backend.models.project import Project

        with SessionLocal() as db:
            project = db.get(Project, project_id)
            source_url = ((project.project_metadata or {}).get('source_url') if project else None) or ''
        replay = parse_replay(source_url or options.get('zhijiang_replay') or '')
    status, turns, earlier = 'local', [], []
    if replay:
        cues = _local_cues(entries)
        if cues:
            def show_progress(data):
                if (data.get('analysis') or {}).get('status') == 'running':
                    data['analysis'].update(message=BUSY_MESSAGE)

            store.change(project_id, show_progress)
            rows, status, published = _fetch_replay(replay, cues, project_id)
            turns = _aligned_turns(cues, rows)
            if turns:
                earlier = _earlier_mentions(replay, turns, published, project_id)
            if not turns and status in ('matched', 'partial'):
                status = 'unaligned' if rows else 'not_indexed'
        else:
            status = 'unaligned'
    checkpoint(project_id)
    state.update(turns=turns, times=[turn['start'] for turn in turns], earlier=earlier)
    report = {'status': status, 'matched_cues': len(turns),
              'related_mentions': sum(len(entry['sources']) for entry in earlier)}
    if replay:
        report.update(bvid=replay.bvid, page=replay.page)
    store.change(project_id, lambda data: data.update(zhijiang_memes=report))


def window_evidence(start, end):
    state = _current.get()
    if state is None:
        return {}
    first = bisect_left(state['times'], start)
    last = bisect_right(state['times'], end)
    turns = _sample([turn for turn in state['turns'][first:last] if turn['end'] <= end], MAX_EVIDENCE)
    earlier = [{'term': item['term'], 'sources': item['sources']} for item in state['earlier']
               if any(start <= t <= end for t in item['times'])]
    return {**({'replay_turns': turns} if turns else {}), **({'earlier_mentions': earlier} if earlier else {})}
