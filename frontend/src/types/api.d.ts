interface Badge {
  episodes: number;
  movies: number;
  sports: number;
  providers: number;
  status: number;
  sonarr_signalr: string;
  radarr_signalr: string;
  sportarr_sse: string;
  announcements: number;
}

declare namespace Workflow {
  type SourceType = "providers" | "embedded" | "whisper" | "existing";
  type TransformType = "translate" | "sync" | "mods" | "command";
  type Trigger = "scheduled" | "import" | "manual";
  type ScoreOperator = "lte" | "lt";
  type MediaType = "series" | "movie" | "sports";

  // "Run only if the score is at most X percent". null is no condition.
  interface ScoreCondition {
    // Also used for sports events.
    episode: number | null;
    movie: number | null;
    operator: ScoreOperator;
  }

  interface StepBase {
    id: string;
    required: boolean;
    maxScore: ScoreCondition;
  }

  interface TranslateStep extends StepBase {
    type: "translate";
    // code2 of the source language. null is the global fallback source.
    from: string | null;
    keepSource: boolean;
  }

  interface SyncStep extends StepBase {
    type: "sync";
  }

  interface ModsStep extends StepBase {
    type: "mods";
    // null is the globally selected modifications.
    mods: string[] | null;
  }

  interface CommandStep extends StepBase {
    type: "command";
    // null runs the command of the settings.
    command: string | null;
  }

  type Transform = TranslateStep | SyncStep | ModsStep | CommandStep;
  // A translation can only be a step of an attempt.
  type FinalStep = Exclude<Transform, TranslateStep>;

  interface AttemptDefinition {
    id: string;
    source: SourceType;
    // null is every language.
    languages: string[] | null;
    triggers: Trigger[];
    missingDays: number;
    transforms: Transform[];
  }

  interface Attempt extends AttemptDefinition {
    // Read-only, sent for the default workflow only. Refused in a definition.
    whisperLastResort?: boolean;
    onlyIfNoSourceFrom?: string | null;
  }

  // What the API receives to create or update a workflow.
  interface Definition {
    version: 1;
    name: string;
    tag: string | null;
    attempts: AttemptDefinition[];
    finalSteps: FinalStep[];
  }

  // Number of media using a workflow.
  type Usage = Record<MediaType, number>;

  // A workflow as the API sends it.
  interface Item extends Definition {
    // Only on the custom workflows of the list.
    usage?: Usage;
    workflowId: number;
    readOnly: boolean;
    attempts: Attempt[];
  }

  interface List {
    // Custom workflows only.
    data: Item[];
    // The read-only default workflow, as built for each media type.
    default: Record<MediaType, Item>;
  }

  interface Availability {
    available: boolean;
    // Why it is unavailable, as a sentence. null when available.
    reason: string | null;
  }

  interface Capabilities {
    sources: Record<SourceType, Availability>;
    transforms: Record<Exclude<TransformType, "translate">, Availability> & {
      // Availability of the translator. A step without its own source language
      // also needs the global one, null when unset.
      translate: Availability & { defaultSource: string | null };
    };
  }

  type ValidationErrorCode =
    | "invalid_json"
    | "unsupported_version"
    | "required"
    | "invalid_type"
    | "invalid_value"
    | "unknown_field"
    | "not_allowed"
    | "duplicate_id"
    | "duplicate_value";

  interface ValidationError {
    // Keys and list indices leading to the field, empty for the whole definition.
    path: (string | number)[];
    // Id of the innermost attempt or step containing the field.
    itemId: string | null;
    code: ValidationErrorCode;
    message: string;
  }

  // The attempt which obtained a subtitle, as recorded in history.
  interface AttemptSnapshot {
    id: string;
    source: SourceType;
  }
}

declare namespace Language {
  type CodeType = string;
  interface Server {
    code2: CodeType;
    code3: CodeType;
    name: string;
    enabled: boolean;
  }

  interface Info {
    code2: CodeType;
    name: string;
    hi?: boolean;
    forced?: boolean;
  }

  interface RawProfileItem {
    id: number;
    audio_exclude: PythonBoolean;
    audio_only_include: PythonBoolean;
    forced: PythonBoolean;
    hi: HiPreference;
    language: CodeType;
  }

  type ProfileItem = CamelCaseKeys<RawProfileItem>;

  type ProfileType = "enhanced";

  // Enhanced profiles: groups in priority order. The cutoff is a group id, 65535 (any group) or null.
  interface RawEnhancedGroup {
    id: number;
    operator: "AND" | "OR";
    items: RawProfileItem[];
  }

  interface RawProfile {
    name: string;
    profileId: number;
    cutoff: number | null;
    items: RawProfileItem[];
    mustContain: string[];
    mustNotContain: string[];
    originalFormat: boolean | null;
    tag: string | undefined;
    profileType: ProfileType;
    // Requirement groups. items is the flat list of every group's items.
    groups: RawEnhancedGroup[];
  }

  // What the settings endpoint receives. Enhanced profiles send their groups instead of a flat item list.
  interface RawProfileSubmission extends Omit<RawProfile, "items" | "groups"> {
    items: RawProfileItem[] | { groups: RawEnhancedGroup[] };
  }

  type Profile = CamelCaseKeys<RawProfile>;
  type EnhancedGroup = CamelCaseKeys<RawEnhancedGroup>;
}

interface RawSubtitle {
  code2: Language.CodeType;
  name: string;
  forced: boolean;
  hi: boolean;
  path: string | null | undefined; // TODO: FIX ME!!!!!!
  embedded_track_id: number | null | undefined; // TODO: FIX ME!!!!!!
  id: number;
}

type Subtitle = CamelCaseKeys<RawSubtitle>;

interface AudioTrack {
  stream: string;
  name: string;
  language: string;
}

interface RawSubtitleTrack {
  stream: string;
  name: string;
  language: string;
  forced: boolean;
  hearing_impaired: boolean;
}

type SubtitleTrack = CamelCaseKeys<RawSubtitleTrack>;

interface RawExternalSubtitle {
  name: string;
  path: string;
  language: string;
  forced: boolean;
  hearing_impaired: boolean;
}

type ExternalSubtitle = CamelCaseKeys<RawExternalSubtitle>;

interface PathType {
  path: string;
}

interface SubtitlePathType {
  subtitles_path: string;
}

interface MonitoredType {
  monitored: boolean;
}

interface RawSubtitleType {
  subtitles: RawSubtitle[];
}

type SubtitleType = CamelCaseKeys<RawSubtitleType>;

interface RawMissingSubtitleType {
  missing_subtitles: RawSubtitle[];
}

type MissingSubtitleType = CamelCaseKeys<RawMissingSubtitleType>;

interface SceneNameType {
  sceneName?: string;
}

interface TagType {
  tags: string[];
}

interface SeriesIdType {
  sonarrSeriesId: number;
}

type EpisodeIdType = SeriesIdType & {
  sonarrEpisodeId: number;
};

interface EpisodeTitleType {
  seriesTitle: string;
  episodeTitle: string;
}

interface MovieIdType {
  radarrId: number;
}

interface LeagueIdType {
  sportarrLeagueId: number;
}

// A sports event row is one playable file, so the id points at the part rather
// than at the Sportarr event.
type SportsEventIdType = LeagueIdType & {
  sportsEventId: number;
};

interface SportsEventTitleType {
  leagueTitle: string;
  eventTitle: string;
  partName?: string | null;
}

interface TitleType {
  title: string;
}

interface RawAudioLanguageType {
  audio_language: Language.Info[];
}

type AudioLanguageType = CamelCaseKeys<RawAudioLanguageType>;

interface ItemHistoryType {
  language: Language.Info;
  provider: string;
}

declare namespace Item {
  type RawBase = PathType &
    TitleType &
    TagType &
    MonitoredType &
    RawAudioLanguageType & {
      created_at_timestamp?: string | null;
      profileId: number | null;
      workflowId: number;
      fanart: string;
      overview: string;
      alternativeTitles: string[];
      poster: string;
    };

  type Base = CamelCaseKeys<RawBase>;

  // Sportarr leagues have no IMDb id and no release year.
  interface RawReleaseType {
    imdbId: string;
    year: string;
  }

  type RawSeries = RawBase &
    RawReleaseType &
    SeriesIdType & {
      episodeFileCount: number;
      episodeMissingCount: number;
      ended: boolean;
      lastAired: string;
      seriesType: SonarrSeriesType;
      tvdbId: number;
    };

  type Series = CamelCaseKeys<RawSeries>;

  type RawMovie = RawBase &
    RawReleaseType &
    MovieIdType &
    RawSubtitleType &
    RawMissingSubtitleType &
    SceneNameType;

  type Movie = CamelCaseKeys<RawMovie>;

  type RawEpisode = PathType &
    TitleType &
    MonitoredType &
    EpisodeIdType &
    RawSubtitleType &
    RawMissingSubtitleType &
    SceneNameType &
    RawAudioLanguageType & {
      season: number;
      episode: number;
    };

  type Episode = CamelCaseKeys<RawEpisode>;

  type RawSportsLeague = RawBase &
    LeagueIdType & {
      externalId: string;
      sport: string;
      sortTitle: string;
      episodeFileCount: number;
      episodeMissingCount: number;
    };

  type SportsLeague = CamelCaseKeys<RawSportsLeague>;

  type RawSportsEvent = PathType &
    TitleType &
    MonitoredType &
    SportsEventIdType &
    RawSubtitleType &
    RawMissingSubtitleType &
    SceneNameType &
    RawAudioLanguageType & {
      season: number;
      episode: number;
      partName?: string | null;
      partNumber?: number | null;
      broadcastDate?: string | null;
      // When Sportarr marked the file missing. Null while the file is on disk.
      missingSince?: string | null;
    };

  type SportsEvent = CamelCaseKeys<RawSportsEvent>;

  interface RawRefTracks {
    audio_tracks: AudioTrack[];
    embedded_subtitles_tracks: RawSubtitleTrack[];
    external_subtitles_tracks: RawExternalSubtitle[];
  }

  type RefTracks = CamelCaseKeys<RawRefTracks>;
}

declare namespace Wanted {
  type RawBase = TagType &
    SceneNameType & {
      missing_subtitles: RawSubtitle[];
    };

  type Base = CamelCaseKeys<RawBase>;

  type RawEpisode = RawBase &
    EpisodeIdType &
    EpisodeTitleType & {
      episode_number: string;
      seriesType: SonarrSeriesType;
    };

  type Episode = CamelCaseKeys<RawEpisode>;

  type RawSportsEvent = RawBase &
    SportsEventIdType &
    SportsEventTitleType & {
      sport: string;
    };

  type SportsEvent = CamelCaseKeys<RawSportsEvent>;

  type RawMovie = RawBase & MovieIdType & TitleType;

  type Movie = CamelCaseKeys<RawMovie>;
}

declare namespace Blacklist {
  type RawBase = ItemHistoryType & {
    parsed_timestamp: string;
    timestamp: string;
    subs_id: string;
  };

  type RawMovie = RawBase & MovieIdType & TitleType;

  type RawEpisode = RawBase &
    EpisodeTitleType &
    SeriesIdType & {
      episode_number: string;
    };

  type RawSportsEvent = RawBase & SportsEventIdType & SportsEventTitleType;

  type Base = CamelCaseKeys<RawBase>;
  type Movie = CamelCaseKeys<RawMovie>;
  type Episode = CamelCaseKeys<RawEpisode>;
  type SportsEvent = CamelCaseKeys<RawSportsEvent>;
}

declare namespace History {
  type RawBase = SubtitlePathType &
    TagType &
    MonitoredType &
    Partial<ItemHistoryType> & {
      action: number;
      blacklisted: boolean;
      score?: string;
      subs_id?: string;
      parsed_timestamp: string;
      timestamp: string;
      description: string;
      matches: string[];
      dont_matches: string[];
      workflowId: number | null;
      // null when the entry has no workflow or the workflow was deleted.
      workflowName: string | null;
      workflowAttempt: Workflow.AttemptSnapshot | null;
    };

  type RawUpgradableBase = RawBase & {
    upgradable: boolean;
  };

  type RawMovie = RawUpgradableBase & MovieIdType & TitleType;

  type RawEpisode = RawUpgradableBase &
    EpisodeIdType &
    EpisodeTitleType & {
      episode_number: string;
    };

  type RawSportsEvent = RawUpgradableBase &
    SportsEventIdType &
    SportsEventTitleType;

  type Base = CamelCaseKeys<RawBase>;
  type Movie = CamelCaseKeys<RawMovie>;
  type Episode = CamelCaseKeys<RawEpisode>;
  type SportsEvent = CamelCaseKeys<RawSportsEvent>;

  type StatItem = {
    count: number;
    date: string;
  };

  type Stat = {
    movies: StatItem[];
    series: StatItem[];
  };

  type TimeFrameOptions = "week" | "month" | "trimester" | "year";
  type ActionOptions = 1 | 2 | 3;
}

declare namespace Parameter {
  interface Range {
    start: number;
    length: number;
  }

  interface ListFilters {
    monitored?: boolean;
    missing?: boolean;
    profileId?: number;
    workflowId?: number;
    audioLanguage?: string;
    tags?: string[];
    ended?: boolean;
  }

  interface ListQuery extends Range {
    sortBy?: string;
    sortOrder?: "asc" | "desc";
    filters?: ListFilters;
  }

  // ListQuery without the paging fields, as managed by the filter/sort UI
  // state (URL params) and passed to the pagination hooks.
  type ListState = Omit<ListQuery, "start" | "length">;
}

declare namespace Plex {
  interface Pin {
    pinId: string;
    code: string;
    clientId: string;
    authUrl: string;
  }

  interface RawValidationResult {
    valid: boolean;
    auth_method?: string;
    username?: string;
    email?: string;
    error?: string;
    code?: string;
  }

  type ValidationResult = CamelCaseKeys<RawValidationResult>;

  interface PinCheckResult {
    authenticated: boolean;
    username?: string;
    email?: string;
    error?: string;
  }

  interface ServerConnection {
    uri: string;
    protocol: string;
    address: string;
    port: number;
    local: boolean;
    available?: boolean;
    latency?: number;
  }

  interface Server {
    name: string;
    machineIdentifier: string;
    connections: ServerConnection[];
    version: string;
    platform: string;
    device: string;
    bestConnection?: ServerConnection | null;
  }

  interface Library {
    key: string;
    title: string;
    type: string;
    count: number;
    agent: string;
    scanner: string;
    language: string;
    uuid: string;
    updatedAt: number;
    createdAt: number;
    locations: string[];
  }

  interface RawWebhookResult {
    success: boolean;
    message: string;
    webhook_url?: string;
    total_webhooks?: number;
  }

  type WebhookResult = CamelCaseKeys<RawWebhookResult>;

  interface WebhookInfo {
    url: string;
  }

  interface RawPlexPassSubscription {
    active: boolean;
    has_webhooks_feature: boolean;
    plan: string | null;
  }

  type PlexPassSubscription = CamelCaseKeys<RawPlexPassSubscription>;

  interface RawWebhookList {
    webhooks: WebhookInfo[];
    count: number;
    plexPassSubscription?: RawPlexPassSubscription;
  }

  type WebhookList = CamelCaseKeys<RawWebhookList>;

  interface AutopulseResult {
    success: boolean;
    message: string;
  }

  interface RawAutopulseConfig {
    config_yaml: string;
    server_name: string;
    rewrite_detected?: boolean;
    rewrite_suggestion?: string;
    template_info?: string;
  }

  type AutopulseConfig = CamelCaseKeys<RawAutopulseConfig>;

  interface AutopulseLibrary {
    key: string;
    title: string;
    type: string;
    locations: string[];
  }
}

interface RawSearchResultType {
  matches: string[];
  dont_matches: string[];
  language: string;
  forced: PythonBoolean;
  hearing_impaired: PythonBoolean;
  orig_score: number;
  provider: string;
  release_info: string[];
  score: number;
  score_without_hash: number;
  subtitle: unknown;
  uploader?: string;
  url?: string;
  original_format: PythonBoolean;
}

type SearchResultType = CamelCaseKeys<RawSearchResultType>;

interface ReleaseInfo {
  current: boolean;
  date: string;
  name: string;
  prerelease: boolean;
  body: string[];
}

interface SubtitleInfo {
  filename: string;
  episode: number;
  season: number;
}

declare namespace SubtitleContents {
  interface RawLineTime {
    hours: number;
    minutes: number;
    seconds: number;
    total_seconds: number;
    microseconds: number;
  }

  type LineTime = CamelCaseKeys<RawLineTime>;

  interface RawLine {
    index: number;
    content: string;
    proprietary: string;
    start: RawLineTime;
    end: RawLineTime;
    // duration: LineTime;
  }

  type Line = CamelCaseKeys<RawLine>;

  // interface Contents extends Array<Line> {}
}

type MediaSearchResult = Partial<SeriesIdType> &
  Partial<MovieIdType> & {
    title: string;
    year: string;
    poster: string;
  };

// A league has no release year, so the search sends its sport instead.
type LeagueSearchResult = LeagueIdType & {
  title: string;
  sport: string | null;
  poster: string | null;
};

type ItemSearchResult = MediaSearchResult | LeagueSearchResult;

type BackendError = {
  code: number;
  message: string;
};
