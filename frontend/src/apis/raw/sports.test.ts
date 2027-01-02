import { http, HttpResponse } from "msw/http";
import { describe, expect, it } from "vitest";
import api from "@/apis/raw";
import server from "@/tests/mocks/node";

describe("SportsApi", () => {
  describe("modifyLeague", () => {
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
        http.post("/api/sports/leagues", async ({ request }) => {
          capturedBody.current = await request.formData();
          return new HttpResponse();
        }),
      );

      await api.sports.modifyLeague({ id: [7, 8], ...change });

      const body = capturedBody.current!;
      const sent = Object.fromEntries(
        Array.from(new Set(body.keys()), (name) => [name, body.getAll(name)]),
      );

      expect(sent).toEqual({ leagueid: ["7", "8"], ...expected });
    });
  });
});
