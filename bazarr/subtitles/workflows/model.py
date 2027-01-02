# coding=utf-8
"""Contract of the subtitle workflows: definitions, run state and step interfaces."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from subliminal_patch.subtitle import Subtitle
from subzero.language import Language

#: ``workflowId`` of the built-in default workflow. Custom workflows never get it.
DEFAULT_WORKFLOW_ID = 65535

Trigger = Literal["scheduled", "import", "manual"]
Origin = Literal["scheduled", "import_webhook", "import_sync", "manual_series",
                 "manual_item", "upgrade", "manual_pick", "upload"]
#: Media type as ``generate_subtitles`` receives it. The translation tools call a series item "episode".
MediaType = Literal["series", "movie", "sports"]
SourceType = Literal["providers", "embedded", "whisper", "existing"]
TransformType = Literal["translate", "sync", "mods", "command"]
StepStatus = Literal["ok", "skipped", "failed"]
ScoreOperator = Literal["lte", "lt"]
HiMode = Literal["don't prefer", "force HI", "force non-HI"]


@dataclass(frozen=True)
class ScoreCondition:
    """"Run only if the score is at most X percent". ``None`` means no condition.

    :ivar episode: threshold for episodes and sports events.
    :ivar movie: threshold for movies.
    :ivar operator: ``lte`` runs when score <= threshold (sync), ``lt`` when score < threshold (command).
    """

    episode: int | None = None
    movie: int | None = None
    operator: ScoreOperator = "lte"


@dataclass(frozen=True)
class Transform:
    """One step applied to a subtitle, either in an attempt or as a final step.

    :ivar id: identifier, unique in the workflow.
    :ivar type: what the step does.
    :ivar max_score: score condition of the step.
    :ivar required: a failure fails the attempt. A failed translation always does.
    :ivar from_language: translate only: code2 of the source language; ``None`` is the global fallback source.
    :ivar mods: mods only: modifications to apply; ``None`` is ``general.subzero_mods``.
    :ivar command: command only: command text; ``None`` is ``general.postprocessing_cmd``.
    :ivar keep_source: translate only: keep the file that was translated, downloaded or extracted. A file
        that existed before the run is never removed.
    """

    id: str
    type: TransformType
    max_score: ScoreCondition
    required: bool = False
    from_language: str | None = None
    mods: tuple[str, ...] | None = None
    command: str | None = None
    keep_source: bool = True


@dataclass(frozen=True)
class Attempt:
    """One way of obtaining a subtitle: a source followed by transforms.

    :ivar id: identifier, unique in the workflow.
    :ivar source: where the subtitle comes from.
    :ivar transforms: steps applied to what the source returned, in order.
    :ivar languages: code2 of the wanted languages the attempt is limited to; ``None`` is all.
    :ivar triggers: kinds of search the attempt runs for.
    :ivar missing_days: days the subtitle must have been missing.
    :ivar whisper_last_resort: default workflow only, never serialised: passed to providers as
        ``fallback_allowed``.
    :ivar only_if_no_source_from: default workflow only, never serialised: id of an attempt; this one runs
        only if that attempt's source found nothing for the language (see ``RunContext.found_sources``).
    :ivar include_local_sources: default workflow only, never serialised: the providers source keeps the
        embedded subtitles and Whisper providers.
    """

    id: str
    source: SourceType
    transforms: tuple[Transform, ...] = ()
    languages: tuple[str, ...] | None = None
    triggers: frozenset[Trigger] = frozenset({"scheduled", "import", "manual"})
    missing_days: int = 0
    whisper_last_resort: bool = False
    only_if_no_source_from: str | None = None
    include_local_sources: bool = False

    @property
    def translate_transform(self) -> Transform | None:
        """Return the translate step of the attempt.

        A source of such an attempt searches the translation source language, not the wanted one.

        :return: the translate transform, or ``None`` if the attempt does not translate.
        """
        return next((transform for transform in self.transforms if transform.type == "translate"), None)

    def snapshot(self) -> str:
        """Describe the attempt for the ``workflowAttempt`` history column, as it was when the result was obtained.

        :return: JSON object with the ``id`` and ``source`` of the attempt.
        """
        return json.dumps({"id": self.id, "source": self.source})


@dataclass(frozen=True)
class Workflow:
    """Attempts tried in order until one succeeds, then the final steps.

    :ivar id: ``workflowId``; ``DEFAULT_WORKFLOW_ID`` for the built-in default.
    :ivar name: name shown to the user.
    :ivar attempts: ordered attempts.
    :ivar final_steps: ordered steps applied to the successful attempt's subtitle. Never translate.
    :ivar tag: tag assigning the workflow to media, if any.
    """

    id: int
    name: str
    attempts: tuple[Attempt, ...] = ()
    final_steps: tuple[Transform, ...] = ()
    tag: str | None = None

    @property
    def is_default(self) -> bool:
        """Tell whether this is the built-in default workflow.

        :return: ``True`` for the default workflow.
        """
        return self.id == DEFAULT_WORKFLOW_ID


@dataclass
class Artifact:
    """One file produced by a source or a transform.

    :ivar path: local path of the subtitle file.
    :ivar language: language of the file, including its hi and forced flags.
    :ivar source: source type of the attempt that obtained it (or what produced it, for manual paths).
    :ivar provider: provider name, ``None`` for translated or extracted files.
    :ivar score: raw score, on the scale of ``max_score``.
    :ivar max_score: highest possible score for the media type.
    :ivar subtitle: provider subtitle object, if the file comes from one.
    :ivar created_paths: files the attempt created, removed on rollback.
    :ivar history_action: history action, 6 translated or 7 extracted; ``None`` for a download.
    :ivar backups: files the attempt overwrote, as original path to backup path, restored on rollback.
    :ivar description: history and notification message of a translation, from the translator.
    :ivar temporary: the file is a working copy outside the media folders: steps change it in place.
    :ivar discarded: the file is removed once translated: no history is written about it.
    """

    path: str
    language: Language
    source: str
    provider: str | None
    score: int | None
    max_score: int
    subtitle: Subtitle | None
    created_paths: list[str] = field(default_factory=list)
    history_action: int | None = None
    backups: dict[str, str] = field(default_factory=dict)
    description: str | None = None
    temporary: bool = False
    discarded: bool = False


@dataclass(frozen=True)
class StepOutcome:
    """Result of a transform. A skipped step never fails a ``required`` check.

    :ivar status: ``ok``, ``skipped`` or ``failed``.
    :ivar artifact: the artifact to continue with; the input one if the step was skipped or failed.
    :ivar message: explanation, if any.
    """

    status: StepStatus
    artifact: Artifact
    message: str = ""


@dataclass(frozen=True)
class WantedLanguage:
    """The wanted language being processed.

    :ivar language: subzero language with its hi and forced flags.
    :ivar code2: code used by profiles and the translator (``pb``, not ``pt``), without hi or forced.
    :ivar hi_mode: hearing impaired preference passed to providers, resolved from the profile.
    :ivar item: the ``(code2, hi, forced)`` tuple the caller asked for, for ``attempted_languages``.
    :ivar missing_since: timestamp since which the subtitle is missing (``table_missing_subtitles.missingSince``),
        ``None`` if unknown. Read for custom workflows only.
    """

    language: Language
    code2: str
    hi_mode: HiMode = "don't prefer"
    item: tuple[str, str, str] | None = None
    missing_since: float | None = None


@dataclass
class RunContext:
    """State of one workflow run on one media file, shared by the engine and the steps.

    :ivar workflow: workflow being run.
    :ivar origin: what started the run.
    :ivar media_type: series, movie or sports.
    :ivar path: local path of the video file.
    :ivar job_id: id of the running job, used for progress and cancellation.
    :ivar audio_language: audio language of the media, as given to ``generate_subtitles``.
    :ivar title: title of the media.
    :ivar scene_name: release name of the file.
    :ivar media_id: id passed to ``get_video``.
    :ivar sonarr_series_id: Sonarr series id, for an episode.
    :ivar sonarr_episode_id: Sonarr episode id, for an episode.
    :ivar radarr_id: Radarr movie id, for a movie.
    :ivar sportarr_league_id: Sportarr league id, for a sports event.
    :ivar sports_event_id: Sportarr event id, for a sports event.
    :ivar profile_id: languages profile id.
    :ivar profile: languages profile.
    :ivar original_format: keep the original subtitle format.
    :ivar min_score: minimum raw score accepted from providers.
    :ivar max_score: highest possible raw score for the media type.
    :ivar translation_score: score of a translation in percent (``translator.default_score``).
    :ivar video: subliminal video object.
    :ivar pool: provider pool of the media type and profile.
    :ivar providers_available: the pool has at least one enabled and unthrottled provider. Without one, only the
        attempts that need no provider run.
    :ivar previous_subtitles_to_delete: upgrade only: subtitle replaced by the new one.
    :ivar save_mods: mods the providers source applies while saving.
    :ivar language: wanted language being processed, set by the engine before each language.
    :ivar intermediates: translation source files by ``(code2, forced)``, reused for other target languages.
    :ivar intermediate_rejections: what identifies the subtitle of each source, by the same key, so a rejected
        one is not reused.
    :ivar found_sources: ids of attempts whose source found a subtitle for the current language, even if
        saving or translating it failed. Added by the source steps, cleared by the engine per language.
    :ivar rejected_subtitles: ``(provider, subtitle id)`` pairs excluded for the rest of the run. An embedded
        track is ``("embedded", track index)``, an existing file ``("existing", path)``.
    :ivar cleanups: called once when the run ends, last added first: removal of the translation sources that are
        not kept, once every language could reuse them.
    :ivar recorded_paths: normalised paths of the files recorded during the run; a cleanup never removes them.
    """

    workflow: Workflow
    origin: Origin
    media_type: MediaType
    path: str
    job_id: int | None = None
    audio_language: str | None = None
    title: str | None = None
    scene_name: str | None = None
    media_id: int | None = None
    sonarr_series_id: int | None = None
    sonarr_episode_id: int | None = None
    radarr_id: int | None = None
    sportarr_league_id: int | None = None
    sports_event_id: int | None = None
    profile_id: int | None = None
    profile: dict[str, Any] = field(default_factory=dict)
    original_format: bool = False
    min_score: int = 0
    max_score: int = 0
    translation_score: int = 0
    video: Any = None
    pool: Any = None
    providers_available: bool = True
    previous_subtitles_to_delete: str | None = None
    save_mods: tuple[str, ...] = ()
    #: The result is recorded: the following steps must not rename its file.
    recorded: bool = False
    language: WantedLanguage | None = None
    intermediates: dict[tuple[str, bool], Artifact] = field(default_factory=dict)
    intermediate_rejections: dict[tuple[str, bool], tuple[str | None, str]] = field(default_factory=dict)
    found_sources: set[str] = field(default_factory=set)
    rejected_subtitles: set[tuple[str | None, str]] = field(default_factory=set)
    cleanups: list[Callable[[], None]] = field(default_factory=list)
    recorded_paths: set[str] = field(default_factory=set)

    @property
    def is_upgrade(self) -> bool:
        """Tell whether the run upgrades an existing subtitle.

        :return: ``True`` for an upgrade.
        """
        return self.origin == "upgrade"


class SourceStep(Protocol):
    """Interface of the source steps."""

    def fetch(self, ctx: RunContext, attempt: Attempt) -> list[Artifact]:
        """Obtain subtitles for ``ctx.language``, or in the source language of a translating attempt.

        :param ctx: run state.
        :param attempt: attempt being run.
        :return: the files obtained; an empty list is a miss.
        """
        ...


class TransformStep(Protocol):
    """Interface of the transform steps."""

    def apply(self, ctx: RunContext, artifact: Artifact, transform: Transform) -> StepOutcome:
        """Apply one transform to an artifact. The engine has already checked the score condition.

        :param ctx: run state.
        :param artifact: file to transform.
        :param transform: step settings.
        :return: the outcome, with the artifact to continue with.
        """
        ...
