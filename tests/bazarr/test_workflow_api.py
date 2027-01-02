"""
API of the subtitle workflows (api.system.workflows).

The database, the configuration writer and the event stream are replaced: no test reads or writes the real ones.
"""
from collections.abc import Iterator
from typing import Any

import pytest
from flask.testing import FlaskClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from api.system import workflows as api_workflows
from app import database as db
from app.config import settings
from subtitles.workflows import repository
from subtitles.workflows.model import DEFAULT_WORKFLOW_ID

URL = '/api/system/workflows'
MEDIA_TYPES = ('series', 'movie', 'sports')
DEFAULT_SETTINGS = ('serie_default_workflow', 'movie_default_workflow', 'league_default_workflow')


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    """
    Point the repository and the API at an empty database, with fixed settings and an empty cache.

    :param monkeypatch: Restores the module attributes and settings afterwards.
    :return: The session in use.
    """
    values = {
        'general': {'use_whisper_fallback': False, 'use_whisper_fallback_series': False,
                    'use_whisper_fallback_on_import': False, 'enabled_providers': [], 'subzero_mods': '',
                    'use_postprocessing': False, 'postprocessing_cmd': '',
                    'use_postprocessing_threshold': False, 'use_postprocessing_threshold_movie': False,
                    **{name: DEFAULT_WORKFLOW_ID for name in DEFAULT_SETTINGS}},
        'embeddedsubtitles': {'prefer_embedded': False},
        'translator': {'translate_fallback_enabled': False},
        'subsync': {'use_subsync': False},
    }
    for section, items in values.items():
        for name, value in items.items():
            monkeypatch.setattr(getattr(settings, section), name, value)

    engine = create_engine('sqlite://', isolation_level='AUTOCOMMIT', poolclass=StaticPool,
                           connect_args={'check_same_thread': False})
    db.metadata.create_all(engine)
    with Session(engine) as session:
        monkeypatch.setattr(repository, 'database', session)
        monkeypatch.setattr(repository, 'write_config', lambda: None)
        monkeypatch.setattr(api_workflows, 'database', session)
        repository._load_workflows.invalidate()
        try:
            yield session
        finally:
            repository._load_workflows.invalidate()
    engine.dispose()


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, Any]]:
    """
    Record the UI events of the API instead of sending them.

    :param monkeypatch: Restores the event stream afterwards.
    :return: The type, action and payload of each event.
    """
    sent: list[tuple[str, str, Any]] = []
    monkeypatch.setattr(api_workflows, 'event_stream',
                        lambda type, action='update', payload=None: sent.append((type, action, payload)))
    return sent


@pytest.fixture
def client(api_client: FlaskClient, api_key: str, session: Session, events: list) -> FlaskClient:
    """
    Return an authenticated client on the test database.

    :param api_client: Client of the API blueprint.
    :param api_key: Configured key.
    :param session: Test database.
    :param events: Recorded events.
    :return: The client.
    """
    api_client.environ_base['HTTP_X_API_KEY'] = api_key
    return api_client


def _definition(name: str = 'Anime', tag: str | None = None) -> dict[str, Any]:
    """
    Return a minimal valid definition.

    :param name: Workflow name.
    :param tag: Workflow tag.
    :return: The definition.
    """
    return {'version': 1, 'name': name, 'tag': tag, 'attempts': [{'id': 'a1', 'source': 'providers'}]}


def _create(client: FlaskClient, name: str = 'Anime', tag: str | None = None) -> dict[str, Any]:
    """
    Create a workflow through the API.

    :param client: Authenticated client.
    :param name: Workflow name.
    :param tag: Workflow tag.
    :return: The response body.
    """
    response = client.post(URL, json=_definition(name, tag))
    assert response.status_code == 201, response.json
    return response.json


@pytest.mark.parametrize('method, path', [('GET', ''), ('POST', ''), ('PUT', '/1'), ('DELETE', '/1'),
                                          ('POST', '/1/duplicate'), ('GET', '/capabilities')])
@pytest.mark.parametrize('headers', [{}, {'X-API-KEY': 'not-the-key'}], ids=['no key', 'wrong key'])
def test_unauthenticated_requests_are_rejected(api_client: FlaskClient, session: Session, method: str, path: str,
                                               headers: dict[str, str]) -> None:
    """
    Every method of every route needs the API key and does nothing without it.

    :param api_client: Client without a key.
    :param session: Test database.
    :param method: HTTP method.
    :param path: Route below the workflows URL.
    :param headers: Headers of the request.
    :return: None
    """
    response = api_client.open(URL + path, method=method, json=_definition(), headers=headers)

    assert response.status_code == 401
    assert repository.list_workflows() == []


def test_get_returns_the_custom_and_default_workflows(client: FlaskClient) -> None:
    """
    The default workflow is read-only, per media type, and alone has the hidden rules.

    :param client: Authenticated client.
    :return: None
    """
    created = _create(client)

    response = client.get(URL)

    assert response.status_code == 200
    assert response.json['data'] == [created | {'usage': {'series': 0, 'movie': 0, 'sports': 0}}]
    assert created['readOnly'] is False
    assert 'whisperLastResort' not in created['attempts'][0]
    assert set(response.json['default']) == set(MEDIA_TYPES)
    for default in response.json['default'].values():
        assert default['workflowId'] == DEFAULT_WORKFLOW_ID
        assert default['readOnly'] is True
        assert default['attempts'][0]['whisperLastResort'] is False
        assert default['attempts'][0]['onlyIfNoSourceFrom'] is None


def test_get_result_can_be_sent_back(client: FlaskClient, events: list) -> None:
    """
    PUT accepts the response-only keys of GET and ignores them.

    :param client: Authenticated client.
    :param events: Recorded events.
    :return: None
    """
    created = _create(client)
    workflow_id = created['workflowId']

    response = client.put(f'{URL}/{workflow_id}', json=created | {'name': 'Cartoons', 'workflowId': 999,
                                                                  'readOnly': True})

    assert response.status_code == 200
    assert response.json == created | {'name': 'Cartoons'}
    assert events == [('workflows', 'update', workflow_id)] * 2


@pytest.mark.parametrize('field', ['name', 'tag'])
def test_duplicate_name_or_tag_is_a_validation_error(client: FlaskClient, field: str) -> None:
    """
    A used name or tag is reported as any other validation error, on create and on update.

    :param client: Authenticated client.
    :param field: Field which collides.
    :return: None
    """
    _create(client, 'Anime', 'anime')
    other = _create(client, 'Other', 'other')
    definition = _definition('Third', 'third') | {field: 'Anime' if field == 'name' else 'anime'}

    for response in (client.post(URL, json=definition),
                     client.put(f"{URL}/{other['workflowId']}", json=definition)):
        assert response.status_code == 400
        assert [(error['path'], error['code'], error['itemId']) for error in response.json['errors']] == \
            [([field], 'duplicate_value', None)]
        assert response.json['errors'][0]['message']


def test_validation_errors_are_located(client: FlaskClient) -> None:
    """
    The path and item of each error are returned.

    :param client: Authenticated client.
    :return: None
    """
    definition = _definition() | {'attempts': [{'id': 'a1', 'source': 'nowhere'}]}

    response = client.post(URL, json=definition)

    assert response.status_code == 400
    error = response.json['errors'][0]
    assert (error['path'], error['code'], error['itemId']) == (['attempts', 0, 'source'], 'invalid_value', 'a1')


@pytest.mark.parametrize('data, content_type', [
    (b'', 'application/json'),
    (b'{', 'application/json'),
    (b'[1]', 'application/json'),
    (b'"text"', 'application/json'),
    (b'null', 'application/json'),
    (b'[' * 100000, 'application/json'),
    (b'{}', 'text/plain'),
    (b'name=Anime', 'application/x-www-form-urlencoded'),
], ids=['empty', 'malformed', 'list', 'text', 'null', 'deeply nested', 'not declared json', 'form'])
def test_body_which_is_not_a_json_object_is_refused(client: FlaskClient, data: bytes, content_type: str) -> None:
    """
    Create, update and duplicate answer 400, never 500. Only duplicate accepts no body.

    :param client: Authenticated client.
    :param data: Body.
    :param content_type: Declared type of the body.
    :return: None
    """
    workflow_id = _create(client)['workflowId']
    requests = [('POST', URL), ('PUT', f'{URL}/{workflow_id}')]
    if data:
        requests.append(('POST', f'{URL}/{workflow_id}/duplicate'))

    for method, url in requests:
        response = client.open(url, method=method, data=data, content_type=content_type)

        assert response.status_code == 400, (method, url)
        assert response.json['errors'][0]['path'] == []
    assert len(repository.list_workflows()) == 1


@pytest.mark.parametrize('workflow_id', ['42', 'abc', '-1', '9' * 30])
def test_unknown_id_is_not_found(client: FlaskClient, workflow_id: str) -> None:
    """
    Update, delete and duplicate of an id nothing has answer 404.

    :param client: Authenticated client.
    :param workflow_id: Unknown id.
    :return: None
    """
    assert client.put(f'{URL}/{workflow_id}', json=_definition()).status_code == 404
    assert client.delete(f'{URL}/{workflow_id}').status_code == 404
    assert client.post(f'{URL}/{workflow_id}/duplicate').status_code == 404


def test_default_workflow_cannot_be_changed_or_deleted(client: FlaskClient, events: list) -> None:
    """
    PUT and DELETE on the default workflow answer 403, whatever the body.

    :param client: Authenticated client.
    :param events: Recorded events.
    :return: None
    """
    url = f'{URL}/{DEFAULT_WORKFLOW_ID}'

    assert client.put(url, json=_definition()).status_code == 403
    assert client.put(url, data=b'[').status_code == 403
    assert client.delete(url).status_code == 403
    assert events == []


def test_delete_resets_media_and_notifies(client: FlaskClient, session: Session, events: list,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Deleting tells the interface about the workflow, the media which used it and the changed default settings.

    :param client: Authenticated client.
    :param session: Test database.
    :param events: Recorded events.
    :param monkeypatch: Restores the settings afterwards.
    :return: None
    """
    workflow_id = _create(client)['workflowId']
    session.execute(db.insert(db.TableShows).values(sonarrSeriesId=1, title='S', path='/s', workflowId=workflow_id))
    session.execute(db.insert(db.TableShows).values(sonarrSeriesId=2, title='T', path='/t'))
    session.execute(db.insert(db.TableMovies).values(radarrId=20, title='M', path='/m.mkv', tmdbId='20',
                                                     workflowId=workflow_id))
    session.execute(db.insert(db.TableSportsLeagues).values(sportarrLeagueId=3, title='L', path='/l',
                                                            workflowId=workflow_id))
    monkeypatch.setattr(settings.general, 'movie_default_workflow', workflow_id)
    events.clear()

    response = client.delete(f'{URL}/{workflow_id}')

    assert response.status_code == 204
    assert response.data == b''
    assert events == [('workflows', 'delete', workflow_id), ('series', 'update', 1), ('movie', 'update', 20),
                      ('sports-league', 'update', 3), ('settings', 'update', None)]
    assert client.get(URL).json['data'] == []


def test_duplicate_a_custom_workflow(client: FlaskClient) -> None:
    """
    A custom workflow is copied without a body and without its tag.

    :param client: Authenticated client.
    :return: None
    """
    created = _create(client, 'Anime', 'anime')

    response = client.post(f"{URL}/{created['workflowId']}/duplicate")

    assert response.status_code == 201
    assert response.json['name'] == 'Anime (copy)'
    assert response.json['tag'] is None
    assert response.json['workflowId'] != created['workflowId']


@pytest.mark.parametrize('workflow', ['default', 'custom'])
def test_duplicate_without_saving(client: FlaskClient, events: list, workflow: str) -> None:
    """
    The definition of the copy is returned and nothing is stored.

    :param client: Authenticated client.
    :param events: Recorded events.
    :param workflow: Kind of workflow to copy.
    :return: None
    """
    source = DEFAULT_WORKFLOW_ID if workflow == 'default' else _create(client)['workflowId']
    stored = repository.list_workflows()
    events.clear()

    response = client.post(f'{URL}/{source}/duplicate', json={'mediaType': 'movie', 'save': False})

    assert response.status_code == 200
    assert 'workflowId' not in response.json
    assert response.json['name'].endswith('(copy)')
    assert repository.list_workflows() == stored
    assert events == []
    assert client.post(URL, json=response.json).status_code == 201


@pytest.mark.parametrize('media_type', MEDIA_TYPES)
def test_duplicate_the_default_workflow(client: FlaskClient, media_type: str) -> None:
    """
    The default workflow of a media type becomes an editable workflow.

    :param client: Authenticated client.
    :param media_type: Media type to copy.
    :return: None
    """
    response = client.post(f'{URL}/{DEFAULT_WORKFLOW_ID}/duplicate', json={'mediaType': media_type})

    assert response.status_code == 201
    assert response.json['readOnly'] is False
    assert 'whisperLastResort' not in response.json['attempts'][0]


@pytest.mark.parametrize('body, code', [(None, 'required'), ({}, 'required'),
                                        ({'mediaType': 'episode'}, 'invalid_value'),
                                        ({'mediaType': []}, 'invalid_value')])
def test_duplicating_the_default_workflow_needs_a_media_type(client: FlaskClient, body: dict | None,
                                                             code: str) -> None:
    """
    A missing or unknown media type is a validation error.

    :param client: Authenticated client.
    :param body: Request body.
    :param code: Expected error code.
    :return: None
    """
    response = client.post(f'{URL}/{DEFAULT_WORKFLOW_ID}/duplicate', json=body)

    assert response.status_code == 400
    assert (response.json['errors'][0]['path'], response.json['errors'][0]['code']) == (['mediaType'], code)


def test_capabilities(client: FlaskClient) -> None:
    """
    Every source and step is listed with its availability.

    :param client: Authenticated client.
    :return: None
    """
    response = client.get(f'{URL}/capabilities')

    assert response.status_code == 200
    assert set(response.json['sources']) == {'providers', 'embedded', 'whisper', 'existing'}
    assert set(response.json['transforms']) == {'translate', 'sync', 'mods', 'command'}
    assert response.json['sources']['providers'] == {'available': False,
                                                     'reason': 'No subtitle provider is available.'}
