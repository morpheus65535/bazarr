import { UseMutationResult } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { describe, expect, it, vitest } from "vitest";
import { customRender, screen, waitFor } from "@/tests";
import server from "@/tests/mocks/node";
import { customWorkflow, workflowList } from "@/tests/mocks/workflows";
import { useBulkSelection } from "@/utilities/bulkSelection";
import {
  BulkActionBarControls,
  BulkActionBarSaveButton,
  PendingChange,
} from "./BulkActionBar";

const mutateAsync = vitest.fn();
const mutation = { mutateAsync } as unknown as UseMutationResult<
  void,
  unknown,
  FormType.ModifyItem
>;

const rows = [[1], [1, 2], [2, 3]];

const Harness = () => {
  const selection = useBulkSelection("key");

  return (
    <>
      {rows.map((ids) => (
        <button
          key={ids.join()}
          onClick={() => selection.setMany(ids, true)}
        >{`Pick ${ids.join()}`}</button>
      ))}
      <BulkActionBarControls
        selection={selection}
        totalCount={3}
        loadedIds={[1, 2, 3]}
        loadedLabel="loaded"
        onSelectAllMatching={vitest.fn()}
        isSelectingAllMatching={false}
      />
      <BulkActionBarSaveButton selection={selection} mutation={mutation} />
    </>
  );
};

const serve = () =>
  server.use(
    http.get("/api/system/languages/profiles", () =>
      HttpResponse.json([{ profileId: 2, name: "French" }]),
    ),
    http.get("/api/system/workflows", () =>
      HttpResponse.json({ ...workflowList, data: [customWorkflow] }),
    ),
  );

const choose = async (ids: number[], placeholder: string, option: string) => {
  const user = userEvent.setup();

  await user.click(screen.getByRole("button", { name: `Pick ${ids.join()}` }));
  await user.click(screen.getByPlaceholderText(placeholder));
  await user.click(await screen.findByRole("option", { name: option }));
};

const save = async () => {
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: /^Save/ }));
};

describe("BulkActionBar", () => {
  beforeEach(() => {
    mutateAsync.mockReset();
    serve();
  });

  it("saves only the profile when only the profile is staged", async () => {
    customRender(<Harness />);

    await choose([1, 2], "Change Profile", "French");
    await save();

    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    expect(mutateAsync.mock.calls[0][0]).toStrictEqual({
      id: [1, 2],
      profileId: [2, 2],
    });
  });

  it("saves only the workflow when only the workflow is staged", async () => {
    customRender(<Harness />);

    await choose([1, 2], "Change Workflow", "Anime");

    expect(
      document.querySelector('[data-onboarding="profile-staged"]'),
    ).toBeNull();

    await save();

    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    expect(mutateAsync.mock.calls[0][0]).toStrictEqual({
      id: [1, 2],
      workflowId: [1, 1],
    });
  });

  it("sends one request for each combination of staged fields", async () => {
    customRender(<Harness />);

    await choose([1, 2], "Change Profile", "Clear");
    await choose([2, 3], "Change Workflow", "Default workflow");
    await save();

    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(3));
    expect(mutateAsync.mock.calls.map(([form]) => form)).toStrictEqual([
      { id: [1], profileId: [null] },
      { id: [2], profileId: [null], workflowId: [65535] },
      { id: [3], workflowId: [65535] },
    ]);
  });

  it("offers the default workflow when the list cannot be loaded", async () => {
    server.use(http.get("/api/system/workflows", () => HttpResponse.error()));
    customRender(<Harness />);

    await choose([1], "Change Workflow", "Default workflow");

    await save();

    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    expect(mutateAsync.mock.calls[0][0]).toStrictEqual({
      id: [1],
      workflowId: [65535],
    });
  });

  it("describes a pending change", async () => {
    customRender(<PendingChange change={{ workflowId: 1 }} />);

    expect(await screen.findByText(/Anime/)).toHaveTextContent(
      "Pending workflow: Anime",
    );
  });
});
