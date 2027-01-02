# coding=utf-8
"""API of the subtitle workflows.

Every endpoint requires authentication: the text of a command step is executed on the server.
"""

from typing import Any, get_args

from flask import request
from flask_restx import Resource, Namespace

from app.database import TableMovies, TableShows, TableSportsLeagues, database, func, select
from app.event_handler import event_stream
from subtitles.workflows import repository
from subtitles.workflows.availability import capabilities
from subtitles.workflows.model import DEFAULT_WORKFLOW_ID, MediaType, Workflow
from subtitles.workflows.schema import FieldError, WorkflowValidationError, serialize_workflow

from ..utils import authenticate

api_ns_system_workflows = Namespace('System Workflows', description='List, create, edit, duplicate or delete '
                                                                    'subtitle workflows')

#: Keys only responses have. They are removed from a definition, so a workflow can be sent back as received.
_RESPONSE_KEYS = frozenset({"workflowId", "readOnly", "usage"})

#: Highest id of an ``INTEGER`` column on every database.
_MAX_ID = 2 ** 31 - 1

Response = tuple[Any, int]


def _workflow_response(workflow: Workflow) -> dict[str, Any]:
    """Return a workflow as the API sends it.

    :param workflow: workflow to send.
    :return: its definition, ``workflowId`` and ``readOnly``.
    """
    return serialize_workflow(workflow) | {"workflowId": workflow.id, "readOnly": workflow.is_default}


def _error_response(errors: tuple[FieldError, ...] | list[FieldError]) -> Response:
    """Return the response of a refused request.

    :param errors: problems of the request.
    :return: the errors and the status 400.
    """
    return {"errors": [error.to_dict() for error in errors]}, 400


def _not_found() -> Response:
    """Return the response for an id no workflow has.

    :return: a message and the status 404.
    """
    return "Workflow not found", 404


def _read_only() -> Response:
    """Return the response to an attempt to change the default workflow.

    :return: a message and the status 403.
    """
    return "The default workflow cannot be changed or deleted", 403


def _parse_id(value: str) -> int | None:
    """Read the id of a URL.

    :param value: path segment.
    :return: the id, or ``None`` if no workflow can have it.
    """
    if not value.isdecimal() or len(value) > len(str(_MAX_ID)):
        return None
    workflow_id = int(value)
    return workflow_id if workflow_id <= _MAX_ID else None


def _json_object() -> dict[str, Any] | Response:
    """Read the body of the request, which must be a JSON object sent as ``application/json``.

    :return: the object, or the error response to send.
    """
    try:
        body = request.get_json(silent=True)
    except RecursionError:
        body = None
    if isinstance(body, dict):
        return body
    # ``None`` is also what an unreadable body gives.
    code = "invalid_json" if body is None else "invalid_type"
    return _error_response([FieldError((), code, "The body must be a JSON object.")])


def _definition() -> dict[str, Any] | Response:
    """Read the definition of a workflow from the body, without the keys only responses have.

    :return: the definition, or the error response to send.
    """
    body = _json_object()
    if not isinstance(body, dict):
        return body
    return {key: value for key, value in body.items() if key not in _RESPONSE_KEYS}


def _notify_change(workflow_id: int, action: str = "update") -> None:
    """Tell the interface that a workflow changed.

    :param workflow_id: ``workflowId``.
    :param action: ``update`` or ``delete``.
    """
    event_stream(type="workflows", action=action, payload=workflow_id)


def _media_using(workflow_id: int) -> list[tuple[str, int]]:
    """List the series, movies and leagues using a workflow.

    :param workflow_id: ``workflowId``.
    :return: the event type and id of each media.
    """
    media = []
    for event_type, table, column in (("series", TableShows, TableShows.sonarrSeriesId),
                                      ("movie", TableMovies, TableMovies.radarrId),
                                      ("sports-league", TableSportsLeagues, TableSportsLeagues.sportarrLeagueId)):
        media.extend((event_type, row[0]) for row in
                     database.execute(select(column).where(table.workflowId == workflow_id)).all())
    return media


def _usage_counts() -> dict[int, dict[str, int]]:
    """Count the series, movies and leagues of each workflow.

    :return: by ``workflowId``, the number of media of each media type. An unused workflow has no entry.
    """
    counts: dict[int, dict[str, int]] = {}
    for media_type, table in (("series", TableShows), ("movie", TableMovies), ("sports", TableSportsLeagues)):
        for row in database.execute(
                select(table.workflowId, func.count().label("total")).group_by(table.workflowId)).all():
            counts.setdefault(row.workflowId, dict.fromkeys(get_args(MediaType), 0))[media_type] = row.total
    return counts


@api_ns_system_workflows.route('system/workflows')
class SystemWorkflows(Resource):
    @authenticate
    @api_ns_system_workflows.response(200, 'Success')
    @api_ns_system_workflows.response(401, 'Not Authenticated')
    def get(self) -> dict[str, Any]:
        """List the custom workflows and the default workflow of each media type

        :return: ``data`` with the custom workflows and ``default`` with one workflow per media type.
        """
        counts = _usage_counts()
        unused = dict.fromkeys(get_args(MediaType), 0)
        return {"data": [_workflow_response(workflow) | {"usage": counts.get(workflow.id, unused)}
                         for workflow in repository.list_workflows()],
                "default": {media_type: _workflow_response(repository.get_workflow(DEFAULT_WORKFLOW_ID, media_type))
                            for media_type in get_args(MediaType)}}

    @authenticate
    @api_ns_system_workflows.response(201, 'Created')
    @api_ns_system_workflows.response(400, 'Invalid definition')
    @api_ns_system_workflows.response(401, 'Not Authenticated')
    def post(self) -> Response:
        """Create a workflow

        :return: the workflow and 201, or the errors and 400.
        """
        definition = _definition()
        if not isinstance(definition, dict):
            return definition
        try:
            workflow = repository.create_workflow(definition)
        except WorkflowValidationError as error:
            return _error_response(error.errors)
        _notify_change(workflow.id)
        return _workflow_response(workflow), 201


# The id is read as a text so that an unusable one gets this API's 404 rather than the one of the application.
@api_ns_system_workflows.route('system/workflows/<string:workflow_id>')
class SystemWorkflow(Resource):
    @authenticate
    @api_ns_system_workflows.response(200, 'Success')
    @api_ns_system_workflows.response(400, 'Invalid definition')
    @api_ns_system_workflows.response(401, 'Not Authenticated')
    @api_ns_system_workflows.response(403, 'The default workflow is read-only')
    @api_ns_system_workflows.response(404, 'Workflow not found')
    def put(self, workflow_id: str) -> Response:
        """Replace the definition of a workflow

        :param workflow_id: ``workflowId``.
        :return: the workflow and 200, or an error.
        """
        parsed_id = _parse_id(workflow_id)
        if parsed_id is None:
            return _not_found()
        if parsed_id == DEFAULT_WORKFLOW_ID:
            return _read_only()
        definition = _definition()
        if not isinstance(definition, dict):
            return definition
        try:
            workflow = repository.update_workflow(parsed_id, definition)
        except repository.WorkflowNotFoundError:
            return _not_found()
        except WorkflowValidationError as error:
            return _error_response(error.errors)
        _notify_change(workflow.id)
        return _workflow_response(workflow), 200

    @authenticate
    @api_ns_system_workflows.response(204, 'Success')
    @api_ns_system_workflows.response(401, 'Not Authenticated')
    @api_ns_system_workflows.response(403, 'The default workflow is read-only')
    @api_ns_system_workflows.response(404, 'Workflow not found')
    def delete(self, workflow_id: str) -> Response:
        """Delete a workflow. Its media go back to the default workflow

        :param workflow_id: ``workflowId``.
        :return: nothing and 204, or an error.
        """
        parsed_id = _parse_id(workflow_id)
        if parsed_id is None:
            return _not_found()
        if parsed_id == DEFAULT_WORKFLOW_ID:
            return _read_only()

        # Read before the deletion, which removes the references.
        media = _media_using(parsed_id)
        in_settings = any(repository.get_default_workflow_id(media_type) == parsed_id
                          for media_type in get_args(MediaType))
        try:
            repository.delete_workflow(parsed_id)
        except repository.WorkflowNotFoundError:
            return _not_found()

        _notify_change(parsed_id, "delete")
        for event_type, media_id in media:
            event_stream(type=event_type, payload=media_id)
        if in_settings:
            event_stream(type="settings")
        return '', 204


@api_ns_system_workflows.route('system/workflows/<string:workflow_id>/duplicate')
class SystemWorkflowDuplicate(Resource):
    @authenticate
    @api_ns_system_workflows.response(201, 'Created')
    @api_ns_system_workflows.response(400, 'Invalid request')
    @api_ns_system_workflows.response(401, 'Not Authenticated')
    @api_ns_system_workflows.response(404, 'Workflow not found')
    def post(self, workflow_id: str) -> Response:
        """Copy a workflow. Copying the default workflow needs a mediaType in a JSON body

        With ``"save": false`` in the body, the definition of the copy is returned without storing it.

        :param workflow_id: ``workflowId``.
        :return: the stored copy and 201, the unsaved definition and 200, or an error.
        """
        parsed_id = _parse_id(workflow_id)
        if parsed_id is None:
            return _not_found()

        # A custom workflow needs no body.
        body: dict[str, Any] | Response = {}
        if request.form or request.get_data():
            body = _json_object()
            if not isinstance(body, dict):
                return body

        media_type = body.get("mediaType")
        media_types = get_args(MediaType)
        if parsed_id == DEFAULT_WORKFLOW_ID:
            if media_type is None:
                return _error_response([FieldError(("mediaType",), "required", "This field is required.")])
            if media_type not in media_types:
                return _error_response([FieldError(("mediaType",), "invalid_value",
                                                   f"Must be one of: {', '.join(media_types)}.")])
        else:
            media_type = "series"

        save = body.get("save", True)
        if not isinstance(save, bool):
            return _error_response([FieldError(("save",), "invalid_type", "Must be true or false.")])

        try:
            if not save:
                return serialize_workflow(repository.build_copy(parsed_id, media_type)), 200
            workflow = repository.duplicate_workflow(parsed_id, media_type)
        except repository.WorkflowNotFoundError:
            return _not_found()
        except WorkflowValidationError as error:
            return _error_response(error.errors)
        _notify_change(workflow.id)
        return _workflow_response(workflow), 201


@api_ns_system_workflows.route('system/workflows/capabilities')
class SystemWorkflowCapabilities(Resource):
    @authenticate
    @api_ns_system_workflows.response(200, 'Success')
    @api_ns_system_workflows.response(401, 'Not Authenticated')
    def get(self) -> dict[str, Any]:
        """List which sources and steps a custom workflow can use with the current settings

        :return: ``sources`` and ``transforms``.
        """
        return capabilities()
