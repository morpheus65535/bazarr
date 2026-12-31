declare namespace FormType {
  // Each list is aligned with id. Omit one to leave it unchanged.
  interface ModifyItem {
    id: number[];
    profileId?: (number | null)[];
    workflowId?: number[];
  }

  type SeriesAction = OneSeriesAction | SearchWantedAction;

  type SportsLeagueAction = OneSportsLeagueAction | SearchWantedAction;

  type MoviesAction = OneMovieAction | SearchWantedAction;

  interface OneMovieAction {
    action: "search-missing" | "scan-disk" | "sync";
    radarrId: number;
  }

  interface OneSeriesAction {
    action: "search-missing" | "scan-disk" | "sync";
    seriesId: number;
  }

  interface OneSportsLeagueAction {
    action: "search-missing" | "scan-disk" | "sync";
    leagueId: number;
  }

  interface SearchWantedAction {
    action: "search-wanted";
  }

  interface Subtitle {
    language: string;
    hi: boolean;
    forced: boolean;
  }

  interface UploadSubtitle extends Subtitle {
    file: File;
  }

  interface DeleteSubtitle extends Subtitle {
    path: string;
  }

  type SubtitleActionTarget = { id: number } & (
    { type: "episode"; seriesId: number } | { type: "movie"; seriesId?: never }
  );

  type ModifySubtitle = SubtitleActionTarget & {
    subtitlesId: number;
    language: string;
    path: string | null;
    mediaTitle?: string;
    forced?: PythonBoolean;
    hi?: PythonBoolean;
    originalFormat?: PythonBoolean;
    overwrite?: PythonBoolean;
    reference?: string;
    maxOffsetSeconds?: string;
    noFixFramerate?: PythonBoolean;
    gss?: PythonBoolean;
    qualityMinScore?: string;
    qualityMaxOffsetSeconds?: string;
    qualityMaxFramerateDev?: string;
  };

  interface DownloadSeries {
    episodePath: string;
    sceneName?: string;
    language: string;
    hi: boolean;
    forced: boolean;
    sonarrSeriesId: number;
    sonarrEpisodeId: number;
    title: string;
  }

  interface AddBlacklist {
    provider: string;
    subsId: string;
    language: Language.CodeType;
    subtitlesPath: string;
  }

  interface DeleteBlacklist {
    provider: string;
    subsId: string;
  }

  interface ManualDownload {
    language: string;
    hi: PythonBoolean;
    forced: PythonBoolean;
    provider: string;
    subtitle: unknown;
    originalFormat: PythonBoolean;
  }

  interface AddAnnouncementsDismiss {
    hash: number;
  }

  interface PlexSelectServer {
    machineIdentifier: string;
    name: string;
    uri: string;
    local: boolean;
    connections?: string[];
  }
}
