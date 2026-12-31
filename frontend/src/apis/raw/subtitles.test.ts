import { showNotification } from "@mantine/notifications";
import { http, HttpResponse } from "msw/http";
import { describe, expect, it, vitest } from "vitest";
import api from "@/apis/raw";
import server from "@/tests/mocks/node";
import { SubtitlesExistError } from "./subtitles";

vitest.mock("@mantine/notifications", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("@mantine/notifications")>();
  return { ...actual, showNotification: vitest.fn() };
});

const embeddedForm = {
  id: 1,
  seriesId: 33,
  subtitlesId: 2,
  type: "episode",
  language: "en",
  path: null,
} satisfies FormType.ModifySubtitle;

const existsBody = {
  code: "subtitles_exist",
  message: "show.en.srt already exists",
  name: "show.en.srt",
  path: "/tv/show/show.en.srt",
};

describe("SubtitlesApi", () => {
  describe("modify", () => {
    it("omits null values and frontend context from the form payload", async () => {
      const capturedBody = { current: null as FormData | null };

      server.use(
        http.patch("/api/subtitles", async ({ request }) => {
          capturedBody.current = await request.formData();
          return new HttpResponse();
        }),
      );

      await api.subtitles.modify("extract", {
        id: 1,
        seriesId: 33,
        subtitlesId: 2,
        type: "episode",
        language: "en",
        path: null,
        mediaTitle: "Episode Title",
        hi: "False",
        forced: "False",
      });

      expect(capturedBody.current).not.toBeNull();
      expect(capturedBody.current!.get("id")).toBe("1");
      expect(capturedBody.current!.get("media_id")).toBeNull();
      expect(capturedBody.current!.get("subtitles_id")).toBe("2");
      expect(capturedBody.current!.get("type")).toBe("episode");
      expect(capturedBody.current!.get("language")).toBe("en");
      expect(capturedBody.current!.get("media_title")).toBeNull();
      expect(capturedBody.current!.get("series_id")).toBeNull();
      expect(capturedBody.current!.get("path")).toBeNull();
      expect(capturedBody.current!.get("hi")).toBe("False");
      expect(capturedBody.current!.get("forced")).toBe("False");
    });

    it("sends non-null path values", async () => {
      const capturedBody = { current: null as FormData | null };

      server.use(
        http.patch("/api/subtitles", async ({ request }) => {
          capturedBody.current = await request.formData();
          return new HttpResponse();
        }),
      );

      await api.subtitles.modify("sync", {
        id: 1,
        seriesId: 33,
        subtitlesId: 2,
        type: "episode",
        language: "en",
        path: "/subtitles/sub.srt",
        hi: "False",
        forced: "False",
      });

      expect(capturedBody.current).not.toBeNull();
      expect(capturedBody.current!.get("path")).toBe("/subtitles/sub.srt");
    });
    it("returns the renamed path when the server responds with one", async () => {
      server.use(
        http.patch("/api/subtitles", () =>
          HttpResponse.json({ path: "/subtitles/sub.en.srt" }),
        ),
      );

      const path = await api.subtitles.modify("remove_HI", {
        id: 1,
        seriesId: 33,
        subtitlesId: 2,
        type: "episode",
        language: "en",
        path: "/subtitles/sub.eng.srt",
        hi: "False",
        forced: "False",
      });

      expect(path).toBe("/subtitles/sub.en.srt");
    });

    it("returns undefined when the server sends no body", async () => {
      server.use(
        http.patch(
          "/api/subtitles",
          () => new HttpResponse(null, { status: 204 }),
        ),
      );

      const path = await api.subtitles.modify("sync", {
        id: 1,
        seriesId: 33,
        subtitlesId: 2,
        type: "episode",
        language: "en",
        path: "/subtitles/sub.srt",
        hi: "False",
        forced: "False",
      });

      expect(path).toBeUndefined();
    });

    it.each(["extract", "translate"])(
      "throws a SubtitlesExistError without an error notification when %s would replace a file",
      async (action) => {
        vitest.mocked(showNotification).mockClear();
        server.use(
          http.patch("/api/subtitles", () =>
            HttpResponse.json(existsBody, { status: 412 }),
          ),
        );

        const error = await api.subtitles
          .modify(action, embeddedForm)
          .catch((e: unknown) => e);

        expect(error).toBeInstanceOf(SubtitlesExistError);
        expect((error as SubtitlesExistError).fileName).toBe("show.en.srt");
        expect((error as SubtitlesExistError).path).toBe(
          "/tv/show/show.en.srt",
        );
        expect(showNotification).not.toHaveBeenCalled();
      },
    );

    it("still reports other errors of an extraction", async () => {
      vitest.mocked(showNotification).mockClear();
      server.use(
        http.patch(
          "/api/subtitles",
          () =>
            new HttpResponse("Unable to take action on subtitles file.", {
              status: 409,
            }),
        ),
      );

      const error = await api.subtitles
        .modify("extract", embeddedForm)
        .catch((e: unknown) => e);

      expect(error).not.toBeInstanceOf(SubtitlesExistError);
      expect(showNotification).toHaveBeenCalledTimes(1);
    });

    it("sends the overwrite flag", async () => {
      const capturedBody = { current: null as FormData | null };
      server.use(
        http.patch("/api/subtitles", async ({ request }) => {
          capturedBody.current = await request.formData();
          return new HttpResponse(null, { status: 204 });
        }),
      );

      await api.subtitles.modify("extract", {
        ...embeddedForm,
        overwrite: "True",
      });

      expect(capturedBody.current!.get("overwrite")).toBe("True");
    });
  });
});
