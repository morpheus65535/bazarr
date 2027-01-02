# coding=utf-8
"""Storage of the custom subtitle workflows, and the workflow of each media.

The built-in default workflow (``DEFAULT_WORKFLOW_ID``) has no row: it is built from the settings each time and
cannot be changed or deleted. ``workflowId`` columns have no foreign key, so their integrity is kept here.

Custom workflows are read through a cache, invalidated after every write, as the languages profiles are. The
media assignments are not cached.

A media id is the id ``generate_subtitles`` receives: ``sonarrEpisodeId`` for series, ``radarrId`` for movies and
the id of ``table_sports_events`` for sports.
"""

import json
import logging
from dataclasses import replace
from datetime import datetime
from typing import Any, NoReturn

from sqlalchemy.exc import IntegrityError

from app.config import settings, write_config
from app.database import (TableEpisodes, TableMovies, TableShows, TableSportsEvents, TableSportsLeagues,
                          TableWorkflows, database, delete, insert, region, select, update)
from subtitles.workflows.default import build_default_workflow
from subtitles.workflows.model import (DEFAULT_WORKFLOW_ID, Attempt, MediaType, Origin, Trigger, Workflow)
from subtitles.workflows.schema import (FieldError, WorkflowValidationError, parse_workflow, serialize_workflow)

#: ``general`` setting holding the workflow given to new media of each type.
_DEFAULT_SETTINGS: dict[MediaType, str] = {"series": "serie_default_workflow",
                                           "movie": "movie_default_workflow",
                                           "sports": "league_default_workflow"}


class WorkflowNotFoundError(LookupError):
    """No custom workflow has this id."""


class DefaultWorkflowReadOnlyError(ValueError):
    """The built-in default workflow cannot be changed or deleted."""


@region.cache_on_arguments()
def _load_workflows() -> tuple[Workflow, ...]:
    """Read and parse every stored workflow. A definition that is not valid is logged and left out.

    :return: the custom workflows, by id.
    """
    workflows = []
    for row in database.execute(
            select(TableWorkflows.workflowId, TableWorkflows.name, TableWorkflows.definition)
            .order_by(TableWorkflows.workflowId)).all():
        try:
            workflows.append(parse_workflow(row.definition, row.workflowId))
        except ValueError as error:
            logging.error(f"BAZARR the subtitle workflow {row.name} (id {row.workflowId}) is not valid and is "
                          f"ignored: {error}")
    return tuple(workflows)


def list_workflows() -> list[Workflow]:
    """Return the custom workflows. The default workflow is not included.

    :return: the workflows, by id.
    """
    return list(_load_workflows())


def get_workflow(workflow_id: int, media_type: MediaType = "series") -> Workflow | None:
    """Return a workflow by id.

    :param workflow_id: ``workflowId``.
    :param media_type: media type the default workflow is shown for; ignored for a custom workflow.
    :return: the workflow, the default one as scheduled searches run it for ``DEFAULT_WORKFLOW_ID``, or ``None``.
    """
    workflow_id = int(workflow_id)
    if workflow_id == DEFAULT_WORKFLOW_ID:
        return build_default_workflow("scheduled", media_type, settings.general.use_whisper_fallback)
    return next((workflow for workflow in _load_workflows() if workflow.id == workflow_id), None)


def workflow_exists(workflow_id: int) -> bool:
    """Tell whether an id can be assigned to media or used as a default.

    :param workflow_id: ``workflowId``.
    :return: ``True`` for the default workflow and the usable custom workflows.
    """
    workflow_id = int(workflow_id)
    return workflow_id == DEFAULT_WORKFLOW_ID or any(workflow.id == workflow_id for workflow in _load_workflows())


def get_media_workflow_id(media_type: MediaType, media_id: int | None) -> int:
    """Return the workflow id stored for a media. Episodes and events have the one of their series or league.

    :param media_type: series, movie or sports.
    :param media_id: episode, movie or sports event id.
    :return: the stored id, or ``DEFAULT_WORKFLOW_ID`` if the media is unknown.
    """
    if media_id is None:
        return DEFAULT_WORKFLOW_ID

    media_id = int(media_id)
    if media_type == "movie":
        query = select(TableMovies.workflowId).where(TableMovies.radarrId == media_id)
    elif media_type == "sports":
        query = (select(TableSportsLeagues.workflowId)
                 .join(TableSportsEvents,
                       TableSportsEvents.sportarrLeagueId == TableSportsLeagues.sportarrLeagueId)
                 .where(TableSportsEvents.id == media_id))
    else:
        query = (select(TableShows.workflowId)
                 .join(TableEpisodes, TableEpisodes.sonarrSeriesId == TableShows.sonarrSeriesId)
                 .where(TableEpisodes.sonarrEpisodeId == media_id))

    row = database.execute(query).first()
    return row.workflowId if row else DEFAULT_WORKFLOW_ID


def resolve_workflow(media_type: MediaType, media_id: int | None, origin: Origin = "scheduled",
                     fallback_allowed: bool = False) -> Workflow:
    """Return the workflow to run for a media.

    :param media_type: series, movie or sports.
    :param media_id: episode, movie or sports event id.
    :param origin: what started the run; only shapes the default workflow.
    :param fallback_allowed: whether Whisper may be a last resort; only shapes the default workflow.
    :return: the custom workflow of the media, or the default workflow if it has none or it cannot be used.
    """
    workflow_id = get_media_workflow_id(media_type, media_id)
    if workflow_id != DEFAULT_WORKFLOW_ID:
        workflow = get_workflow(workflow_id)
        if workflow:
            return workflow
        logging.warning(f"BAZARR the subtitle workflow {workflow_id} of {media_type} {media_id} does not exist, "
                        f"the default workflow is used.")
    return build_default_workflow(origin, media_type, fallback_allowed)


def get_default_workflow_id(media_type: MediaType) -> int:
    """Return the workflow to give to new media.

    :param media_type: series, movie or sports.
    :return: the configured id, or ``DEFAULT_WORKFLOW_ID`` if that workflow does not exist.
    """
    workflow_id = getattr(settings.general, _DEFAULT_SETTINGS[media_type])
    return workflow_id if workflow_exists(workflow_id) else DEFAULT_WORKFLOW_ID


def get_matching_workflow(tags: list[str]) -> int | None:
    """Return the first custom workflow whose tag is one of the media tags.

    Whether tags are used for a media type is decided by the caller, as for the languages profiles.

    :param tags: tag labels of the media.
    :return: the matching workflow id, or ``None``.
    """
    return next((workflow.id for workflow in _load_workflows() if workflow.tag and workflow.tag in tags), None)


def create_workflow(definition: str | bytes | dict[str, Any]) -> Workflow:
    """Validate and store a new custom workflow.

    :param definition: JSON text, or the object decoded from it.
    :return: the stored workflow, with its id.
    :raises WorkflowValidationError: if the definition is not valid or its name or tag is already used.
    """
    workflow = parse_workflow(definition)
    _check_unique(workflow)

    now = datetime.now()
    values = _columns(workflow) | {"created_at_timestamp": now, "updated_at_timestamp": now}
    workflow_id = _insert(workflow, values)
    if workflow_id == DEFAULT_WORKFLOW_ID:
        # Reserved for the default workflow. Ids are never reused, so the next insert gets another one.
        database.execute(delete(TableWorkflows).where(TableWorkflows.workflowId == workflow_id))
        workflow_id = _insert(workflow, values)

    _load_workflows.invalidate()
    return replace(workflow, id=workflow_id)


def update_workflow(workflow_id: int, definition: str | bytes | dict[str, Any]) -> Workflow:
    """Replace the definition of a custom workflow.

    :param workflow_id: ``workflowId``.
    :param definition: JSON text, or the object decoded from it.
    :return: the stored workflow.
    :raises DefaultWorkflowReadOnlyError: for the default workflow.
    :raises WorkflowNotFoundError: if the workflow does not exist.
    :raises WorkflowValidationError: if the definition is not valid or its name or tag is already used.
    """
    workflow_id = _check_stored(workflow_id)
    workflow = parse_workflow(definition, workflow_id)
    _check_unique(workflow)

    try:
        database.execute(
            update(TableWorkflows)
            .where(TableWorkflows.workflowId == workflow_id)
            .values(_columns(workflow) | {"updated_at_timestamp": datetime.now()}))
    except IntegrityError:
        _raise_conflict(workflow)

    _load_workflows.invalidate()
    return workflow


def delete_workflow(workflow_id: int) -> None:
    """Delete a custom workflow. Its media and the default workflow settings using it go back to the default.

    :param workflow_id: ``workflowId``.
    :raises DefaultWorkflowReadOnlyError: for the default workflow.
    :raises WorkflowNotFoundError: if the workflow does not exist.
    """
    workflow_id = _check_stored(workflow_id)

    # The engines use AUTOCOMMIT: the references go first, so a failure never leaves one to a missing workflow.
    _reset_references(workflow_id)

    changed = False
    for name in _DEFAULT_SETTINGS.values():
        if getattr(settings.general, name) == workflow_id:
            setattr(settings.general, name, DEFAULT_WORKFLOW_ID)
            changed = True
    if changed:
        write_config()

    database.execute(delete(TableWorkflows).where(TableWorkflows.workflowId == workflow_id))
    _load_workflows.invalidate()
    # A sync or mass edit running meanwhile may have assigned the workflow again.
    _reset_references(workflow_id)


def _reset_references(workflow_id: int) -> None:
    """Give the media using a workflow the default workflow.

    :param workflow_id: ``workflowId``.
    :return: None
    """
    for table in (TableShows, TableMovies, TableSportsLeagues):
        database.execute(
            update(table)
            .where(table.workflowId == workflow_id)
            .values(workflowId=DEFAULT_WORKFLOW_ID))


def duplicate_workflow(workflow_id: int, media_type: MediaType = "series", name: str | None = None) -> Workflow:
    """Store a copy of a workflow, see :func:`build_copy`.

    :param workflow_id: workflow to copy, ``DEFAULT_WORKFLOW_ID`` included.
    :param media_type: media type whose default workflow is copied; ignored for a custom workflow.
    :param name: name of the copy; one based on the copied name if not given.
    :return: the stored copy.
    :raises WorkflowNotFoundError: if the workflow does not exist.
    :raises WorkflowValidationError: if the name is already used.
    """
    return create_workflow(serialize_workflow(build_copy(workflow_id, media_type, name)))


def build_copy(workflow_id: int, media_type: MediaType = "series", name: str | None = None) -> Workflow:
    """Build a copy of a workflow without storing it. The copy has no tag, as tags are unique.

    A copy of the default workflow is made from what scheduled searches of the media type do now. The providers of
    a custom workflow leave embedded subtitles and Whisper out, so they get their own attempts.

    :param workflow_id: workflow to copy, ``DEFAULT_WORKFLOW_ID`` included.
    :param media_type: media type whose default workflow is copied; ignored for a custom workflow.
    :param name: name of the copy; one based on the copied name if not given.
    :return: the copy, with the id 0.
    :raises WorkflowNotFoundError: if the workflow does not exist.
    """
    source = get_workflow(workflow_id, media_type)
    if source is None:
        raise WorkflowNotFoundError(f"No subtitle workflow has the id {workflow_id}")

    attempts, final_steps = source.attempts, source.final_steps
    if source.is_default:
        attempts = _custom_attempts(source, media_type)
        # An empty post-processing command does nothing, so it is left out. Else the copy follows the setting, as it
        # does for the modifications.
        final_steps = tuple(replace(step, command=None) if step.type == "command" else step
                            for step in final_steps
                            if step.type != "command" or (step.command or "").strip())

    return Workflow(id=0,
                    name=_copy_name(source.name) if name is None else name,
                    attempts=attempts,
                    final_steps=final_steps)


def _custom_attempts(default: Workflow, media_type: MediaType) -> tuple[Attempt, ...]:
    """Convert the attempts of the default workflow to those of a custom workflow doing the same.

    Embedded subtitles come before the providers, and Whisper after them, also to obtain a translation source.

    :param default: default workflow, built for a scheduled search.
    :param media_type: series, movie or sports.
    :return: the attempts of the copy.
    """
    originals = {attempt.id: attempt for attempt in default.attempts}
    enabled = settings.general.enabled_providers
    use_embedded = "embeddedsubtitles" in enabled
    use_whisper = settings.general.use_whisper_fallback and "whisperai" in enabled
    triggers = _whisper_triggers(media_type)

    def plain(attempt: Attempt) -> Attempt:
        """Remove what only the default workflow can express.

        :param attempt: attempt of the default workflow.
        :return: the attempt as a custom workflow has it.
        """
        return replace(attempt, whisper_last_resort=False, include_local_sources=False,
                       only_if_no_source_from=None)

    attempts = []
    if use_embedded:
        attempts.append(Attempt(id="embedded", source="embedded"))
    attempts.append(plain(originals["providers"]))
    if use_whisper:
        attempts.append(Attempt(id="whisper", source="whisper", triggers=triggers))

    if "providers-translate" in originals:
        providers = plain(originals["providers-translate"])
        embedded = plain(originals["embedded-translate"])
        # With the embedded provider, a track is preferred to a download. Without it, extracting a track stays
        # what is done when nothing else is found.
        if use_embedded:
            attempts.append(embedded)
        attempts.append(providers)
        if use_whisper:
            step = replace(providers.translate_transform, id="whisper-translate-step")
            attempts.append(Attempt(id="whisper-translate", source="whisper", transforms=(step,),
                                    triggers=triggers))
        if not use_embedded:
            attempts.append(embedded)

    return tuple(attempts)


def _whisper_triggers(media_type: MediaType) -> frozenset[Trigger]:
    """Return the kinds of search for which Whisper is a last resort, from the fallback settings.

    This is an approximation: a custom ``import`` trigger covers webhook and SignalR imports, and ``manual`` also
    covers the search of a single language.

    :param media_type: series, movie or sports.
    :return: the triggers of a Whisper attempt.
    """
    triggers: set[Trigger] = {"scheduled"}
    if media_type != "movie" and settings.general.use_whisper_fallback_series:
        triggers.add("manual")
    if media_type != "sports" and settings.general.use_whisper_fallback_on_import:
        triggers.add("import")
    return frozenset(triggers)


def _copy_name(name: str) -> str:
    """Return a free name for a copy.

    :param name: name of the copied workflow.
    :return: ``name (copy)``, or ``name (copy 2)`` and so on.
    """
    used = {row.name for row in database.execute(select(TableWorkflows.name)).all()}
    candidate = f"{name} (copy)"
    number = 2
    while candidate in used:
        candidate = f"{name} (copy {number})"
        number += 1
    return candidate


def _check_stored(workflow_id: int) -> int:
    """Check that a workflow can be written. The row is read directly, so an invalid definition can be replaced.

    :param workflow_id: ``workflowId``.
    :return: the id as an integer.
    :raises DefaultWorkflowReadOnlyError: for the default workflow.
    :raises WorkflowNotFoundError: if the workflow does not exist.
    """
    workflow_id = int(workflow_id)
    if workflow_id == DEFAULT_WORKFLOW_ID:
        raise DefaultWorkflowReadOnlyError("The default workflow cannot be changed or deleted")
    if not database.execute(
            select(TableWorkflows.workflowId).where(TableWorkflows.workflowId == workflow_id)).first():
        raise WorkflowNotFoundError(f"No subtitle workflow has the id {workflow_id}")
    return workflow_id


def _check_unique(workflow: Workflow) -> None:
    """Check that no other workflow has the name or the tag. The name of the default workflow is taken too.

    :param workflow: workflow about to be stored, with id 0 if it is new.
    :raises WorkflowValidationError: with a ``duplicate_value`` error for each value already used.
    """
    errors = []
    default_name = build_default_workflow("scheduled", "series", False).name
    for key, column, value in (("name", TableWorkflows.name, workflow.name),
                               ("tag", TableWorkflows.tag, workflow.tag)):
        if value is None:
            continue
        taken = key == "name" and value == default_name
        if not taken:
            taken = database.execute(
                select(TableWorkflows.workflowId)
                .where(column == value, TableWorkflows.workflowId != workflow.id)).first() is not None
        if taken:
            errors.append(FieldError((key,), "duplicate_value", f"Another workflow already has this {key}."))
    if errors:
        raise WorkflowValidationError(errors)


def _columns(workflow: Workflow) -> dict[str, str | None]:
    """Return the columns of a workflow, without its id and timestamps.

    :param workflow: parsed workflow: its name is stripped and an empty tag is ``None``.
    :return: the column values.
    """
    return {"name": workflow.name, "tag": workflow.tag, "definition": json.dumps(serialize_workflow(workflow))}


def _insert(workflow: Workflow, values: dict[str, Any]) -> int:
    """Insert the row of a new workflow.

    :param workflow: workflow being stored.
    :param values: column values of the row.
    :return: the id given by the database.
    :raises WorkflowValidationError: if the name or tag was taken in the meantime.
    """
    try:
        return database.execute(
            insert(TableWorkflows).values(values).returning(TableWorkflows.workflowId)).scalar_one()
    except IntegrityError:
        _raise_conflict(workflow)


def _raise_conflict(workflow: Workflow) -> NoReturn:
    """Turn a unique constraint failure into the matching validation error. Call it from the ``except`` block.

    :param workflow: workflow that could not be stored.
    :raises WorkflowValidationError: if its name or tag is used.
    :raises IntegrityError: if the failure has another cause.
    """
    database.rollback()
    _check_unique(workflow)
    raise
