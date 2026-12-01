"""Unified creative workspace. Legacy projects are adapted, never overwritten."""
import json
import uuid
from pathlib import Path
from typing import Annotated, Optional, Literal
from urllib.parse import urlparse
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, Query
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask
from sqlalchemy.orm import Session
from pydantic import BaseModel, BeforeValidator, Field, ValidationError
from backend.core.database import get_db
from backend.core.sentry_setup import capture_studio_exception
from backend.models.project import Project
from backend.models.clip import Clip
from backend.schemas.project import ProjectCreate, ProjectType
from backend.services.project_service import ProjectService
from backend.services.platform_strategy import list_platform_strategies
from backend.services.studio import store, jobs, intelligence
from backend.services.studio.models import Draft, CreateDraft, DuplicateDraft, ExportDraftRequest, RewriteRequest, Preferences, Language, Scene, ImportOptions, ConfirmPlan, AppendPlatformsRequest, PostCopy

router = APIRouter()


from backend.services import visual_reactions


@router.get('/visual-reactions/status')
def visual_reaction_status():
    return call(visual_reactions.status)


@router.get('/{project_id}/visual-reactions')
def visual_reaction_report(project_id: str, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    return call(visual_reactions.public_report, project_id)


class ReactionReview(BaseModel):
    run_id: str = Field(pattern=r'^[a-f0-9]{64}$')
    ignored: bool


@router.patch('/{project_id}/visual-reactions/{event_id}')
def review_visual_reaction(project_id: str, event_id: str, body: ReactionReview, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    return call(visual_reactions.ignore, project_id, event_id, body.run_id, body.ignored)


@router.get('/{project_id}/visual-reactions/frames/{run_id}/{window_id}/{index}')
def visual_reaction_frame(project_id: str, run_id: str, window_id: int, index: int, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    return FileResponse(call(visual_reactions.frame_path, project_id, run_id, window_id, index), media_type='image/jpeg')


from backend.services import creator_library, singing_detection, subtitle_repair


@router.get('/creator-library')
def get_creator_library():
    return call(creator_library.load).model_dump()


@router.put('/creator-library')
def put_creator_library(body: creator_library.Library):
    return call(creator_library.save, body).model_dump()


@router.post('/creator-library/changes', response_model=creator_library.Library)
def merge_creator_library(body: creator_library.Changes):
    try:
        return creator_library.apply_changes(body)
    except creator_library.MergeConflict as error:
        raise HTTPException(409, detail={'code': 'creator_library_conflict',
                                       'current': error.current.model_dump(),
                                       'conflicts': error.conflicts}) from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


from backend.services import creator_knowledge, creator_learning


@router.get('/creator-knowledge')
def get_creator_knowledge(query: str = Query(default='', max_length=200)):
    return call(creator_learning.dashboard, query)


@router.post('/creator-knowledge/references')
def learn_reference(body: creator_learning.Request):
    return call(creator_learning.enqueue, body)


@router.post('/creator-knowledge/references/{job_id}/retry')
def retry_reference(job_id: str):
    return call(creator_learning.retry, job_id)


@router.post('/creator-knowledge/references/{job_id}/cancel')
def cancel_reference(job_id: str):
    return call(creator_learning.cancel, job_id)


@router.patch('/creator-knowledge/items/{item_id}')
def review_creator_knowledge(item_id: str, body: creator_knowledge.Review):
    return call(creator_knowledge.review, item_id, body).model_dump()


@router.get('/{project_id}/creator-knowledge-context')
def project_creator_knowledge(project_id: str, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    return call(creator_knowledge.project_receipt, project_id)


class CorrectionRequest(BaseModel):
    texts: list[str] = Field(max_length=10000)


@router.post('/{project_id}/vocabulary-suggestions')
def vocabulary_suggestions(project_id: str, body: CorrectionRequest, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    if any(len(text) > 2000 for text in body.texts):
        raise HTTPException(422, '字幕正文过长')
    return {'suggestions': call(creator_library.corrections, body.texts, creator_library.project_query(project_id))}


class SelectionFeedbackRequest(BaseModel):
    direction: Literal['more', 'less']
    category: Literal['singing', 'humor', 'interaction', 'meme', 'other']
    note: str = Field(default='', max_length=300)


@router.post('/{project_id}/drafts/{draft_id}/selection-feedback')
def selection_feedback(project_id: str, draft_id: str, body: SelectionFeedbackRequest, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    return call(creator_library.record_feedback, project_id, draft_id, body.direction, body.category, body.note).model_dump()


@router.get('/singing/status')
def singing_status():
    return singing_detection.status()


@router.post('/singing/prepare')
def singing_prepare():
    return call(singing_detection.prepare)


class BackgroundRequest(BaseModel):
    query: str = Field(min_length=1, max_length=200)
    force_refresh: bool = False


@router.post('/background-research')
def research_character_background(body: BackgroundRequest):
    from backend.services.character_background import research
    return call(research, body.query, body.force_refresh).model_dump()


class SpeakerRequest(BaseModel):
    backend: Literal['whisper', 'sensevoice'] = 'whisper'
    prompt: str = Field(default='', max_length=500)
    reuse_subtitles: bool = True


@router.get('/speaker-subtitles/status')
def speaker_runtime_status():
    from backend.services.speaker_integration import status
    from backend.services.ai_model_settings import load
    settings = load()
    selection = settings.transcription if settings else None
    defaults = {'backend': 'whisper', 'prompt': ''}
    if selection and selection.provider in ('whisper_local', 'sensevoice_local'):
        defaults = {'backend': 'whisper' if selection.provider == 'whisper_local' else 'sensevoice',
                    'prompt': selection.initial_prompt}
    return {**status(), 'defaults': defaults}


@router.post('/{project_id}/speaker-subtitles')
def recognize_speaker_subtitles(project_id: str, body: SpeakerRequest, db: Session = Depends(get_db)):
    from backend.services.speaker_integration import start
    project_or_404(project_id, db)
    return call(start, project_id, body.backend, body.prompt, body.reuse_subtitles)


@router.post('/{project_id}/speaker-subtitles/cancel')
def cancel_speaker_subtitles(project_id: str, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    from backend.services.speaker_integration import job_state, job_path, atomic_json
    from backend.core.project_cancellation import stop
    value = call(job_state, project_id)
    if value['status'] in ('queued', 'running'):
        atomic_json(job_path(project_id).with_name('speaker_stop.json'), {'job_id': value.get('job_id')})
        stop(project_id)
    return value


@router.post('/{project_id}/speaker-subtitles/ensure')
def ensure_speaker_subtitles(project_id: str, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    from backend.services.speaker_autoflow import enqueue
    return call(enqueue, project_id)


@router.post('/{project_id}/pause-processing')
def pause_audio_processing(project_id: str, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    state = store.read(project_id)
    if (state.get('analysis') or {}).get('status') == 'running':
        from backend.core.project_cancellation import stop
        from backend.services.speaker_integration import atomic_json
        atomic_json(store.directory(project_id) / 'metadata/audio_pause.json', {'run_id': state['analysis'].get('run_id')})
        stop(project_id)
    return {'status': 'requested'}


@router.get('/{project_id}/speaker-subtitles')
def speaker_subtitle_state(project_id: str, db: Session = Depends(get_db), include_document: bool = True):
    from backend.services.speaker_integration import job_state, load_document, sidecar
    project_or_404(project_id, db)
    job = call(job_state, project_id)
    document = call(load_document, project_id) if include_document else None
    latest = call(job_state, project_id)
    if latest.get('job_id') != job.get('job_id') or latest.get('status') != job.get('status'):
        document = None  # A recognition that changed while reading cannot publish an older result.
    return {'job': latest, 'has_document': sidecar(project_id).is_file(),
            'document': document.model_dump() if document else None}


class SubtitleWaveformResponse(BaseModel):
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    peaks: list[float] = Field(min_length=64, max_length=1600)
    source_version: str = Field(pattern=r'^[a-f0-9]{64}$')


@router.get('/{project_id}/subtitle-waveform', response_model=SubtitleWaveformResponse)
def subtitle_waveform(project_id: str, start: float = Query(ge=0, allow_inf_nan=False),
                      end: float = Query(gt=0, allow_inf_nan=False), points: int = Query(800, ge=64, le=1600),
                      db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    from backend.services.subtitle_waveform import waveform
    return call(waveform, project_id, start, end, points)


@router.post('/{project_id}/subtitle-repairs', response_model=subtitle_repair.State)
def start_subtitle_repair(project_id: str, body: subtitle_repair.Request, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    return call(subtitle_repair.start, project_id, body)


@router.get('/{project_id}/subtitle-repairs/{job_id}', response_model=subtitle_repair.State)
def get_subtitle_repair(project_id: str, job_id: str, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    return call(subtitle_repair.state, project_id, job_id)


@router.post('/{project_id}/subtitle-repairs/{job_id}/cancel', response_model=subtitle_repair.State)
def cancel_subtitle_repair(project_id: str, job_id: str, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    return call(subtitle_repair.cancel, project_id, job_id)


@router.get('/{project_id}/drafts/{draft_id}/speaker-subtitles.ass')
def export_speaker_ass(project_id: str, draft_id: str, db: Session = Depends(get_db)):
    from backend.services.speaker_ass import draft_ass
    project_or_404(project_id, db)
    saved = next((d for d in store.read(project_id)['drafts'] if d['id'] == draft_id), None)
    if not saved:
        raise HTTPException(404, '草稿不存在或已移除')
    draft = Draft.model_validate(saved)
    if not draft.speaker_subtitles:
        raise HTTPException(422, '请先识别说话人字幕')
    info = call(intelligence._probe, call(jobs.source, project_id))
    width, height = {'portrait': (1080, 1920), 'landscape': (1920, 1080)}.get(
        draft.aspect, (info.get('width'), info.get('height')))
    if not width or not height:
        raise HTTPException(422, '无法读取原视频尺寸')
    document = draft.speaker_subtitles
    if not draft.speaker_colors:
        document = document.model_copy(update={'speakers': [s.model_copy(update={'color': '#FFFFFF'}) for s in document.speakers]})
    return Response(draft_ass(document, draft.scenes, int(width) // 2 * 2, int(height) // 2 * 2,
                              style=draft.subtitle_style, layout=draft.speaker_subtitle_layout),
                    media_type='text/plain; charset=utf-8',
                    headers={'Content-Disposition': 'attachment; filename="speaker-subtitles.ass"'})


def project_or_404(project_id: str, db: Session):
    call(store.directory, project_id)
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(404, '项目不存在')
    return project

def call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except store.ConflictError as error:
        raise HTTPException(409, str(error)) from None
    except FileNotFoundError as error:
        raise HTTPException(404, str(error)) from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None

def validate_draft(project_id, draft):
    duration = intelligence._probe(jobs.source(project_id)).get('duration', 0)
    intelligence.validate_scenes(draft.scenes, duration)

@router.get('/title-presets/{style}/thumbnail')
def title_preset_thumbnail(style: Literal['comic', 'neon', 'arena', 'editorial', 'pixel', 'frosted'], v: int = Query(1, ge=1, le=6)):
    from backend.services.studio.title_art import thumbnail
    return Response(call(thumbnail, style, v), media_type='image/png', headers={'Cache-Control':'public, max-age=86400'})

@router.get('/readiness')
def import_readiness():
    from backend.services.studio import readiness
    return readiness.report()


@router.get('/capabilities')
def capabilities():
    return {'visual_analysis': intelligence.ready(), 'visual_model': intelligence.visual_config()[2], 'languages': ['source', 'zh', 'en', 'ja']}


@router.get('/platform-strategies')
def platform_strategies():
    """Public output targets for the quick-generation entry point."""
    return {'strategies': list_platform_strategies()}


from backend.services.studio import vision_settings, analysis_preferences

@router.get('/analysis-preferences')
def get_analysis_preferences():
    return call(analysis_preferences.load)

@router.put('/analysis-preferences')
def save_analysis_preferences(body: analysis_preferences.AnalysisPreferences):
    return call(analysis_preferences.save, body)


@router.get('/vision-settings')
def get_vision_settings():
    return vision_settings.public()

@router.put('/vision-settings')
def save_vision_settings(body: vision_settings.VisionSettingsInput):
    return call(vision_settings.save, body)

@router.post('/vision-settings/test')
def test_vision_settings(body: vision_settings.VisionSettingsInput):
    try:
        return vision_settings.test(body)
    except Exception as error:
        capture_studio_exception(error, 'vision_test', analysis_mode='visual')
        raise HTTPException(502, '视觉连接测试失败，请检查接口地址、密钥和模型是否支持图片输入') from None

@router.post('/import')
async def import_visual(
    goal: Literal['auto', 'content', 'highlight', 'promo'] = Form('auto'),
    language: Language = Form('source'),
    aspect: Optional[Literal['original', 'portrait', 'landscape']] = Form(None),
    duration: Optional[int] = Form(None, ge=10, le=120),
    instruction: str = Form('', max_length=1000),
    background_query: str = Form('', max_length=200),
    detect_singing: bool = Form(False),
    zhijiang_memes: bool = Form(False),
    zhijiang_replay: str = Form('', max_length=1000),
    visual_reactions: bool = Form(False),
    reaction_budget: int = Form(8, ge=1, le=12),
    # Browser FormData sends numbers as strings; convert before validating the enum.
    auto_render_limit: Annotated[Literal[1, 3, 10], BeforeValidator(lambda value: int(value) if isinstance(value, str) else value), Form()] = 10,
    platforms: list[str] = Form(['douyin'], min_length=1, max_length=8),
    auto_start: bool = Form(False),
    quick_preview: bool = Form(False),
    portrait_style: Literal['auto', 'interview', 'podcast'] = Form('auto'),
    html_template: Optional[Literal['editorial', 'street', 'classic']] = Form(None),
    recommended_template: Optional[Literal['editorial', 'street', 'classic']] = Form(None),
    brand_outro_enabled: bool = Form(True),
    subtitle: Optional[UploadFile] = File(None),
    name: str = Form('智能剪辑', max_length=200),
    url: Optional[str] = Form(None),
    browser: Optional[Literal['chrome', 'edge', 'firefox', 'safari']] = Form(None),
    video: Optional[UploadFile] = File(None),
    features: str = Form(''),
    db: Session = Depends(get_db),
):
    if bool(url) == bool(video):
        raise HTTPException(422, '请提供一个视频链接或文件')
    if url:
        parsed = urlparse(url)
        host = (parsed.hostname or '').lower()
        if parsed.scheme != 'https' or parsed.username or parsed.password or not any(host == d or host.endswith('.' + d) for d in ('youtube.com', 'youtu.be', 'bilibili.com', 'b23.tv')):
            raise HTTPException(422, '仅支持 HTTPS 的 B 站或 YouTube 视频链接')
    ext = Path(video.filename or '').suffix.lower() if video else '.mp4'
    if ext not in ('.mp4', '.mov', '.mkv', '.webm', '.avi', '.flv'):
        raise HTTPException(422, '不支持的视频格式')
    first_chunk = await video.read(1024 * 1024) if video else None
    if video and not first_chunk:
        await video.close()
        raise HTTPException(422, '视频文件为空，请重新选择')
    subtitle_bytes = None
    if subtitle:
        try:
            if Path(subtitle.filename or '').suffix.lower() != '.srt':
                raise HTTPException(422, '字幕文件仅支持 SRT')
            subtitle_bytes = await subtitle.read(2 * 1024 * 1024 + 1)
            if not subtitle_bytes or len(subtitle_bytes) > 2 * 1024 * 1024:
                raise HTTPException(422, '字幕文件为空或超过 2 MB')
        finally:
            await subtitle.close()
    try:
        prefs = ImportOptions(
            goal=goal, language=language, aspect=aspect, duration=duration, instruction=instruction, background_query=background_query, detect_singing=detect_singing,
            zhijiang_memes=zhijiang_memes, zhijiang_replay=zhijiang_replay if zhijiang_memes and not url else '',
            visual_reactions=visual_reactions, reaction_budget=reaction_budget, auto_render_limit=auto_render_limit,
            platforms=platforms, auto_start=auto_start, quick_preview=quick_preview, portrait_style=portrait_style, html_template=html_template,
            recommended_template=recommended_template,
            branding={'outro_enabled': brand_outro_enabled},
        )
    except ValidationError as error:
        details = error.errors(include_url=False, include_context=False, include_input=False)
        for detail in details:
            # The model-level validator normalizes and checks platform IDs.
            detail['loc'] = ['body', *(detail['loc'] or ('platforms',))]
        raise HTTPException(422, detail=details) from None
    project = ProjectService(db).create_project(ProjectCreate(name=name.strip() or '智能剪辑', project_type=ProjectType.DEFAULT, source_url=url, settings={'creative': {'goal': goal}, 'smart_import': prefs.model_dump(), 'import_staging': not prefs.auto_start, 'creative_browser': browser, 'platforms': prefs.platforms, 'brand_outro_enabled': prefs.branding.outro_enabled}))
    pid = str(project.id)
    raw = store.directory(pid) / 'raw'
    raw.mkdir(parents=True, exist_ok=True)
    try:
        if subtitle_bytes is not None:
            (raw / 'input.srt').write_bytes(subtitle_bytes)
        if video:
            path = raw / ('input' + ext)
            with path.open('wb') as target:
                target.write(first_chunk)
                while chunk := await video.read(1024 * 1024):
                    target.write(chunk)
            project.video_path = str(path)
            db.commit()
        snapshot = None
        if features and len(features) <= 4000:
            try:
                parsed = json.loads(features)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                snapshot = parsed
        run_id = call(jobs.inspect_project, pid, prefs, url, browser, features=snapshot)
    except Exception:
        project.status = 'failed'
        db.commit()
        raise
    finally:
        if video:
            await video.close()
    return {'project_id': pid, 'analysis_run_id': run_id}


@router.post('/template-recommend')
async def template_recommend(
    url: Optional[str] = Form(None),
    header: Optional[UploadFile] = File(None),
):
    """Recommend an editing style from a link or a file header. No download."""
    if url:
        parsed = urlparse(url)
        host = (parsed.hostname or '').lower()
        if parsed.scheme != 'https' or parsed.username or parsed.password or not any(host == domain or host.endswith('.' + domain) for domain in ('youtube.com', 'youtu.be', 'bilibili.com', 'b23.tv')):
            raise HTTPException(422, '仅支持 HTTPS 的 B 站或 YouTube 视频链接')
    blob = None
    if header is not None:
        try:
            blob = await header.read(1024 * 1024)
        finally:
            await header.close()
    if not url and not blob:
        raise HTTPException(422, '请提供一个视频链接或文件')
    from backend.services.studio.template_recommend import recommend_template
    return recommend_template(url=url, header=blob)


@router.get('/{project_id}')
def workspace(project_id: str, db: Session = Depends(get_db)):
    project = project_or_404(project_id, db)
    data = call(store.read, project_id)
    from backend.core.llm_usage import timings
    return {**data, 'timings': timings(project_id), 'material_origin': 'sample' if (project.processing_config or {}).get('example') else 'user', 'example_version': (project.processing_config or {}).get('example_version'), 'jobs': [{k: v for k, v in j.items() if k not in ('instance', 'snapshot')} for j in data['jobs']]}

@router.get('/{project_id}/source-preview')
def source_preview_status(project_id: str, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    from backend.services.studio import preview
    return call(preview.status, project_id)

@router.post('/{project_id}/source-preview')
def prepare_source_preview(project_id: str, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    from backend.services.studio import preview
    return call(preview.start, project_id)

@router.get('/{project_id}/source-preview/video')
def source_preview_video(project_id: str, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    from backend.services.studio import preview
    return FileResponse(call(preview.ready_file, project_id), media_type='video/mp4')

@router.get('/{project_id}/source')
def source_video(project_id: str, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    path = call(jobs.source, project_id)
    return FileResponse(path)

@router.get('/{project_id}/drafts/{draft_id}/thumbnail')
def draft_thumbnail(project_id: str, draft_id: str, revision: int = Query(..., ge=1),
                    job_id: Optional[str] = Query(None, pattern=r'^[a-f0-9]{32}$'), db: Session = Depends(get_db)):
    from backend.services.studio.thumbnails import draft_frame
    project_or_404(project_id, db)
    data = call(draft_frame, project_id, draft_id, revision, job_id)
    # Server memory cache is keyed by actual source stats. Revalidate on navigation.
    return Response(data, media_type='image/jpeg', headers={'Cache-Control': 'private, no-cache'})

@router.post('/{project_id}/title-preview')
def title_preview(project_id: str, body: Draft, db: Session = Depends(get_db), layer: Literal['artwork', 'backdrop'] = 'artwork'):
    from backend.services.studio import title_art
    project_or_404(project_id, db)
    info = call(intelligence._probe, call(jobs.source, project_id))
    w,h = {'portrait':(1080,1920),'landscape':(1920,1080)}.get(body.aspect, (info.get('width'),info.get('height')))
    if not w or not h:
        raise HTTPException(422,'无法读取原视频尺寸')
    # Use the same output resolution/font metrics as export; no LLM call or draft mutation.
    w,h = int(w)//2*2, int(h)//2*2
    if layer == 'backdrop':
        from backend.services.studio.title_materials import backdrop_png
        data = call(backdrop_png, body.hook, body.title_style, w, h, **title_art.options_for(body))
    else:
        data = call(title_art.png_bytes, body.hook, body.title_style, w, h, **title_art.options_for(body))
    return Response(data, media_type='image/png', headers={'Cache-Control':'no-store'})

@router.get('/{project_id}/candidates')
def candidates(project_id: str, db: Session = Depends(get_db)):
    """Only offer ranges from this project's actual source video."""
    project_or_404(project_id, db)
    info = call(intelligence._probe, call(jobs.source, project_id))
    duration = info.get('duration', 0)
    rows = []
    skipped = 0
    raw_events = call(store.read, project_id)['events']
    raw_clips = db.query(Clip).filter(Clip.project_id == project_id).order_by(Clip.start_time).all()
    sources = [('visual', e) for e in raw_events]
    sources.extend(('legacy', {'id': str(c.id), 'label': c.title[:120], 'start': c.start_time,
                              'end': c.end_time, 'evidence': (c.recommendation_reason or '')[:1000]}) for c in raw_clips)
    for kind, raw in sources:
        try:
            scene = Scene.model_validate(raw)
            intelligence.validate_scenes([scene], duration)
        except ValueError:
            skipped += 1
            continue
        rows.append({**scene.model_dump(), 'id': f'{kind}-{scene.id}', 'kind': kind})
    return {'duration': duration, 'candidates': rows,
            'warnings': [f'{skipped} 个片段时间无效，已从候选中排除'] if skipped else []}

@router.post('/{project_id}/analyze')
def analyze_again(project_id: str, db: Session = Depends(get_db)):
    project = project_or_404(project_id, db)
    config = project.processing_config or {}
    # Legacy visual projects must enter the same screening/confirmation boundary.
    # A stored creative goal describes output, not permission for a new paid scan.
    prefs = ImportOptions.model_validate(config['smart_import']) if 'smart_import' in config else ImportOptions.model_validate(Preferences.model_validate(config.get('creative', {})).model_dump())
    url = None
    try:
        jobs.source(project_id)
    except FileNotFoundError:
        url = (project.project_metadata or {}).get('source_url')
        if not url:
            raise HTTPException(404, '原素材不存在，请重新导入')
    run_id = call(jobs.inspect_project, project_id, prefs, url, (project.processing_config or {}).get('creative_browser'))
    return {'ok': True, 'analysis_run_id': run_id}

@router.put('/{project_id}/plan')
def correct_plan(project_id: str, body: ImportOptions, db: Session = Depends(get_db)):
    project = project_or_404(project_id, db)
    # Keep the check, requested preferences and job reservation atomic with other submissions.
    with store.lock:
        if (store.read(project_id).get('analysis') or {}).get('status') == 'running':
            raise HTTPException(409, '当前分析尚未结束，完成后可修改方案；已有草稿会保留')
        url = None
        try:
            jobs.source(project_id)
        except FileNotFoundError:
            url = (project.project_metadata or {}).get('source_url')
            if not url:
                raise HTTPException(404, '原素材不存在，请重新导入')
        previous_config = dict(project.processing_config or {})
        project.processing_config = {**previous_config, 'smart_import': body.model_dump()}
        db.commit()
        try:
            run_id = call(jobs.inspect_project, project_id, body, url, previous_config.get('creative_browser'))
        except Exception:
            # A rejected submission must not persist preferences for a plan
            # that was never produced. inspect_project restores the JSON state.
            project.processing_config = previous_config
            db.commit()
            raise
    return {'ok': True, 'analysis_run_id': run_id}

@router.post('/{project_id}/start')
def confirm_and_start(project_id: str, body: ConfirmPlan, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    run_id = call(jobs.confirm_project, project_id, body)
    return {'ok': True, 'analysis_run_id': run_id}

@router.post('/{project_id}/platforms')
def append_platforms(project_id: str, body: AppendPlatformsRequest, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    variants = call(jobs.append_platform_variants, project_id, body.platforms, body.branding.model_dump())
    return {'variants': variants}


def _variant_job(project_id: str, variant_id: str):
    state = call(store.read, project_id)
    variant = next((item for item in state.get('output_variants', []) if item['id'] == variant_id), None)
    if not variant:
        raise HTTPException(404, '成片版本不存在')
    job = next((j for j in state['jobs'] if j['job_id'] == variant.get('render_job_id')), None)
    if not job or job['status'] != 'completed':
        raise HTTPException(409, '成片尚未生成')
    return variant, job


@router.get('/{project_id}/output-variants/{variant_id}/cover')
def output_variant_cover(project_id: str, variant_id: str, db: Session = Depends(get_db)):
    from backend.services.studio import publish_kit
    project_or_404(project_id, db)
    variant, job = _variant_job(project_id, variant_id)
    path, _ = publish_kit.cover_file(project_id, job['job_id'], variant['strategy_id'])
    if path is None:
        raise HTTPException(404, '封面尚未生成')
    return FileResponse(path, media_type='image/jpeg', headers={'Cache-Control': 'no-store'})


@router.post('/{project_id}/output-variants/{variant_id}/cover/ai')
def redesign_output_variant_cover(project_id: str, variant_id: str, db: Session = Depends(get_db)):
    from backend.services import cover
    project_or_404(project_id, db)
    _variant_job(project_id, variant_id)
    cfg = cover.load_config()
    if not (cfg.enabled and cfg.configured):
        raise HTTPException(409, '请先在设置里开启 AI 封面并选择图像模型')
    if not cfg.allow_send_frame:
        raise HTTPException(409, '请先在设置里允许发送参考帧')
    job = call(jobs.request_ai_cover, project_id, variant_id)
    if job is None:
        raise HTTPException(409, '请先检查 AI 封面设置')
    return job


@router.get('/{project_id}/output-variants/{variant_id}/cover/ai')
def output_variant_cover_job(project_id: str, variant_id: str, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    _variant_job(project_id, variant_id)
    return call(jobs.ai_cover_status, project_id, variant_id)


@router.put('/{project_id}/output-variants/{variant_id}/post')
def update_output_variant_post(project_id: str, variant_id: str, body: PostCopy, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    return call(jobs.update_post, project_id, variant_id, body)


@router.get('/{project_id}/output-variants/{variant_id}/kit')
def output_variant_kit(project_id: str, variant_id: str, db: Session = Depends(get_db)):
    from urllib.parse import quote
    from backend.services.platform_strategy import platform_strategy
    from backend.services.studio import publish_kit
    project_or_404(project_id, db)
    variant, job = _variant_job(project_id, variant_id)
    video = store.directory(project_id) / 'output' / 'studio' / f"{job['job_id']}.mp4"
    if not video.is_file():
        raise HTTPException(404, '成片文件已移除')
    cover, _ = publish_kit.cover_file(project_id, job['job_id'], variant['strategy_id'])
    post = variant.get('post') or {'title': (job.get('result') or {}).get('title', '')}
    strategy = platform_strategy(variant['strategy_id'])
    path, name = publish_kit.kit_file(video, cover, post, strategy.label, english=strategy.audience_language == 'en')
    return FileResponse(path, media_type='application/zip', headers={'Content-Disposition': f"attachment; filename*=UTF-8''{quote(name)}"},
                        background=BackgroundTask(path.unlink, missing_ok=True))


@router.post('/{project_id}/output-variants/{variant_id}/produce')
def produce_output_variant(project_id: str, variant_id: str, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    return call(jobs.produce_variant, project_id, variant_id)


@router.post('/{project_id}/output-variants/{variant_id}/retry')
def retry_output_variant(project_id: str, variant_id: str, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    return call(jobs.retry_variant, project_id, variant_id)


@router.post('/{project_id}/drafts')
def create_draft(project_id: str, body: CreateDraft, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    clips = db.query(Clip).filter(Clip.project_id == project_id, Clip.id.in_(body.clip_ids)).all()
    by_id = {str(c.id): c for c in clips}
    if any(cid not in by_id for cid in body.clip_ids):
        raise HTTPException(404, '所选片段不属于当前项目')
    scenes = [Scene(id=uuid.uuid4().hex, label=by_id[cid].title, start=by_id[cid].start_time, end=by_id[cid].end_time) for cid in body.clip_ids]
    project = project_or_404(project_id, db)
    prefs = (project.processing_config or {}).get('creative', {})
    draft = Draft(id=uuid.uuid4().hex, title=body.title, scenes=scenes, origin='legacy', language=prefs.get('language', 'source'), aspect=prefs.get('aspect') or 'original')
    call(validate_draft, project_id, draft)
    store.directory(project_id).mkdir(parents=True, exist_ok=True)
    import hashlib
    import json
    source_key = hashlib.sha256(json.dumps(body.clip_ids).encode()).hexdigest()
    return call(store.open_legacy_editor, project_id, draft, source_key, reuse_existing=body.reuse_existing)

@router.post('/{project_id}/events/{event_id}/draft')
def event_draft(project_id: str, event_id: str, db: Session = Depends(get_db)):
    project = project_or_404(project_id, db)
    prefs = Preferences.model_validate((project.processing_config or {}).get('creative', {}))
    event = next((e for e in store.read(project_id)['events'] if e['id'] == event_id), None)
    if not event:
        raise HTTPException(404, '片段不存在')
    draft = Draft(id=uuid.uuid4().hex, title=event['label'], scenes=[Scene.model_validate(event)], aspect=prefs.aspect, layout='crop' if prefs.aspect == 'portrait' else 'fit', language=prefs.language, subtitles=False, origin='visual-highlight')
    call(validate_draft, project_id, draft)
    return call(store.save_draft, project_id, draft, create=True)

@router.put('/{project_id}/drafts/{draft_id}')
def save(project_id: str, draft_id: str, body: Draft, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    if draft_id != body.id:
        raise HTTPException(422, '草稿 ID 不匹配')
    call(validate_draft, project_id, body)
    return call(store.save_draft, project_id, body)

@router.post('/{project_id}/drafts/{draft_id}/duplicate')
def duplicate(project_id: str, draft_id: str, body: DuplicateDraft, db: Session = Depends(get_db)):
    project = project_or_404(project_id, db)
    if draft_id != body.draft.id:
        raise HTTPException(422, '来源草稿 ID 不匹配')
    call(validate_draft, project_id, body.draft)
    result = call(store.duplicate_draft, project_id, body)
    project.processing_config = {**(project.processing_config or {}), 'studio_draft_count': len(store.read(project_id)['drafts'])}
    db.commit()
    return result

@router.post('/{project_id}/rewrite')
def rewrite(project_id: str, body: RewriteRequest, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    if not any(d['id'] == body.draft.id for d in store.read(project_id)['drafts']):
        raise HTTPException(404, '草稿不存在')
    try:
        result = intelligence.text_json('你是剪辑文案编辑。按用户要求优化 title 和 hook，保持事实；依据仅限原文与镜头证据。不能声称已修改镜头、声音或视频，也不能承诺投放效果。返回 {"title":"...","hook":"..."}。', {'instruction': body.instruction, 'language': body.draft.language, 'title': body.draft.title, 'hook': body.draft.hook, 'scenes': [s.model_dump() for s in body.draft.scenes]})
        candidate = Draft.model_validate({**body.draft.model_dump(), 'title': result['title'], 'hook': result['hook']})
    except Exception as error:
        capture_studio_exception(error, 'rewrite')
        raise HTTPException(502, '生成文案失败，请检查模型设置后重试；原稿未改动') from None
    return candidate

@router.get('/{project_id}/subtitles')
def subtitles(project_id: str, db: Session = Depends(get_db)):
    """Subtitle cues in seconds, for the editor's styled preview overlay."""
    from backend.pipeline.quality import to_seconds
    from backend.services.publish_export import _load_srt_entries
    project_or_404(project_id, db)
    entries = _load_srt_entries(project_id)
    return {'cues': [{'start': to_seconds(e['start_time']), 'end': to_seconds(e['end_time']), 'text': e.get('text', '')} for e in entries]}

@router.get('/framing/status')
def framing_status():
    from backend.services.studio import framing
    return framing.get_status()

@router.post('/framing/install')
def framing_install():
    from backend.services.studio import framing
    return {**framing.start_install(manual=True), **framing.get_status()}

@router.post('/{project_id}/auto-frame')
def auto_frame(project_id: str, body: Draft, db: Session = Depends(get_db)):
    """Centre each scene's crop window on the speaker. Pure analysis: nothing is saved."""
    from backend.services.publish_export import _probe
    from backend.services.studio import framing
    project_or_404(project_id, db)
    if not framing.is_installed():
        raise HTTPException(409, framing.unavailable_reason())
    video = call(jobs.source, project_id)
    info = _probe(video)
    if not info.get('width') or not info.get('height'):
        raise HTTPException(422, '无法读取原视频尺寸')
    try:
        return framing.auto_frame(video, body, int(info['width']), int(info['height']))
    except Exception as error:
        capture_studio_exception(error, 'auto_frame')
        raise HTTPException(502, '自动取景失败，可手动调整取景位置') from None

@router.post('/{project_id}/drafts/{draft_id}/export')
def export(project_id: str, draft_id: str, body: ExportDraftRequest | None = None, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    state = store.read(project_id)
    raw = next((d for d in state['drafts'] if d['id'] == draft_id), None)
    if not raw:
        raise HTTPException(404, '草稿不存在')
    if body and body.revision != raw['revision']:
        raise HTTPException(409, '草稿已在另一窗口更新，请重新加载后再导出')
    draft = Draft.model_validate(raw)
    call(validate_draft, project_id, draft)
    variant = next((v for v in state.get('output_variants', []) if v['draft_id'] == draft_id), None)
    if variant:
        return call(jobs.export, project_id, draft, brand_outro=bool(variant.get('branding', {}).get('outro_enabled', True)))
    return call(jobs.export, project_id, draft)

@router.get('/{project_id}/exports/{job_id}/video')
def rendered_video(project_id: str, job_id: str, download: bool = False, db: Session = Depends(get_db)):
    project_or_404(project_id, db)
    job = next((j for j in store.read(project_id)['jobs'] if j['job_id'] == job_id), None)
    if not job:
        raise HTTPException(404, '导出不存在')
    if job['status'] != 'completed':
        raise HTTPException(409, '导出尚未完成')
    path = store.directory(project_id) / 'output' / 'studio' / f'{job_id}.mp4'
    if not path.is_file():
        raise HTTPException(404, '导出文件已移除')
    return FileResponse(path, media_type='video/mp4', filename=path.name if download else None)
