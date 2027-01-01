# coding=utf-8
"""Engine of the subtitle workflows: attempt loop, transform chain, final steps and synchronization hand-off.

A search follows the workflow of its media (:func:`workflow_for`), an upgrade included. A custom workflow runs
through ``subtitles.workflows.custom``. A manual pick and an upload run the final steps of the workflow of their
media (:func:`media_final_steps_workflow`). The default workflow keeps the behaviour Bazarr had before the workflows:

- per wanted language, the attempts are tried in order. A source that found a subtitle ends the language, even if
  saving it failed; the translate chain is controlled by ``Attempt.only_if_no_source_from``;
- an exception raised while searching ends the whole run, as it did in ``generate_subtitles``. Errors raised while
  saving, blacklisting or removing an upgraded subtitle are not caught;
- without an enabled and unthrottled provider, only the attempts that need no provider run (the embedded track
  translated by the fallback). When none of them can run, the run ends before reading the video;
- a downloaded subtitle in the translation source language is translated instead of processed, also during an
  upgrade. The kept source is yielded first, before the translation starts, to be recorded and published like any
  download (history action 1) but without final steps, so a failed or canceled translation keeps its record. The
  translation then runs the final steps and is yielded, to be recorded with history action 6 and the workflow
  columns;
- a result is recorded, then published. The final steps that precede the recording run before the result is
  yielded: all of them when no synchronization job is queued. The rest (the synchronization hand-off, the steps
  after it and the publication) travels with the result and runs once the caller recorded it
  (``finalize.record`` or ``finalize.complete``), so the synchronization job is only queued after the recording.

:func:`run_download` is the body of ``generate_subtitles``. :func:`process_artifact` is the body of
``process_subtitle``. :func:`run_final_steps` runs the final steps of any caller.
"""

import logging
import os
import time
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

import subliminal
from subliminal_patch.subtitle import Subtitle
from subzero.language import Language

from app.config import get_array_from, settings, sync_checker
from app.database import (TableEpisodes, TableMissingSubtitles, TableMovies, TableShows, TableSportsEvents, database,
                          get_profiles_list, select)
from app.jobs_queue import jobs_queue, JobCanceled
from constants import HI_EXCLUDED
from languages.get_languages import alpha2_from_alpha3, language_from_alpha3
from subtitles.pool import _get_pool
from subtitles.serialization import missing_subtitle_to_language_tuple
from subtitles.utils import _get_download_code3, _get_scores, _set_forced_providers, get_video
from utilities.analytics import event_tracker
from utilities.helper import force_unicode
from utilities.path_mappings import path_mappings

from subtitles.workflows import finalize
from subtitles.workflows.conditions import attempt_applies, is_score_allowed, percent_score
from subtitles.workflows.default import build_default_workflow
from subtitles.workflows.model import (Artifact, Attempt, HiMode, MediaType, Origin, RunContext, ScoreCondition,
                                       StepOutcome, Transform, WantedLanguage, Workflow)
from subtitles.workflows.repository import list_workflows, resolve_workflow
from subtitles.workflows.steps import command as command_step
from subtitles.workflows.steps import mods as mods_step
from subtitles.workflows.steps import sync as sync_step
from subtitles.workflows.steps.embedded import EXTRACTED_ACTION, EmbeddedSource
from subtitles.workflows.steps.existing import ExistingSource, has_source_file
from subtitles.workflows.steps.providers import (ProvidersSource, SaveResult, parse_language_object,
                                                 save_downloaded)
from subtitles.workflows.steps.translate import (TRANSLATED_ACTION, TranslateStep, profile_code2,
                                                 translation_source_language)

#: History action of a downloaded subtitle.
DOWNLOADED_ACTION = 1

if TYPE_CHECKING:
    from subtitles.processing import ProcessSubtitlesResult

#: Runs one step on an artifact, as the transform modules do.
StepRunner = Callable[[RunContext, Artifact, Transform], StepOutcome]
#: Publishes a processed artifact once its final steps are done.
Publisher = Callable[[Artifact], None]
#: Hands a synchronization off to its own job, which then runs the callback; returns whether a job was requested.
HandOff = Callable[[RunContext, Artifact, Callable[[], None]], bool]
#: Parses the ``(code2, hi, forced)`` tuples of a search, filling the optional mapping from language to tuple.
LanguageParser = Callable[..., list[Language]]
#: Returns the languages still missing for a video path, to check the cutoff between two languages.
MissingLanguagesLoader = Callable[[str, MediaType], list[Language]]

# What happened to one artifact of an attempt.
_ArtifactStatus = Literal["download", "translated", "failed"]

# The translation Bazarr applies to any downloaded subtitle in the translation source language, when the fallback
# is enabled. The default workflow only describes it for its translating attempts.
_IMPLICIT_TRANSLATE = Transform(id="fallback-translate", type="translate", max_score=ScoreCondition())

_TRANSFORMS: dict[str, StepRunner] = {
    "mods": mods_step.apply,
    "command": command_step.apply,
    "sync": sync_step.apply,
}


class _RunAborted(Exception):
    """A source raised an error: the run ends without yielding anything more."""


def resolve_origin(origin: Origin | None, is_upgrade: bool) -> Origin:
    """Return the origin of a ``generate_subtitles`` call.

    :param origin: origin given by the caller, if any.
    :param is_upgrade: the caller upgrades an existing subtitle; this always wins.
    :return: ``upgrade`` for an upgrade, else the given origin, else ``scheduled``.
    """
    if is_upgrade:
        return "upgrade"
    return origin or "scheduled"


def run_download(path: str, languages: Any, audio_language: str | None, scene_name: str | None, title: str | None,
                 media_type: MediaType, profile_id: int | None, origin: Origin, language_parser: LanguageParser,
                 missing_languages: MissingLanguagesLoader | None = None, forced_minimum_score: Any = None,
                 previous_subtitles_to_delete: str | None = None, job_id: int | None = None,
                 fallback_allowed: bool = False, attempted_languages: set | None = None,
                 media_id: int | None = None) -> Iterator["ProcessSubtitlesResult"]:
    """Search, save and process subtitles for a video, one wanted language at a time.

    The caller keeps the ``update_pools`` decorator. Each processed subtitle is yielded once it is on disk and the
    final steps that precede its recording are done. The caller records it, which also runs its pending
    publication (``finalize.record``, or ``finalize.complete`` after recording it), before the generator resumes,
    so the cutoff check of the next language sees it. A caller that keeps only some results completes the others.

    If the run ends with an exception, or the caller closes the generator, the results already yielded are
    completed here, so their publication is never lost; completing is idempotent.

    The parameters are those of :func:`_run_download`.

    :return: generator of the processed subtitles.
    """
    yielded: list["ProcessSubtitlesResult"] = []
    try:
        for result in _run_download(path, languages, audio_language, scene_name, title, media_type, profile_id,
                                    origin, language_parser, missing_languages=missing_languages,
                                    forced_minimum_score=forced_minimum_score,
                                    previous_subtitles_to_delete=previous_subtitles_to_delete, job_id=job_id,
                                    fallback_allowed=fallback_allowed, attempted_languages=attempted_languages,
                                    media_id=media_id):
            yielded.append(result)
            yield result
    except BaseException:
        _complete_quietly(yielded)
        raise


def _complete_quietly(results: list["ProcessSubtitlesResult"]) -> None:
    """Complete results while another exception is propagating, logging an error of the publication instead.

    :param results: results to complete.
    :return: None
    """
    try:
        finalize.complete(*results)
    except Exception as e:
        logging.exception(f'BAZARR Error publishing a subtitle: {e}')


def _run_download(path: str, languages: Any, audio_language: str | None, scene_name: str | None,
                  title: str | None, media_type: MediaType, profile_id: int | None, origin: Origin,
                  language_parser: LanguageParser, missing_languages: MissingLanguagesLoader | None = None,
                  forced_minimum_score: Any = None, previous_subtitles_to_delete: str | None = None,
                  job_id: int | None = None, fallback_allowed: bool = False, attempted_languages: set | None = None,
                  media_id: int | None = None) -> Iterator["ProcessSubtitlesResult"]:
    """Search, save and process subtitles for a video, one wanted language at a time (body of :func:`run_download`).

    :param path: local path of the video file.
    :param languages: ``(code2, hi, forced)`` tuples, in priority order.
    :param audio_language: audio language of the media.
    :param scene_name: release name of the file.
    :param title: title of the media.
    :param media_type: series, movie or sports.
    :param profile_id: languages profile id.
    :param origin: what started the run; see :func:`resolve_origin`.
    :param language_parser: builds the subzero languages from ``languages``. Called with ``languages`` and
        ``language_items_by_object`` keywords.
    :param missing_languages: reloads the missing languages before each language, to skip those whose cutoff was
        reached during the search; ``None`` does not check.
    :param forced_minimum_score: minimum score an upgrade must exceed.
    :param previous_subtitles_to_delete: upgrade only: subtitle replaced by the new one.
    :param job_id: id of the running job.
    :param fallback_allowed: whether the providers may use Whisper as a last resort.
    :param attempted_languages: if given, receives the tuple of each language that was searched.
    :param media_id: id given to ``get_video``.
    :return: generator of the processed subtitles.
    """
    if not languages:
        return None

    logging.debug(f'BAZARR Searching subtitles for this file: {path}')

    if settings.general.utf8_encode:
        os.environ["SZ_KEEP_ENCODING"] = ""
    else:
        os.environ["SZ_KEEP_ENCODING"] = "True"

    pool = _get_pool(media_type, profile_id)
    providers = pool.providers

    workflow = workflow_for(origin, media_type, media_id, fallback_allowed)
    custom = not workflow.is_default
    # A custom workflow reads the missing days condition of each language from its item.
    language_items = {} if attempted_languages is not None or custom else None
    language_set = language_parser(languages=languages, language_items_by_object=language_items)
    profile = get_profiles_list(profile_id=profile_id)
    if not profile or not isinstance(profile, dict):
        logging.warning(f"BAZARR unable to get subtitle profile (profile_id={profile_id})")
        return None
    original_format = profile.get('originalFormat', '')
    also_forced = any([x.forced for x in language_set])
    forced_required = all([x.forced for x in language_set])
    _set_forced_providers(pool=pool, also_forced=also_forced, forced_required=forced_required)

    if custom:
        # Each attempt of a custom workflow uses its own pool, and is skipped when that pool is empty.
        logging.debug(f"BAZARR Searching subtitles with the workflow {workflow.name} (id {workflow.id})")
        if origin == "upgrade":
            # Imported here: the custom runner imports this module.
            from subtitles.workflows import custom as custom_runner
            if not any(custom_runner.upgrade_attempt(workflow, profile_code2(language)) for language in language_set):
                # Nothing to search: the video is not even read.
                logging.debug(f"BAZARR the workflow {workflow.name} has no providers attempt for this upgrade")
                return None
    elif not providers:
        if not runs_without_providers(workflow) and not _has_file_to_translate(workflow, media_type, media_id):
            logging.info("BAZARR All providers are throttled")
            return None
        logging.debug("BAZARR All providers are throttled: only the steps that need no provider will run")

    try:
        video = get_video(force_unicode(path), title, scene_name, providers=providers, media_type=media_type,
                          media_id=media_id)
    except ValueError as e:
        logging.exception(f'BAZARR Unable to get video object for {path}: {e}')
        return None

    if video:
        if media_type == 'sports':
            minimum_score = settings.general.minimum_score_sports
        else:
            minimum_score = settings.general.minimum_score
        minimum_score_movie = settings.general.minimum_score_movie
        min_score, max_score, _ = _get_scores(media_type, minimum_score_movie, minimum_score)

        if forced_minimum_score:
            min_score = int(forced_minimum_score) + 1

        ctx = RunContext(workflow=workflow,
                         origin=origin,
                         media_type=media_type,
                         path=path,
                         job_id=job_id,
                         audio_language=audio_language,
                         title=title,
                         scene_name=scene_name,
                         media_id=media_id,
                         profile_id=profile_id,
                         profile=profile,
                         original_format=original_format in (1, "1", "True", True),
                         min_score=min_score,
                         max_score=max_score,
                         translation_score=settings.translator.default_score,
                         video=video,
                         pool=pool,
                         providers_available=bool(providers),
                         previous_subtitles_to_delete=previous_subtitles_to_delete,
                         save_mods=tuple(get_array_from(settings.general.subzero_mods)))

        missing_since = _missing_since(media_type, media_id) if custom else {}
        saved_any = False
        try:
            for language in language_set:
                # confirm if language is still missing or if cutoff has been reached
                if missing_languages is not None and language not in missing_languages(path, media_type):
                    logging.debug(f"BAZARR this language ({parse_language_object(language)}) is ignored because "
                                  f"cutoff has been reached during this search.")
                    continue

                item = language_items.get(language) if language_items else None
                ctx.language = WantedLanguage(language=language,
                                              code2=profile_code2(language),
                                              hi_mode=_hi_mode(profile, language),
                                              item=item,
                                              missing_since=missing_since.get(item))
                ctx.found_sources.clear()
                progress = _LanguageProgress()
                try:
                    if custom:
                        # Imported here: the custom runner imports this module.
                        from subtitles.workflows import custom as custom_runner
                        saved = yield from custom_runner.run_language(ctx, progress)
                    else:
                        saved = yield from _run_language(ctx, progress)
                except _RunAborted:
                    return None
                finally:
                    if attempted_languages is not None and progress.counts_as_attempted:
                        attempted_languages.add(language_items[language])
                saved_any = saved_any or saved
        finally:
            run_cleanups(ctx)

        if not saved_any:
            logging.debug(f'BAZARR No Subtitles were found for this file: {path}')
            return None

    subliminal.region.backend.sync()

    logging.debug(f'BAZARR Ended searching Subtitles for file: {path}')


def uses_media_workflow(origin: Origin) -> bool:
    """Tell whether a search with this origin follows the workflow of its media.

    A manual pick and an upload search nothing: they only run the final steps of the workflow of their media
    (:func:`media_final_steps_workflow`). An upgrade follows it, with one provider search (see
    ``custom.upgrade_attempt``).

    :param origin: what started the search.
    :return: ``True`` if the custom workflow of the media, if any, is run.
    """
    return origin not in ("manual_pick", "upload")


def media_final_steps_workflow(media_type: MediaType, media_id: int | None) -> Workflow | None:
    """Return the custom workflow whose final steps run on a subtitle the user picked or uploaded.

    Its unavailable steps are left out and ``required`` is ignored: a file the user chose is never removed. A
    workflow that cannot be read counts as the default one.

    :param media_type: series, movie or sports.
    :param media_id: episode, movie or sports event id.
    :return: the custom workflow, with its final steps only; ``None`` for the default workflow.
    """
    if media_id is None:
        return None
    try:
        workflow = resolve_workflow(media_type, media_id, "manual_pick", fallback_allowed=False)
    except Exception:
        logging.exception(f'BAZARR unable to read the subtitle workflow of {media_type} {media_id}, the default '
                          f'workflow is used')
        return None
    if workflow.is_default:
        return None
    # Imported here: the custom runner imports this module.
    from subtitles.workflows import custom as custom_runner
    return custom_runner.final_steps_only(workflow)


def upgrade_searches(media_type: MediaType, media_id: int | None, code2: str) -> bool:
    """Tell whether an upgrade of a subtitle of this media searches anything.

    The default workflow always searches the providers. A custom workflow searches only if it has a providers
    attempt for the language (see ``custom.upgrade_attempt``).

    :param media_type: series, movie or sports.
    :param media_id: episode, movie or sports event id.
    :param code2: code2 of the language, without hi or forced.
    :return: ``True`` if the upgrade searches.
    """
    try:
        if not list_workflows():
            return True
    except Exception:
        logging.debug('BAZARR unable to read the subtitle workflows, the default workflow is assumed')
        return True
    workflow = workflow_for("upgrade", media_type, media_id, fallback_allowed=False)
    if workflow.is_default:
        return True
    # Imported here: the custom runner imports this module.
    from subtitles.workflows import custom as custom_runner
    return custom_runner.upgrade_attempt(workflow, code2) is not None


def workflow_for(origin: Origin, media_type: MediaType, media_id: int | None, fallback_allowed: bool) -> Workflow:
    """Return the workflow a search runs.

    A workflow that cannot be read falls back to the default one, so a database error never stops a search.

    :param origin: what started the search.
    :param media_type: series, movie or sports.
    :param media_id: episode, movie or sports event id, as ``generate_subtitles`` receives it.
    :param fallback_allowed: whether Whisper may be a last resort; only shapes the default workflow.
    :return: the custom workflow of the media, or the default workflow.
    """
    if uses_media_workflow(origin) and media_id is not None:
        try:
            return resolve_workflow(media_type, media_id, origin, fallback_allowed)
        except Exception:
            logging.exception(f'BAZARR unable to read the subtitle workflow of {media_type} {media_id}, the default '
                              f'workflow is used')
    return build_default_workflow(origin, media_type, fallback_allowed)


def uses_custom_workflow(media_type: MediaType, media_id: int | None, origin: Origin = "scheduled") -> bool:
    """Tell whether a search of this media runs a custom workflow.

    Its callers then ask which languages were searched (``attempted_languages``): a language for which no attempt
    ran (conditions not met, or every attempt skipped) is not a failed search.

    :param media_type: series, movie or sports.
    :param media_id: episode, movie or sports event id.
    :param origin: what starts the search.
    :return: ``True`` for a custom workflow.
    """
    return not workflow_for(origin, media_type, media_id, fallback_allowed=False).is_default


def _missing_since(media_type: MediaType, media_id: int | None) -> dict[tuple[str, str, str], float | None]:
    """Read since when each missing language of a media is missing.

    :param media_type: series, movie or sports.
    :param media_id: episode, movie or sports event id.
    :return: ``missingSince`` by ``(code2, hi, forced)`` item; empty if unknown.
    """
    if media_id is None:
        return {}
    try:
        rows = database.execute(
            select(TableMissingSubtitles.language, TableMissingSubtitles.missingSince)
            .where(TableMissingSubtitles.media_type == media_type,
                   TableMissingSubtitles.media_id == int(media_id))).all()
    except Exception:
        logging.exception(f'BAZARR unable to read since when the subtitles of {media_type} {media_id} are missing')
        return {}
    return {tuple(missing_subtitle_to_language_tuple(row.language)): row.missingSince for row in rows}


def run_cleanups(ctx: RunContext) -> None:
    """Run the cleanups of a run once, last added first. An error is logged and the other cleanups still run.

    :param ctx: run state.
    :return: None
    """
    while ctx.cleanups:
        cleanup = ctx.cleanups.pop()
        try:
            cleanup()
        except Exception:
            logging.exception('BAZARR unable to remove a temporary subtitle file')


def _hi_mode(profile: dict, language: Language) -> HiMode:
    """Resolve the hearing impaired preference of a wanted language from its profile item.

    :param profile: languages profile.
    :param language: wanted language.
    :return: ``force HI``, ``force non-HI`` or ``don't prefer``.
    """
    code2 = profile_code2(language)
    for item in profile['items']:
        if item['language'] == code2 \
                and item['forced'] == ("True" if language.forced else "False") \
                and (item['hi'] == "True") == bool(language.hi):
            if item['hi'] == "True":
                return "force HI"
            elif item['hi'] == HI_EXCLUDED:
                return "force non-HI"
            break
    return "don't prefer"


@dataclass
class _LanguageProgress:
    """What the attempts of one wanted language did, to tell whether the language counts as searched.

    :ivar ran: at least one attempt ran.
    :ivar skipped_without_providers: an applicable attempt was skipped because no provider is enabled and
        unthrottled.
    """

    ran: bool = False
    skipped_without_providers: bool = False

    @property
    def counts_as_attempted(self) -> bool:
        """Tell whether the language counts as searched, for the adaptive searching of the caller.

        A language for which no attempt ran was not searched. Neither was one whose provider attempts were
        skipped for lack of an available provider: recording a failure would delay its next provider search.

        :return: ``True`` if the language was searched.
        """
        return self.ran and not self.skipped_without_providers


def needs_providers(attempt: Attempt) -> bool:
    """Tell whether an attempt of the default workflow needs an enabled and unthrottled provider.

    The providers source searches the provider pool. The embedded source without a translation searches the
    embedded subtitles provider, which is in the pool only while it is enabled and unthrottled. The embedded
    source of a translating attempt reads the indexed tracks and needs no provider.

    :param attempt: attempt to check.
    :return: ``True`` if the attempt cannot run without a provider.
    """
    if attempt.source == "providers":
        return True
    return attempt.source == "embedded" and attempt.translate_transform is None


def runs_without_providers(workflow: Workflow) -> bool:
    """Tell whether an attempt of a workflow can run while no provider is enabled and unthrottled.

    Only the conditions of the settings are checked, not those of a language or a media file: an embedded track
    can only be found when the embedded subtitles are indexed (``general.use_embedded_subs``).

    :param workflow: workflow to check.
    :return: ``True`` if at least one attempt may run without a provider.
    """
    for attempt in workflow.attempts:
        if needs_providers(attempt):
            continue
        if attempt.source == "embedded" and settings.general.use_embedded_subs:
            return True
    return False


def _translating_providers_attempts(workflow: Workflow) -> list[Attempt]:
    """Return the providers attempts of a workflow which translate.

    :param workflow: workflow to check.
    :return: the attempts: they need no provider for a media that has the source subtitle.
    """
    return [attempt for attempt in workflow.attempts
            if attempt.source == "providers" and attempt.translate_transform is not None]


def _has_file_to_translate(workflow: Workflow, media_type: MediaType, media_id: int | None) -> bool:
    """Tell whether the default workflow has a subtitle file of this media to translate.

    :param workflow: default workflow of the run.
    :param media_type: series, movie or sports.
    :param media_id: id of the media, if known.
    :return: ``True`` if the run can do something without a provider.
    """
    return any(has_source_file(media_type, media_id, translation_source_language(attempt.translate_transform))
               for attempt in _translating_providers_attempts(workflow))


def can_run_without_providers(origin: Origin, media_type: MediaType) -> bool:
    """Tell whether a search can do anything while no provider is enabled and unthrottled.

    Callers looping over many media use it to stop when nothing can run, as they did before any search could run
    without a provider. Besides the default workflow, a custom workflow with an ``embedded`` or ``existing``
    attempt, or one translating, needs no provider, for the origins that follow the workflow of the media. An
    upgrade of a custom
    workflow only searches the providers.

    :param origin: what starts the searches.
    :param media_type: series, movie or sports.
    :return: ``True`` if at least one attempt may run without a provider.
    """
    default = build_default_workflow(origin, media_type, fallback_allowed=False)
    if runs_without_providers(default) or _translating_providers_attempts(default):
        return True
    if origin == "upgrade" or not uses_media_workflow(origin):
        return False
    try:
        workflows = list_workflows()
    except Exception:
        logging.exception('BAZARR unable to read the subtitle workflows')
        return False
    return any(attempt.source in ("embedded", "existing") or attempt.translate_transform is not None
               for workflow in workflows for attempt in workflow.attempts)


def _translates_an_existing_file(ctx: RunContext, attempt: Attempt) -> bool:
    """Tell whether a providers attempt of the default workflow translates a subtitle the media already has.

    :param ctx: run state, with its current language.
    :param attempt: applicable attempt.
    :return: ``True`` if it needs no provider for this language.
    """
    return (attempt.source == "providers" and attempt.translate_transform is not None
            and ExistingSource().search(ctx, attempt) is not None)


def _applicable_attempts(ctx: RunContext) -> list[Attempt]:
    """Return the attempts whose language, trigger and missing days conditions are met for the current language.

    :param ctx: run state, with its current language.
    :return: the applicable attempts, in order.
    """
    now = time.time()
    return [attempt for attempt in ctx.workflow.attempts
            if attempt_applies(attempt, ctx.language.code2, ctx.origin, None, now)]


def _attempt_runs(ctx: RunContext, attempt: Attempt) -> bool:
    """Tell whether an applicable attempt runs, from the run conditions the definition cannot express.

    A translating attempt is skipped when the source language is the wanted one, or when the attempt it depends
    on found a source.

    :param ctx: run state, with its current language.
    :param attempt: applicable attempt.
    :return: ``True`` if the attempt runs.
    """
    if attempt.source not in ("providers", "embedded"):
        logging.debug(f"BAZARR workflow attempt {attempt.id} skipped: the {attempt.source} source is not available")
        return False
    transform = attempt.translate_transform
    if transform is not None and translation_source_language(transform) == ctx.language.code2:
        return False
    if attempt.only_if_no_source_from is not None and attempt.only_if_no_source_from in ctx.found_sources:
        return False
    return True


def _run_language(ctx: RunContext,
                  progress: _LanguageProgress | None = None) -> Generator["ProcessSubtitlesResult", None, bool]:
    """Run the attempts for the current language until one succeeds or a source found a subtitle.

    Without an available provider, the attempts that need one are skipped and the others still run.

    :param ctx: run state, with its current language.
    :param progress: filled with what the attempts did, even if the run is aborted.
    :return: generator of the processed subtitles, returning whether a subtitle was saved or translated.
    :raises _RunAborted: if searching a source raised an error.
    """
    progress = progress if progress is not None else _LanguageProgress()
    saved = False
    for attempt in _applicable_attempts(ctx):
        if not ctx.providers_available and needs_providers(attempt) and not _translates_an_existing_file(ctx, attempt):
            logging.debug(f"BAZARR workflow attempt {attempt.id} skipped: no enabled or unthrottled provider")
            progress.skipped_without_providers = True
            continue
        if not _attempt_runs(ctx, attempt):
            continue

        progress.ran = True
        result = _obtain(ctx, attempt)
        saved = saved or result.saved

        succeeded = False
        for artifact in result.artifacts:
            artifact, status = yield from _apply_attempt_transforms(ctx, attempt, artifact)
            if status == "failed":
                continue
            if status == "translated":
                # A translation succeeds even if the media is gone from the database and nothing is yielded.
                succeeded = True
                translated = _process_translation(ctx, attempt, artifact)
                if translated:
                    yield translated
                continue
            processed = _process(ctx, artifact)
            if not processed:
                logging.debug(f"BAZARR unable to process this subtitles: {artifact.subtitle}")
                continue
            succeeded = True
            yield processed

        if succeeded:
            break
        if attempt.translate_transform is None and attempt.id in ctx.found_sources:
            # Something was found, even if it could not be saved: the next attempts are not tried.
            break
    return saved


def _obtain(ctx: RunContext, attempt: Attempt) -> SaveResult:
    """Search the source of an attempt, then save what it found.

    Only the search is guarded, as before the workflows: a save, blacklist or upgrade removal error propagates.
    A cancellation of the job is never treated as a search error.

    :param ctx: run state.
    :param attempt: attempt being run.
    :return: the saved or translated files, and whether a save succeeded.
    :raises _RunAborted: if the search raised an error, which is logged.
    :raises JobCanceled: if the job is canceled while searching or translating.
    """
    try:
        if attempt.source == "embedded" and attempt.translate_transform is not None:
            # The extracted track is removed after use, or kept and recorded by the step itself: only the
            # translation is returned. The extractor and the translator rename the job and change its progress.
            with _preserved_job_state(ctx.job_id):
                artifacts = EmbeddedSource().fetch(ctx, attempt)
            return SaveResult(artifacts, bool(artifacts))
        if attempt.translate_transform is not None:
            # A subtitle the media already has is translated: a download would replace it.
            existing = ExistingSource().search(ctx, attempt)
            if existing is not None:
                return SaveResult([replace(existing, source=attempt.source)], False)
        source = EmbeddedSource() if attempt.source == "embedded" else ProvidersSource()
        downloaded = source.search(ctx, attempt)
    except JobCanceled:
        raise
    except Exception as e:
        logging.exception(f'BAZARR Error downloading Subtitles for this file {ctx.path}: {str(e)}')
        raise _RunAborted() from e
    return save_downloaded(ctx, attempt, downloaded)


def _apply_attempt_transforms(ctx: RunContext, attempt: Attempt,
                              artifact: Artifact) -> Generator["ProcessSubtitlesResult", None,
                                                               tuple[Artifact, _ArtifactStatus]]:
    """Apply the transforms of an attempt to one of its files.

    An attempt without transforms of the default workflow still translates a file in the translation source
    language, as Bazarr always did when the translation fallback is enabled.

    A downloaded file that a translate step keeps as its source is yielded before it is translated, to be recorded
    and published like any download, without final steps: a translation that then fails or is canceled leaves it
    recorded.

    :param ctx: run state.
    :param attempt: attempt that obtained the file.
    :param artifact: file obtained.
    :return: generator of the recorded translation sources, returning the artifact to continue with, and
        ``download`` to process it, ``translated`` if it was translated (then processed as a translation) or
        ``failed`` if its translation failed (the source file is kept).
    :raises JobCanceled: if the job is canceled during a translation.
    """
    if artifact.history_action == TRANSLATED_ACTION:
        return artifact, "translated"

    transforms = attempt.transforms
    if not transforms and ctx.workflow.is_default and settings.translator.translate_fallback_enabled:
        transforms = (_IMPLICIT_TRANSLATE,)

    translated = False
    for transform in transforms:
        if transform.type == "translate":
            step = TranslateStep()
            if not step.applies(ctx, artifact, transform):
                continue
            if transform.keep_source and artifact.subtitle is not None:
                source = _process_translation_source(ctx, artifact)
                if source:
                    yield source
            # The translator changes the progress of the job, which is restored afterwards.
            with _preserved_job_state(ctx.job_id):
                outcome = step.apply(ctx, artifact, transform)
            if outcome.status == "failed":
                return artifact, "failed"
            if outcome.status == "ok":
                translated = True
        else:
            outcome = _apply_step(ctx, artifact, transform)
            if outcome.status == "failed" and transform.required:
                return artifact, "failed"
        artifact = outcome.artifact
    return artifact, "translated" if translated else "download"


def _process_translation_source(ctx: RunContext, artifact: Artifact) -> "ProcessSubtitlesResult | None":
    """Build the result of a downloaded subtitle kept as the source of a translation.

    It is recorded with history action 1 (provider and score) and published like any download, but gets no final
    step: the translation does.

    :param ctx: run state.
    :param artifact: saved provider subtitle in the translation source language.
    :return: the result to yield, or ``None`` if the media is not in the database.
    """
    result = process_artifact(ctx, artifact, final_steps=False)
    if result is not None:
        result.history_action = DOWNLOADED_ACTION
    return result


def _process(ctx: RunContext, artifact: Artifact) -> "ProcessSubtitlesResult | None":
    """Process a downloaded subtitle through ``process_subtitle``, which runs the final steps.

    :param ctx: run state.
    :param artifact: saved provider subtitle.
    :return: the result to yield, or ``None`` if the media is not in the database.
    """
    # Imported here: subtitles.processing imports this module.
    from subtitles.processing import process_subtitle
    return process_subtitle(subtitle=artifact.subtitle, media_type=ctx.media_type,
                            audio_language=ctx.audio_language, is_upgrade=ctx.is_upgrade, is_manual=False,
                            path=ctx.path, max_score=ctx.max_score, job_id=ctx.job_id)


@dataclass
class Processed:
    """What processing a subtitle of a workflow gave.

    :ivar result: the result to yield; ``None`` if the media is not in the database or a required step failed.
    :ivar failed: a required final step failed: nothing was announced or published, the files are to be rolled
        back by the caller.
    :ivar artifact: the subtitle after the steps that ran before the recording, if any ran.
    """

    result: "ProcessSubtitlesResult | None"
    failed: bool = False
    artifact: Artifact | None = None


def final_steps_context(origin: Origin, media_type: MediaType, path: str, audio_language: str | None,
                        job_id: int | None = None, workflow: Workflow | None = None) -> RunContext:
    """Build the run state of a subtitle that only goes through the final steps of a workflow.

    :param origin: what produced the subtitle: a download origin, ``manual_pick`` or ``upload``.
    :param media_type: series, movie or sports.
    :param path: local path of the video file.
    :param audio_language: audio language of the media.
    :param job_id: id of the running job.
    :param workflow: workflow whose final steps run; ``None`` is the default workflow of the origin.
    :return: the run state, with the save time mods of the settings and no media id yet.
    """
    return RunContext(workflow=workflow or build_default_workflow(origin, media_type, fallback_allowed=False),
                      origin=origin,
                      media_type=media_type,
                      path=path,
                      job_id=job_id,
                      audio_language=audio_language,
                      save_mods=tuple(get_array_from(settings.general.subzero_mods)))


def subtitle_artifact(subtitle: Subtitle, max_score: int, source: str = "providers") -> Artifact:
    """Describe a saved provider subtitle.

    :param subtitle: saved subtitle, with its ``storage_path`` and ``score``.
    :param max_score: highest possible score for the media type.
    :param source: source type that obtained it.
    :return: the artifact of the saved file.
    """
    return Artifact(path=subtitle.storage_path,
                    language=subtitle.language,
                    source=source,
                    provider=getattr(subtitle, 'provider_name', None),
                    score=getattr(subtitle, 'score', None),
                    max_score=max_score,
                    subtitle=subtitle)


def _tag_workflow(ctx: RunContext, result: "ProcessSubtitlesResult | None", attempt: Attempt | None) -> None:
    """Store a custom workflow and its attempt on a result, for its history row.

    :param ctx: run state.
    :param result: result to tag, if any.
    :param attempt: attempt that obtained the subtitle; ``None`` for a manual pick, which only runs final steps.
    :return: None
    """
    if result is not None and not ctx.workflow.is_default:
        result.workflow_id = ctx.workflow.id
        if attempt is not None:
            result.workflow_attempt = attempt.snapshot()


def process_artifact(ctx: RunContext, artifact: Artifact,
                     final_steps: bool = True) -> "ProcessSubtitlesResult | None":
    """Run the final steps that precede the recording of a saved provider subtitle, announce it and build its result.

    The media ids are read from the database by the video path. Indexing, history and notifications are left to the
    caller. The rest of the workflow is attached to the result as ``pending_publication``: the synchronization job
    when one is queued, the steps after it, then the publication (Sonarr or Radarr, media servers, external
    webhook). It runs when the caller records the result.

    :param ctx: run state; its media ids are filled here.
    :param artifact: saved subtitle; ``artifact.subtitle`` is required.
    :param final_steps: run the final steps; without them, only the publication follows the recording (a subtitle
        kept as the source of a translation).
    :return: the result, or ``None`` if the media is not in the database.
    """
    return process_download(ctx, artifact, final_steps).result


def process_download(ctx: RunContext, artifact: Artifact, final_steps: bool = True, attempt: Attempt | None = None,
                     steps: tuple[Transform, ...] | None = None, stop_on_failure: bool = False) -> Processed:
    """Body of :func:`process_artifact`, with what a custom workflow needs.

    The recorded path and hearing impaired flag are those of the subtitle after the steps that ran before the
    recording, so a file renamed by the mods (removal of the HI tags) is recorded under its new name.

    :param ctx: run state; its media ids are filled here.
    :param artifact: saved subtitle; ``artifact.subtitle`` is required.
    :param final_steps: run the final steps; without them, only the publication follows the recording.
    :param attempt: attempt of a custom workflow that obtained the subtitle, stored in the history row.
    :param steps: steps to run instead of the final steps of the workflow.
    :param stop_on_failure: when a required step fails, return ``failed`` without announcing anything.
    :return: what processing gave.
    """
    # Imported here: subtitles.processing imports this module.
    from subtitles.processing import ProcessSubtitlesResult

    subtitle = artifact.subtitle
    downloaded_provider = subtitle.provider_name
    downloaded_language_code3 = _get_download_code3(subtitle)
    downloaded_language = language_from_alpha3(downloaded_language_code3)
    downloaded_language_code2 = alpha2_from_alpha3(downloaded_language_code3)
    downloaded_path = subtitle.storage_path
    language_forced = subtitle.language.forced if subtitle.language else False
    language_hi = subtitle.language.hi if subtitle.language else False
    if language_hi:
        modifier_string = " HI"
    elif language_forced:
        modifier_string = " forced"
    else:
        modifier_string = ""
    logging.debug(f'BAZARR Subtitles file saved to disk: {downloaded_path}')
    if not final_steps:
        # A translation source is a new download, even when an upgrade found it.
        action = "downloaded"
    elif ctx.is_upgrade:
        action = "upgraded"
    elif ctx.origin == "manual_pick":
        action = "manually downloaded"
    else:
        action = "downloaded"

    score = percent_score(subtitle.score, artifact.max_score)
    message = (f"{downloaded_language}{modifier_string} subtitles {action} from {downloaded_provider} with a score of "
               f"{score}%.")

    step_list = ctx.workflow.final_steps if steps is None else steps
    if not final_steps or not any(step.type == "sync" for step in step_list):
        # Logged by the synchronization step otherwise.
        logging.debug("Sync checker: %s", sync_checker)

    metadata = _media_metadata(ctx)
    if not metadata:
        return Processed(None)

    def _publish(final: Artifact) -> None:
        """Publish the subtitle once its final steps are done.

        :param final: the subtitle after the final steps.
        :return: None
        """
        finalize.publish(ctx.media_type, ctx.path, metadata, subtitle_path=final.path, language=downloaded_language)

    current = artifact
    if final_steps:
        pending, current = _run_final_steps(ctx, artifact, _publish, steps=steps)
        if pending is None and stop_on_failure:
            return Processed(None, failed=True, artifact=current)
    else:
        pending = finalize.PendingPublication(lambda: _publish(artifact))

    recorded_path = downloaded_path
    if current.path != downloaded_path:
        recorded_path = current.path
        language_hi = bool(current.language.hi)

    try:
        reversed_path, reversed_subtitles_path = _announce(ctx, recorded_path)

        event_tracker.track_subtitles(provider=downloaded_provider, action=action, language=downloaded_language)

        result = ProcessSubtitlesResult(message=message,
                                        reversed_path=reversed_path,
                                        downloaded_language_code2=downloaded_language_code2,
                                        downloaded_provider=downloaded_provider,
                                        score=subtitle.score,
                                        forced=language_forced,
                                        subtitle_id=subtitle.id,
                                        reversed_subtitles_path=reversed_subtitles_path,
                                        hearing_impaired=language_hi,
                                        matched=list(subtitle.matches or []),
                                        not_matched=_not_matched(subtitle, ctx.media_type))
    except BaseException:
        # No result reaches the caller, so nothing will record it: publish what was saved anyway.
        if pending is not None:
            pending.run()
        raise
    result.pending_publication = pending
    _tag_workflow(ctx, result, attempt)
    return Processed(result, artifact=current)


def _announce(ctx: RunContext, subtitle_path: str) -> tuple[str, str]:
    """Send the UI events of a new result and return its paths as the history stores them.

    :param ctx: run state, with the media ids filled.
    :param subtitle_path: local path of the subtitle.
    :return: the video path and the subtitle path, reverse mapped.
    """
    if ctx.media_type == 'series':
        reversed_path = path_mappings.path_replace_reverse(ctx.path)
        reversed_subtitles_path = path_mappings.path_replace_reverse(subtitle_path)
        finalize.announce('series', ctx.sonarr_episode_id, ctx.sonarr_series_id)
    elif ctx.media_type == 'sports':
        reversed_path = path_mappings.path_replace_reverse_sports(ctx.path)
        reversed_subtitles_path = path_mappings.path_replace_reverse_sports(subtitle_path)
        finalize.announce('sports', ctx.sports_event_id, ctx.sportarr_league_id)
    else:
        reversed_path = path_mappings.path_replace_reverse_movie(ctx.path)
        reversed_subtitles_path = path_mappings.path_replace_reverse_movie(subtitle_path)
        finalize.announce('movie', ctx.radarr_id)
    return reversed_path, reversed_subtitles_path


def _process_translation(ctx: RunContext, attempt: Attempt, artifact: Artifact) -> "ProcessSubtitlesResult | None":
    """Run the final steps that precede the recording of a translation, announce it and build its result.

    The result is recorded with history action 6, the workflow and the attempt, whatever the action of the caller.
    Its score is ``translator.default_score``. The rest of the final steps and the publication follow the
    recording, as for a download.

    :param ctx: run state; its media ids are filled here.
    :param attempt: attempt that produced the translation.
    :param artifact: translated subtitle.
    :return: the result, or ``None`` if the media is not in the database.
    """
    return process_produced(ctx, attempt, artifact).result


def process_produced(ctx: RunContext, attempt: Attempt, artifact: Artifact,
                     steps: tuple[Transform, ...] | None = None, stop_on_failure: bool = False) -> Processed:
    """Run the final steps that precede the recording of a translated or extracted subtitle, and build its result.

    A translation is recorded with history action 6 and a score of ``translator.default_score``; a track extracted
    as the result of a custom workflow with history action 7 and a score of 100%. Both carry the workflow and the
    attempt. The recorded path and flags are those after the steps that ran before the recording.

    :param ctx: run state; its media ids are filled here.
    :param attempt: attempt that produced the subtitle.
    :param artifact: translated or extracted subtitle, with its ``history_action`` and ``description``.
    :param steps: steps to run instead of the final steps of the workflow.
    :param stop_on_failure: when a required step fails, return ``failed`` without announcing anything.
    :return: what processing gave.
    """
    # Imported here: subtitles.processing imports this module.
    from subtitles.processing import ProcessSubtitlesResult

    metadata = _media_metadata(ctx)
    if not metadata:
        return Processed(None)

    extracted = artifact.history_action == EXTRACTED_ACTION
    language = artifact.language if extracted else ctx.language.language
    language_name = language_from_alpha3(_get_download_code3(artifact))

    def _publish(final: Artifact) -> None:
        """Publish the subtitle once its final steps are done.

        :param final: the subtitle after the final steps.
        :return: None
        """
        finalize.publish(ctx.media_type, ctx.path, metadata, subtitle_path=final.path, language=language_name)

    pending, current = _run_final_steps(ctx, artifact, _publish, steps=steps)
    if pending is None and stop_on_failure:
        return Processed(None, failed=True, artifact=current)
    hearing_impaired = bool(language.hi)
    if current.path != artifact.path:
        hearing_impaired = bool(current.language.hi)

    try:
        reversed_path, reversed_subtitles_path = _announce(ctx, current.path)
        if extracted:
            message = artifact.description or f"{language_name} subtitles extracted from an embedded track."
        else:
            message = artifact.description or f"Subtitles translated to {language_name}."
        result = ProcessSubtitlesResult(message=message,
                                        reversed_path=reversed_path,
                                        downloaded_language_code2=profile_code2(language) if extracted
                                        else ctx.language.code2,
                                        downloaded_provider=None,
                                        score=artifact.score,
                                        forced=language.forced,
                                        subtitle_id=None,
                                        reversed_subtitles_path=reversed_subtitles_path,
                                        hearing_impaired=hearing_impaired)
    except BaseException:
        # No result reaches the caller, so nothing will record it: publish what was saved anyway.
        if pending is not None:
            pending.run()
        raise
    result.history_action = EXTRACTED_ACTION if extracted else TRANSLATED_ACTION
    result.workflow_id = ctx.workflow.id
    result.workflow_attempt = attempt.snapshot()
    result.pending_publication = pending
    return Processed(result, artifact=current)


def _media_metadata(ctx: RunContext) -> Any:
    """Read the media row of the video path and fill the media ids of the run state.

    :param ctx: run state.
    :return: the database row, with what :func:`finalize.publish` reads; ``None`` if the media is unknown.
    """
    if ctx.media_type == 'series':
        metadata = database.execute(
            select(TableShows.imdbId, TableShows.tvdbId, TableEpisodes.sonarrSeriesId,
                   TableEpisodes.sonarrEpisodeId, TableEpisodes.season, TableEpisodes.episode)
            .join(TableShows)
            .where(TableEpisodes.path == path_mappings.path_replace_reverse(ctx.path))) \
            .first()
        if metadata:
            ctx.sonarr_series_id = metadata.sonarrSeriesId
            ctx.sonarr_episode_id = metadata.sonarrEpisodeId
    elif ctx.media_type == 'sports':
        metadata = database.execute(
            select(TableSportsEvents.id, TableSportsEvents.sportarrLeagueId, TableSportsEvents.season,
                   TableSportsEvents.episode)
            .where(TableSportsEvents.path == path_mappings.path_replace_reverse_sports(ctx.path))) \
            .first()
        if metadata:
            ctx.sportarr_league_id = metadata.sportarrLeagueId
            ctx.sports_event_id = metadata.id
    else:
        metadata = database.execute(
            select(TableMovies.radarrId, TableMovies.imdbId, TableMovies.tmdbId)
            .where(TableMovies.path == path_mappings.path_replace_reverse_movie(ctx.path))) \
            .first()
        if metadata:
            ctx.radarr_id = metadata.radarrId
    return metadata


def _not_matched(subtitle: Subtitle, media_type: MediaType) -> list[str]:
    """List the score criteria a subtitle did not match, for the history.

    :param subtitle: processed subtitle.
    :param media_type: series, movie or sports.
    :return: the unmatched criteria; empty for a hash match.
    """
    _, _, scores = _get_scores(media_type)

    if subtitle.matches and isinstance(subtitle.matches, set) and 'hash' not in subtitle.matches:
        return list(set(scores) - set(subtitle.matches))
    else:
        return []


def run_final_steps(ctx: RunContext, artifact: Artifact, publish: Publisher,
                    overrides: Mapping[str, StepRunner] | None = None,
                    hand_off: HandOff | None = None) -> finalize.PendingPublication | None:
    """Run the final steps of the workflow that precede the recording, and return what follows it.

    A result is recorded, then published. Steps up to the last ``required`` one run inline, a synchronization
    included. In the remaining steps, the first synchronization that will be queued as its own job splits them:
    the steps before it run now; the hand-off, the steps after it and ``publish`` are returned, to run once the
    caller recorded the result. Without such a synchronization, every remaining step runs now and only ``publish``
    is returned. So the synchronization job is only queued after the recording, and cannot start before it.

    If a step after the synchronization raises, ``publish`` still runs. If a step raises while no synchronization
    is to be queued, ``publish`` runs before the exception propagates, as nothing will record the result.

    The default workflow has no score condition of its own: its steps apply the thresholds of the settings, and
    the queued synchronization applies its threshold inside the job.

    :param ctx: run state, with the media ids filled.
    :param artifact: subtitle to process.
    :param publish: called once with the subtitle after the steps (Sonarr or Radarr, media servers, webhook).
    :param overrides: step runners replacing the default one of a step type (for example the upload command). A
        ``sync`` override runs the synchronization inline instead of handing it off.
    :param hand_off: replaces :func:`sync_step.hand_off` to queue the synchronization job (upload gives its own
        language code); it must run its callback exactly once, in the job or right away.
    :return: the pending publication to run after the recording, or ``None`` if a required step failed: nothing
        is published then.
    """
    return _run_final_steps(ctx, artifact, publish, overrides, hand_off)[0]


def _run_final_steps(ctx: RunContext, artifact: Artifact, publish: Publisher,
                     overrides: Mapping[str, StepRunner] | None = None, hand_off: HandOff | None = None,
                     steps: tuple[Transform, ...] | None = None) -> tuple[finalize.PendingPublication | None,
                                                                          Artifact]:
    """Body of :func:`run_final_steps`, also returning the subtitle after the steps that ran before the recording.

    :param ctx: run state, with the media ids filled.
    :param artifact: subtitle to process.
    :param publish: called once with the subtitle after the steps.
    :param overrides: step runners replacing the default one of a step type.
    :param hand_off: replaces :func:`sync_step.hand_off` to queue the synchronization job.
    :param steps: steps to run instead of the final steps of the workflow (a custom attempt adds the transforms
        that follow its last translation or required transform).
    :return: the pending publication (``None`` if a required step failed), and the subtitle as the steps that ran
        before the recording left it; at a failure, as the failed step got it.
    """
    custom = not ctx.workflow.is_default
    steps = ctx.workflow.final_steps if steps is None else steps
    required = [index for index, step in enumerate(steps) if step.required]
    head_length = required[-1] + 1 if required else 0

    for step in steps[:head_length]:
        outcome = _apply_step(ctx, artifact, step, overrides)
        if outcome.status == "failed" and step.required:
            return None, artifact
        artifact = outcome.artifact

    tail = steps[head_length:]
    sync_index = next((index for index, step in enumerate(tail)
                       if step.type == "sync" and "sync" not in (overrides or {})
                       and _score_allowed(ctx, artifact, step)), None)
    if sync_index is not None and not sync_step.will_hand_off(artifact, enabled_by_workflow=custom):
        # The job would not be queued: the synchronization is skipped and the following steps run now.
        tail = tail[:sync_index] + tail[sync_index + 1:]
        sync_index = None

    if sync_index is None:
        current = artifact
        try:
            for step in tail:
                current = _apply_step(ctx, current, step, overrides).artifact
        except BaseException:
            publish(current)
            raise
        final = current
        return finalize.PendingPublication(lambda: publish(final)), final

    for step in tail[:sync_index]:
        artifact = _apply_step(ctx, artifact, step, overrides).artifact
    synced = artifact
    remaining = tail[sync_index + 1:]
    after_sync = finalize.PendingPublication(lambda: _run_then_publish(ctx, synced, remaining, publish, overrides))
    queue_sync = hand_off or sync_step.hand_off

    def _sync_then_publish() -> None:
        """Hand the synchronization off, its job then runs the following steps and publishes.

        :return: None
        """
        try:
            queue_sync(ctx, synced, after_sync.run)
        except Exception:
            logging.exception(f'BAZARR Unable to queue the synchronization of {synced.path}')
            after_sync.run()

    return finalize.PendingPublication(_sync_then_publish), synced


def _run_then_publish(ctx: RunContext, artifact: Artifact, steps: tuple[Transform, ...], publish: Publisher,
                      overrides: Mapping[str, StepRunner] | None) -> None:
    """Run steps inline, then publish even if a step raised.

    :param ctx: run state.
    :param artifact: subtitle to process.
    :param steps: steps to run, in order.
    :param publish: publication of the subtitle.
    :param overrides: step runners replacing the default ones.
    :return: None
    """
    current = artifact
    try:
        for step in steps:
            current = _apply_step(ctx, current, step, overrides).artifact
    finally:
        publish(current)


def _score_allowed(ctx: RunContext, artifact: Artifact, step: Transform) -> bool:
    """Tell whether the score condition of a step lets it run.

    :param ctx: run state.
    :param artifact: subtitle the step applies to.
    :param step: step to check.
    :return: always ``True`` for the default workflow, whose steps apply the thresholds of the settings.
    """
    if ctx.workflow.is_default:
        return True
    return is_score_allowed(step.max_score, percent_score(artifact.score, artifact.max_score), ctx.media_type)


def _apply_step(ctx: RunContext, artifact: Artifact, step: Transform,
                overrides: Mapping[str, StepRunner] | None = None) -> StepOutcome:
    """Run one step inline, unless its score condition skips it.

    :param ctx: run state.
    :param artifact: subtitle the step applies to.
    :param step: step to run; never a translation.
    :param overrides: step runners replacing the default ones.
    :return: the outcome of the step.
    """
    if not _score_allowed(ctx, artifact, step):
        return StepOutcome("skipped", artifact)
    runner = (overrides or {}).get(step.type) or _TRANSFORMS[step.type]
    if step.type == "sync":
        with _preserved_job_state(ctx.job_id):
            return runner(ctx, artifact, step)
    return runner(ctx, artifact, step)


@contextmanager
def _preserved_job_state(job_id: int | None) -> Iterator[None]:
    """Restore the name and progress of a job after a step that changes them (inline synchronization).

    :param job_id: id of the running job; nothing is done without one.
    :return: context manager.
    """
    job = jobs_queue.get_job(job_id) if job_id else None
    if job is None:
        yield
        return
    name, value, maximum, message = job.job_name, job.progress_value, job.progress_max, job.progress_message
    try:
        yield
    finally:
        jobs_queue.update_job_name(job_id=job_id, new_job_name=name)
        jobs_queue.update_job_progress(job_id=job_id, progress_value=value, progress_max=maximum,
                                       progress_message=message)
