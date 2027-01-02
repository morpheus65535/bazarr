# coding=utf-8
"""Run of a custom workflow for one wanted language: the attempts, their transforms and the final steps.

The engine (``subtitles.workflows.engine``) resolves the workflow and loops over the wanted languages; this module
runs the attempts of one language, in order, until one gives a result:

- an attempt runs only if its language, trigger and missing days conditions are met, and if its source and its
  translation are available (enabled and configured). A source whose pool has no unthrottled provider (providers,
  Whisper) is skipped too. A skipped attempt does not count as searched for the adaptive searching, and a language
  with a throttled attempt is not a failed search, as with the default workflow;
- an attempt whose source finds nothing is a miss, and the next attempt runs. An error of a source fails that
  attempt only;
- the transforms of the attempt, then the final steps of the workflow, run on what the source found. A failed
  translation, or a failed ``required`` step, fails the attempt: the files it wrote are rolled back (an overwritten
  file is restored) and, for a required step, the subtitle is excluded for the rest of the run;
- everything up to the last translation or required transform runs inline; the rest of the transforms joins the
  final steps, where a synchronization after the last required step is handed off to its own job once the result
  is recorded;
- a translation source is reused by the other wanted languages of the run, unless a required step rejected it. A
  translate step that keeps its source records it (a download, or an extracted track) before translating; one that
  does not moves a downloaded source out of the media folders, to a temporary folder removed when the run ends. A
  file that existed before the run is never removed, and the steps before a translation work on a copy of it;
- every result carries the workflow and the attempt, for its history row;
- an upgrade runs one provider search (:func:`upgrade_attempt`) with the transforms of that attempt, then the
  final steps. A manual pick or an upload only runs the final steps (:func:`final_steps_only`).
"""

import logging
import os
import shutil
import tempfile
import time
from collections.abc import Generator
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Literal

from subzero.language import Language

from app.config import get_array_from, settings
from app.jobs_queue import JobCanceled
from subtitles.embedded import _language_from_alpha2
from subtitles.pool import get_whisper_pool, get_workflow_pool
from subtitles.workflows import engine, publishing
from subtitles.workflows.availability import attempt_availability, step_availability
from subtitles.workflows.conditions import attempt_applies, matches_language
from subtitles.workflows.limits import translation_limiter
from subtitles.workflows.model import Artifact, Attempt, RunContext, StepOutcome, Transform, Workflow
from subtitles.workflows.rollback import AttemptFiles, normalized
from subtitles.workflows.steps.embedded import DirectEmbeddedSource, ExtractedSource
from subtitles.workflows.steps.existing import ExistingSource, blocks_download
from subtitles.workflows.steps.providers import save_downloaded, search_pool
from subtitles.workflows.steps.translate import (TRANSLATED_ACTION, TranslateStep, intermediate_key, source_for,
                                                 translation_source_language)
from subtitles.workflows.steps.whisper import WhisperSource

if TYPE_CHECKING:
    from subtitles.processing import ProcessSubtitlesResult

#: What an attempt did: ``skipped`` did not run, ``miss`` found nothing, ``failed`` found something it could not
#: use, ``ok`` gave a result.
AttemptStatus = Literal["skipped", "miss", "failed", "ok"]

#: Runs the attempts and steps of a workflow and yields its results; returns what the attempt did.
_AttemptRun = Generator["ProcessSubtitlesResult", None, AttemptStatus]


@dataclass
class _Obtained:
    """What the source of an attempt gave.

    :ivar artifacts: the files to continue with.
    :ivar reused: the files were not obtained by this attempt (a translation source of the run, or an existing
        subtitle): they are never recorded, kept or removed by it.
    :ivar extracted: the temporarily extracted track, for an ``embedded`` source of a translating attempt.
    :ivar rejection: what is excluded for the run when a required step fails, by artifact path.
    """

    artifacts: list[Artifact] = field(default_factory=list)
    reused: bool = False
    extracted: ExtractedSource | None = None
    rejection: dict[str, tuple[str | None, str]] = field(default_factory=dict)


def effective_workflow(workflow: Workflow) -> Workflow:
    """Leave out the transforms and final steps that cannot run with the current settings.

    An unavailable step is skipped, and a skipped step never fails a ``required`` check. A translation is kept: it
    makes its attempt unavailable instead (see :func:`attempt_availability`).

    :param workflow: custom workflow.
    :return: the workflow without its unavailable steps.
    """
    def available(step: Transform) -> bool:
        """Tell whether a step can run, logging why not.

        :param step: transform or final step.
        :return: ``True`` if it is kept.
        """
        if step.type == "translate":
            return True
        availability = step_availability(step, workflow)
        if not availability.available:
            logging.debug(f"BAZARR workflow step {step.id} skipped: {availability.reason}")
        return availability.available

    attempts = tuple(replace(attempt, transforms=tuple(step for step in attempt.transforms if available(step)))
                     for attempt in workflow.attempts)
    return replace(workflow, attempts=attempts,
                   final_steps=tuple(step for step in workflow.final_steps if available(step)))


def final_steps_only(workflow: Workflow) -> Workflow:
    """Keep only what a manual pick or an upload runs: the available final steps, none of them required.

    A file the user chose is never removed, so ``required`` is ignored.

    :param workflow: custom workflow.
    :return: the workflow without attempts, with its available final steps and ``required`` off.
    """
    effective = effective_workflow(workflow)
    return replace(effective, attempts=(),
                   final_steps=tuple(replace(step, required=False) for step in effective.final_steps))


def upgrade_attempt(workflow: Workflow, code2: str) -> Attempt | None:
    """Return the attempt an upgrade runs: one provider search in the wanted language.

    It is the first ``providers`` attempt for the language that does not translate. Its trigger and missing days
    conditions are ignored. Its transforms run, so an upgraded file is processed like a first download.

    :param workflow: custom workflow.
    :param code2: code2 of the wanted language, without hi or forced.
    :return: the attempt, or ``None`` if the upgrade has nothing to search.
    """
    for attempt in workflow.attempts:
        if attempt.source == "providers" and attempt.translate_transform is None \
                and matches_language(attempt.languages, code2):
            return attempt
    return None


def save_time_mods(steps: tuple[Transform, ...]) -> tuple[str, ...]:
    """Return the mods applied while saving a subtitle that then goes through these steps.

    When the first step is an unconditional ``mods`` step, its mods are applied at save time, so a subtitle they
    cannot parse is blacklisted as before the workflows. Otherwise nothing is applied at save time: the steps apply
    the mods themselves.

    :param steps: steps that run on the saved subtitle, in order.
    :return: the mods to apply while saving.
    """
    if not steps or steps[0].type != "mods":
        return ()
    first = steps[0]
    if first.max_score.episode is not None or first.max_score.movie is not None:
        return ()
    return tuple(first.mods) if first.mods is not None else tuple(get_array_from(settings.general.subzero_mods))


def run_language(ctx: RunContext, progress: "engine._LanguageProgress") -> Generator["ProcessSubtitlesResult", None,
                                                                                     bool]:
    """Run the attempts of a custom workflow for the current language, until one gives a result.

    An upgrade runs only :func:`upgrade_attempt`, whatever its trigger and missing days conditions.

    :param ctx: run state, with its current language.
    :param progress: filled with what the attempts did: ``ran`` once an attempt was not skipped.
    :return: generator of the results, returning whether a result was obtained.
    :raises JobCanceled: if the job is canceled; the files of the current attempt are rolled back.
    """
    workflow = effective_workflow(ctx.workflow)
    if ctx.is_upgrade:
        return (yield from _run_upgrade(ctx, progress, workflow))
    now = time.time()
    for attempt in workflow.attempts:
        if not attempt_applies(attempt, ctx.language.code2, ctx.origin, ctx.language.missing_since, now):
            continue
        transform = attempt.translate_transform
        if transform is not None and translation_source_language(transform) == ctx.language.code2:
            continue
        availability = attempt_availability(attempt, ctx.workflow)
        if not availability.available and not _translates_an_existing_file(ctx, attempt):
            logging.debug(f"BAZARR workflow attempt {attempt.id} skipped: {availability.reason}")
            continue

        status = yield from run_attempt(ctx, attempt, workflow.final_steps)
        logging.debug(f"BAZARR workflow attempt {attempt.id} for {ctx.language.code2}: {status}")
        if status == "skipped":
            # Only a throttled pool skips a source that is available: the language was not fully searched.
            progress.skipped_without_providers = True
            continue
        progress.ran = True
        if status == "ok":
            return True
        progress.translation_failed |= transform is not None
    return False


def _translates_an_existing_file(ctx: RunContext, attempt: Attempt) -> bool:
    """Tell whether an attempt whose source is unavailable can still translate a subtitle the media already has.

    :param ctx: run state, with its current language.
    :param attempt: applicable attempt.
    :return: ``True`` for a providers or Whisper attempt with a usable translation and such a file.
    """
    transform = attempt.translate_transform
    return (transform is not None and attempt.source in ("providers", "whisper")
            and step_availability(transform, ctx.workflow).available
            and ExistingSource().search(ctx, attempt) is not None)


def _run_upgrade(ctx: RunContext, progress: "engine._LanguageProgress",
                 workflow: Workflow) -> Generator["ProcessSubtitlesResult", None, bool]:
    """Run the provider search of an upgrade, then the final steps, for the current language.

    :param ctx: run state, with its current language.
    :param progress: filled with what the attempt did.
    :param workflow: custom workflow, without its unavailable steps.
    :return: generator of the results, returning whether a result was obtained.
    :raises JobCanceled: if the job is canceled; the files of the attempt are rolled back.
    """
    attempt = upgrade_attempt(workflow, ctx.language.code2)
    if attempt is None:
        logging.debug(f"BAZARR workflow {workflow.id} has no providers attempt to upgrade {ctx.language.code2}")
        return False
    availability = attempt_availability(attempt, ctx.workflow)
    if not availability.available:
        logging.debug(f"BAZARR workflow attempt {attempt.id} skipped: {availability.reason}")
        return False
    status = yield from run_attempt(ctx, attempt, workflow.final_steps)
    logging.debug(f"BAZARR workflow upgrade attempt {attempt.id} for {ctx.language.code2}: {status}")
    if status != "skipped":
        progress.ran = True
    return status == "ok"


def run_attempt(ctx: RunContext, attempt: Attempt, final_steps: tuple[Transform, ...]) -> _AttemptRun:
    """Run one attempt: its source, its transforms and the final steps, rolling back what a failure leaves.

    :param ctx: run state, with its current language.
    :param attempt: attempt to run.
    :param final_steps: final steps of the workflow, without the unavailable ones.
    :return: generator of the results, returning what the attempt did.
    :raises JobCanceled: if the job is canceled; the files of the attempt are rolled back first.
    """
    files = AttemptFiles(ctx)
    try:
        obtained = _obtain(ctx, attempt, files)
        if isinstance(obtained, str):
            if obtained == "failed":
                files.rollback()
            return obtained
        status: AttemptStatus = "failed"
        for artifact in obtained.artifacts:
            outcome = yield from _run_chain(ctx, attempt, artifact, obtained, final_steps, files)
            if outcome == "ok":
                status = "ok"
        return status
    except BaseException:
        files.rollback()
        raise
    finally:
        files.close()


def _search_language(ctx: RunContext, attempt: Attempt) -> Language:
    """Return the language a source searches: the wanted one, or the source language of a translating attempt.

    :param ctx: run state.
    :param attempt: attempt being run.
    :return: the language to search.
    """
    transform = attempt.translate_transform
    if transform is None:
        return ctx.language.language
    language = _language_from_alpha2(translation_source_language(transform))
    return source_for(language, ctx.language.language)


def _save_mods(ctx: RunContext, attempt: Attempt, final_steps: tuple[Transform, ...]) -> tuple[str, ...]:
    """Return the mods applied while saving a downloaded subtitle.

    When the first step to run on the subtitle is an unconditional ``mods`` step, its mods are applied at save
    time, so a subtitle they cannot parse is blacklisted as before the workflows. Otherwise nothing is applied at
    save time: the steps apply the mods themselves.

    :param ctx: run state.
    :param attempt: attempt being run.
    :param final_steps: final steps of the workflow.
    :return: the mods to apply while saving.
    """
    return save_time_mods(attempt.transforms + final_steps)


def _reusable_intermediate(ctx: RunContext, attempt: Attempt) -> Artifact | None:
    """Return the translation source an earlier language of the run obtained with the same source type.

    :param ctx: run state.
    :param attempt: translating attempt.
    :return: a copy of the source, not created by this attempt; ``None`` if there is none or its file is gone.
    """
    transform = attempt.translate_transform
    if transform is None:
        return None
    key = intermediate_key(translation_source_language(transform), ctx.language.language)
    intermediate = ctx.intermediates.get(key)
    if intermediate is None or intermediate.source != attempt.source or not os.path.isfile(intermediate.path):
        return None
    return replace(intermediate, created_paths=[], backups={}, history_action=None, description=None)


def _obtain(ctx: RunContext, attempt: Attempt, files: AttemptFiles) -> _Obtained | AttemptStatus:
    """Run the source of an attempt.

    :param ctx: run state.
    :param attempt: attempt being run.
    :param files: files of the attempt; the source registers what it writes.
    :return: what the source gave, or ``skipped``, ``miss`` or ``failed``.
    :raises JobCanceled: if the job is canceled, a cancellation while waiting for Whisper included.
    """
    ctx.save_mods = ()
    try:
        if attempt.source != "existing":
            reused = _reusable_intermediate(ctx, attempt)
            if reused is not None:
                ctx.found_sources.add(attempt.id)
                logging.debug(f"BAZARR workflow attempt {attempt.id} reuses the translation source {reused.path}")
                rejected = ctx.intermediate_rejections.get(intermediate_key(
                    translation_source_language(attempt.translate_transform), ctx.language.language))
                return _Obtained([reused], reused=True, rejection={reused.path: rejected} if rejected else {})

        if attempt.source in ("providers", "whisper"):
            if attempt.translate_transform is not None:
                # A subtitle the media already has is translated: a download would replace it. One rejected by a
                # required step is not replaced either.
                existing = ExistingSource().search(ctx, attempt)
                if existing is not None:
                    return _use_existing(ctx, existing)
                if blocks_download(ctx, attempt):
                    return "miss"
            return _obtain_download(ctx, attempt, files)
        if attempt.source == "existing":
            artifact = ExistingSource().search(ctx, attempt)
            return "miss" if artifact is None else _use_existing(ctx, artifact)
        return _obtain_embedded(ctx, attempt, files)
    except JobCanceled:
        raise
    except Exception as e:
        logging.exception(f'BAZARR Error obtaining subtitles for this file {ctx.path} with workflow attempt '
                          f'{attempt.id}: {e}')
        return "failed"


def _use_existing(ctx: RunContext, artifact: Artifact) -> _Obtained | AttemptStatus:
    """Give a subtitle the media already has to the attempt, which neither records nor removes it.

    :param ctx: run state.
    :param artifact: the existing file.
    :return: the file, or ``miss`` if a required step rejected it earlier in the run.
    """
    rejection = ("existing", artifact.path)
    if rejection in ctx.rejected_subtitles:
        return "miss"
    return _Obtained([artifact], reused=True, rejection={artifact.path: rejection})


def _obtain_download(ctx: RunContext, attempt: Attempt, files: AttemptFiles) -> _Obtained | AttemptStatus:
    """Search the providers of a custom workflow, or Whisper, then save what was found.

    :param ctx: run state.
    :param attempt: ``providers`` or ``whisper`` attempt.
    :param files: files of the attempt.
    :return: the saved subtitles, or ``skipped`` (no unthrottled provider), ``miss`` (nothing found, or it would
        replace the file of another variant) or ``failed`` (not saved).
    """
    if attempt.source == "whisper":
        if get_whisper_pool(ctx.media_type, ctx.profile_id) is None:
            logging.debug(f"BAZARR workflow attempt {attempt.id} skipped: Whisper is throttled")
            return "skipped"
        downloaded = WhisperSource().search(ctx, attempt)
    else:
        pool = get_workflow_pool(ctx.media_type, ctx.profile_id)
        if pool is None:
            logging.debug(f"BAZARR workflow attempt {attempt.id} skipped: no enabled or unthrottled provider")
            return "skipped"
        downloaded = search_pool(ctx, attempt, pool, _search_language(ctx, attempt),
                                 excluded=frozenset(ctx.rejected_subtitles))
    if not downloaded or not any(downloaded.values()):
        return "miss"
    ctx.found_sources.add(attempt.id)

    ctx.save_mods = _save_mods(ctx, attempt, ctx.workflow.final_steps)
    files.snapshot()
    previous = ctx.previous_subtitles_to_delete
    if ctx.is_upgrade and previous and files.existed(previous):
        # Saving removes the subtitle being upgraded: a rollback puts it back.
        files.register(previous)
    saved = save_downloaded(ctx, attempt, downloaded)
    for artifact in saved.artifacts:
        files.register(artifact.path)
    if not saved.artifacts:
        return "failed"
    if attempt.translate_transform is None and any(
            artifact.language.hi != ctx.language.language.hi and artifact.path != previous
            and files.existed(artifact.path) for artifact in saved.artifacts):
        # A normal subtitle found for a hearing impaired language, or the opposite, is named as the other variant.
        logging.info(f"BAZARR workflow attempt {attempt.id} keeps the existing subtitle of the other variant")
        files.rollback()
        return "miss"
    return _Obtained(saved.artifacts,
                     rejection={artifact.path: (artifact.provider, str(artifact.subtitle.id))
                                for artifact in saved.artifacts if artifact.subtitle is not None})


def _obtain_embedded(ctx: RunContext, attempt: Attempt, files: AttemptFiles) -> _Obtained | AttemptStatus:
    """Read the tracks of the video file and extract the best one.

    Without a translation, the track is extracted under its normal name; a file already there makes the attempt a
    miss, so the next attempt runs. With a translation, the track is extracted to a temporary folder, removed when
    the run ends.

    :param ctx: run state.
    :param attempt: ``embedded`` attempt.
    :param files: files of the attempt.
    :return: the extracted file, or ``miss`` or ``failed``.
    """
    excluded = frozenset(int(key) for source, key in ctx.rejected_subtitles if source == "embedded")
    source = DirectEmbeddedSource()
    track = source.search(ctx, attempt, excluded_tracks=excluded)
    if track is None:
        return "miss"
    rejection = ("embedded", str(track.index))
    if attempt.translate_transform is None:
        files.snapshot()
        artifacts = source.save(ctx, attempt, track)
        for artifact in artifacts:
            files.register(artifact.path)
        if not artifacts:
            return "miss"
        return _Obtained(artifacts, rejection={artifact.path: rejection for artifact in artifacts})

    extracted = source.extract_source(ctx, attempt, track)
    if extracted is None:
        return "failed"
    ctx.cleanups.append(extracted.close)
    return _Obtained([extracted.artifact], extracted=extracted, rejection={extracted.artifact.path: rejection})


def _inline_length(transforms: tuple[Transform, ...]) -> int:
    """Return how many transforms of an attempt run inline: up to the last translation or required one.

    :param transforms: transforms of the attempt.
    :return: the number of leading transforms that run before the final steps are planned.
    """
    marks = [index for index, step in enumerate(transforms) if step.type == "translate" or step.required]
    return marks[-1] + 1 if marks else 0


def _run_chain(ctx: RunContext, attempt: Attempt, artifact: Artifact, obtained: _Obtained,
               final_steps: tuple[Transform, ...], files: AttemptFiles) -> _AttemptRun:
    """Run the transforms and the final steps on one file of an attempt, then yield its result.

    :param ctx: run state.
    :param attempt: attempt that obtained the file.
    :param artifact: file obtained by the source.
    :param obtained: what the source gave.
    :param final_steps: final steps of the workflow.
    :param files: files of the attempt.
    :return: generator of the results (a kept translation source, then the result), returning ``ok`` or
        ``failed``.
    """
    rejection = obtained.rejection.get(artifact.path)
    transforms = attempt.transforms
    inline = _inline_length(transforms)
    current = artifact
    # The steps that run before the recording need the media ids (command placeholders, synchronization history).
    publishing._media_metadata(ctx)
    # Before the first write of the steps, for a source that wrote nothing itself.
    files.snapshot()
    if obtained.reused and any(step.type == "translate" for step in transforms[1:inline]):
        # The steps before the translation must not change a file this attempt did not obtain.
        current = _working_copy(ctx, current)
    translation = attempt.translate_transform
    if translation is not None and (current.temporary or not (obtained.reused or translation.keep_source)):
        # A synchronization of this source would leave a history entry about a file which is gone.
        current = replace(current, discarded=True)

    for step in transforms[:inline]:
        if step.type == "translate":
            outcome = yield from _translate(ctx, attempt, step, current, obtained, files, rejection)
            if outcome.status != "ok":
                logging.info(f"BAZARR workflow attempt {attempt.id} failed: the translation failed")
                files.rollback()
                return "failed"
        else:
            outcome = publishing._apply_step(ctx, current, step)
            if outcome.status == "failed" and step.required:
                return _fail_required(ctx, attempt, step, None, files, rejection)
        # A new file is rolled back; a file changed in place only if it existed before the attempt (it is then
        # restored), never a temporary extracted track or a source reused from earlier in the run.
        if outcome.artifact.path != current.path or files.existed(outcome.artifact.path):
            files.register(outcome.artifact.path)
        current = outcome.artifact

    remaining = transforms[inline:] + final_steps
    if current.history_action in (TRANSLATED_ACTION, publishing.EXTRACTED_ACTION):
        processed = publishing.process_produced(ctx, attempt, current, steps=remaining, stop_on_failure=True)
    else:
        processed = publishing.process_download(ctx, current, attempt=attempt, steps=remaining, stop_on_failure=True)
    if processed.failed:
        return _fail_required(ctx, attempt, None, processed.artifact or current, files, rejection)
    if processed.result is None:
        logging.debug(f"BAZARR unable to process this subtitles: {current.path}")
        return "failed"

    if processed.artifact is not None:
        ctx.recorded_paths.add(normalized(processed.artifact.path))
    if os.path.isfile(current.path):
        # A renamed file is not protected: another source may be written under its old name later.
        ctx.recorded_paths.add(normalized(current.path))
    files.commit()
    yield processed.result
    return "ok"


def _fail_required(ctx: RunContext, attempt: Attempt, step: Transform | None, artifact: Artifact | None,
                   files: AttemptFiles, rejection: tuple[str | None, str] | None) -> AttemptStatus:
    """Roll back an attempt whose required step failed, and exclude its subtitle for the rest of the run.

    :param ctx: run state.
    :param attempt: failed attempt.
    :param step: failed transform; ``None`` for a final step.
    :param artifact: the file as the failed step left it; ``None`` when it is already registered (a failed
        transform returns its input).
    :param files: files of the attempt.
    :param rejection: what identifies the subtitle the source found, if anything.
    :return: ``failed``.
    """
    logging.info(f"BAZARR workflow attempt {attempt.id} failed: the required step "
                 f"{step.id if step is not None else 'of the final steps'} failed")
    if artifact is not None:
        files.register(artifact.path)
    files.rollback()
    if rejection is not None:
        ctx.rejected_subtitles.add(rejection)
        for language, rejected in list(ctx.intermediate_rejections.items()):
            if rejected == rejection:
                del ctx.intermediate_rejections[language]
                ctx.intermediates.pop(language, None)
    return "failed"


def _working_copy(ctx: RunContext, artifact: Artifact) -> Artifact:
    """Copy a file to a temporary folder, removed when the run ends.

    :param ctx: run state.
    :param artifact: file to copy.
    :return: the temporary copy.
    """
    directory = tempfile.mkdtemp(prefix="bazarr_source_")
    ctx.cleanups.append(partial(shutil.rmtree, directory, ignore_errors=True))
    path = os.path.join(directory, os.path.basename(artifact.path))
    shutil.copyfile(artifact.path, path)
    return replace(artifact, path=path, temporary=True, created_paths=[])


def _translate(ctx: RunContext, attempt: Attempt, step: Transform, source: Artifact, obtained: _Obtained,
               files: AttemptFiles, rejection: tuple[str | None, str] | None
               ) -> Generator["ProcessSubtitlesResult", None, StepOutcome]:
    """Translate a source, after keeping or planning the removal of the source as the step says.

    The source is reused by the other wanted languages of the run. A kept downloaded source is yielded first, to be
    recorded and published like any download, without final steps; a kept extracted track is recorded by the
    extraction itself. A downloaded source that is not kept is moved to a temporary folder before the translation,
    so that recording the result does not index it. A reused source (an earlier language's, or an existing
    subtitle) is neither recorded nor removed here.

    :param ctx: run state.
    :param attempt: translating attempt.
    :param step: translate step.
    :param source: file to translate.
    :param obtained: what the source of the attempt gave.
    :param files: files of the attempt.
    :param rejection: what identifies the subtitle the source found, if anything.
    :return: generator of the recorded source, returning the outcome of the translation.
    :raises JobCanceled: if the job is canceled while waiting for the translator or translating.
    """
    translator = TranslateStep()
    if not translator.applies(ctx, source, step):
        return StepOutcome("failed", source, "The source is not in the language to translate from.")

    source_language = translation_source_language(step)
    if not obtained.reused:
        if obtained.extracted is not None:
            if step.keep_source:
                with publishing._preserved_job_state(ctx.job_id):
                    kept = obtained.extracted.keep(workflow_id=ctx.workflow.id,
                                                   workflow_attempt=attempt.snapshot())
                if kept:
                    ctx.recorded_paths.add(normalized(kept))
        elif source.subtitle is not None:
            if step.keep_source:
                files.unregister(source.path)
                kept_result = publishing.process_download(ctx, source, final_steps=False, attempt=attempt).result
                if kept_result is not None:
                    kept_result.history_action = engine.DOWNLOADED_ACTION
                    ctx.recorded_paths.add(normalized(source.path))
                    yield kept_result
            else:
                moved = _working_copy(ctx, source)
                # Removes the download, and puts back what saving or the steps overwrote.
                for path in {source.path, source.subtitle.storage_path or source.path}:
                    files.detach(path)()
                source = moved
        key = intermediate_key(source_language, ctx.language.language)
        if key not in ctx.intermediates:
            ctx.intermediates[key] = replace(source, source=attempt.source)
            if rejection is not None:
                ctx.intermediate_rejections[key] = rejection

    with translation_limiter.acquire(ctx.job_id), publishing._preserved_job_state(ctx.job_id):
        return translator.apply(ctx, source, step)
