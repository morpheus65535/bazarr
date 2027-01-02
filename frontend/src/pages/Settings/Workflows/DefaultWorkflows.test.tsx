import { waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { beforeEach, describe, expect, it, vi, vitest } from "vitest";
import { baseSettings, setupMocks } from "@/pages/Settings/Languages/testing";
import { customRender, screen } from "@/tests";
import server from "@/tests/mocks/node";
import { customWorkflow, workflowList } from "@/tests/mocks/workflows";
import SettingsWorkflowsView from ".";

vi.mock("@/apis/hooks/system", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/apis/hooks/system")>();
  return {
    ...actual,
    useSystemSettings: vitest.fn(),
    useSettingsMutation: vitest.fn(),
  };
});

vi.mock("@/apis/hooks/languages", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("@/apis/hooks/languages")>();
  return {
    ...actual,
    useLanguages: vitest.fn(),
    useLanguageProfiles: vitest.fn(),
  };
});

const renderPage = (
  overrides?: Parameters<typeof setupMocks>[0],
  mutate?: ReturnType<typeof vitest.fn>,
) => {
  setupMocks(overrides, mutate);
  return customRender(<SettingsWorkflowsView />);
};

const saveButton = () => screen.getByRole("button", { name: /^Save( \d+)?$/ });

const workflowSelector = (name: string) =>
  screen.getByRole("combobox", { name });

// Every selector renders its own list of options, with the same names.
const workflowOption = (combobox: HTMLElement, name: string) => {
  const listbox = document.getElementById(
    combobox.getAttribute("aria-controls") ?? "",
  );

  if (!listbox) {
    throw new Error("The workflow list is closed");
  }

  return within(listbox).findByRole("option", { hidden: true, name });
};

describe("Default workflows", () => {
  beforeEach(() => {
    vitest.clearAllMocks();
    server.use(
      http.get("/api/system/workflows", () =>
        HttpResponse.json({ ...workflowList, data: [customWorkflow] }),
      ),
      http.get("/api/system/languages", () =>
        HttpResponse.json([
          { code2: "en", code3: "eng", name: "English", enabled: true },
        ]),
      ),
    );
  });

  it("offers the default workflows, without leagues when Sportarr is off", () => {
    renderPage();

    expect(workflowSelector("Series workflow")).toHaveValue("Default workflow");
    expect(workflowSelector("Movies workflow")).toHaveValue("Default workflow");
    expect(
      screen.queryByRole("combobox", { name: "Leagues workflow" }),
    ).not.toBeInTheDocument();
  });

  it.each([
    ["Series workflow", "settings-general-serie_default_workflow"],
    ["Movies workflow", "settings-general-movie_default_workflow"],
    ["Leagues workflow", "settings-general-league_default_workflow"],
  ])("saves the %s selector", async (label, key) => {
    const mutate = vitest.fn();
    renderPage(
      {
        settings: { general: { ...baseSettings.general, use_sportarr: true } },
      },
      mutate,
    );

    const selector = workflowSelector(label);
    await userEvent.click(selector);
    await userEvent.click(await workflowOption(selector, "Anime"));
    await userEvent.click(saveButton());

    const submitted = mutate.mock.calls[0][0] as Record<string, unknown>;

    expect(submitted[key]).toBe(1);
  });

  it("keeps the workflow when its selected option is clicked again", async () => {
    renderPage({
      settings: {
        general: { ...baseSettings.general, serie_default_workflow: 1 },
      },
    });

    const selector = workflowSelector("Series workflow");
    await waitFor(() => expect(selector).toHaveValue("Anime"));

    await userEvent.click(selector);
    await userEvent.click(await workflowOption(selector, "Anime"));

    expect(selector).toHaveValue("Anime");
  });

  it("drops a staged selection of a workflow deleted since", async () => {
    const stored = { workflows: [customWorkflow] };
    server.use(
      http.get("/api/system/workflows", () =>
        HttpResponse.json({ ...workflowList, data: stored.workflows }),
      ),
      http.delete("/api/system/workflows/1", () => {
        stored.workflows = [];
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderPage();

    const selector = workflowSelector("Series workflow");
    await userEvent.click(selector);
    await userEvent.click(await workflowOption(selector, "Anime"));
    expect(saveButton()).toBeEnabled();

    await userEvent.click(
      await screen.findByRole("button", { name: "Delete Anime" }),
    );
    await userEvent.click(
      await screen.findByRole("button", { name: "Delete" }),
    );

    await waitFor(() => expect(saveButton()).toBeDisabled());
    expect(selector).toHaveValue("Default workflow");
  });

  it("keeps a staged selection while a workflow is edited", async () => {
    const mutate = vitest.fn();
    renderPage(undefined, mutate);

    const selector = workflowSelector("Series workflow");
    await userEvent.click(selector);
    await userEvent.click(await workflowOption(selector, "Anime"));
    await userEvent.click(
      await screen.findByRole("button", { name: "Edit Anime" }),
    );

    // The editor has its own save.
    expect(
      screen.queryByRole("button", { name: /^Save( \d+)?$/ }),
    ).not.toBeInTheDocument();

    // Enter submits the surrounding settings form, which must not save.
    await userEvent.type(
      screen.getByRole("textbox", { name: "Workflow name" }),
      "{Enter}",
    );
    expect(mutate).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(workflowSelector("Series workflow")).toHaveValue("Anime");
    expect(saveButton()).toBeEnabled();
  });
});
