import { PropsWithChildren } from "react";
import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw/http";
import queryClient from "@/apis/queries";
import {
  episodeListQueryKey,
  QueryKeys,
  subtitleContentsQueryKeys,
} from "@/apis/queries/keys";
import {
  beginMediaEdit,
  scheduleMediaRefresh,
} from "@/apis/queries/mediaRefresh";
import api from "@/apis/raw";
import { confirmReplace } from "@/modules/modals/confirmReplace";
import { createDefaultReducer } from "@/modules/socketio/reducer";
import server from "@/tests/mocks/node";
import { useSubtitleAction, useSubtitleContents } from "./subtitles";

vitest.mock("@/modules/modals/confirmReplace", () => ({
  confirmReplace: vitest.fn(),
}));

const subtitlePath = "/subtitles/episode.srt";
const episodeSelection = {
  type: "episode",
  id: 72,
  seriesId: 33,
  subtitlesId: 12,
  language: "en",
  path: subtitlePath,
} satisfies FormType.ModifySubtitle;

const wrapper = ({ children }: PropsWithChildren) => (
  <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
);

describe("subtitle actions", () => {
  beforeEach(() => {
    server.use(
      http.patch(
        "/api/subtitles",
        () => new HttpResponse(null, { status: 204 }),
      ),
    );
  });

  it("invalidates cached movie references after renaming a subtitle without a socket event", async () => {
    const movieId = 72;
    const referenceKey = [
      QueryKeys.Movies,
      movieId,
      QueryKeys.Subtitles,
      "/movies/movie.fr.srt",
    ];
    const unrelatedReferenceKey = [
      QueryKeys.Movies,
      73,
      QueryKeys.Subtitles,
      "/movies/other.fr.srt",
    ];
    queryClient.setQueryData(referenceKey, {});
    queryClient.setQueryData(unrelatedReferenceKey, {});

    const { result } = renderHook(useSubtitleAction, { wrapper });
    await act(async () => {
      await result.current.mutateAsync({
        action: "remove_HI",
        form: {
          type: "movie",
          id: movieId,
          subtitlesId: 12,
          language: "en",
          path: "/movies/movie.en.hi.srt",
        },
      });
    });

    expect(queryClient.getQueryState(referenceKey)?.isInvalidated).toBe(true);
    expect(
      queryClient.getQueryState(unrelatedReferenceKey)?.isInvalidated,
    ).toBe(false);
  });

  it("sends a queued action to the path a previous mod renamed the subtitles file to", async () => {
    const sentPaths: (string | null)[] = [];
    server.use(
      http.patch("/api/subtitles", async ({ request }) => {
        const body = await request.formData();
        sentPaths.push(body.get("path") as string | null);
        if (new URL(request.url).searchParams.get("action") === "remove_HI") {
          return HttpResponse.json({ path: "/subtitles/rename-test.en.srt" });
        }
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const staleForm = {
      ...episodeSelection,
      path: "/subtitles/rename-test.eng.srt",
    } satisfies FormType.ModifySubtitle;

    const { result } = renderHook(useSubtitleAction, { wrapper });
    await act(async () => {
      await result.current.mutateAsync({
        action: "remove_HI",
        form: staleForm,
      });
      // Captured before the rename finished, as a task queued earlier would be.
      await result.current.mutateAsync({
        action: "remove_tags",
        form: staleForm,
      });
    });

    expect(sentPaths).toEqual([
      "/subtitles/rename-test.eng.srt",
      "/subtitles/rename-test.en.srt",
    ]);
  });

  it("invalidates the parent series episode list and only the edited preview", async () => {
    const parentEpisodeList = episodeListQueryKey(episodeSelection.seriesId);
    const unrelatedEpisodeList = episodeListQueryKey(episodeSelection.id);
    const editedPreview = subtitleContentsQueryKeys.file(
      "episode",
      episodeSelection.id,
      subtitlePath,
    );
    const otherPreview = subtitleContentsQueryKeys.file(
      "episode",
      episodeSelection.id,
      "/subtitles/episode.fr.srt",
    );
    const cachedQueries = [
      parentEpisodeList,
      unrelatedEpisodeList,
      editedPreview,
      otherPreview,
    ];
    for (const queryKey of cachedQueries) {
      queryClient.setQueryData(queryKey, []);
    }

    const { result } = renderHook(useSubtitleAction, { wrapper });
    await act(async () => {
      await result.current.mutateAsync({
        action: "remove_tags",
        form: episodeSelection,
      });
    });

    expect(queryClient.getQueryState(parentEpisodeList)?.isInvalidated).toBe(
      true,
    );
    expect(queryClient.getQueryState(editedPreview)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(unrelatedEpisodeList)?.isInvalidated).toBe(
      false,
    );
    expect(queryClient.getQueryState(otherPreview)?.isInvalidated).toBe(false);
  });

  it.each([
    { scenario: "with a matching socket event", isSocketEventReceived: true },
    { scenario: "without a socket event", isSocketEventReceived: false },
  ])(
    "refetches the edited preview once $scenario",
    async ({ isSocketEventReceived }) => {
      const previewResponse = { subtitleContent: "Before edit" };
      const readPreview = vi.fn(() =>
        HttpResponse.json({
          data: [{ content: previewResponse.subtitleContent }],
        }),
      );
      server.use(http.get("/api/subtitles/contents", readPreview));
      const { result } = renderHook(
        () => ({
          preview: useSubtitleContents(episodeSelection),
          action: useSubtitleAction(),
        }),
        { wrapper },
      );
      await waitFor(() => {
        expect(result.current.preview.query.data?.contents[0]?.content).toBe(
          "Before edit",
        );
      });
      previewResponse.subtitleContent = "After edit";

      await act(async () => {
        await result.current.action.mutateAsync({
          action: "remove_tags",
          form: episodeSelection,
        });
        if (isSocketEventReceived) {
          const episodeReducer = createDefaultReducer().find(
            (reducer) => reducer.key === "episode",
          );
          episodeReducer?.update?.([episodeSelection.id]);
        }
      });

      await waitFor(() => {
        expect(result.current.preview.query.data?.contents[0]?.content).toBe(
          "After edit",
        );
      });
      expect(readPreview).toHaveBeenCalledTimes(2);
    },
  );

  it("coalesces an early socket update with a slow edit response", async () => {
    const otherSelection = {
      ...episodeSelection,
      path: "/subtitles/episode.fr.srt",
    };
    const editStarted = Promise.withResolvers<void>();
    const editResponse = Promise.withResolvers<void>();
    const editSettled = Promise.withResolvers<void>();
    const previewResponse = { subtitleContent: "Before edit" };
    const readEditedPreview = vi.fn();
    server.use(
      http.patch("/api/subtitles", async () => {
        editStarted.resolve();
        await editResponse.promise;
        return new HttpResponse(null, { status: 204 });
      }),
      http.get("/api/subtitles/contents", ({ request }) => {
        const path = new URL(request.url).searchParams.get("subtitlePath");
        if (path === subtitlePath) {
          readEditedPreview();
        }
        return HttpResponse.json({
          data: [{ content: previewResponse.subtitleContent }],
        });
      }),
    );
    const { result } = renderHook(
      () => ({
        editedPreview: useSubtitleContents(episodeSelection),
        otherPreview: useSubtitleContents(otherSelection),
        action: useSubtitleAction(),
      }),
      { wrapper },
    );
    await waitFor(() => {
      expect(
        result.current.editedPreview.query.data?.contents[0]?.content,
      ).toBe("Before edit");
      expect(result.current.otherPreview.query.data?.contents[0]?.content).toBe(
        "Before edit",
      );
    });

    act(() => {
      void result.current.action
        .mutateAsync({ action: "remove_tags", form: episodeSelection })
        .then(() => editSettled.resolve(), editSettled.reject);
    });
    await editStarted.promise;
    previewResponse.subtitleContent = "After socket update";
    const episodeReducer = createDefaultReducer().find(
      (reducer) => reducer.key === "episode",
    );
    act(() => episodeReducer?.update?.([episodeSelection.id]));

    await waitFor(() => {
      expect(result.current.otherPreview.query.data?.contents[0]?.content).toBe(
        "After socket update",
      );
    });
    expect(result.current.editedPreview.query.isStale).toBe(true);
    expect(readEditedPreview).toHaveBeenCalledTimes(1);

    await act(async () => {
      editResponse.resolve();
      await editSettled.promise;
    });
    await waitFor(() => {
      expect(
        result.current.editedPreview.query.data?.contents[0]?.content,
      ).toBe("After socket update");
    });
    expect(readEditedPreview).toHaveBeenCalledTimes(2);
  });

  it("refreshes an open preview after the queued sync updates its episode", async () => {
    const previewResponse = { requestCount: 0, subtitleContent: "Before sync" };
    server.use(
      http.get("/api/subtitles/contents", () => {
        previewResponse.requestCount++;
        return HttpResponse.json({
          data: [{ content: previewResponse.subtitleContent }],
        });
      }),
    );
    const moviePreview = subtitleContentsQueryKeys.file(
      "movie",
      episodeSelection.id,
      subtitlePath,
    );
    queryClient.setQueryData(moviePreview, []);
    const { result } = renderHook(
      () => ({
        preview: useSubtitleContents(episodeSelection),
        action: useSubtitleAction(),
      }),
      { wrapper },
    );
    await waitFor(() => {
      expect(result.current.preview.query.data?.contents[0]?.content).toBe(
        "Before sync",
      );
    });

    await act(async () => {
      await result.current.action.mutateAsync({
        action: "sync",
        form: episodeSelection,
      });
    });
    expect(previewResponse.requestCount).toBe(1);
    expect(result.current.preview.query.data?.contents[0]?.content).toBe(
      "Before sync",
    );

    previewResponse.subtitleContent = "After sync";
    const episodeReducer = createDefaultReducer().find(
      (reducer) => reducer.key === "episode",
    );
    expect(episodeReducer?.update).toBeTypeOf("function");
    act(() => episodeReducer?.update?.([episodeSelection.id]));
    await waitFor(() => {
      expect(result.current.preview.query.data?.contents[0]?.content).toBe(
        "After sync",
      );
    });
    expect(previewResponse.requestCount).toBe(2);
    expect(queryClient.getQueryState(moviePreview)?.isInvalidated).toBe(false);
  });

  it("fetches fresh subtitle contents on reopen if a media event was missed", async () => {
    server.use(
      http.get("/api/subtitles/contents", () =>
        HttpResponse.json({ data: [{ content: "Before edit" }] }),
      ),
    );
    const firstPreview = renderHook(
      () => useSubtitleContents(episodeSelection),
      {
        wrapper,
      },
    );
    await waitFor(() => {
      expect(firstPreview.result.current.query.data?.contents[0]?.content).toBe(
        "Before edit",
      );
    });
    firstPreview.unmount();

    server.use(
      http.get("/api/subtitles/contents", () =>
        HttpResponse.json({ data: [{ content: "After edit" }] }),
      ),
    );
    const reopenedPreview = renderHook(
      () => useSubtitleContents(episodeSelection),
      { wrapper },
    );
    await waitFor(() => {
      expect(
        reopenedPreview.result.current.query.data?.contents[0]?.content,
      ).toBe("After edit");
    });
  });

  it("rejects a read that resolves just before an update but reaches the cache afterward", async () => {
    const previewKey = subtitleContentsQueryKeys.file(
      "episode",
      episodeSelection.id,
      subtitlePath,
    );
    queryClient.setQueryData(previewKey, { contents: [], revision: 0 });
    const preUpdateRead = Promise.withResolvers<SubtitleContents.Line[]>();
    using readPreview = vi
      .spyOn(api.subtitles, "contents")
      .mockReturnValueOnce(preUpdateRead.promise)
      .mockResolvedValueOnce([]);
    const { result } = renderHook(() => useSubtitleContents(episodeSelection), {
      wrapper,
    });
    expect(readPreview).toHaveBeenCalledTimes(1);
    const finishEdit = beginMediaEdit(queryClient, [previewKey]);

    await act(async () => {
      preUpdateRead.resolve([]);
      // Allow the retryer to resolve before React Query writes the result.
      await Promise.resolve();
      await Promise.resolve();
      scheduleMediaRefresh(queryClient, { queryKey: previewKey });
    });

    await waitFor(() => {
      expect(result.current.query.isFetching).toBe(false);
      expect(result.current.query.isStale).toBe(false);
    });
    expect(result.current.isCurrentRevision()).toBe(false);

    act(() => finishEdit(false));
    await waitFor(() => expect(result.current.isCurrentRevision()).toBe(true));
    expect(readPreview).toHaveBeenCalledTimes(2);
  });
});

describe("subtitle extraction replacing an existing file", () => {
  const embeddedSelection = {
    type: "movie",
    id: 5,
    subtitlesId: 9,
    language: "en",
    path: null,
  } satisfies FormType.ModifySubtitle;

  const sentOverwrites: (string | null)[] = [];

  beforeEach(() => {
    sentOverwrites.length = 0;
    vitest.mocked(confirmReplace).mockReset();
    server.use(
      http.patch("/api/subtitles", async ({ request }) => {
        const overwrite = (await request.formData()).get("overwrite") as
          string | null;
        sentOverwrites.push(overwrite);
        if (overwrite === "True") {
          return new HttpResponse(null, { status: 204 });
        }
        return HttpResponse.json(
          {
            code: "subtitles_exist",
            message: "movie.en.srt already exists",
            name: "movie.en.srt",
            path: "/movies/movie.en.srt",
          },
          { status: 412 },
        );
      }),
    );
  });

  it.each(["extract", "translate"])(
    "sends %s again with the overwrite flag when the user chooses Replace",
    async (action) => {
      vitest.mocked(confirmReplace).mockResolvedValue(true);
      const { result } = renderHook(useSubtitleAction, { wrapper });

      const outcome = await act(() =>
        result.current.mutateAsync({ action, form: embeddedSelection }),
      );

      expect(confirmReplace).toHaveBeenCalledWith("movie.en.srt");
      expect(sentOverwrites).toEqual([null, "True"]);
      expect(outcome).toBe("sent");
    },
  );

  it("sends nothing more when the user cancels", async () => {
    vitest.mocked(confirmReplace).mockResolvedValue(false);
    const { result } = renderHook(useSubtitleAction, { wrapper });

    const outcome = await act(() =>
      result.current.mutateAsync({
        action: "extract",
        form: embeddedSelection,
      }),
    );

    expect(sentOverwrites).toEqual([null]);
    expect(outcome).toBe("cancelled");
  });
});
