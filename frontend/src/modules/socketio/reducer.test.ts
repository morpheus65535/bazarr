import { onlineManager, QueryObserver } from "@tanstack/react-query";
import queryClient from "@/apis/queries";
import {
  episodeListQueryKey,
  historyQueryKeys,
  QueryKeys,
  subtitleContentsQueryKeys,
} from "@/apis/queries/keys";
import {
  beginMediaEdit,
  getMediaRefreshRevision,
  scheduleMediaRefresh,
} from "@/apis/queries/mediaRefresh";
import { createDefaultReducer, prepareMediaAfterReconnect } from "./reducer";

describe("subtitle updates from Socket.IO", () => {
  it.each([
    {
      scenario: "with a fresh cache",
      isInvalidated: false,
      isBrowserOnline: false,
    },
    {
      scenario: "with a stale cache",
      isInvalidated: true,
      isBrowserOnline: false,
    },
    {
      scenario: "after the browser comes online first",
      isInvalidated: false,
      isBrowserOnline: true,
    },
  ])(
    "refreshes movie details exactly once on reconnect $scenario",
    async ({ isInvalidated, isBrowserOnline }) => {
      vi.useFakeTimers();
      const wasOnline = onlineManager.isOnline();
      onlineManager.setOnline(false);
      queryClient.mount();
      const queryKey = [QueryKeys.Movies, 72];
      queryClient.setQueryData(queryKey, { subtitles: [] });
      if (isInvalidated) {
        await queryClient.invalidateQueries({ queryKey, refetchType: "none" });
      }
      const readMovie = vi.fn(async () => ({
        subtitles: ["/subtitles/extracted.srt"],
      }));
      const observer = new QueryObserver(queryClient, {
        queryKey,
        queryFn: readMovie,
        refetchOnMount: false,
      });
      const unsubscribe = observer.subscribe(() => undefined);

      try {
        if (isBrowserOnline) {
          window.dispatchEvent(new Event("online"));
          expect(onlineManager.isOnline()).toBe(true);
          await vi.advanceTimersByTimeAsync(0);
          expect(readMovie).not.toHaveBeenCalled();
        }
        prepareMediaAfterReconnect();
        onlineManager.setOnline(true);
        await vi.advanceTimersByTimeAsync(250);
        expect(observer.getCurrentResult().data?.subtitles).toEqual([
          "/subtitles/extracted.srt",
        ]);
        expect(readMovie).toHaveBeenCalledTimes(1);
      } finally {
        unsubscribe();
        queryClient.unmount();
        onlineManager.setOnline(wasOnline);
        vi.useRealTimers();
      }
    },
  );

  it.each([false, true])(
    "keeps an edited preview stale until the edit settles (browser online first: %s)",
    async (isBrowserOnline) => {
      vi.useFakeTimers();
      const wasOnline = onlineManager.isOnline();
      onlineManager.setOnline(false);
      queryClient.mount();

      const queryKey = subtitleContentsQueryKeys.file(
        "movie",
        72,
        "/subtitles/movie.srt",
      );
      queryClient.setQueryData(queryKey, {
        contents: ["Before edit"],
        revision: 0,
      });
      const readPreview = vi.fn(async () => ({
        contents: ["After edit"],
        revision: getMediaRefreshRevision(queryClient, queryKey),
      }));
      const observer = new QueryObserver(queryClient, {
        queryKey,
        queryFn: readPreview,
        staleTime: Infinity,
      });
      const unsubscribe = observer.subscribe(() => undefined);
      const finishEdit = beginMediaEdit(queryClient, [queryKey]);

      try {
        if (isBrowserOnline) {
          scheduleMediaRefresh(queryClient, { queryKey });
          window.dispatchEvent(new Event("online"));
          expect(onlineManager.isOnline()).toBe(true);
          await vi.advanceTimersByTimeAsync(0);
        }

        prepareMediaAfterReconnect();
        onlineManager.setOnline(true);
        await vi.advanceTimersByTimeAsync(250);

        expect(readPreview).not.toHaveBeenCalled();
        expect(observer.getCurrentResult()).toMatchObject({
          data: { contents: ["Before edit"], revision: 0 },
          isStale: true,
        });
        expect(getMediaRefreshRevision(queryClient, queryKey)).toBeGreaterThan(
          0,
        );

        finishEdit(true);
        await vi.advanceTimersByTimeAsync(250);
        expect(readPreview).toHaveBeenCalledTimes(1);
        expect(observer.getCurrentResult()).toMatchObject({
          data: {
            contents: ["After edit"],
            revision: getMediaRefreshRevision(queryClient, queryKey),
          },
          isStale: false,
        });
      } finally {
        unsubscribe();
        finishEdit(false);
        queryClient.unmount();
        onlineManager.setOnline(wasOnline);
        vi.useRealTimers();
      }
    },
  );

  it("matches a batch of uncached episode updates with a single preview cache scan", () => {
    using findAll = vi.spyOn(queryClient.getQueryCache(), "findAll");
    const episodeReducer = createDefaultReducer().find(
      (reducer) => reducer.key === "episode",
    );

    episodeReducer?.update?.([71, 72, 73]);

    // One scan for previews and one to look for uncached episodes in series lists.
    expect(findAll).toHaveBeenCalledTimes(2);
  });
  it("finds the parent series when only its episode list is cached", () => {
    const episodeId = 72;
    const seriesId = 33;
    const affectedEpisodeList = episodeListQueryKey(seriesId);
    const unrelatedEpisodeList = episodeListQueryKey(episodeId);
    queryClient.setQueryData(affectedEpisodeList, [
      { sonarrEpisodeId: episodeId, sonarrSeriesId: seriesId },
    ]);
    queryClient.setQueryData(unrelatedEpisodeList, []);
    const episodeReducer = createDefaultReducer().find(
      (reducer) => reducer.key === "episode",
    );

    episodeReducer?.update?.([episodeId]);

    expect(queryClient.getQueryState(affectedEpisodeList)?.isInvalidated).toBe(
      true,
    );
    expect(queryClient.getQueryState(unrelatedEpisodeList)?.isInvalidated).toBe(
      false,
    );
  });

  it("invalidates previews for the updated movie without touching an episode with the same ID", () => {
    const mediaId = 72;
    const path = "/subtitles/preview.srt";
    const moviePreview = subtitleContentsQueryKeys.file("movie", mediaId, path);
    const episodePreview = subtitleContentsQueryKeys.file(
      "episode",
      mediaId,
      path,
    );
    queryClient.setQueryData(moviePreview, []);
    queryClient.setQueryData(episodePreview, []);
    const movieReducer = createDefaultReducer().find(
      (reducer) => reducer.key === "movie",
    );

    movieReducer?.update?.([mediaId]);

    expect(queryClient.getQueryState(moviePreview)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(episodePreview)?.isInvalidated).toBe(
      false,
    );
  });

  it.each([
    ["episode-history", historyQueryKeys.episodes, historyQueryKeys.movies],
    ["movie-history", historyQueryKeys.movies, historyQueryKeys.episodes],
  ] as const)(
    "invalidates the matching history list and details for %s",
    (eventType, matchingHistory, unrelatedHistory) => {
      const historyList = [...matchingHistory, QueryKeys.Range, { start: 0 }];
      const itemHistory = [...matchingHistory, 72];
      queryClient.setQueryData(historyList, []);
      queryClient.setQueryData(itemHistory, []);
      queryClient.setQueryData(unrelatedHistory, []);
      const historyReducer = createDefaultReducer().find(
        (reducer) => reducer.key === eventType,
      );

      historyReducer?.any?.();

      expect(queryClient.getQueryState(historyList)?.isInvalidated).toBe(true);
      expect(queryClient.getQueryState(itemHistory)?.isInvalidated).toBe(true);
      expect(queryClient.getQueryState(unrelatedHistory)?.isInvalidated).toBe(
        false,
      );
    },
  );
});
