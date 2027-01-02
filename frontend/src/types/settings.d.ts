interface Settings {
  general: Settings.General;
  log: Settings.Log;
  proxy: Settings.Proxy;
  auth: Settings.Auth;
  subsync: Settings.Subsync;
  analytics: Settings.Analytic;
  sonarr: Settings.Sonarr;
  sportarr: Settings.Sportarr;
  radarr: Settings.Radarr;
  jellyfin: Settings.Jellyfin;
  backup: Settings.Backup;
  translator: Settings.Translator;
  // Anitcaptcha
  anticaptcha: Settings.Anticaptcha;
  deathbycaptcha: Settings.DeathByCaptche;
  captchaai: Settings.CaptchaAI;
  // Providers
  opensubtitlescom: Settings.OpenSubtitlesCom;
  addic7ed: Settings.Addic7ed;
  legendasdivx: Settings.Legandasdivx;
  xsubs: Settings.XSubs;
  assrt: Settings.Assrt;
  napisy24: Settings.Napisy24;
  betaseries: Settings.Betaseries;
  titlovi: Settings.Titlovi;
  ktuvit: Settings.Ktuvit;
  notifications: Settings.Notifications;
}

declare namespace Settings {
  interface General {
    adaptive_searching: boolean;
    adaptive_searching_delay: string;
    adaptive_searching_delta: string;
    anti_captcha_provider?: string;
    auto_update: boolean;
    base_url?: string;
    branch: string;
    chmod?: string;
    chmod_enabled: boolean;
    concurrent_jobs: number;
    days_to_upgrade_subs: number;
    debug: boolean;
    dont_notify_manual_actions: boolean;
    embedded_subs_show_desired: boolean;
    enabled_providers: string[];
    ignore_pgs_subs: boolean;
    ignore_vobsub_subs: boolean;
    instance_name: string;
    ip: string;
    allowed_hosts: string[];
    trusted_proxy: string[];
    language_equals: string[];
    multithreading: boolean;
    minimum_score: number;
    minimum_score_movie: number;
    minimum_score_sports: number;
    movie_default_enabled: boolean;
    movie_default_profile?: number;
    movie_default_workflow: number;
    league_default_enabled: boolean;
    league_default_profile?: number;
    league_default_workflow: number;
    serie_default_enabled: boolean;
    serie_default_profile?: number;
    serie_default_workflow: number;
    path_mappings: [string, string][];
    path_mappings_movie: [string, string][];
    path_mappings_sports: [string, string][];
    page_size: number;
    theme: string;
    port: number;
    upgrade_subs: boolean;
    postprocessing_cmd?: string;
    postprocessing_threshold: number;
    postprocessing_threshold_movie: number;
    remove_profile_tags: string[];
    single_language: boolean;
    subfolder: string;
    subfolder_custom?: string;
    subzero_mods?: string[];
    subzero_color_selection?: string;
    update_restart: boolean;
    upgrade_frequency: number;
    upgrade_manual: boolean;
    use_embedded_subs: boolean;
    use_postprocessing: boolean;
    use_postprocessing_threshold: boolean;
    use_postprocessing_threshold_movie: boolean;
    use_jellyfin: boolean;
    use_plex: boolean;
    use_radarr: boolean;
    use_scenename: boolean;
    use_sonarr: boolean;
    use_sportarr: boolean;
    utf8_encode: boolean;
    use_m49_language_tag: boolean;
    wanted_search_frequency: number;
    wanted_search_frequency_movie: number;
    use_external_webhook?: boolean;
    external_webhook_url?: string;
    external_webhook_username?: string;
    external_webhook_password?: string;
  }

  interface Log {
    include_filter: string;
    exclude_filter: string;
    ignore_case: boolean;
    use_regex: boolean;
  }

  interface Proxy {
    exclude: string[];
    type?: string;
    url?: string;
    port?: number;
    username?: string;
    password?: string;
  }

  interface Backup {
    folder: string;
    retention: number;
    frequency: string;
    day: number;
    hour: number;
  }

  interface Auth {
    type?: string;
    username?: string;
    password?: string;
    apikey: string;
    allow_iframe_embedding?: boolean;
    oidc_issuer?: string;
    oidc_client_id?: string;
    oidc_client_secret_file?: string;
    oidc_redirect_uri?: string;
    oidc_allowed_subjects?: string[];
  }

  interface Subsync {
    use_subsync: boolean;
    engine: string;
    lapse_path: string;
    lapse_url: string;
    use_subsync_threshold: boolean;
    subsync_threshold: number;
    use_subsync_movie_threshold: boolean;
    subsync_movie_threshold: number;
    debug: boolean;
    force_audio: boolean;
    use_original_language: boolean;
    auto_use_original_language: boolean;
    max_offset_seconds: number;
    no_fix_framerate: boolean;
    gss: boolean;
    quality_min_score: number;
    quality_max_offset_seconds: number;
    quality_max_framerate_deviation: number;
    concurrent_syncs: number;
  }

  interface Analytic {
    enabled: boolean;
  }

  interface Notifications {
    providers: NotificationInfo[];
  }

  interface NotificationInfo {
    enabled: boolean;
    name: string;
    url: string | null;
  }

  // Sonarr / Radarr
  type FullUpdateOptions = "Manually" | "Daily" | "Weekly";

  interface Sonarr {
    ip: string;
    port: number;
    base_url?: string;
    ssl: boolean;
    verify_ssl: boolean;
    apikey?: string;
    full_update: FullUpdateOptions;
    full_update_day: number;
    full_update_hour: number;
    only_monitored: boolean;
    series_sync: number;
    excluded_tags: string[];
    excluded_series_types: SonarrSeriesType[];
  }

  interface Sportarr {
    ip: string;
    port: number;
    base_url?: string;
    ssl: boolean;
    verify_ssl: boolean;
    apikey?: string;
    full_update: FullUpdateOptions;
    full_update_day: number;
    full_update_hour: number;
    only_monitored: boolean;
    leagues_sync: number;
    excluded_tags: string[];
    excluded_sports: string[];
    use_ffprobe_cache: boolean;
    sync_only_monitored_leagues: boolean;
    sync_only_monitored_events: boolean;
    http_timeout: number;
  }

  interface Radarr {
    ip: string;
    port: number;
    base_url?: string;
    ssl: boolean;
    verify_ssl: boolean;
    apikey?: string;
    full_update: FullUpdateOptions;
    full_update_day: number;
    full_update_hour: number;
    only_monitored: boolean;
    movies_sync: number;
    excluded_tags: string[];
  }

  interface Translator {
    default_score: number;
    gemini_keys: string[];
    gemini_model: string;
    gemini_batch_size: number;
    lingarr_url: string;
    lingarr_token: string;
    lingarr_timeout: number;
    openai_base_url: string;
    openai_model: string;
    openai_api_key: string;
    openai_batch_size: number;
    openai_timeout: number;
    translate_fallback_enabled: boolean;
    translate_fallback_source_language: string;
    translator_info: boolean;
    translator_type: string;
  }

  interface Plex {
    ip: string;
    port: number;
    apikey?: string;
    ssl?: boolean;
    verify_ssl?: boolean;
    set_movie_added?: boolean;
    set_episode_added?: boolean;
    movie_library?: string[];
    series_library?: string[];
    update_movie_library?: boolean;
    update_series_library?: boolean;
    use_autopulse?: boolean;
    autopulse_host?: string;
    autopulse_port?: number;
    autopulse_username?: string;
    autopulse_password?: string;
  }

  interface Jellyfin {
    url?: string;
    apikey?: string;
    verify_ssl: boolean;
  }

  interface Anticaptcha {
    anti_captcha_key?: string;
  }

  interface DeathByCaptche {
    username?: string;
    password?: string;
  }

  interface CaptchaAI {
    captchaai_key?: string;
  }

  // Providers

  interface BaseProvider {
    username?: string;
    password?: string;
  }

  interface OpenSubtitlesCom extends BaseProvider {
    use_hash: boolean;
  }

  interface Addic7ed extends BaseProvider {}

  interface Legandasdivx extends BaseProvider {
    skip_wrong_fps: boolean;
  }

  interface XSubs extends BaseProvider {}

  interface Napisy24 extends BaseProvider {}

  interface Titlovi extends BaseProvider {}

  interface Ktuvit {
    email?: string;
    hashed_password?: string;
  }

  interface Betaseries {
    token?: string;
  }

  interface Assrt {
    token?: string;
  }
}
