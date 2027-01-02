import { http, HttpResponse } from "msw/http";
import { describe, expect, it } from "vitest";
import api from "@/apis/raw";
import server from "@/tests/mocks/node";

describe("SeriesApi", () => {
  describe("modify", () => {
    it.each([
      [{ profileId: [2, null] }, { profileid: ["2", "null"] }],
      [{ workflowId: [1, 65535] }, { workflowid: ["1", "65535"] }],
      [
        { profileId: [2, 3], workflowId: [1, 4] },
        { profileid: ["2", "3"], workflowid: ["1", "4"] },
      ],
    ])("sends only the given fields of %j", async (change, expected) => {
      const capturedBody = { current: null as FormData | null };

      server.use(
        http.post("/api/series", async ({ request }) => {
          capturedBody.current = await request.formData();
          return new HttpResponse();
        }),
      );

      await api.series.modify({ id: [7, 8], ...change });

      const body = capturedBody.current!;
      const sent = Object.fromEntries(
        Array.from(new Set(body.keys()), (name) => [name, body.getAll(name)]),
      );

      expect(sent).toEqual({ seriesid: ["7", "8"], ...expected });
    });
  });

  describe("action", () => {
    it.each([
      ["search-missing", 1],
      ["scan-disk", 2],
      ["sync", 3],
    ] as const)("sends seriesid for '%s' action", async (action, seriesId) => {
      const capturedBody = { current: null as FormData | null };

      server.use(
        http.patch("/api/series", async ({ request }) => {
          capturedBody.current = await request.formData();
          return new HttpResponse();
        }),
      );

      await api.series.action({ action, seriesId });

      expect(capturedBody.current).not.toBeNull();
      expect(capturedBody.current!.get("action")).toBe(action);
      expect(capturedBody.current!.get("seriesid")).toBe(String(seriesId));
      expect(capturedBody.current!.get("series_id")).toBeNull();
    });

    it("does not send seriesid for search-wanted action", async () => {
      const capturedBody = { current: null as FormData | null };

      server.use(
        http.patch("/api/series", async ({ request }) => {
          capturedBody.current = await request.formData();
          return new HttpResponse();
        }),
      );

      await api.series.action({ action: "search-wanted" });

      expect(capturedBody.current).not.toBeNull();
      expect(capturedBody.current!.get("action")).toBe("search-wanted");
      expect(capturedBody.current!.get("seriesid")).toBeNull();
    });
  });
});
