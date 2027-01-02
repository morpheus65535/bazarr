# coding=utf-8
# fmt: off
"""Result of a processed subtitle, and the final steps of a provider subtitle run through the workflow engine."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from subtitles.workflows.finalize import PendingPublication
    from subtitles.workflows.model import RunContext


class ProcessSubtitlesResult:
    #: What the workflow does once the result is recorded (synchronization job, later steps, publication). Set by
    #: the workflow engine; run by ``finalize.record`` or ``finalize.complete``.
    pending_publication: "PendingPublication | None" = None
    #: History action the result is recorded with, replacing the one of the caller: 6 for a translation, 1 for a
    #: subtitle downloaded to be translated. ``None`` keeps the action of the caller.
    history_action: int | None = None
    #: ``workflowId`` and attempt snapshot (JSON with its id and source) stored in the history row, if any.
    workflow_id: int | None = None
    workflow_attempt: str | None = None

    def __init__(self, message, reversed_path, downloaded_language_code2, downloaded_provider, score, forced,
                 subtitle_id, reversed_subtitles_path, hearing_impaired, matched=None, not_matched=None):
        self.message = message
        self.path = reversed_path
        self.provider = downloaded_provider
        self.score = score
        self.subs_id = subtitle_id
        self.subs_path = reversed_subtitles_path
        self.matched = matched
        self.not_matched = not_matched

        if hearing_impaired:
            self.language_code = f"{downloaded_language_code2}:hi"
        elif forced:
            self.language_code = f"{downloaded_language_code2}:forced"
        else:
            self.language_code = downloaded_language_code2


def process_subtitle(subtitle: Any, media_type: str, audio_language: str | None, path: str, max_score: int,
                     is_upgrade: bool = False, is_manual: bool = False,
                     job_id: int | None = None, context: "RunContext | None" = None) -> ProcessSubtitlesResult | None:
    """Run the final steps of a workflow that precede the recording, and build the result.

    Indexing, history and notifications are left to the caller, which must record the result with
    ``finalize.record`` (or call ``finalize.complete`` after recording it): that runs the pending synchronization,
    the steps after it and the publication.

    :param subtitle: saved provider subtitle, with its ``storage_path`` and ``score``.
    :param media_type: series, movie or sports.
    :param audio_language: audio language of the media.
    :param path: local path of the video file.
    :param max_score: highest possible score for the media type.
    :param is_upgrade: the subtitle upgrades an existing one.
    :param is_manual: the user picked the subtitle.
    :param job_id: id of the running job.
    :param context: run state carrying the workflow and the run (its origin, job and media); without it, the
        default workflow of the origin given by ``is_upgrade`` and ``is_manual`` runs, and the other arguments
        except ``subtitle`` and ``max_score`` describe the run.
    :return: the result, or ``None`` if the media is not in the database.
    """
    # Imported here: the engine imports, through the translator, this module.
    from subtitles.workflows import publishing

    if context is not None:
        return publishing.process_artifact(context, publishing.subtitle_artifact(subtitle, max_score))

    if is_upgrade:
        origin = "upgrade"
    elif is_manual:
        origin = "manual_pick"
    else:
        origin = "scheduled"
    return publishing.process_artifact(publishing.final_steps_context(origin, media_type, path, audio_language, job_id),
                                       publishing.subtitle_artifact(subtitle, max_score))
