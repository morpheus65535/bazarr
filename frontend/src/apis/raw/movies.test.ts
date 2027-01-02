import { http, HttpResponse } from "msw/http";
import { describe, expect, it } from "vitest";
import api from "@/apis/raw";
import server from "@/tests/mocks/node";

describe("MovieApi", () => {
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
        http.post("/api/movies", async ({ request }) => {
          capturedBody.current = await request.formData();
          return new HttpResponse();
        }),
      );

      await api.movies.modify({ id: [7, 8], ...change });

      const body = capturedBody.current!;
      const sent = Object.fromEntries(
        Array.from(new Set(body.keys()), (name) => [name, body.getAll(name)]),
      );

      expect(sent).toEqual({ radarrid: ["7", "8"], ...expected });
    });
  });

  describe("action", () => {
    it.each([
      ["search-missing", 1],
      ["scan-disk", 2],
      ["sync", 3],
    ] as const)("sends radarrid for '%s' action", async (action, radarrId) => {
      const capturedBody = { current: null as FormData | null };

      server.use(
        http.patch("/api/movies", async ({ request }) => {
          capturedBody.current = await request.formData();
          return new HttpResponse();
        }),
      );

      await api.movies.action({ action, radarrId });

      expect(capturedBody.current).not.toBeNull();
      expect(capturedBody.current!.get("action")).toBe(action);
      expect(capturedBody.current!.get("radarrid")).toBe(String(radarrId));
      expect(capturedBody.current!.get("radarr_id")).toBeNull();
    });

    it("does not send radarrid for search-wanted action", async () => {
      const capturedBody = { current: null as FormData | null };

      server.use(
        http.patch("/api/movies", async ({ request }) => {
          capturedBody.current = await request.formData();
          return new HttpResponse();
        }),
      );

      await api.movies.action({ action: "search-wanted" });

      expect(capturedBody.current).not.toBeNull();
      expect(capturedBody.current!.get("action")).toBe("search-wanted");
      expect(capturedBody.current!.get("radarrid")).toBeNull();
    });
  });
});
