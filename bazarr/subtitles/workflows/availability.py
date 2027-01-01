# coding=utf-8
"""Which steps of a workflow can run with the current settings.

A step is available when it is enabled and configured. Temporary throttling of a provider does not make it
unavailable. Only settings are read (and, for the LAPSE engine, whether its executable exists): no service is
contacted. An unavailable step is skipped; the editor and the health check show why.

A custom workflow enables the synchronization and its commands by itself. The built-in default workflow follows
the global settings, so ``subsync.use_subsync`` and ``general.use_postprocessing`` gate its steps only.
"""

from dataclasses import dataclass
from shutil import which
from typing import Any, Literal, get_args

from app.config import settings, get_array_from
from subtitles.workflows.model import (Attempt, ScoreCondition, SourceType, Transform, TransformType,
                                       Workflow)

#: Providers a custom workflow only reaches through its ``embedded`` and ``whisper`` attempts.
_LOCAL_PROVIDERS = frozenset({"embeddedsubtitles", "whisperai"})

_SKIPPED_ATTEMPT = "This attempt will be skipped."
_SKIPPED_STEP = "This step will be skipped."


@dataclass(frozen=True)
class Availability:
    """Whether something can run.

    :ivar reason: why it cannot, as a sentence for the user; ``None`` when it can.
    """

    reason: str | None = None

    @property
    def available(self) -> bool:
        """Tell whether it can run.

        :return: ``True`` if there is no reason preventing it.
        """
        return self.reason is None

    def to_dict(self) -> dict[str, Any]:
        """Return the availability as the API sends it.

        :return: ``available`` and ``reason``.
        """
        return {"available": self.available, "reason": self.reason}


@dataclass(frozen=True)
class Problem:
    """An unavailable attempt or step of a workflow.

    :ivar item_id: id of the attempt, or of the step.
    :ivar kind: what is skipped.
    :ivar type: source of the attempt, or type of the step. ``translate`` for an attempt skipped because it
        cannot translate.
    :ivar reason: why it cannot run.
    """

    item_id: str
    kind: Literal["attempt", "step"]
    type: SourceType | TransformType
    reason: str

    @property
    def message(self) -> str:
        """Return the warning to show: the reason and what happens.

        :return: the text of the warning.
        """
        return f"{self.reason} {_SKIPPED_ATTEMPT if self.kind == 'attempt' else _SKIPPED_STEP}"

    def to_dict(self) -> dict[str, Any]:
        """Return the problem as the API sends it.

        :return: ``itemId``, ``kind``, ``type``, ``reason`` and ``message``.
        """
        return {"itemId": self.item_id, "kind": self.kind, "type": self.type, "reason": self.reason,
                "message": self.message}


def source_availability(attempt: Attempt, workflow: Workflow) -> Availability:
    """Tell whether the source of an attempt can be used. Its transforms are not checked.

    :param attempt: attempt to check.
    :param workflow: workflow of the attempt.
    :return: the availability of the source.
    """
    enabled = set(settings.general.enabled_providers or ())

    if attempt.source == "providers":
        # The default workflow also searches embedded subtitles and Whisper in this source.
        if attempt.include_local_sources:
            usable = enabled
        else:
            usable = enabled - _LOCAL_PROVIDERS
        if not usable:
            return Availability("No online subtitle provider is enabled.")
    elif attempt.source == "whisper":
        if "whisperai" not in enabled:
            return Availability("Whisper is not enabled.")
        if not str(settings.whisperai.endpoint).strip():
            return Availability("The Whisper endpoint is not set.")
    elif attempt.source == "embedded" and workflow.is_default:
        # A custom workflow reads the tracks of the video file and needs no setting.
        if attempt.translate_transform is None:
            if "embeddedsubtitles" not in enabled:
                return Availability("The embedded subtitles provider is not enabled.")
        elif not settings.general.use_embedded_subs:
            return Availability("Use of embedded subtitles is not enabled.")

    return Availability()


def step_availability(step: Transform, workflow: Workflow) -> Availability:
    """Tell whether a transform or final step can run.

    :param step: step to check.
    :param workflow: workflow of the step.
    :return: the availability of the step.
    """
    if step.type == "translate":
        return _translate_availability(step)
    if step.type == "sync":
        return _sync_availability(workflow)
    if step.type == "mods":
        if step.mods is None and not get_array_from(settings.general.subzero_mods):
            return Availability("No subtitle modification is selected.")
        return Availability()
    return _command_availability(step, workflow)


def attempt_availability(attempt: Attempt, workflow: Workflow) -> Availability:
    """Tell whether an attempt can run: its source and, if it translates, the translation.

    Its other transforms never prevent it from running, even when required: they are skipped on their own.

    :param attempt: attempt to check.
    :param workflow: workflow of the attempt.
    :return: the availability of the attempt, with the first reason preventing it.
    """
    result = source_availability(attempt, workflow)
    transform = attempt.translate_transform
    if result.available and transform is not None:
        return step_availability(transform, workflow)
    return result


def workflow_problems(workflow: Workflow) -> list[Problem]:
    """List what a workflow cannot run, in the order of its definition.

    Language, trigger, missing days and score conditions are not considered.

    :param workflow: workflow to check.
    :return: one problem per unavailable attempt and per unavailable step other than a translation.
    """
    problems = []
    for attempt in workflow.attempts:
        source = source_availability(attempt, workflow)
        if not source.available:
            problems.append(Problem(attempt.id, "attempt", attempt.source, source.reason))
        for step in attempt.transforms:
            result = step_availability(step, workflow)
            if result.available:
                continue
            if step.type != "translate":
                problems.append(Problem(step.id, "step", step.type, result.reason))
            elif source.available:
                problems.append(Problem(attempt.id, "attempt", step.type, result.reason))

    for step in workflow.final_steps:
        result = step_availability(step, workflow)
        if not result.available:
            problems.append(Problem(step.id, "step", step.type, result.reason))
    return problems


def capabilities() -> dict[str, dict[str, dict[str, Any]]]:
    """Tell which sources and steps a custom workflow can use, for the editor.

    ``translate`` tells whether the translator is configured, and ``defaultSource`` gives the global fallback source
    language (``None`` if unset), which a step without its own source language needs. ``mods`` is taken with the
    globally selected modifications: a step choosing its own is available whatever it says. A command is always
    available, as every workflow has its own command text.

    :return: ``sources`` and ``transforms``, each mapping a type to ``available`` and ``reason``.
    """
    # A workflow id other than the default one: custom workflow rules apply.
    workflow = Workflow(id=0, name="")
    sources = {source: source_availability(Attempt(id="", source=source), workflow).to_dict()
               for source in get_args(SourceType)}
    transforms = {}
    for step_type in get_args(TransformType):
        if step_type == "command":
            transforms[step_type] = Availability().to_dict()
        else:
            # With a source language of its own, a translate step only depends on the translator.
            step = Transform(id="", type=step_type, max_score=ScoreCondition(),
                             from_language="en" if step_type == "translate" else None)
            transforms[step_type] = step_availability(step, workflow).to_dict()
    transforms["translate"]["defaultSource"] = settings.translator.translate_fallback_source_language or None
    return {"sources": sources, "transforms": transforms}


def _translate_availability(step: Transform) -> Availability:
    """Tell whether the configured translator can be used for a translate step.

    :param step: translate step.
    :return: the availability of the translation.
    """
    if not (step.from_language or settings.translator.translate_fallback_source_language):
        return Availability("No source language is selected for the translation.")

    translator = settings.translator
    translator_type = translator.translator_type
    if translator_type == "google_translate":
        return Availability()
    if translator_type == "gemini":
        if not any(str(key or "").strip() for key in translator.gemini_keys):
            return Availability("No Gemini API key is set.")
        if not str(translator.gemini_model).strip():
            return Availability("No Gemini model is set.")
    elif translator_type == "lingarr":
        if not str(translator.lingarr_url).strip():
            return Availability("The Lingarr URL is not set.")
    elif translator_type == "openai_compatible":
        if not str(translator.openai_base_url).strip():
            return Availability("The base URL of the OpenAI compatible translator is not set.")
        if not str(translator.openai_model).strip():
            return Availability("The model of the OpenAI compatible translator is not set.")
    else:
        return Availability("No translator is selected.")
    return Availability()


def _sync_availability(workflow: Workflow) -> Availability:
    """Tell whether a synchronization can run.

    :param workflow: workflow of the step.
    :return: the availability of the synchronization.
    """
    if workflow.is_default and not settings.subsync.use_subsync:
        return Availability("Subtitle synchronization is not enabled.")
    # ffsubsync is bundled and needs no configuration. LAPSE is a server or an external executable.
    if (settings.subsync.engine == "lapse" and not settings.subsync.lapse_url.strip()
            and not which(settings.subsync.lapse_path.strip() or "lapse")):
        return Availability("The LAPSE server URL is not set and its executable was not found.")
    return Availability()


def _command_availability(step: Transform, workflow: Workflow) -> Availability:
    """Tell whether a command step can run.

    :param step: command step; without a command text, ``general.postprocessing_cmd`` is used.
    :param workflow: workflow of the step.
    :return: the availability of the command.
    """
    if workflow.is_default:
        # As the command step: the setting alone decides.
        if settings.general.use_postprocessing is not True:
            return Availability("Custom post-processing is not enabled.")
        return Availability()

    command = step.command if step.command is not None else settings.general.postprocessing_cmd
    if not str(command).strip():
        return Availability("No command is set.")
    return Availability()
