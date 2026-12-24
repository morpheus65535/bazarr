import { http, HttpResponse } from "msw/http";
import { describe, expect, it } from "vitest";
import api from "@/apis/raw";
import server from "@/tests/mocks/node";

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
  });
});
