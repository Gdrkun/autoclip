"""Real multipart validation with isolated SQLite and no media/model jobs."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.api.v1 import studio
from backend.core.database import get_db
from backend.models import Base, Project
from backend.services.studio import store


@pytest.fixture
def form_client(tmp_path, monkeypatch):
    monkeypatch.setenv('AUTOCLIP_DATA_DIR', str(tmp_path / 'data'))
    engine = create_engine('sqlite:///' + str(tmp_path / 'form.sqlite'),
                           connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    calls = []

    def session():
        with sessions() as db:
            yield db

    def inspect(project_id, options, url, browser, **kwargs):
        calls.append((project_id, options, url))
        return 'isolated-run'

    monkeypatch.setattr(studio.jobs, 'inspect_project', inspect)
    app = FastAPI()
    app.include_router(studio.router, prefix='/studio')
    app.dependency_overrides[get_db] = session
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield SimpleNamespace(client=client, calls=calls, sessions=sessions)
    finally:
        engine.dispose()


@pytest.mark.parametrize('count', [1, 3, 10])
@pytest.mark.parametrize('source', ['file', 'link'])
def test_browser_multipart_count_is_parsed_and_saved(form_client, count, source):
    data = {'auto_render_limit': str(count), 'auto_start': 'true',
            'visual_reactions': 'true', 'reaction_budget': '8'}
    files = {'video': ('fixture.mp4', b'isolated-upload', 'video/mp4')}
    if source == 'link':
        data['url'] = 'https://www.youtube.com/watch?v=isolated-fixture'
        files = {'features': (None, '{}')}
    response = form_client.client.post('/studio/import', data=data, files=files)
    assert response.status_code == 200, response.text
    project_id = response.json()['project_id']
    assert response.json()['analysis_run_id'] == 'isolated-run'
    assert len(form_client.calls) == 1
    options = form_client.calls[0][1]
    assert type(options.auto_render_limit) is int and options.auto_render_limit == count
    assert options.visual_reactions and options.reaction_budget == 8 and options.auto_start
    with form_client.sessions() as db:
        project = db.get(Project, project_id)
        assert project.processing_config['smart_import'].get('auto_render_limit', 10) == count
    if source == 'file':
        assert (store.directory(project_id) / 'raw/input.mp4').read_bytes() == b'isolated-upload'


@pytest.mark.parametrize('count', ['0', '2', '11', '3.0', 'true', 'invalid'])
def test_invalid_count_never_creates_project_or_job(form_client, count):
    response = form_client.client.post('/studio/import', data={'auto_render_limit': count},
                                      files={'video': ('fixture.mp4', b'isolated-upload', 'video/mp4')})
    assert response.status_code == 422
    assert response.json()['detail'][0]['loc'] == ['body', 'auto_render_limit']
    assert not form_client.calls
    with form_client.sessions() as db:
        assert db.query(Project).count() == 0


def test_omitted_count_retains_legacy_default_and_schema_enum(form_client):
    response = form_client.client.post('/studio/import',
                                      files={'video': ('fixture.mp4', b'isolated-upload', 'video/mp4')})
    assert response.status_code == 200, response.text
    assert form_client.calls[0][1].auto_render_limit == 10
    schema = form_client.client.get('/openapi.json').json()
    request = schema['paths']['/studio/import']['post']['requestBody']
    ref = request['content']['multipart/form-data']['schema']['$ref'].split('/')[-1]
    assert schema['components']['schemas'][ref]['properties']['auto_render_limit']['enum'] == [1, 3, 10]


@pytest.mark.parametrize('platforms', [['missing-platform'], [''], ['douyin'] * 9])
def test_invalid_platforms_report_field_without_creating_project(form_client, platforms):
    response = form_client.client.post('/studio/import', data={'platforms': platforms},
                                      files={'video': ('fixture.mp4', b'isolated-upload', 'video/mp4')})
    assert response.status_code == 422, response.text
    errors = response.json()['detail']
    assert errors[0]['loc'] == ['body', 'platforms']
    assert errors[0]['msg']
    if len(platforms) <= 8:
        assert all('input' not in error and 'ctx' not in error for error in errors)
    assert not form_client.calls
    with form_client.sessions() as db:
        assert db.query(Project).count() == 0


def test_multipart_platform_aliases_are_normalized_and_deduplicated(form_client):
    response = form_client.client.post('/studio/import',
                                      data={'platforms': ['tiktok', 'reels', 'tiktok']},
                                      files={'video': ('fixture.mp4', b'isolated-upload', 'video/mp4')})
    assert response.status_code == 200, response.text
    assert form_client.calls[0][1].platforms == ['tiktok', 'instagram_reels']


def test_long_source_filename_preserves_upload_with_bounded_project_name(form_client):
    filename = 'a' * 201 + '.mp4'
    response = form_client.client.post('/studio/import', data={'name': 'a' * 200},
                                      files={'video': (filename, b'unchanged-media', 'video/mp4')})
    assert response.status_code == 200, response.text
    project_id = response.json()['project_id']
    with form_client.sessions() as db:
        assert db.get(Project, project_id).name == 'a' * 200
    assert (store.directory(project_id) / 'raw/input.mp4').read_bytes() == b'unchanged-media'
