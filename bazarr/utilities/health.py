# coding=utf-8

import logging
from typing import TypedDict

from sqlalchemy import func

from app.config import settings
from app.host_check import effective_allowed_hosts
from app.proxy_monitor import scheme_mismatch_count
from app.database import (TableShowsRootfolder, TableMoviesRootfolder, TableLanguagesProfiles, database, select,
                          TableShows, TableMovies, TableSportsLeagues)
from app.event_handler import event_stream
from app.jobs_queue import jobs_queue
from utilities.path_mappings import path_mappings
from sonarr.rootfolder import check_sonarr_rootfolder
from radarr.rootfolder import check_radarr_rootfolder
from subtitles.workflows.availability import workflow_problems
from subtitles.workflows.repository import list_workflows


class HealthIssue(TypedDict):
    object: str | None
    issue: str | None


def check_health(job_id: int | None = None, wait_for_completion: bool = False) -> None:
    """
    Perform a health check of the configured media management integrations.

    When no ``job_id`` is provided, the health check is scheduled as a new job
    in the jobs queue rather than executed directly. Otherwise, the root
    folders of Sonarr and Radarr are verified (if the respective integration
    is enabled), a badge refresh event is emitted to the event stream, backup
    rotation is triggered, and the job name is updated to reflect completion.

    :param job_id: Identifier of the job under which this health check is
        executed. If omitted or falsy, the check is enqueued as a new job
        and the function returns immediately.
    :param wait_for_completion: Whether the caller should block until the
        enqueued health check job has completed. Only relevant when
        ``job_id`` is not provided.
    :return: None
    """
    if not job_id:
        jobs_queue.add_job_from_function("Checking Health", is_progress=False, wait_for_completion=wait_for_completion)
        return

    if settings.general.use_sonarr:
        check_sonarr_rootfolder()
    if settings.general.use_radarr:
        check_radarr_rootfolder()
    event_stream(type='badges')

    from .backup import backup_rotation
    backup_rotation()

    jobs_queue.update_job_name(job_id=job_id, new_job_name="Checked Health")


def get_health_issues() -> list[HealthIssue]:
    """
    Collect and return a list of health issues detected in the current
    configuration and database state.

    The function performs several checks and aggregates any problems found
    into a single list. Each entry in the resulting list is a dictionary
    with two keys: ``object`` (the item affected by the issue) and
    ``issue`` (a human-readable description of the problem).

    The following checks are performed:

    - When Sonarr integration is enabled, every series root folder flagged
      as not accessible is reported, with its path translated through the
      configured path mappings.
    - When Radarr integration is enabled, every movie root folder flagged
      as not accessible is reported, with its path translated through the
      configured movie path mappings.
    - Every languages profile that has a cutoff defined is inspected for
      duplicate language IDs among its items; profiles without a cutoff are
      ignored.
    - When ``general.allowed_hosts`` is empty, or contains ``*``, and authentication is disabled, Bazarr answers any
      host name and is open to DNS rebinding attacks, so an issue is reported. With authentication enabled, a
      rebinding page cannot use the session, so no issue is reported.
    - When Socket.IO handshakes were refused since startup because the ``Origin`` scheme did not match the request
      scheme, which usually means a reverse proxy's ``X-Forwarded-Proto`` was not applied, an issue is reported with
      the number of refused handshakes.
    - The existence of at least one languages profile is verified. If none
      exists, an issue is reported. If profiles exist but no series or
      movies are assigned to one, and the corresponding default profile
      setting is enabled yet left empty, an issue is reported as well.
    - Every custom subtitle workflow in use that has an attempt or a step which cannot run with the current settings
      is reported once, with the reasons. See :func:`_workflow_issues`.

    :return: A list of health issue dictionaries, each containing an
        ``object`` key identifying the affected item and an ``issue`` key
        describing the problem. The list is empty when no issues are
        detected.
    """
    # this function must return a list of dictionaries consisting of to keys: object and issue
    health_issues: list[HealthIssue] = []

    # get Sonarr rootfolder issues
    if settings.general.use_sonarr:
        rootfolder = database.execute(
            select(TableShowsRootfolder.path,
                   TableShowsRootfolder.accessible,
                   TableShowsRootfolder.error)
            .where(TableShowsRootfolder.accessible == 0)) \
            .all()
        for item in rootfolder:
            health_issues.append({'object': path_mappings.path_replace(item.path),
                                  'issue': item.error})

    # get Radarr rootfolder issues
    if settings.general.use_radarr:
        rootfolder = database.execute(
            select(TableMoviesRootfolder.path,
                   TableMoviesRootfolder.accessible,
                   TableMoviesRootfolder.error)
            .where(TableMoviesRootfolder.accessible == 0)) \
            .all()
        for item in rootfolder:
            health_issues.append({'object': path_mappings.path_replace_movie(item.path),
                                  'issue': item.error})

    # check if there's at least one languages profile created
    languages_profiles_count = database.execute(select(func.count(TableLanguagesProfiles.profileId))).scalar()
    series_with_profile = database.execute(select(func.count(TableShows.sonarrSeriesId))
                                           .where(TableShows.profileId.is_not(None))).scalar()
    movies_with_profile = database.execute(select(func.count(TableMovies.radarrId))
                                           .where(TableMovies.profileId.is_not(None))).scalar()
    default_series_profile_empty = settings.general.serie_default_enabled and settings.general.serie_default_profile == ''
    default_movies_profile_empty = settings.general.movie_default_enabled and settings.general.movie_default_profile == ''
    if languages_profiles_count == 0:
        health_issues.append({'object': 'Missing languages profile',
                              'issue': 'You must create at least one languages profile and assign it to your content.'})
    elif languages_profiles_count is not None and languages_profiles_count > 0 and ((settings.general.use_sonarr and series_with_profile == 0 and default_series_profile_empty) or
                                           (settings.general.use_radarr and movies_with_profile == 0 and default_movies_profile_empty)):
        health_issues.append({'object': 'No assigned languages profile',
                              'issue': 'Although you have created at least one languages profile, you must assign it '
                                       'to your content.'})

    if not effective_allowed_hosts(settings.general.allowed_hosts, settings.general.ip) and \
            settings.auth.type is None:
        health_issues.append({'object': 'Host name checking disabled',
                              'issue': 'general.allowed_hosts is empty and authentication is disabled, so Bazarr '
                                       'answers requests for any host name, which leaves it open to DNS rebinding '
                                       'attacks. Enable authentication, or add the host names you use for Bazarr '
                                       'under Settings > General > Allowed hosts. If a reverse proxy handles '
                                       'authentication, stop Bazarr and set auth.type to external in '
                                       'config.yaml.'})

    mismatches = scheme_mismatch_count()
    if mismatches:
        health_issues.append({'object': 'Reverse proxy scheme not applied',
                              'issue': f'{mismatches} Socket.IO connection(s) were refused because the browser uses '
                                       'HTTPS but Bazarr received plain HTTP. Your reverse proxy is probably not '
                                       'forwarding X-Forwarded-Proto from the address Bazarr sees. Add the IP address '
                                       'or CIDR network of the proxy under Settings > General > Security > Trusted Networks. '
                                       'This count resets on restart.'})

    health_issues.extend(_workflow_issues())

    return health_issues


def _workflow_issues() -> list[HealthIssue]:
    """
    Report the custom subtitle workflows in use which have an unavailable attempt or step.

    A workflow is in use when media of an enabled integration are assigned to it, or when it is the default for
    the new media of one. An unused workflow never runs, so nothing is skipped and it is not reported: the editor
    still shows its warnings. Without custom workflows, only the cached workflow list is read.

    A failure is logged and reports nothing, so that the other health issues are still returned.

    :return: one issue per affected workflow, with each distinct warning once.
    """
    try:
        broken = {}
        for workflow in list_workflows():
            problems = workflow_problems(workflow)
            if problems:
                broken[workflow.id] = (workflow.name, problems)
        if not broken:
            return []

        used = _used_workflow_ids(list(broken))
        return [{'object': f'Subtitle workflow: {name}',
                 'issue': ' '.join(dict.fromkeys(problem.message for problem in problems))}
                for workflow_id, (name, problems) in broken.items() if workflow_id in used]
    except Exception:
        logging.exception('BAZARR cannot check the subtitle workflows')
        return []


def _used_workflow_ids(workflow_ids: list[int]) -> set[int]:
    """
    Tell which workflows are assigned to media, or given to new media, by an enabled integration.

    :param workflow_ids: ids of the custom workflows to look for.
    :return: the ids among them which are in use.
    """
    integrations = (('use_sonarr', TableShows, 'serie_default_workflow'),
                    ('use_radarr', TableMovies, 'movie_default_workflow'),
                    ('use_sportarr', TableSportsLeagues, 'league_default_workflow'))
    used = set()
    for enabled, table, default_setting in integrations:
        if not getattr(settings.general, enabled):
            continue
        used.add(getattr(settings.general, default_setting))
        rows = database.execute(
            select(table.workflowId)
            .where(table.workflowId.in_(workflow_ids))
            .distinct()) \
            .all()
        used.update(row.workflowId for row in rows)
    return used.intersection(workflow_ids)
