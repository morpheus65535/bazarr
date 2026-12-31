import { act } from "react";
import { UseMutationResult } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { describe, expect, it, vitest } from "vitest";
import { useLanguageProfiles } from "@/apis/hooks";
import { useModals } from "@/modules/modals";
import { customRender, screen } from "@/tests";
import server from "@/tests/mocks/node";
import { customWorkflow, workflowList } from "@/tests/mocks/workflows";
import ItemEditForm from "./ItemEditForm";

vitest.mock("@/apis/hooks", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/apis/hooks")>();
  return { ...actual, useLanguageProfiles: vitest.fn() };
});

vitest.mock("@/modules/modals", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/modules/modals")>();
  return { ...actual, useModals: vitest.fn() };
});

const mockUseLanguageProfiles = vitest.mocked(useLanguageProfiles);
const mockUseModals = vitest.mocked(useModals);

const profiles = [
  { profileId: 1, name: "English" },
  { profileId: 2, name: "French" },
];

const item = {
  profileId: 1,
  workflowId: 65535,
  audioLanguage: [{ code2: "en", name: "English" }],
  radarrId: 5,
  title: "Movie Title",
  path: "/movie/path",
  sceneName: "movie.scene",
  subtitles: [],
  missingSubtitles: [],
  tags: [],
  monitored: true,
  year: "2024",
  description: "",
  sortTitle: "Movie Title",
  subtitlesCount: 0,
} as unknown as Item.Base;

describe("ItemEditForm", () => {
  beforeEach(() => {
    vitest.clearAllMocks();
  });

  const renderForm = (
    props?: Partial<React.ComponentProps<typeof ItemEditForm>>,
  ) => {
    const closeSelf = vitest.fn();
    mockUseModals.mockReturnValue({
      closeSelf,
    } as unknown as ReturnType<typeof useModals>);
    mockUseLanguageProfiles.mockReturnValue({
      data: profiles,
      isFetching: false,
    } as unknown as ReturnType<typeof useLanguageProfiles>);

    const mutate = vitest.fn();
    const mutation = {
      mutate,
      isPending: false,
    } as unknown as UseMutationResult<
      void,
      unknown,
      FormType.ModifyItem,
      unknown
    >;

    const onComplete = vitest.fn();
    const onCancel = vitest.fn();

    customRender(
      <ItemEditForm
        mutation={mutation}
        item={item}
        onComplete={onComplete}
        onCancel={onCancel}
        {...props}
      />,
    );

    return { mutation, mutate, onComplete, onCancel, closeSelf };
  };

  it("renders the form with the profile selector", () => {
    renderForm();

    expect(screen.getByText("Languages Profile")).toBeInTheDocument();
    expect(screen.getByText("Audio Languages")).toBeInTheDocument();
  });

  const choose = async (
    user: ReturnType<typeof userEvent.setup>,
    label: string,
    option: string,
  ) => {
    await user.click(screen.getByRole("combobox", { name: label }));
    await user.click(await screen.findByRole("option", { name: option }));
  };

  const serveWorkflows = () =>
    server.use(
      http.get("/api/system/workflows", () =>
        HttpResponse.json({ ...workflowList, data: [customWorkflow] }),
      ),
    );

  it("submits only the changed profile", async () => {
    const { mutate, onComplete, closeSelf } = renderForm();
    const user = userEvent.setup();

    await choose(user, "Languages Profile", "French");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(mutate).toHaveBeenCalledTimes(1);

    const mutateArgs = mutate.mock.calls[0];
    const payload = mutateArgs[0];
    const options = mutateArgs[1];

    expect(payload).toStrictEqual({
      id: [5],
      profileId: [profiles[1].profileId],
    });
    expect(options.onSuccess).toBeInstanceOf(Function);
    expect(options.onError).toBeInstanceOf(Function);

    act(() => {
      options.onSuccess();
    });

    expect(onComplete).toHaveBeenCalledTimes(1);
    expect(closeSelf).toHaveBeenCalledTimes(1);
  });

  it("shows a notification on mutation error", async () => {
    const { mutate, onComplete, closeSelf } = renderForm();
    const user = userEvent.setup();

    await choose(user, "Languages Profile", "French");
    await user.click(screen.getByRole("button", { name: "Save" }));

    act(() => {
      mutate.mock.calls[0][1].onError();
    });

    expect(onComplete).not.toHaveBeenCalled();
    expect(closeSelf).not.toHaveBeenCalled();
  });

  it("submits only the changed workflow", async () => {
    serveWorkflows();
    const { mutate } = renderForm();
    const user = userEvent.setup();

    await choose(user, "Subtitle Workflow", "Anime");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(mutate.mock.calls[0][0]).toStrictEqual({
      id: [5],
      workflowId: [1],
    });
  });

  it("submits the profile and the workflow together", async () => {
    serveWorkflows();
    const { mutate } = renderForm();
    const user = userEvent.setup();

    await user.click(
      screen.getByRole("combobox", { name: "Languages Profile" }),
    );
    // Choosing the selected profile again clears it.
    await user.click(await screen.findByRole("option", { name: "English" }));
    await choose(user, "Subtitle Workflow", "Anime");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(mutate.mock.calls[0][0]).toStrictEqual({
      id: [5],
      profileId: [null],
      workflowId: [1],
    });
  });

  it("sends nothing when nothing changed", async () => {
    const { mutate, closeSelf } = renderForm();
    const user = userEvent.setup();

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(mutate).not.toHaveBeenCalled();
    expect(closeSelf).toHaveBeenCalledTimes(1);
  });

  it("keeps the default workflow usable when the list cannot be loaded", async () => {
    server.use(http.get("/api/system/workflows", () => HttpResponse.error()));
    const { mutate } = renderForm({
      item: { ...item, workflowId: 3 } as Item.Base,
    });
    const user = userEvent.setup();
    const selector = screen.getByRole("combobox", {
      name: "Subtitle Workflow",
    });

    expect(
      await screen.findByText("Could not load the list of custom workflows."),
    ).toBeInTheDocument();
    expect(selector).toHaveValue("Current workflow");

    await choose(user, "Subtitle Workflow", "Default workflow");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(mutate.mock.calls[0][0]).toStrictEqual({
      id: [5],
      workflowId: [65535],
    });
  });

  it("does not deselect the workflow", async () => {
    const { mutate } = renderForm();
    const user = userEvent.setup();

    await choose(user, "Subtitle Workflow", "Default workflow");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(
      screen.getByRole("combobox", { name: "Subtitle Workflow" }),
    ).toHaveValue("Default workflow");
    expect(mutate).not.toHaveBeenCalled();
  });

  it("cancels and closes the modal", async () => {
    const { onCancel, closeSelf } = renderForm();
    const user = userEvent.setup();

    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(closeSelf).toHaveBeenCalledTimes(1);
  });

  it("shows an error when item has no valid id", async () => {
    const badItem = { ...item, radarrId: null as unknown as number };

    const { mutation } = renderForm({ item: badItem as Item.Base });
    const user = userEvent.setup();

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(mutation.mutate).not.toHaveBeenCalled();
    expect(screen.getByText("Invalid profile")).toBeInTheDocument();
  });
});
