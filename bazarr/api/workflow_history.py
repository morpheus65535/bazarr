# coding=utf-8
"""Workflow fields of the history rows returned by the episodes, movies and sports history APIs."""

import json
from typing import Any

from flask_restx import Namespace, fields

from app.database import TableWorkflows, database, select
from subtitles.workflows.model import DEFAULT_WORKFLOW_ID
from subtitles.workflows.repository import get_workflow


def workflow_history_response_fields(namespace: Namespace) -> dict[str, fields.Raw]:
    """Return the marshalling fields of the workflow of a history row.

    :param namespace: namespace of the history API, on which the attempt model is registered.
    :return: the ``workflowId``, ``workflowName`` and ``workflowAttempt`` fields.
    """
    attempt_model = namespace.model('history_workflow_attempt_model', {
        'id': fields.String(),
        'source': fields.String(),
    })
    return {
        'workflowId': fields.Integer(),
        'workflowName': fields.String(),
        'workflowAttempt': fields.Nested(attempt_model, allow_null=True),
    }


def add_workflow_fields(items: list[dict[str, Any]]) -> None:
    """Add ``workflowName`` to history rows and decode their ``workflowAttempt``, in place.

    The names are read once for all the rows.

    :param items: history rows with the stored ``workflowId`` and ``workflowAttempt`` values.
    """
    names = _workflow_names({item['workflowId'] for item in items if item['workflowId'] is not None})
    for item in items:
        item['workflowName'] = names.get(item['workflowId'])
        item['workflowAttempt'] = _parse_attempt(item['workflowAttempt'])


def _workflow_names(workflow_ids: set[int]) -> dict[int, str]:
    """Return the names of workflows. A custom workflow whose definition is not valid still has its name.

    :param workflow_ids: ids found in history rows.
    :return: the name of each id; a deleted workflow is left out.
    """
    names = {}
    if DEFAULT_WORKFLOW_ID in workflow_ids:
        names[DEFAULT_WORKFLOW_ID] = get_workflow(DEFAULT_WORKFLOW_ID).name

    custom_ids = workflow_ids - {DEFAULT_WORKFLOW_ID}
    if custom_ids:
        rows = database.execute(
            select(TableWorkflows.workflowId, TableWorkflows.name)
            .where(TableWorkflows.workflowId.in_(sorted(custom_ids)))).all()
        names.update({row.workflowId: row.name for row in rows})
    return names


def _parse_attempt(value: str | None) -> dict[str, str] | None:
    """Decode the ``workflowAttempt`` history column.

    :param value: stored JSON text, ``None`` when no attempt obtained the subtitle.
    :return: the ``id`` and ``source`` of the attempt, or ``None`` if there is none or the value is malformed.
    """
    if not value:
        return None
    try:
        attempt = json.loads(value)
    except ValueError:
        return None
    if not isinstance(attempt, dict):
        return None
    attempt_id, source = attempt.get('id'), attempt.get('source')
    if not isinstance(attempt_id, str) or not isinstance(source, str):
        return None
    return {'id': attempt_id, 'source': source}
