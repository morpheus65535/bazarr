# coding=utf-8
"""Parse, validate and serialise the JSON definition of a workflow. No settings or database is read here.

Shape of a definition (version 1)::

    {"version": 1, "name": "Anime", "tag": "anime",
     "attempts": [
       {"id": "a1", "source": "providers", "languages": ["fr"], "triggers": ["scheduled"], "missingDays": 7,
        "transforms": [
          {"id": "t1", "type": "translate", "from": "en", "keepSource": true, "required": true,
           "maxScore": {"episode": null, "movie": null, "operator": "lte"}}]}],
     "finalSteps": [
       {"id": "f1", "type": "command", "command": "script \\"{{subtitles}}\\"", "required": false,
        "maxScore": {"episode": 90, "movie": 70, "operator": "lt"}}]}

``version``, ``name`` and a non-empty ``attempts`` are required, as are ``id`` and ``source`` of an attempt,
``id`` and ``type`` of a step and ``command`` of a command step. Everything else has the default of the model.
``from`` and ``keepSource`` belong to translate steps, ``mods`` to mods steps and ``command`` to command steps.
Elsewhere they may only be ``null``. Unknown keys are rejected.

The built-in default workflow is serialised with two read-only attempt keys, ``whisperLastResort`` and
``onlyIfNoSourceFrom``. They are rejected in a definition and never written for a custom workflow.

Errors are reported all at once by :class:`WorkflowValidationError`. Each :class:`FieldError` locates a field by
its path of keys and list indices, for example ``("attempts", 1, "transforms", 0, "from")``, and names the
attempt or step it belongs to. :meth:`FieldError.to_dict` gives the form to send to the editor::

    {"path": ["attempts", 1, "transforms", 0, "from"], "itemId": "t1", "code": "invalid_type",
     "message": "Must be a text or null."}

``path`` is empty when the whole definition is at fault. ``itemId`` is the id of the innermost attempt or step
containing the field, or ``null`` outside of them or when that item has no usable id (use ``path`` then).
``code`` is one of :data:`ErrorCode` and is stable; ``message`` is English text for the user.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, get_args

from subtitles.workflows.model import (DEFAULT_WORKFLOW_ID, Attempt, ScoreCondition, ScoreOperator, SourceType,
                                       Transform, TransformType, Trigger, Workflow)

#: Version of the definitions written by this module.
SCHEMA_VERSION = 1

ErrorCode = Literal["invalid_json", "unsupported_version", "required", "invalid_type", "invalid_value",
                    "unknown_field", "not_allowed", "duplicate_id", "duplicate_value"]
Path = tuple[str | int, ...]

_WORKFLOW_KEYS = frozenset({"version", "name", "tag", "attempts", "finalSteps"})
_ATTEMPT_KEYS = frozenset({"id", "source", "languages", "triggers", "missingDays", "transforms"})
_STEP_KEYS = frozenset({"id", "type", "maxScore", "required"})
#: Keys only one type of step accepts.
_TYPE_KEYS: dict[str, TransformType] = {"from": "translate", "keepSource": "translate", "mods": "mods",
                                        "command": "command"}
_SCORE_KEYS = frozenset({"episode", "movie", "operator"})


@dataclass(frozen=True)
class FieldError:
    """One problem of a workflow definition.

    :ivar path: keys and list indices leading to the field.
    :ivar code: stable identifier of the problem.
    :ivar message: explanation for the user.
    :ivar item_id: id of the attempt or step containing the field, if any.
    """

    path: Path
    code: ErrorCode
    message: str
    item_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return the error as the API sends it.

        :return: the ``path``, ``itemId``, ``code`` and ``message`` of the error.
        """
        return {"path": list(self.path), "itemId": self.item_id, "code": self.code, "message": self.message}


class WorkflowValidationError(ValueError):
    """A workflow definition is not valid.

    :ivar errors: every problem found, in the order of the definition.
    """

    def __init__(self, errors: list[FieldError]) -> None:
        """Build the exception from the problems found.

        :param errors: problems of the definition.
        """
        self.errors = tuple(errors)
        super().__init__("; ".join(f"{'.'.join(map(str, error.path)) or 'definition'}: {error.message}"
                                   for error in self.errors))


class _Parser:
    """Read a definition, collecting the errors instead of stopping at the first one.

    A value in error is replaced by a placeholder: the result is discarded when there is any error.
    """

    def __init__(self) -> None:
        """Start with no error and no known id."""
        self.errors: list[FieldError] = []
        self.ids: set[str] = set()

    def error(self, path: Path, code: ErrorCode, message: str, item_id: str | None = None) -> None:
        """Record a problem.

        :param path: location of the field.
        :param code: stable identifier of the problem.
        :param message: explanation for the user.
        :param item_id: id of the attempt or step containing the field.
        """
        self.errors.append(FieldError(path, code, message, item_id))

    def unknown_keys(self, data: dict[str, Any], allowed: frozenset[str], path: Path,
                     item_id: str | None = None) -> None:
        """Reject the keys an object does not have.

        :param data: object being read.
        :param allowed: keys of the object.
        :param path: location of the object.
        :param item_id: id of the attempt or step containing the object.
        """
        for key in data:
            if key not in allowed:
                self.error((*path, key), "unknown_field", "This field is not accepted.", item_id)

    def text(self, data: dict[str, Any], key: str, path: Path, item_id: str | None = None) -> str:
        """Read a required text which is not blank.

        :param data: object being read.
        :param key: key of the text.
        :param path: location of the object.
        :param item_id: id of the attempt or step containing the object.
        :return: the text as written, or an empty one on error.
        """
        value = data.get(key)
        if value is None:
            self.error((*path, key), "required", "This field is required.", item_id)
        elif not isinstance(value, str):
            self.error((*path, key), "invalid_type", "Must be a text.", item_id)
        elif not value.strip():
            self.error((*path, key), "required", "This field cannot be empty.", item_id)
        else:
            return value
        return ""

    def optional_text(self, data: dict[str, Any], key: str, path: Path, item_id: str | None = None) -> str | None:
        """Read an optional text. A blank one is the same as none.

        :param data: object being read.
        :param key: key of the text.
        :param path: location of the object.
        :param item_id: id of the attempt or step containing the object.
        :return: the stripped text, or ``None``.
        """
        value = data.get(key)
        if value is not None and not isinstance(value, str):
            self.error((*path, key), "invalid_type", "Must be a text or null.", item_id)
            return None
        return (value or "").strip() or None

    def choice(self, value: object, choices: tuple[str, ...], path: Path, item_id: str | None = None) -> str:
        """Check that a value is one of the known ones.

        :param value: value to check.
        :param choices: accepted values.
        :param path: location of the value.
        :param item_id: id of the attempt or step containing the value.
        :return: the value, or the first choice on error.
        """
        if value is None:
            self.error(path, "required", "This field is required.", item_id)
        elif value not in choices:
            self.error(path, "invalid_value", f"Must be one of: {', '.join(choices)}.", item_id)
        else:
            return value
        return choices[0]

    def items(self, data: dict[str, Any], key: str, path: Path,
              read: Callable[[dict[str, Any], Path], Any], item_id: str | None = None) -> tuple[Any, ...]:
        """Read an optional list of objects.

        :param data: object being read.
        :param key: key of the list.
        :param path: location of the object.
        :param read: reader of one element, given the element and its location.
        :param item_id: id of the attempt or step containing the object.
        :return: what ``read`` returned for each element which is an object.
        """
        value = data.get(key, [])
        if not isinstance(value, list):
            self.error((*path, key), "invalid_type", "Must be a list.", item_id)
            return ()
        results = []
        for index, element in enumerate(value):
            if isinstance(element, dict):
                results.append(read(element, (*path, key, index)))
            else:
                self.error((*path, key, index), "invalid_type", "Must be an object.", item_id)
        return tuple(results)

    def strings(self, data: dict[str, Any], key: str, path: Path, item_id: str | None) -> tuple[str, ...] | None:
        """Read an optional list of distinct texts. ``null`` means no restriction, so an empty list is refused.

        :param data: object being read.
        :param key: key of the list.
        :param path: location of the object.
        :param item_id: id of the attempt or step containing the object.
        :return: the texts, or ``None``.
        """
        value = data.get(key)
        if value is None:
            return None
        location = (*path, key)
        if not isinstance(value, list) or not all(isinstance(entry, str) and entry.strip() for entry in value):
            self.error(location, "invalid_type", "Must be a list of texts or null.", item_id)
        elif not value:
            self.error(location, "required", "Choose at least one value, or null for the default.", item_id)
        elif len(set(value)) != len(value):
            self.error(location, "duplicate_value", "The same value is listed twice.", item_id)
        else:
            return tuple(value)
        return None

    def unique_id(self, data: dict[str, Any], path: Path) -> str | None:
        """Read the id of an attempt or step, unique in the whole workflow.

        :param data: attempt or step being read.
        :param path: location of the attempt or step.
        :return: the id, or ``None`` if it is missing or not a text.
        """
        value = data.get("id")
        item_id = value if isinstance(value, str) and value.strip() else None
        if item_id is None:
            self.text(data, "id", path)
        elif item_id in self.ids:
            self.error((*path, "id"), "duplicate_id", "This id is already used.", item_id)
        else:
            self.ids.add(item_id)
        return item_id

    def threshold(self, data: dict[str, Any], key: str, path: Path, item_id: str | None) -> int | None:
        """Read a score threshold in percent.

        :param data: score condition being read.
        :param key: ``episode`` or ``movie``.
        :param path: location of the score condition.
        :param item_id: id of the step.
        :return: the threshold, or ``None`` without one.
        """
        value = data.get(key)
        if value is None:
            return None
        if type(value) is not int:
            self.error((*path, key), "invalid_type", "Must be a whole number or null.", item_id)
        elif not 0 <= value <= 100:
            self.error((*path, key), "invalid_value", "Must be between 0 and 100.", item_id)
        else:
            return value
        return None

    def score_condition(self, data: dict[str, Any], path: Path, item_id: str | None) -> ScoreCondition:
        """Read the score condition of a step.

        :param data: step being read.
        :param path: location of the step.
        :param item_id: id of the step.
        :return: the condition; no condition if absent.
        """
        value = data.get("maxScore")
        if value is None:
            return ScoreCondition()
        location = (*path, "maxScore")
        if not isinstance(value, dict):
            self.error(location, "invalid_type", "Must be an object or null.", item_id)
            return ScoreCondition()
        self.unknown_keys(value, _SCORE_KEYS, location, item_id)
        return ScoreCondition(episode=self.threshold(value, "episode", location, item_id),
                              movie=self.threshold(value, "movie", location, item_id),
                              operator=self.choice(value.get("operator", "lte"), get_args(ScoreOperator),
                                                   (*location, "operator"), item_id))

    def boolean(self, data: dict[str, Any], key: str, default: bool, path: Path, item_id: str | None) -> bool:
        """Read an optional boolean.

        :param data: object being read.
        :param key: key of the boolean.
        :param default: value when the key is absent.
        :param path: location of the object.
        :param item_id: id of the step.
        :return: the boolean.
        """
        value = data.get(key, default)
        if isinstance(value, bool):
            return value
        self.error((*path, key), "invalid_type", "Must be true or false.", item_id)
        return default

    def transform(self, data: dict[str, Any], path: Path) -> Transform:
        """Read a transform or final step.

        :param data: step being read.
        :param path: location of the step.
        :return: the step.
        """
        item_id = self.unique_id(data, path)
        self.unknown_keys(data, _STEP_KEYS | _TYPE_KEYS.keys(), path, item_id)
        value = data.get("type")
        types = get_args(TransformType)
        step_type = self.choice(value, types, (*path, "type"), item_id)
        fields: dict[str, Any] = {}

        # With an unknown type there is no telling which keys belong to the step.
        if value in types:
            for key, owner in _TYPE_KEYS.items():
                if owner != step_type and data.get(key) is not None:
                    self.error((*path, key), "not_allowed", f"Only a {owner} step has this field.", item_id)
            if step_type == "translate":
                fields["from_language"] = self.optional_text(data, "from", path, item_id)
                if data.get("keepSource") is not None:
                    fields["keep_source"] = self.boolean(data, "keepSource", True, path, item_id)
            elif step_type == "mods":
                fields["mods"] = self.strings(data, "mods", path, item_id)
            elif step_type == "command":
                # No command is the one of the settings, a blank one is a mistake.
                if data.get("command") is not None:
                    fields["command"] = self.text(data, "command", path, item_id)

        return Transform(id=item_id or "",
                         type=step_type,
                         max_score=self.score_condition(data, path, item_id),
                         required=self.boolean(data, "required", False, path, item_id),
                         **fields)

    def attempt(self, data: dict[str, Any], path: Path) -> Attempt:
        """Read an attempt and check where it translates.

        :param data: attempt being read.
        :param path: location of the attempt.
        :return: the attempt.
        """
        item_id = self.unique_id(data, path)
        self.unknown_keys(data, _ATTEMPT_KEYS, path, item_id)
        source = self.choice(data.get("source"), get_args(SourceType), (*path, "source"), item_id)

        triggers = data.get("triggers")
        known = get_args(Trigger)
        if triggers is None:
            triggers = known
        elif not isinstance(triggers, list):
            self.error((*path, "triggers"), "invalid_type", "Must be a list.", item_id)
            triggers = known
        elif not triggers:
            self.error((*path, "triggers"), "required", "Choose at least one kind of search.", item_id)
        else:
            triggers = [self.choice(trigger, known, (*path, "triggers", index), item_id)
                        for index, trigger in enumerate(triggers)]

        missing_days = data.get("missingDays", 0)
        if type(missing_days) is not int:
            self.error((*path, "missingDays"), "invalid_type", "Must be a whole number.", item_id)
            missing_days = 0
        elif missing_days < 0:
            self.error((*path, "missingDays"), "invalid_value", "Cannot be negative.", item_id)

        languages = self.strings(data, "languages", path, item_id)
        transforms = self.items(data, "transforms", path, self.transform, item_id)

        translations = [index for index, step in enumerate(transforms) if step.type == "translate"]
        for index in translations[1:]:
            self.error((*path, "transforms", index, "type"), "not_allowed", "An attempt can only translate once.",
                       transforms[index].id or None)
        if data.get("source") == "existing" and not translations:
            self.error((*path, "transforms"), "required", "Existing subtitles must be translated.", item_id)

        return Attempt(id=item_id or "",
                       source=source,
                       transforms=transforms,
                       languages=languages,
                       triggers=frozenset(triggers),
                       missing_days=missing_days)

    def final_step(self, data: dict[str, Any], path: Path) -> Transform:
        """Read a final step, which cannot translate.

        :param data: step being read.
        :param path: location of the step.
        :return: the step.
        """
        step = self.transform(data, path)
        if step.type == "translate":
            self.error((*path, "type"), "not_allowed", "A translation can only be a step of an attempt.",
                       step.id or None)
        return step

    def workflow(self, data: object, workflow_id: int) -> Workflow:
        """Read a whole definition.

        :param data: decoded definition.
        :param workflow_id: id to give to the workflow.
        :return: the workflow.
        """
        if not isinstance(data, dict):
            self.error((), "invalid_type", "The definition must be an object.")
            return Workflow(id=workflow_id, name="")

        version = data.get("version")
        if type(version) is not int or version != SCHEMA_VERSION:
            # Another version may give the other fields another meaning: nothing else is worth reporting.
            self.error(("version",), "unsupported_version", f"The version must be {SCHEMA_VERSION}.")
            return Workflow(id=workflow_id, name="")

        self.unknown_keys(data, _WORKFLOW_KEYS, ())
        name = self.text(data, "name", ()).strip()
        tag = self.optional_text(data, "tag", ())
        if data.get("attempts") in (None, []):
            self.error(("attempts",), "required", "Add at least one attempt.")
            attempts = ()
        else:
            attempts = self.items(data, "attempts", (), self.attempt)

        return Workflow(id=workflow_id,
                        name=name,
                        tag=tag,
                        attempts=attempts,
                        final_steps=self.items(data, "finalSteps", (), self.final_step))


def parse_workflow(definition: str | bytes | dict[str, Any], workflow_id: int = 0) -> Workflow:
    """Parse and validate the definition of a custom workflow.

    Name and tag are stripped and an empty tag is ``None``. Their uniqueness is not checked here.

    :param definition: JSON text, or the object decoded from it.
    :param workflow_id: ``workflowId`` of the workflow, 0 for one which is not saved yet.
    :return: the workflow.
    :raises WorkflowValidationError: if the definition is not valid.
    :raises ValueError: if ``workflow_id`` is the one of the default workflow.
    """
    if workflow_id == DEFAULT_WORKFLOW_ID:
        raise ValueError(f"{DEFAULT_WORKFLOW_ID} is reserved for the default workflow")

    if isinstance(definition, (str, bytes)):
        try:
            definition = json.loads(definition)
        except ValueError as error:
            raise WorkflowValidationError([FieldError((), "invalid_json", "The definition is not valid JSON.")]
                                          ) from error

    parser = _Parser()
    workflow = parser.workflow(definition, workflow_id)
    if parser.errors:
        raise WorkflowValidationError(parser.errors)
    if not _storable(workflow):
        raise WorkflowValidationError([FieldError((), "invalid_value", "A text contains an invalid character.")])
    return workflow


def _storable(workflow: Workflow) -> bool:
    """Tell whether the texts of a workflow can be written to the database.

    :param workflow: parsed workflow.
    :return: ``False`` for a lone surrogate anywhere, or a null character in the name or tag.
    """
    # PostgreSQL refuses a null character in the name and tag columns; the definition column has it escaped.
    if "\x00" in workflow.name or "\x00" in (workflow.tag or ""):
        return False
    try:
        json.dumps(serialize_workflow(workflow), ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def serialize_workflow(workflow: Workflow) -> dict[str, Any]:
    """Serialise a workflow to the object of its definition. The id is not part of it.

    For a custom workflow the result is accepted by :func:`parse_workflow`. The default workflow also gets the
    read-only ``whisperLastResort`` and ``onlyIfNoSourceFrom`` of its attempts. ``include_local_sources`` is
    never written. Nothing is validated.

    :param workflow: workflow to serialise.
    :return: an object ready to be encoded as JSON.
    """
    return {"version": SCHEMA_VERSION,
            "name": workflow.name,
            "tag": workflow.tag or None,
            "attempts": [_serialize_attempt(attempt, workflow.is_default) for attempt in workflow.attempts],
            "finalSteps": [_serialize_transform(step) for step in workflow.final_steps]}


def _serialize_attempt(attempt: Attempt, is_default: bool) -> dict[str, Any]:
    """Serialise an attempt.

    :param attempt: attempt to serialise.
    :param is_default: whether it belongs to the default workflow.
    :return: the object of the attempt.
    """
    data = {"id": attempt.id,
            "source": attempt.source,
            "languages": None if attempt.languages is None else list(attempt.languages),
            "triggers": [trigger for trigger in get_args(Trigger) if trigger in attempt.triggers],
            "missingDays": attempt.missing_days,
            "transforms": [_serialize_transform(step) for step in attempt.transforms]}
    if is_default:
        data["whisperLastResort"] = attempt.whisper_last_resort
        data["onlyIfNoSourceFrom"] = attempt.only_if_no_source_from
    return data


def _serialize_transform(step: Transform) -> dict[str, Any]:
    """Serialise a transform or final step with the keys of its type only.

    :param step: step to serialise.
    :return: the object of the step.
    """
    data: dict[str, Any] = {"id": step.id,
                            "type": step.type,
                            "required": step.required,
                            "maxScore": {"episode": step.max_score.episode,
                                         "movie": step.max_score.movie,
                                         "operator": step.max_score.operator}}
    if step.type == "translate":
        data["from"] = step.from_language
        data["keepSource"] = step.keep_source
    elif step.type == "mods":
        data["mods"] = None if step.mods is None else list(step.mods)
    elif step.type == "command":
        data["command"] = step.command
    return data
