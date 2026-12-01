"""Reuse recognized captions while keeping their visibility and source masking independent."""
from backend.services.studio.burned_subtitles import safe_caption_band

UNLOCATED_WARNING = '未找到可靠的原字幕范围，已保留画面与新字幕。'


def has_captions(value):
    document = value.get('speaker_subtitles') or {}
    return isinstance(document, dict) and bool(document.get('subtitles'))


def attach_document(project_id, value):
    if value.get('speaker_subtitles') or not value.get('speaker_colors', True):
        return value
    from backend.services.speaker_integration import load_document
    document = load_document(project_id)
    return {**value, 'speaker_subtitles': document.model_dump()} if document else value


def caption_band(generation):
    band = safe_caption_band(generation.get('burned_caption_band'))
    return list(band) if band else None


def active_caption_mask(value):
    if not value.get('mask_source_captions', True) or (not value.get('subtitles', True) and value.get('speaker_subtitles')):
        return None
    return safe_caption_band(value.get('caption_mask'))


def reconcile(value, generation, *, recover_legacy=False):
    if not has_captions(value):
        return value
    result = dict(value)
    legacy = (recover_legacy and value.get('revision', 1) == 1
              and str(value.get('origin') or '').startswith('auto-')
              and not value.get('parent_draft_id')
              and value.get('speaker_colors', True)
              and generation.get('source_has_burned_subtitles'))
    if not result.get('subtitles', True) and (result.get('subtitles_auto_suppressed') or legacy):
        result['subtitles'] = True
        result.pop('subtitles_auto_suppressed', None)
    if result.get('subtitles', True) and generation.get('source_has_burned_subtitles'):
        band = caption_band(generation)
        if band:
            result['caption_mask'] = band
    return result
