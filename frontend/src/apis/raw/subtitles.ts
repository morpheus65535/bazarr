import { isAxiosError } from "axios";
import { camelCaseKeys, snakeCaseKeys } from "@/utilities/case";
import BaseApi from "./base";
import client from "./client";

// Status and code of the response telling that extracting an embedded track would replace an existing file.
const SUBTITLES_EXIST_STATUS = 412;
const SUBTITLES_EXIST_CODE = "subtitles_exist";

// Actions extracting an embedded track, which the server refuses when the file to write already exists.
const extractingActions = new Set(["extract", "translate"]);

interface SubtitlesExistBody {
  code: typeof SUBTITLES_EXIST_CODE;
  name: string;
  path: string;
}

const isSubtitlesExistBody = (data: unknown): data is SubtitlesExistBody =>
  typeof data === "object" &&
  data !== null &&
  (data as Record<string, unknown>).code === SUBTITLES_EXIST_CODE &&
  typeof (data as Record<string, unknown>).name === "string";

/**
 * Thrown when an action would replace an existing subtitles file: send it again with `overwrite` to replace it.
 */
export class SubtitlesExistError extends Error {
  readonly fileName: string;
  readonly path: string;

  constructor({ name, path }: SubtitlesExistBody) {
    super(`${name} already exists`);
    this.name = "SubtitlesExistError";
    this.fileName = name;
    this.path = path;
  }
}

class SubtitlesApi extends BaseApi {
  constructor() {
    super("/subtitles");
  }

  async getRefTracksByEpisodeId(
    subtitlesPath: string,
    sonarrEpisodeId: number,
  ) {
    const response = await this.get<DataWrapper<Item.RawRefTracks>>("", {
      subtitlesPath,
      sonarrEpisodeId,
    });
    return camelCaseKeys(response.data);
  }

  async getRefTracksByMovieId(
    subtitlesPath: string,
    radarrMovieId?: number | undefined,
  ) {
    const response = await this.get<DataWrapper<Item.RawRefTracks>>("", {
      subtitlesPath,
      radarrMovieId,
    });
    return camelCaseKeys(response.data);
  }

  async info(names: string[]) {
    const response = await this.get<DataWrapper<SubtitleInfo[]>>(`/info`, {
      filenames: names,
    });
    return response.data;
  }

  /**
   * Applies an action to a subtitles file.
   *
   * @returns The resulting subtitles path when the action renamed or rewrote the file (mods), otherwise undefined.
   * @throws SubtitlesExistError when extracting an embedded track would replace an existing file.
   */
  async modify(
    action: string,
    form: FormType.ModifySubtitle,
  ): Promise<string | undefined> {
    const payload = snakeCaseKeys(form);
    const cleaned = Object.fromEntries(
      Object.entries(payload)
        .filter(([, value]) => value != null)
        .filter(([key]) => key !== "media_title" && key !== "series_id"),
    );
    const extracting = extractingActions.has(action);
    const response = await this.patch<{ path?: string } | "">(
      "",
      cleaned,
      { action },
      extracting ? { silentErrorStatuses: [SUBTITLES_EXIST_STATUS] } : {},
    ).catch((error: unknown) => {
      if (
        !extracting ||
        !isAxiosError(error) ||
        error.response?.status !== SUBTITLES_EXIST_STATUS
      ) {
        throw error;
      }
      if (isSubtitlesExistBody(error.response.data)) {
        throw new SubtitlesExistError(error.response.data);
      }
      // Not the expected body: report it as any other error.
      client.handleError({
        code: SUBTITLES_EXIST_STATUS,
        message: error.message,
      });
      throw error;
    });
    return typeof response.data === "object" && response.data !== null
      ? response.data.path
      : undefined;
  }

  async contents(subtitlePath: string) {
    const response = await this.get<DataWrapper<SubtitleContents.RawLine[]>>(
      "/contents",
      {
        subtitlePath,
      },
    );
    return response.data.map((line) => camelCaseKeys(line));
  }
}

const subtitlesApi = new SubtitlesApi();
export default subtitlesApi;
