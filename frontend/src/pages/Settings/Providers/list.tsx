import { ReactNode } from "react";
import { Anchor } from "@mantine/core";
import { SelectorOption } from "@/components";

type Text = string | number;

type Input<T, N> = {
  type: N;
  key: string;
  defaultValue?: T;
  name?: string;
  description?: string;
  options?: SelectorOption<string>[];
  validation?: {
    rule: (value: string) => string | null;
  };
};

type AvailableInput =
  | Input<Text, "text">
  | Input<string, "password">
  | Input<boolean, "switch">
  | Input<string, "select">
  | Input<string, "testbutton">
  | Input<Text[], "chips">;

export interface ProviderInfo {
  key: string;
  name?: string;
  description?: string;
  // Extra information shown at the bottom of the provider/integration modal.
  // Accepts rich content (e.g. text with inline links).
  message?: ReactNode;
  // Key of an integration (from IntegrationList) this provider depends on.
  // When set, the provider modal warns if that integration is not configured.
  requiredIntegration?: string;
  inputs?: AvailableInput[];
}

export const logLevelOptions: SelectorOption<string>[] = [
  { label: "DEBUG", value: "DEBUG" },
  { label: "INFO", value: "INFO" },
  { label: "WARNING", value: "WARNING" },
  { label: "ERROR", value: "ERROR" },
  { label: "CRITICAL", value: "CRITICAL" },
];

export const ProviderList: Readonly<ProviderInfo[]> = [
  {
    key: "addic7ed",
    description: "Requires Anti-Captcha Provider or cookies",
    inputs: [
      {
        type: "text",
        key: "username",
      },
      {
        type: "password",
        key: "password",
      },
      {
        type: "text",
        key: "cookies",
        name: "Cookies, e.g., PHPSESSID=abc; wikisubtitlesuser=xyz; wikisubtitlespass=efg",
      },
      {
        type: "text",
        key: "user_agent",
        name: "User-Agent, e.g., Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:95.0) Gecko/20100101 Firefox/95.0",
      },
      {
        type: "switch",
        key: "vip",
        name: "VIP",
      },
    ],
  },
  {
    key: "altyazidb",
    name: "AltyaziDB",
    description: "Turkish Subtitles Provider",
    message: (
      <>
        An API key is required. It can be obtained on{" "}
        <Anchor
          href="https://altyazidb.com/"
          target="_blank"
          rel="noopener noreferrer"
        >
          AltyaziDB
        </Anchor>
        .
      </>
    ),
    inputs: [
      {
        type: "password",
        key: "api_key",
        name: "API Key",
      },
    ],
  },
  {
    key: "animekalesi",
    name: "AnimeKalesi",
    description: "Turkish Anime Series Subtitles Provider",
  },
  {
    key: "animetosho",
    name: "Anime Tosho",
    description:
      "Anime Tosho is a free, completely automated service which mirrors most torrents posted on TokyoTosho's anime category, Nyaa.si's English translated anime category and AniDex's anime category.",
    inputs: [
      {
        type: "text",
        key: "search_threshold",
        defaultValue: 6,
        name: "Search Threshold. Increase if you often cannot find subtitles for your Anime. Note that increasing the value will decrease the performance of the search for each Episode.",
      },
    ],
    requiredIntegration: "anidb",
  },
  {
    key: "animetosho_net",
    name: "AnimeTosho.net",
    description:
      "AnimeTosho.net is a free, completely automated service which mirrors most torrents posted on TokyoTosho's anime category, Nyaa.si's English translated anime category and AniDex's anime category.",
    requiredIntegration: "anidb",
  },
  {
    key: "tsukihime",
    name: "TsukiHime",
    description:
      "Anime subtitle tracks extracted from the releases indexed by TsukiHime.",
    requiredIntegration: "anidb",
  },
  {
    key: "animesubinfo",
    name: "AnimeSub.info",
    description: "Polish Anime Subtitles Provider",
  },
  {
    key: "avistaz",
    name: "AvistaZ",
    description:
      "avistaz.to - AvistaZ is an Asian torrent tracker for HD movies, TV shows and music",
    inputs: [
      {
        type: "text",
        key: "cookies",
        name: "Cookies, you must copy the whole value from your browser",
      },
      {
        type: "text",
        key: "user_agent",
        name: "User-Agent, e.g., Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:95.0) Gecko/20100101 Firefox/95.0",
      },
    ],
  },
  {
    key: "bayflix",
    name: "Bayflix",
    description: "Bulgarian Subtitles Provider",
  },
  {
    key: "assrt",
    description: "Chinese Subtitles Provider",
    inputs: [
      {
        type: "text",
        key: "token",
      },
    ],
  },
  {
    key: "betaseries",
    name: "BetaSeries",
    description: "French / English Provider for TV Shows Only",
    inputs: [
      {
        type: "text",
        key: "token",
        name: "API KEY",
      },
    ],
  },
  {
    key: "bsplayer",
    name: "BSplayer",
    description:
      "Provider removed from Bazarr because it was causing too many issues.\nIt will always return no subtitles.",
  },
  {
    key: "cinemaz",
    name: "CinemaZ",
    description:
      "cinemaz.to - CinemaZ is a private torrent tracker which is dedicated to little-known\nand cult films that you will not find on other popular torrent resources.",
    inputs: [
      {
        type: "text",
        key: "cookies",
        name: "Cookies, you must copy the whole value from your browser",
      },
      {
        type: "text",
        key: "user_agent",
        name: "User-Agent, e.g., Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:95.0) Gecko/20100101 Firefox/95.0",
      },
    ],
  },
  {
    key: "embeddedsubtitles",
    name: "Embedded Subtitles",
    description:
      "This provider extracts embedded subtitles from your media files. You must disable 'Treat Embedded Subtitles as Downloaded' in Settings -> Subtitles for this provider to work.",
    inputs: [
      {
        type: "chips",
        key: "included_codecs",
        name: "Allowed codecs (subrip, ass, webvtt, mov_text). Leave empty to allow all.",
        defaultValue: [],
      },
      {
        type: "text",
        key: "timeout",
        defaultValue: 600,
        name: "Extraction timeout in seconds",
      },
      {
        type: "switch",
        key: "hi_fallback",
        name: "Use HI subtitles as a fallback (don't enable this if you have a HI language profile)",
      },
      {
        type: "switch",
        key: "unknown_as_fallback",
        name: "Use subtitles with unknown info/language as fallback language",
      },
      {
        type: "text",
        key: "fallback_lang",
        name: "Fallback language",
        defaultValue: "en",
      },
      {
        type: "switch",
        key: "use_mediainfo",
        name: "Use mediainfo for language detection (detects region variants such as pt-BR that ffprobe may miss; requires the mediainfo binary)",
      },
      {
        type: "switch",
        key: "prefer_embedded",
        name: "Prefer embedded subtitles (search embedded tracks first and skip other providers for any language they satisfy)",
      },
    ],
    message:
      "Warning for cloud users: this provider needs to read the entire file in order to extract subtitles.",
  },
  {
    key: "subvault",
    name: "Subvault (Addic7ed proxy)",
    description: "Proxy for Addic7ed website. No need for login or cookies.",
  },
  {
    key: "greeksubs",
    name: "GreekSubs",
    description: "Greek Subtitles Provider",
  },
  {
    key: "greeksubtitles",
    name: "GreekSubtitles",
    description: "Greek Subtitles Provider",
  },
  {
    key: "hdbits",
    name: "HDBits.org",
    description: "Private Tracker Subtitles Provider",
    message:
      "You must have 2FA enabled and whitelist your IP if you are running from a server.",
    inputs: [
      {
        type: "text",
        key: "username",
      },
      {
        type: "password",
        key: "passkey",
        name: "Your profile's passkey",
      },
    ],
  },
  {
    key: "jimaku",
    name: "Jimaku.cc",
    description: "Japanese Subtitles Provider",
    message:
      "API key required. Subtitles stem from various sources and might have quality/timing issues.",
    requiredIntegration: "anidb",
    inputs: [
      {
        type: "password",
        key: "api_key",
        name: "API key",
      },
      {
        type: "switch",
        key: "enable_name_search_fallback",
        name: "Search by name if no AniList ID was determined (Less accurate, required for live action)",
      },
      {
        type: "switch",
        key: "enable_archives_download",
        name: "Also consider archives alongside uncompressed subtitles",
      },
      {
        type: "switch",
        key: "enable_ai_subs",
        name: "Download AI generated subtitles",
      },
    ],
  },
  { key: "hosszupuska", description: "Hungarian Subtitles Provider" },
  {
    key: "karagarga",
    name: "Karagarga.in",
    description: "Movie Subtitles Provider (Private Tracker)",
    inputs: [
      {
        type: "text",
        key: "username",
      },
      {
        type: "password",
        key: "password",
      },
      {
        type: "text",
        key: "f_username",
        name: "Forum username",
      },
      {
        type: "password",
        key: "f_password",
        name: "Forum password",
      },
    ],
  },
  {
    key: "ktuvit",
    name: "Ktuvit",
    description: "Hebrew Subtitles Provider",
    inputs: [
      {
        type: "text",
        key: "email",
      },
      {
        type: "text",
        key: "hashed_password",
        name: "Hashed Password",
      },
    ],
  },
  {
    key: "pipocas",
    name: "Pipocas.tv",
    description:
      "Portuguese / Brazilian / English / Spanish Subtitles Provider",
    inputs: [
      {
        type: "text",
        key: "username",
        name: "Username",
      },
      {
        type: "password",
        key: "password",
        name: "Password",
      },
    ],
  },
  {
    key: "legendasdivx",
    name: "LegendasDivx",
    description: "Brazilian / Portuguese Subtitles Provider",
    inputs: [
      {
        type: "text",
        key: "username",
      },
      {
        type: "password",
        key: "password",
      },
      { type: "switch", key: "skip_wrong_fps", name: "Skip Wrong FPS" },
    ],
  },
  {
    key: "legendasnet",
    name: "Legendas.net",
    description: "Brazilian Subtitles Provider",
    inputs: [
      {
        type: "text",
        key: "username",
      },
      {
        type: "password",
        key: "password",
      },
    ],
  },
  {
    key: "napiprojekt",
    description: "Polish Subtitles Provider",
    message:
      "Hash-only search is a temporary workaround for catalogue search failures. It searches only for subtitles matching your video file's fingerprint and may return fewer results. Subtitles visible on the NapiProjekt website may not appear in Bazarr. Author filters are ignored while enabled.",
    inputs: [
      {
        type: "switch",
        key: "hash_only",
        name: "Hash-only search",
      },
      {
        type: "switch",
        key: "only_authors",
        name: "Skip subtitles without authors or possibly AI generated",
      },
      {
        type: "switch",
        key: "only_real_names",
        name: "Download subtitles with real name authors only",
      },
    ],
  },
  {
    key: "napisy24",
    description: "Polish Subtitles Provider",
    message:
      "The provided credentials must have API access. Leave empty to use the defaults.",
    inputs: [
      {
        type: "text",
        key: "username",
      },
      {
        type: "password",
        key: "password",
      },
    ],
  },
  { key: "nekur", description: "Latvian Subtitles Provider" },
  {
    key: "opensubtitlescom",
    name: "OpenSubtitles.com",
    inputs: [
      {
        type: "text",
        key: "username",
        validation: {
          rule: (value: string) =>
            /^.\S+@\S+$/.test(value)
              ? "Invalid Username. Do not use your e-mail."
              : null,
        },
      },
      {
        type: "password",
        key: "password",
      },
      {
        type: "switch",
        key: "use_hash",
        name: "Use Hash",
      },
      {
        type: "switch",
        key: "include_ai_translated",
        name: "Include subtitles generated by opensubtitles.com's AI translation service in search results",
      },
      {
        type: "switch",
        key: "include_machine_translated",
        name: "Include subtitles machine translated by users in search results",
      },
    ],
  },
  {
    key: "prijevodionline",
    name: "Prijevodi Online",
    message:
      "API key required, in the form po_... Paid translations spend tokens from your account when downloaded.",
    inputs: [
      {
        type: "password",
        key: "api_key",
        name: "API key",
      },
      {
        type: "switch",
        key: "allow_paid_translations",
        name: "Allow paid translations (downloading one spends tokens from your account)",
      },
    ],
  },
  {
    key: "regielive",
    name: "RegieLive",
    description: "Romanian Subtitles Provider",
  },
  {
    key: "soustitreseu",
    name: "Sous-Titres.eu",
    description: "Mostly French Subtitles Provider",
  },
  {
    key: "subclub",
    name: "SubClub.eu",
    description: "Estonian Subtitles Provider",
  },
  {
    key: "subdl",
    name: "SubDL",
    inputs: [
      {
        type: "password",
        key: "api_key",
        name: "API key",
      },
      {
        type: "switch",
        key: "ai_translate",
        name: "AI-translate missing languages (requires SubDL Plus or Pro; also includes AI-translated subtitles in results)",
        defaultValue: false,
      },
      {
        type: "switch",
        key: "include_ai_translated",
        name: "Include AI-translated subtitles in search results",
        defaultValue: false,
      },
    ],
    message: (
      <>
        Everything above works on a free API key except AI translation. That one
        fills in languages nobody has uploaded yet, in about a minute, using the
        monthly translation quota that comes with{" "}
        <Anchor
          href="https://subdl.com/pro?ref=bazarr"
          target="_blank"
          rel="noopener noreferrer"
        >
          SubDL Plus or Pro
        </Anchor>
        . Leave it off on a free key — it has no effect there, and searches
        behave exactly as before.
      </>
    ),
  },
  {
    key: "subf2m",
    name: "subf2m.co",
    inputs: [
      {
        type: "switch",
        key: "verify_ssl",
        name: "Verify SSL",
        defaultValue: true,
      },
      {
        type: "text",
        key: "user_agent",
        name: "User-agent header",
      },
    ],
    message: "Make sure to use a unique and credible user agent.",
  },
  {
    key: "subhd",
    name: "SubHD",
    description: "Chinese Subtitles Provider (subhd.tv)",
    inputs: [
      {
        type: "text",
        key: "base_url",
        name: "Base URL",
        defaultValue: "https://subhd.tv",
      },
    ],
  },
  {
    key: "subsource",
    name: "subsource.net",
    message:
      "API key is  required. You can create your own API key on your Subsource profile page.",
    inputs: [
      {
        type: "password",
        key: "apikey",
        name: "API key",
      },
    ],
  },
  {
    key: "subsarr",
    name: "Subsarr",
    description:
      "Self-hosted Subscene subtitle provider. (requires slimcdk/subsarr https://github.com/slimcdk/subsarr)",
    inputs: [
      {
        type: "text",
        key: "base_url",
        name: "Base URL",
      },
    ],
  },
  {
    key: "subsdump",
    name: "SubsDump",
    description:
      "Connect Bazarr to a self-hosted SubsDump instance for fast subtitle search and downloads from your local Subscene archive.",
    message: (
      <Anchor
        href="https://github.com/D3lphi3r/SubsDump"
        target="_blank"
        rel="noopener noreferrer"
      >
        SubsDump project
      </Anchor>
    ),
    inputs: [
      {
        type: "text",
        key: "base_url",
        name: "Base URL",
      },
      {
        type: "password",
        key: "api_key",
        name: "API Key (optional)",
      },
    ],
  },
  {
    key: "subsland",
    name: "Subsland",
    description: "Bulgarian Subtitles Provider",
    message: (
      <>
        Downloads need a logged-in session, and the login form has a captcha, so
        Bazarr uses the session cookies of your browser:
        <br />
        1. Log in at{" "}
        <Anchor
          href="https://subsland.com/login"
          target="_blank"
          rel="noopener noreferrer"
        >
          subsland.com
        </Anchor>{" "}
        in your browser.
        <br />
        2. Press F12, open the Network tab, reload the page and select the first
        request.
        <br />
        3. Under Request Headers, copy the whole value of the Cookie header and
        paste it above.
        <br />
        Only the uid and pass cookies are used, the rest is ignored. They give
        access to your account like a password: do not share them. When they
        expire, Subsland is paused until you log in again and paste the new
        value.
      </>
    ),
    inputs: [
      {
        type: "text",
        key: "cookies",
        name: "Cookies, you must copy the whole value from your browser",
      },
    ],
  },
  {
    key: "subssabbz",
    name: "Subs.sab.bz",
    description: "Bulgarian Subtitles Provider",
  },
  {
    key: "subs4free",
    name: "Subs4Free",
    description:
      "Greek Subtitles Provider (movies only).\nRequires FlareSolverr to be enabled for this provider.",
  },
  { key: "subscenter", description: "Hebrew Subtitles Provider" },
  {
    key: "subsro",
    name: "Subs.ro",
    description: "Romanian Subtitles Provider",
    message:
      "API key required. Get your key from Subs.ro website: https://subs.ro/api",
    inputs: [
      {
        type: "text",
        key: "api_key",
        name: "API Key",
      },
    ],
  },
  {
    key: "subsunacs",
    name: "Subsunacs.net",
    description: "Bulgarian Subtitles Provider",
  },
  { key: "subsynchro", description: "French Subtitles Provider" },
  {
    key: "subtis",
    name: "Subtis",
    description: "Spanish Subtitles Provider for Movies",
    message: "No configuration required. Spanish subtitles only.",
  },
  {
    key: "subtitrarinoi",
    name: "Subtitrari-noi.ro",
    description: "Romanian Subtitles Provider",
  },
  {
    key: "subtitriid",
    name: "subtitri.id.lv",
    description: "Latvian Subtitles Provider",
  },
  {
    key: "subtitulamostv",
    name: "Subtitulamos.tv",
    description: "Spanish Subtitles Provider",
  },
  {
    key: "subx",
    name: "SubX",
    description:
      "SubX API is a search and download API for Subdivx, a LatAm Spanish / Spanish Subtitles Provider",
    message:
      "API key required. Get your key from SubX website: https://subx-api.duckdns.org/",
    inputs: [
      {
        type: "text",
        key: "api_key",
        name: "API Key",
      },
    ],
  },
  {
    key: "subtitlecat",
    name: "Subtitle Cat",
    description: "Multi-language Subtitles Provider",
    inputs: [
      {
        type: "switch",
        key: "include_machine_translated",
        name: "Include subtitles machine translated by SubtitleCat in search results",
      },
    ],
  },
  { key: "supersubtitles" },
  {
    key: "titlovi",
    inputs: [
      {
        type: "text",
        key: "username",
      },
      {
        type: "password",
        key: "password",
      },
    ],
  },
  {
    key: "titrari",
    name: "Titrari.ro",
    description: "Mostly Romanian Subtitles Provider",
  },
  {
    key: "titulky",
    name: "Titulky.com",
    description: "CZ/SK Subtitles Provider. Available only with VIP.",
    inputs: [
      {
        type: "text",
        key: "username",
      },
      {
        type: "password",
        key: "password",
      },
      {
        type: "switch",
        key: "approved_only",
        name: "Skip unapproved subtitles",
      },
      {
        type: "switch",
        key: "skip_wrong_fps",
        name: "Skip subtitles with mismatched fps to video's",
      },
    ],
  },
  {
    key: "turkcealtyaziorg",
    name: "Turkcealtyazi.org",
    description: "Turkish Subtitles Provider",
    message:
      "For requests coming from outside of Turkey, cookies and user agent are required. Especially cf_clearance cookie.",
    inputs: [
      {
        type: "text",
        key: "cookies",
        name: "Cookies, e.g., PHPSESSID=abc; wikisubtitlesuser=xyz; wikisubtitlespass=efg",
      },
      {
        type: "text",
        key: "user_agent",
        name: "User-Agent, e.g., Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:95.0) Gecko/20100101 Firefox/95.0",
      },
    ],
  },
  { key: "tvsubtitles", name: "TVSubtitles" },
  {
    key: "whisperai",
    name: "Whisper",
    description: "AI Generated Subtitles powered by Whisper",
    inputs: [
      {
        type: "text",
        key: "endpoint",
        defaultValue: "http://127.0.0.1:9000",
        name: "Whisper ASR Docker Endpoint",
      },
      {
        type: "text",
        key: "response",
        defaultValue: 5,
        name: "Connection/response timeout in seconds",
      },
      {
        type: "text",
        key: "timeout",
        defaultValue: 3600,
        name: "Transcription/translation timeout in seconds",
      },
      {
        type: "text",
        key: "detect_seconds",
        defaultValue: 300,
        name: "Language detection audio window in seconds",
      },
      {
        type: "select",
        key: "loglevel",
        name: "Logging level",
        options: logLevelOptions,
      },
      {
        type: "switch",
        key: "pass_video_name",
        name: "Pass video filename to Whisper (for logging)",
        defaultValue: false,
      },
      {
        type: "testbutton",
        key: "whisperai",
        name: "Test Connection button",
      },
    ],
  },
  { key: "wizdom", description: "Wizdom.xyz Subtitles Provider" },
  {
    key: "xsubs",
    name: "XSubs",
    description: "Greek Subtitles Provider",
    inputs: [
      {
        type: "text",
        key: "username",
      },
      {
        type: "password",
        key: "password",
      },
    ],
  },
  { key: "yifysubtitles", name: "YIFY Subtitles" },
  {
    key: "vladoonmooo",
    name: "Vladoon Mooo",
    description: "Bulgarian Subtitles Provider",
  },
  {
    key: "zimuku",
    name: "Zimuku",
    description:
      "Chinese Subtitles Provider.\nRequires Anti-Captcha Provider to solve numeric captchas for each search and download.",
  },
];

export const IntegrationList: Readonly<ProviderInfo[]> = [
  {
    key: "anidb",
    name: "AniDB",
    description:
      "AniDB is non-profit database of anime information that is freely open to the public.",
    message: (
      <>
        Register an API client on{" "}
        <Anchor
          href="https://anidb.net/software/add"
          target="_blank"
          rel="noopener noreferrer"
        >
          AniDB
        </Anchor>{" "}
        to obtain the API Client name and version below.
      </>
    ),
    inputs: [
      {
        type: "text",
        key: "api_client",
        name: "API Client",
      },
      {
        type: "text",
        key: "api_client_ver",
        name: "API Client Version",
      },
    ],
  },
];
