import { QueryClient, QueryObserver } from "@tanstack/react-query";
import {
  episodeListQueryKey,
  QueryKeys,
  subtitleContentsQueryKeys,
} from "./keys";
import { beginMediaEdit, scheduleMediaRefresh } from "./mediaRefresh";

const previewKey = subtitleContentsQueryKeys.file(
  "episode",
  72,
  "/subtitles/episode.srt",
);

describe("media refresh", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it.each([
    { scenario: "a cached preview", isPreviewCached: true },
    { scenario: "an initial preview", isPreviewCached: false },
  ])(
    "discards a pre-update read for $scenario",
    async ({ isPreviewCached }) => {
      const client = new QueryClient({
        defaultOptions: {
          queries: { gcTime: Infinity, networkMode: "always" },
        },
      });
      if (isPreviewCached) {
        client.setQueryData(previewKey, "Cached subtitles");
      }

      const oldRead = Promise.withResolvers<string>();
      const freshRead = Promise.withResolvers<string>();
      const readPreview = vi
        .fn<() => Promise<string>>()
        .mockReturnValueOnce(oldRead.promise)
        .mockReturnValueOnce(freshRead.promise);
      const observer = new QueryObserver(client, {
        queryKey: previewKey,
        queryFn: readPreview,
        refetchOnMount: "always",
        staleTime: Infinity,
      });
      const unsubscribe = observer.subscribe(() => undefined);
      expect(readPreview).toHaveBeenCalledTimes(1);

      scheduleMediaRefresh(client, { queryKey: previewKey });
      if (isPreviewCached) {
        oldRead.resolve("Obsolete subtitles");
        await vi.advanceTimersByTimeAsync(0);
        expect(observer.getCurrentResult()).toMatchObject({
          data: "Cached subtitles",
          isStale: true,
        });
      }

      await vi.runOnlyPendingTimersAsync();
      expect(readPreview).toHaveBeenCalledTimes(2);
      oldRead.resolve("Obsolete subtitles");
      await vi.advanceTimersByTimeAsync(0);
      expect(observer.getCurrentResult().isStale).toBe(true);

      freshRead.resolve("Updated subtitles");
      await vi.advanceTimersByTimeAsync(0);
      expect(observer.getCurrentResult()).toMatchObject({
        data: "Updated subtitles",
        isStale: false,
      });
      unsubscribe();
      client.clear();
    },
  );

  it("shows the first episode list during a scan and refetches it once after updates", async () => {
    const client = new QueryClient({
      defaultOptions: {
        queries: { gcTime: Infinity, networkMode: "always" },
      },
    });
    const seriesId = 33;
    const episodeListKey = episodeListQueryKey(seriesId);
    const firstRead = Promise.withResolvers<string[]>();
    const trailingRead = Promise.withResolvers<string[]>();
    const readEpisodes = vi
      .fn<() => Promise<string[]>>()
      .mockReturnValueOnce(firstRead.promise)
      .mockReturnValueOnce(trailingRead.promise);
    const observer = new QueryObserver(client, {
      queryKey: episodeListKey,
      queryFn: readEpisodes,
      staleTime: Infinity,
    });
    const unsubscribe = observer.subscribe(() => undefined);

    for (const _update of [1, 2, 3]) {
      scheduleMediaRefresh(client, { queryKey: [QueryKeys.Series, seriesId] });
      await vi.advanceTimersByTimeAsync(2_000);
      expect(readEpisodes).toHaveBeenCalledTimes(1);
    }

    firstRead.resolve(["First episode"]);
    await vi.advanceTimersByTimeAsync(0);
    expect(observer.getCurrentResult().data).toEqual(["First episode"]);
    await vi.runOnlyPendingTimersAsync();
    expect(readEpisodes).toHaveBeenCalledTimes(2);
    expect(observer.getCurrentResult().data).toEqual(["First episode"]);

    trailingRead.resolve(["First episode", "Second episode"]);
    await vi.runOnlyPendingTimersAsync();
    expect(observer.getCurrentResult().data).toEqual([
      "First episode",
      "Second episode",
    ]);
    expect(readEpisodes).toHaveBeenCalledTimes(2);
    unsubscribe();
    client.clear();
  });

  it("replaces a stalled episode list read after allowing time for it to finish", async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { gcTime: Infinity, networkMode: "always" } },
    });
    const queryKey = episodeListQueryKey(33);
    client.setQueryData(queryKey, ["Cached episodes"]);
    const stalledRead = Promise.withResolvers<string[]>();
    const readEpisodes = vi
      .fn<() => Promise<string[]>>()
      .mockReturnValueOnce(stalledRead.promise)
      .mockResolvedValueOnce(["Updated episodes"]);
    const observer = new QueryObserver(client, {
      queryKey,
      queryFn: readEpisodes,
      refetchOnMount: "always",
      staleTime: Infinity,
    });
    const unsubscribe = observer.subscribe(() => undefined);

    scheduleMediaRefresh(client, { queryKey });
    await vi.advanceTimersByTimeAsync(100);
    expect(readEpisodes).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(5_100);
    expect(readEpisodes).toHaveBeenCalledTimes(2);
    expect(observer.getCurrentResult().data).toEqual(["Updated episodes"]);
    stalledRead.resolve(["Obsolete episodes"]);
    await vi.advanceTimersByTimeAsync(0);
    expect(observer.getCurrentResult().data).toEqual(["Updated episodes"]);
    unsubscribe();
    client.clear();
  });

  it("refreshes a socket update after overlapping edits settle, even if the last edit fails", async () => {
    const client = new QueryClient({
      defaultOptions: {
        queries: { gcTime: Infinity, networkMode: "always" },
      },
    });
    client.setQueryData(previewKey, "Cached subtitles");
    const readPreview = vi.fn(async () => "Updated subtitles");
    const observer = new QueryObserver(client, {
      queryKey: previewKey,
      queryFn: readPreview,
      staleTime: Infinity,
    });
    const unsubscribe = observer.subscribe(() => undefined);
    const finishFirstEdit = beginMediaEdit(client, [previewKey]);
    const finishSecondEdit = beginMediaEdit(client, [previewKey]);

    scheduleMediaRefresh(client, { queryKey: previewKey });
    finishFirstEdit(true);
    await vi.advanceTimersByTimeAsync(100);
    expect(readPreview).not.toHaveBeenCalled();
    expect(observer.getCurrentResult().isStale).toBe(true);

    finishSecondEdit(false);
    await vi.runOnlyPendingTimersAsync();
    expect(readPreview).toHaveBeenCalledTimes(1);
    expect(observer.getCurrentResult().data).toBe("Updated subtitles");
    unsubscribe();
    client.clear();
  });

  it("refreshes the series list after a stalled edit's hold expires", async () => {
    const client = new QueryClient({
      defaultOptions: {
        queries: { gcTime: Infinity, networkMode: "always" },
      },
    });
    const seriesId = 33;
    const episodeListKey = episodeListQueryKey(seriesId);
    client.setQueryData(episodeListKey, "Cached episodes");
    const readEpisodes = vi.fn(async () => "Updated episodes");
    const observer = new QueryObserver(client, {
      queryKey: episodeListKey,
      queryFn: readEpisodes,
      staleTime: Infinity,
    });
    const unsubscribe = observer.subscribe(() => undefined);
    const finishStalledEdit = beginMediaEdit(client, [episodeListKey]);
    scheduleMediaRefresh(client, { queryKey: [QueryKeys.Series, seriesId] });

    await vi.advanceTimersByTimeAsync(100);
    expect(readEpisodes).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(5_000);
    expect(observer.getCurrentResult().data).toBe("Updated episodes");
    expect(readEpisodes).toHaveBeenCalledTimes(1);

    const finishNextEdit = beginMediaEdit(client, [episodeListKey]);
    scheduleMediaRefresh(client, { queryKey: [QueryKeys.Series, seriesId] });
    finishStalledEdit(false);
    await vi.advanceTimersByTimeAsync(100);
    expect(readEpisodes).toHaveBeenCalledTimes(1);

    finishNextEdit(false);
    await vi.runOnlyPendingTimersAsync();
    expect(readEpisodes).toHaveBeenCalledTimes(2);
    unsubscribe();
    client.clear();
  });
});
