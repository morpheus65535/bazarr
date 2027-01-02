import { cleanNotifications, showNotification } from "@mantine/notifications";
import { isArray, isEmpty, isNumber } from "lodash";
import queryClient from "@/apis/queries";
import {
  historyQueryKeys,
  QueryKeys,
  subtitleContentsQueryKeys,
} from "@/apis/queries/keys";
import {
  prepareMediaReconnect,
  scheduleMediaRefresh,
} from "@/apis/queries/mediaRefresh";
import api from "@/apis/raw";
import { notification } from "@/modules/task";
import { LOG } from "@/utilities/console";
import { setCriticalError, setOnlineStatus } from "@/utilities/event";

const invalidateMovies = (movieIds: number[]) => {
  LOG("info", "Invalidating movies", movieIds);
  for (const movieId of movieIds) {
    scheduleMediaRefresh(
      queryClient,
      { queryKey: [QueryKeys.Movies, movieId] },
      { queryKey: subtitleContentsQueryKeys.media("movie", movieId) },
    );
  }
};

const invalidateSeries = (seriesIds: Iterable<number>) => {
  const affectedSeriesIds = new Set(seriesIds);
  if (affectedSeriesIds.size === 0) return;

  scheduleMediaRefresh(queryClient, {
    queryKey: [QueryKeys.Series],
    predicate: ({ queryKey: [, seriesId] }) =>
      typeof seriesId === "number" && affectedSeriesIds.has(seriesId),
  });
};

// History rows carry the workflow name, so they change with the workflows.
const invalidateWorkflows = () => {
  for (const queryKey of [
    [QueryKeys.System, QueryKeys.Workflows],
    historyQueryKeys.episodes,
    historyQueryKeys.movies,
    [QueryKeys.SportsLeagues, QueryKeys.SportsEvents, QueryKeys.History],
  ]) {
    void queryClient.invalidateQueries({ queryKey });
  }
};

const invalidateEpisodes = (episodeIds: number[]) => {
  LOG("info", "Invalidating episodes", episodeIds);
  const seriesIds = new Set<number>();
  const uncachedEpisodeIds = new Set<number>();
  const affectedEpisodeIds = new Set(episodeIds);

  scheduleMediaRefresh(queryClient, {
    queryKey: [...subtitleContentsQueryKeys.root, "episode"],
    predicate: ({ queryKey: [, , , episodeId] }) =>
      typeof episodeId === "number" && affectedEpisodeIds.has(episodeId),
  });

  for (const episodeId of affectedEpisodeIds) {
    const episode = queryClient.getQueryData<Item.Episode>([
      QueryKeys.Episodes,
      episodeId,
    ]);
    if (!episode) {
      uncachedEpisodeIds.add(episodeId);
      continue;
    }
    seriesIds.add(episode.sonarrSeriesId);
  }

  if (uncachedEpisodeIds.size > 0) {
    // The series list can outlive its individual episode cache entries.
    const episodeLists = queryClient.getQueriesData<Item.Episode[]>({
      queryKey: [QueryKeys.Series],
      predicate: ({ queryKey }) =>
        queryKey.length === 4 &&
        typeof queryKey[1] === "number" &&
        queryKey[2] === QueryKeys.Episodes &&
        queryKey[3] === QueryKeys.All,
    });
    for (const [, episodes] of episodeLists) {
      const matchingEpisode = episodes?.find((episode) =>
        uncachedEpisodeIds.has(episode.sonarrEpisodeId),
      );
      if (matchingEpisode) {
        seriesIds.add(matchingEpisode.sonarrSeriesId);
      }
    }
  }

  invalidateSeries(seriesIds);
};

export const prepareMediaAfterReconnect = () => {
  prepareMediaReconnect(queryClient, {
    predicate: ({ queryKey: [category, segment, detail] }) =>
      (category === QueryKeys.Movies &&
        (typeof segment === "number" || segment === QueryKeys.History)) ||
      (category === QueryKeys.Series &&
        (typeof segment === "number" ||
          (segment === QueryKeys.Episodes && detail === QueryKeys.History))) ||
      (category === QueryKeys.Episodes &&
        typeof segment === "number" &&
        detail === QueryKeys.Subtitles) ||
      (category === QueryKeys.Subtitles && segment === QueryKeys.Contents),
  });
};

export const createDefaultReducer = (): SocketIO.Reducer[] => [
  {
    key: "connect",
    any: () => setOnlineStatus(true),
  },
  {
    key: "connect_error",
    any: () => {
      setCriticalError("Cannot connect to backend");
      cleanNotifications();
    },
  },
  {
    key: "disconnect",
    any: () => setOnlineStatus(false),
  },
  {
    key: "message",
    update: (msg) => {
      msg
        .map((message) => notification.info("Notification", message))
        .forEach((data) => showNotification(data));
    },
  },
  {
    key: "series",
    update: (ids) => {
      LOG("info", "Invalidating series", ids);
      invalidateSeries(ids);
    },
    delete: (ids) => {
      LOG("info", "Invalidating series", ids);
      invalidateSeries(ids);
    },
  },
  {
    key: "movie",
    update: invalidateMovies,
    delete: invalidateMovies,
  },
  {
    key: "episode",
    update: invalidateEpisodes,
    delete: invalidateEpisodes,
  },
  {
    key: "episode-wanted",
    update: () => {
      // Find a better way to update wanted
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.Episodes, QueryKeys.Wanted],
      });
    },
    delete: () => {
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.Episodes, QueryKeys.Wanted],
      });
    },
  },
  {
    key: "movie-wanted",
    update: () => {
      // Find a better way to update wanted
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.Movies, QueryKeys.Wanted],
      });
    },
    delete: () => {
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.Movies, QueryKeys.Wanted],
      });
    },
  },
  {
    key: "settings",
    any: () => {
      void queryClient.invalidateQueries({ queryKey: [QueryKeys.System] });
    },
  },
  {
    key: "languages",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.System, QueryKeys.Languages],
      });
    },
  },
  {
    key: "workflows",
    update: invalidateWorkflows,
    delete: invalidateWorkflows,
  },
  {
    key: "badges",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.System, QueryKeys.Badges],
      });
    },
  },
  {
    key: "backup",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.System, QueryKeys.Backups],
      });
    },
  },
  {
    key: "movie-history",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: historyQueryKeys.movies,
      });
    },
  },
  {
    key: "movie-blacklist",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.Movies, QueryKeys.Blacklist],
      });
    },
  },
  {
    key: "sports-league",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.SportsLeagues],
      });
    },
  },
  {
    key: "sports-event",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.SportsEvents],
      });
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.SportsLeagues],
      });
    },
  },
  {
    key: "sports-event-wanted",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: [
          QueryKeys.SportsLeagues,
          QueryKeys.SportsEvents,
          QueryKeys.Wanted,
        ],
      });
    },
  },
  {
    key: "sports-event-blacklist",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: [
          QueryKeys.SportsLeagues,
          QueryKeys.SportsEvents,
          QueryKeys.Blacklist,
        ],
      });
    },
  },
  {
    key: "sports-event-history",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: [
          QueryKeys.SportsLeagues,
          QueryKeys.SportsEvents,
          QueryKeys.History,
        ],
      });
    },
  },
  {
    key: "episode-history",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: historyQueryKeys.episodes,
      });
    },
  },
  {
    key: "episode-blacklist",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.Episodes, QueryKeys.Blacklist],
      });
    },
  },
  {
    key: "reset-episode-wanted",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.Episodes, QueryKeys.Wanted],
      });
    },
  },
  {
    key: "reset-movie-wanted",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.Movies, QueryKeys.Wanted],
      });
    },
  },
  {
    key: "task",
    any: () => {
      void queryClient.invalidateQueries({
        queryKey: [QueryKeys.System, QueryKeys.Tasks],
      });
    },
  },
  {
    key: "jobs",
    update: (items) => {
      const keys = [QueryKeys.System, QueryKeys.Jobs];
      const MAX_JOBS_IN_CACHE = 100;

      items.forEach((payload) => {
        // Payload is always a JSON string:
        // {"job_id": <number>, "progress_value": <number|null>, "progress_message": <string>, "status": <string>}
        // If progress_value is present (not null/undefined), apply (with progress_message and status) directly to
        // cache without an API call
        if (isNumber(payload.progress_value)) {
          const current = queryClient.getQueryData<System.Jobs[]>(keys) || [];
          const idx = current.findIndex((j) => j.job_id === payload.job_id);

          const initialJob =
            idx >= 0
              ? { ...current[idx] }
              : ({ job_id: payload.job_id } as System.Jobs);

          const updatedJob = {
            ...initialJob,
            status: payload.status,
            progress_value: payload.progress_value,
            progress_max: payload.progress_max,
            progress_message: payload.progress_message,
          };

          const next =
            idx >= 0
              ? [
                  ...current.slice(0, idx),
                  updatedJob,
                  ...current.slice(idx + 1),
                ]
              : [...current, updatedJob];

          // Prevent memory leak: keep only the most recent jobs
          const trimmed =
            next.length > MAX_JOBS_IN_CACHE
              ? next.slice(-MAX_JOBS_IN_CACHE)
              : next;

          queryClient.setQueryData(keys, trimmed);
          LOG(
            "info",
            "Applied inline payload content to cache",
            payload.job_id,
          );
          return;
        }

        // progress_value is null/undefined -> refresh this job via API
        LOG(
          "info",
          "progress_value missing; fetching job from API",
          payload.job_id,
        );
        void api.system
          .jobs(payload.job_id)
          .then((resp: System.Jobs[] | undefined) => {
            const incomingJobs = isArray(resp) ? resp : [];
            if (isEmpty(incomingJobs)) {
              return;
            }
            const incoming = incomingJobs[0];

            const current = queryClient.getQueryData<System.Jobs[]>(keys) || [];

            const idx = current.findIndex((j) => j.job_id === incoming.job_id);
            const next =
              idx >= 0
                ? [
                    ...current.slice(0, idx),
                    { ...current[idx], ...incoming },
                    ...current.slice(idx + 1),
                  ]
                : [...current, incoming];

            // Prevent memory leak: keep only the most recent jobs
            const trimmed =
              next.length > MAX_JOBS_IN_CACHE
                ? next.slice(-MAX_JOBS_IN_CACHE)
                : next;

            queryClient.setQueryData(keys, trimmed);
          })
          .catch((e: unknown) => {
            LOG("warning", "Failed to fetch job update", payload.job_id, e);
          });
      });
    },
  },
];
