import { ReactNode } from "react";
import {
  onlineManager,
  QueryClient,
  QueryClientProvider,
} from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw/http";
import { afterEach, beforeEach, vi } from "vitest";
import { QueryKeys } from "@/apis/queries/keys";
import server from "@/tests/mocks/node";
import { customWorkflow, workflowList } from "@/tests/mocks/workflows";
import {
  getWorkflowValidationErrors,
  useCreateWorkflow,
  useDeleteWorkflow,
  useDuplicateWorkflow,
  useUpdateWorkflow,
  useWorkflows,
} from "./workflows";

const renderWithClient = <T,>(hook: () => T) => {
  const client = new QueryClient();
  const invalidate = vi.spyOn(client, "invalidateQueries");
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );

  return { ...renderHook(hook, { wrapper }), invalidate };
};

const workflowsKey = [QueryKeys.System, QueryKeys.Workflows];

describe("workflow hooks", () => {
  beforeEach(() => onlineManager.setOnline(true));
  afterEach(() => onlineManager.setOnline(false));

  it("loads the workflows", async () => {
    const { result } = renderWithClient(() => useWorkflows());

    await waitFor(() => expect(result.current.data).toEqual(workflowList));
  });

  it("refreshes the workflows after create, update and duplicate", async () => {
    server.use(
      http.post("/api/system/workflows", () =>
        HttpResponse.json(customWorkflow, { status: 201 }),
      ),
      http.put("/api/system/workflows/1", () =>
        HttpResponse.json(customWorkflow),
      ),
      http.post("/api/system/workflows/1/duplicate", () =>
        HttpResponse.json(customWorkflow, { status: 201 }),
      ),
    );
    const { result, invalidate } = renderWithClient(() => ({
      create: useCreateWorkflow(),
      update: useUpdateWorkflow(),
      duplicate: useDuplicateWorkflow(),
    }));

    for (const run of [
      () => result.current.create.mutateAsync(customWorkflow),
      () =>
        result.current.update.mutateAsync({
          id: 1,
          definition: customWorkflow,
        }),
      () => result.current.duplicate.mutateAsync({ id: 1 }),
    ]) {
      invalidate.mockClear();
      await act(async () => {
        await run();
      });
      expect(invalidate).toHaveBeenCalledWith({ queryKey: workflowsKey });
    }
  });

  it("refreshes the media and settings after delete", async () => {
    server.use(
      http.delete(
        "/api/system/workflows/1",
        () => new HttpResponse(null, { status: 204 }),
      ),
    );
    const { result, invalidate } = renderWithClient(() => useDeleteWorkflow());

    await act(async () => {
      await result.current.mutateAsync(1);
    });

    for (const key of [
      QueryKeys.System,
      QueryKeys.Series,
      QueryKeys.Movies,
      QueryKeys.SportsLeagues,
    ]) {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: [key] });
    }
  });

  it("exposes the validation errors of a refused save", async () => {
    const errors: Workflow.ValidationError[] = [
      {
        path: ["name"],
        itemId: null,
        code: "duplicate_value",
        message: "Another workflow already has this name.",
      },
    ];
    server.use(
      http.post("/api/system/workflows", () =>
        HttpResponse.json({ errors }, { status: 400 }),
      ),
    );
    const { result } = renderWithClient(() => useCreateWorkflow());

    act(() => result.current.mutate(customWorkflow));

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(getWorkflowValidationErrors(result.current.error)).toEqual(errors);
  });

  it("has no validation errors for other failures", () => {
    expect(getWorkflowValidationErrors(new Error("offline"))).toBeNull();
    expect(getWorkflowValidationErrors(null)).toBeNull();
  });
});
