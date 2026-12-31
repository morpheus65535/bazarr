import { http, HttpResponse } from "msw/http";
import { describe, expect, it } from "vitest";
import api from "@/apis/raw";
import server from "@/tests/mocks/node";
import {
  customWorkflow,
  workflowCapabilities,
  workflowList,
} from "@/tests/mocks/workflows";

describe("WorkflowApi", () => {
  it("reads the workflows and the capabilities without changing keys", async () => {
    await expect(api.workflows.list()).resolves.toEqual(workflowList);
    await expect(api.workflows.capabilities()).resolves.toEqual(
      workflowCapabilities,
    );
  });

  it.each([
    [
      "create",
      "post",
      "/api/system/workflows",
      () => api.workflows.create(customWorkflow),
    ],
    [
      "update",
      "put",
      "/api/system/workflows/1",
      () => api.workflows.update(1, customWorkflow),
    ],
  ] as const)("sends the definition as JSON on %s", async (...testCase) => {
    const [, method, url, run] = testCase;
    const sent: { body?: unknown; contentType?: string | null } = {};

    server.use(
      http[method](url, async ({ request }) => {
        sent.contentType = request.headers.get("content-type");
        sent.body = await request.json();
        return HttpResponse.json(customWorkflow);
      }),
    );

    await expect(run()).resolves.toEqual(customWorkflow);
    expect(sent.contentType).toContain("application/json");
    expect(sent.body).toEqual(customWorkflow);
  });

  it("sends the media type when duplicating the default workflow", async () => {
    const sent: { body?: unknown } = {};

    server.use(
      http.post(
        "/api/system/workflows/65535/duplicate",
        async ({ request }) => {
          sent.body = await request.json();
          return HttpResponse.json(customWorkflow, { status: 201 });
        },
      ),
    );

    await api.workflows.duplicate(65535, "movie");

    expect(sent.body).toEqual({ mediaType: "movie" });
  });

  it("sends no body when duplicating a custom workflow", async () => {
    const sent: { body?: string } = {};

    server.use(
      http.post("/api/system/workflows/1/duplicate", async ({ request }) => {
        sent.body = await request.text();
        return HttpResponse.json(customWorkflow, { status: 201 });
      }),
    );

    await api.workflows.duplicate(1);

    expect(sent.body).toBe("");
  });

  it("deletes a workflow", async () => {
    const sent = { deleted: false };

    server.use(
      http.delete("/api/system/workflows/1", () => {
        sent.deleted = true;
        return new HttpResponse(null, { status: 204 });
      }),
    );

    await api.workflows.remove(1);

    expect(sent.deleted).toBe(true);
  });
});
