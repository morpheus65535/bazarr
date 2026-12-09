import { http, HttpResponse } from "msw/http";
import queryClient from "@/apis/queries";
import { subtitleContentsQueryKeys } from "@/apis/queries/keys";
import {
  beginMediaEdit,
  scheduleMediaRefresh,
} from "@/apis/queries/mediaRefresh";
import { act, customRender, screen, waitFor } from "@/tests";
import server from "@/tests/mocks/node";
import SubtitlePreview from "./SubtitlePreview";

it("keeps visible lines when reopening a cached preview gets a temporary error", async () => {
  const selection = {
    type: "movie",
    id: 72,
    subtitlesId: 12,
    language: "en",
    path: "/subtitles/movie.srt",
  } satisfies FormType.ModifySubtitle;
  const time = {
    hours: 0,
    minutes: 0,
    seconds: 1,
    total_seconds: 1,
    microseconds: 0,
  };
  const line = "A cached subtitle line";
  server.use(
    http.get("/api/subtitles/contents", () =>
      HttpResponse.json({
        data: [{ index: 1, content: line, start: time, end: time }],
      }),
    ),
  );
  const preview = customRender(<SubtitlePreview selections={[selection]} />);
  expect(await screen.findByText(line)).toBeVisible();
  preview.unmount();

  server.use(
    http.get(
      "/api/subtitles/contents",
      () => new HttpResponse(null, { status: 503 }),
    ),
  );
  customRender(<SubtitlePreview selections={[selection]} />);
  expect(
    await screen.findByText(/Showing the last loaded version/),
  ).toBeVisible();
  expect(screen.getByText(line)).toBeVisible();
});

it("shows an empty preview only after an empty read succeeds", async () => {
  const selection = {
    type: "movie",
    id: 72,
    subtitlesId: 12,
    language: "en",
    path: "/subtitles/movie.srt",
  } satisfies FormType.ModifySubtitle;
  const previewKey = subtitleContentsQueryKeys.file(
    selection.type,
    selection.id,
    selection.path,
  );
  const firstReadStarted = Promise.withResolvers<void>();
  const firstReadResponse = Promise.withResolvers<void>();
  const readContents = vi
    .fn(async () => HttpResponse.json({ data: [] }))
    .mockImplementationOnce(async () => {
      firstReadStarted.resolve();
      await firstReadResponse.promise;
      return HttpResponse.json({ data: [] });
    });
  server.use(http.get("/api/subtitles/contents", readContents));

  customRender(<SubtitlePreview selections={[selection]} />);
  await firstReadStarted.promise;
  const finishEdit = beginMediaEdit(queryClient, [previewKey]);
  act(() => scheduleMediaRefresh(queryClient, { queryKey: previewKey }));
  firstReadResponse.resolve();
  const emptyMessage = "No content could be read from this subtitle file.";

  await waitFor(() => {
    expect(queryClient.getQueryState(previewKey)?.fetchStatus).toBe("idle");
    expect(
      screen.getByRole("status", { name: "Loading subtitle contents" }),
    ).toBeInTheDocument();
  });
  expect(screen.queryByText(emptyMessage)).not.toBeInTheDocument();

  act(() => finishEdit(false));
  expect(await screen.findByText(emptyMessage)).toBeInTheDocument();
  expect(readContents).toHaveBeenCalledTimes(2);
});
