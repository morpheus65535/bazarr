export enum QueryKeys {
  Movies = "movies",
  Episodes = "episodes",
  Series = "series",
  SportsLeagues = "sports-leagues",
  SportsEvents = "sports-events",
  Badges = "badges",
  FileSystem = "file-system",
  System = "system",
  Settings = "settings",
  Subtitles = "subtitles",
  Contents = "contents",
  Providers = "providers",
  Languages = "languages",
  LanguagesProfiles = "languages-profiles",
  Tags = "tags",
  Workflows = "workflows",
  Capabilities = "capabilities",
  Blacklist = "blacklist",
  Search = "search",
  Actions = "actions",
  Announcements = "announcements",
  Tasks = "tasks",
  Jobs = "jobs",
  Backups = "backups",
  Logs = "logs",
  Infos = "infos",
  History = "history",
  Wanted = "wanted",
  Range = "range",
  All = "all",
  Plex = "plex",
  Jellyfin = "jellyfin",
}

export const episodeListQueryKey = (seriesId: number) =>
  [QueryKeys.Series, seriesId, QueryKeys.Episodes, QueryKeys.All] as const;

export const historyQueryKeys = {
  episodes: [QueryKeys.Series, QueryKeys.Episodes, QueryKeys.History] as const,
  movies: [QueryKeys.Movies, QueryKeys.History] as const,
};

export const subtitleContentsQueryKeys = {
  root: [QueryKeys.Subtitles, QueryKeys.Contents] as const,
  media: (mediaType: FormType.SubtitleActionTarget["type"], mediaId: number) =>
    [...subtitleContentsQueryKeys.root, mediaType, mediaId] as const,
  file: (
    mediaType: FormType.SubtitleActionTarget["type"],
    mediaId: number,
    path: string,
  ) => [...subtitleContentsQueryKeys.media(mediaType, mediaId), path] as const,
};
