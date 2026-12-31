import {
  skipToken,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryKey,
} from "@tanstack/react-query";
import {
  episodeListQueryKey,
  QueryKeys,
  subtitleContentsQueryKeys,
} from "@/apis/queries/keys";
import {
  beginMediaEdit,
  getMediaRefreshRevision,
} from "@/apis/queries/mediaRefresh";
import api from "@/apis/raw";
import { SubtitlesExistError } from "@/apis/raw/subtitles";
import { confirmReplace } from "@/modules/modals/confirmReplace";

const queuedSubtitleActions = new Set(["sync", "translate", "extract"]);

// Maps a subtitles path to the path a mod renamed it to (e.g. .eng.srt to .en.srt). Queued tasks capture their
// form when they are created, so they resolve paths through this map when they run.
const renamedSubtitlesPaths = new Map<string, string>();

const resolveRenamedPath = (
  path: string,
  visited: Set<string> = new Set(),
): string => {
  const renamed = renamedSubtitlesPaths.get(path);
  if (renamed === undefined || visited.has(path)) {
    return path;
  }
  visited.add(path);
  return resolveRenamedPath(renamed, visited);
};

const resolveForm = (form: FormType.ModifySubtitle): FormType.ModifySubtitle =>
  form.path ? { ...form, path: resolveRenamedPath(form.path) } : form;

interface SubtitleAction {
  action: string;
  form: FormType.ModifySubtitle;
}

/** Whether the action was sent, or cancelled because the user chose not to replace an existing file. */
export type SubtitleActionResult = "sent" | "cancelled";

// Sends an action; when it would replace an existing subtitles file (extraction of an embedded track), asks the
// user first and sends it again with the overwrite flag only if they choose Replace.
const modifyConfirmingReplace = async (
  action: string,
  form: FormType.ModifySubtitle,
): Promise<{ result: SubtitleActionResult; renamedPath?: string }> => {
  try {
    return {
      result: "sent",
      renamedPath: await api.subtitles.modify(action, form),
    };
  } catch (error) {
    if (!(error instanceof SubtitlesExistError)) {
      throw error;
    }
    if (!(await confirmReplace(error.fileName))) {
      return { result: "cancelled" };
    }
    return {
      result: "sent",
      renamedPath: await api.subtitles.modify(action, {
        ...form,
        overwrite: "True",
      }),
    };
  }
};

export const useSubtitleAction = () => {
  const client = useQueryClient();
  return useMutation({
    mutationKey: [QueryKeys.Subtitles],
    mutationFn: async ({
      action,
      form: staleForm,
    }: SubtitleAction): Promise<SubtitleActionResult> => {
      const form = resolveForm(staleForm);
      const { result, renamedPath } = await modifyConfirmingReplace(
        action,
        form,
      );
      if (form.path && renamedPath && renamedPath !== form.path) {
        renamedSubtitlesPaths.set(form.path, renamedPath);
      }
      return result;
    },

    onMutate: ({ action, form: staleForm }) => {
      // Queued actions publish media updates after the job changes the subtitles.
      if (queuedSubtitleActions.has(action)) {
        return;
      }

      const form = resolveForm(staleForm);
      const mediaQueryKey =
        form.type === "episode"
          ? episodeListQueryKey(form.seriesId)
          : [QueryKeys.Movies, form.id];
      const queryKeys: QueryKey[] = [mediaQueryKey];
      if (form.path) {
        queryKeys.push(
          subtitleContentsQueryKeys.file(form.type, form.id, form.path),
        );
      }

      const relatedQueries =
        form.type === "movie"
          ? [{ queryKey: [QueryKeys.Movies, form.id, QueryKeys.Subtitles] }]
          : [];
      return beginMediaEdit(client, queryKeys, relatedQueries);
    },
    onSettled: (_response, error, _action, finishMediaEdit) => {
      finishMediaEdit?.(error === null);
    },
  });
};

export const useEpisodeSubtitleModification = () => {
  const client = useQueryClient();

  interface Param<T> {
    seriesId: number;
    episodeId: number;
    form: T;
  }

  const download = useMutation({
    mutationKey: [QueryKeys.Subtitles, QueryKeys.Episodes],

    mutationFn: (param: Param<FormType.Subtitle>) =>
      api.episodes.downloadSubtitles(
        param.seriesId,
        param.episodeId,
        param.form,
      ),

    onSuccess: (_, param) => {
      client.invalidateQueries({
        queryKey: [QueryKeys.Series, param.seriesId],
      });
    },
  });

  const remove = useMutation({
    mutationKey: [QueryKeys.Subtitles, QueryKeys.Episodes],

    mutationFn: (param: Param<FormType.DeleteSubtitle>) =>
      api.episodes.deleteSubtitles(param.seriesId, param.episodeId, param.form),

    onSuccess: (_, param) => {
      client.invalidateQueries({
        queryKey: [QueryKeys.Series, param.seriesId],
      });
    },
  });

  const upload = useMutation({
    mutationKey: [QueryKeys.Subtitles, QueryKeys.Episodes],

    mutationFn: (param: Param<FormType.UploadSubtitle>) =>
      api.episodes.uploadSubtitles(param.seriesId, param.episodeId, param.form),

    onSuccess: (_, { seriesId }) => {
      client.invalidateQueries({
        queryKey: [QueryKeys.Series, seriesId],
      });
    },
  });

  return { download, remove, upload };
};

export const useSportsSubtitleModification = () => {
  const client = useQueryClient();

  interface Param<T> {
    leagueId: number;
    eventId: number;
    form: T;
  }

  const invalidate = (leagueId: number) => {
    void client.invalidateQueries({
      queryKey: [QueryKeys.SportsLeagues, leagueId],
    });
  };

  const download = useMutation({
    mutationKey: [QueryKeys.Subtitles, QueryKeys.SportsEvents],

    mutationFn: (param: Param<FormType.Subtitle>) =>
      api.sports.downloadSubtitles(param.leagueId, param.eventId, param.form),

    onSuccess: (_, param) => invalidate(param.leagueId),
  });

  const remove = useMutation({
    mutationKey: [QueryKeys.Subtitles, QueryKeys.SportsEvents],

    mutationFn: (param: Param<FormType.DeleteSubtitle>) =>
      api.sports.deleteSubtitles(param.leagueId, param.eventId, param.form),

    onSuccess: (_, param) => invalidate(param.leagueId),
  });

  const upload = useMutation({
    mutationKey: [QueryKeys.Subtitles, QueryKeys.SportsEvents],

    mutationFn: (param: Param<FormType.UploadSubtitle>) =>
      api.sports.uploadSubtitles(param.leagueId, param.eventId, param.form),

    onSuccess: (_, { leagueId }) => invalidate(leagueId),
  });

  return { download, remove, upload };
};

export const useMovieSubtitleModification = () => {
  const client = useQueryClient();

  interface Param<T> {
    radarrId: number;
    form: T;
  }

  const download = useMutation({
    mutationKey: [QueryKeys.Subtitles, QueryKeys.Movies],

    mutationFn: (param: Param<FormType.Subtitle>) =>
      api.movies.downloadSubtitles(param.radarrId, param.form),

    onSuccess: (_, param) => {
      client.invalidateQueries({
        queryKey: [QueryKeys.Movies, param.radarrId],
      });
    },
  });

  const remove = useMutation({
    mutationKey: [QueryKeys.Subtitles, QueryKeys.Movies],

    mutationFn: (param: Param<FormType.DeleteSubtitle>) =>
      api.movies.deleteSubtitles(param.radarrId, param.form),

    onSuccess: (_, param) => {
      client.invalidateQueries({
        queryKey: [QueryKeys.Movies, param.radarrId],
      });
    },
  });

  const upload = useMutation({
    mutationKey: [QueryKeys.Subtitles, QueryKeys.Movies],

    mutationFn: (param: Param<FormType.UploadSubtitle>) =>
      api.movies.uploadSubtitles(param.radarrId, param.form),

    onSuccess: (_, { radarrId }) => {
      client.invalidateQueries({
        queryKey: [QueryKeys.Movies, radarrId],
      });
    },
  });

  return { download, remove, upload };
};

export const useSubtitleInfos = (names: string[]) =>
  useQuery({
    queryKey: [QueryKeys.Subtitles, QueryKeys.Infos, names],

    queryFn: () => api.subtitles.info(names),
  });

export const useSubtitleContents = (
  selection?: Pick<FormType.ModifySubtitle, "type" | "id" | "path">,
) => {
  const client = useQueryClient();
  const subtitlePath = selection?.path;
  const queryKey =
    selection && subtitlePath
      ? subtitleContentsQueryKeys.file(
          selection.type,
          selection.id,
          subtitlePath,
        )
      : subtitleContentsQueryKeys.root;

  const query = useQuery({
    queryKey,
    queryFn: subtitlePath
      ? async () => {
          const revision = getMediaRefreshRevision(client, queryKey);
          const contents = await api.subtitles.contents(subtitlePath);
          return { contents, revision };
        }
      : skipToken,
    placeholderData: undefined,
    staleTime: Infinity,
    refetchOnMount: "always",
  });

  return {
    query,
    isCurrentRevision: () =>
      query.data?.revision === getMediaRefreshRevision(client, queryKey),
  };
};

export const useRefTracksByEpisodeId = (
  subtitlesPath: string,
  sonarrEpisodeId: number,
  isEpisode: boolean,
) =>
  useQuery({
    queryKey: [
      QueryKeys.Episodes,
      sonarrEpisodeId,
      QueryKeys.Subtitles,
      subtitlesPath,
    ],
    queryFn: () =>
      api.subtitles.getRefTracksByEpisodeId(subtitlesPath, sonarrEpisodeId),
    enabled: isEpisode,
  });

export const useRefTracksByMovieId = (
  subtitlesPath: string,
  radarrMovieId: number,
  isMovie: boolean,
) =>
  useQuery({
    queryKey: [
      QueryKeys.Movies,
      radarrMovieId,
      QueryKeys.Subtitles,
      subtitlesPath,
    ],
    queryFn: () =>
      api.subtitles.getRefTracksByMovieId(subtitlesPath, radarrMovieId),
    enabled: isMovie,
  });
