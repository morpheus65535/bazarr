import { FunctionComponent } from "react";
import { createBrowserRouter, Link, RouterProvider } from "react-router";
import { fireEvent, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { beforeEach, describe, expect, it } from "vitest";
import queryClient from "@/apis/queries";
import { AllProviders } from "@/providers";
import { customRender, rawRender, screen } from "@/tests";
import server from "@/tests/mocks/node";
import {
  customWorkflow,
  defaultWorkflow,
  workflowList,
} from "@/tests/mocks/workflows";
import SettingsWorkflowsView from ".";

const copy: Workflow.Item = {
  ...customWorkflow,
  workflowId: 2,
  name: "Default workflow (copy)",
  tag: null,
};

// The list the API currently returns.
const api = { stored: [] as Workflow.Item[] };

const serveList = () =>
  server.use(
    http.get("/api/system/workflows", () =>
      HttpResponse.json({ ...workflowList, data: api.stored }),
    ),
    http.get("/api/system/languages", () =>
      HttpResponse.json([
        { code2: "en", code3: "eng", name: "English", enabled: true },
        { code2: "fr", code3: "fre", name: "French", enabled: true },
      ]),
    ),
  );

const renderPage = () => customRender(<SettingsWorkflowsView />);

const button = (name: string) => screen.findByRole("button", { name });
const click = async (name: string) => userEvent.click(await button(name));
const nameInput = () => screen.getByRole("textbox", { name: "Workflow name" });
const rename = (value: string) =>
  fireEvent.change(nameInput(), { target: { value } });
const refresh = () => queryClient.invalidateQueries();

describe("SettingsWorkflowsView", () => {
  beforeEach(() => {
    api.stored = [customWorkflow];
    serveList();
  });

  it("lists the default workflow first, then the custom ones", async () => {
    renderPage();

    await button("Edit Anime");
    const names = screen
      .getAllByRole("group")
      .map((card) => card.getAttribute("aria-label"));

    expect(names).toEqual(["Default workflow", "Anime"]);
    expect(
      screen.getByText(/search your providers for an English subtitle/),
    ).toBeInTheDocument();
  });

  it("shows an empty state without custom workflows", async () => {
    api.stored = [];
    renderPage();

    expect(
      await screen.findByText("No custom workflows yet"),
    ).toBeInTheDocument();
  });

  it("reports a loading failure and retries", async () => {
    server.use(
      http.get(
        "/api/system/workflows",
        () => new HttpResponse(null, { status: 500 }),
      ),
    );
    renderPage();

    expect(
      await screen.findByText("Workflows could not be loaded"),
    ).toBeInTheDocument();

    serveList();
    await click("Retry");

    expect(await button("Edit Anime")).toBeInTheDocument();
  });

  it("creates a workflow and returns to the list", async () => {
    const received: Workflow.Definition[] = [];
    server.use(
      http.post("/api/system/workflows", async ({ request }) => {
        received.push((await request.json()) as Workflow.Definition);
        api.stored = [...api.stored, { ...copy, name: "Docs" }];
        return HttpResponse.json(api.stored[1], { status: 201 });
      }),
    );
    renderPage();

    await click("Create workflow");
    rename("Docs");
    await click("Save workflow");

    expect(await button("Edit Docs")).toBeInTheDocument();
    expect(received[0]?.name).toBe("Docs");
  });

  it("shows the errors of a refused update", async () => {
    server.use(
      http.put("/api/system/workflows/1", () =>
        HttpResponse.json(
          {
            errors: [
              {
                path: ["name"],
                itemId: null,
                code: "duplicate_value",
                message: "This name is already used.",
              },
            ],
          },
          { status: 400 },
        ),
      ),
    );
    renderPage();

    await click("Edit Anime");
    rename("Films");
    await click("Save workflow");

    expect(
      await screen.findByText("This name is already used."),
    ).toBeInTheDocument();
    expect(nameInput()).toHaveValue("Films");
  });

  it("keeps the draft when the workflow is changed elsewhere", async () => {
    renderPage();

    await click("Edit Anime");
    rename("Mine");
    api.stored = [{ ...customWorkflow, name: "Theirs" }];
    await refresh();

    expect(await screen.findByText(/changed elsewhere/)).toBeInTheDocument();
    expect(nameInput()).toHaveValue("Mine");
  });

  it("keeps the draft of a deleted workflow as a new one", async () => {
    const received: Workflow.Definition[] = [];
    server.use(
      http.post("/api/system/workflows", async ({ request }) => {
        received.push((await request.json()) as Workflow.Definition);
        return HttpResponse.json(copy, { status: 201 });
      }),
    );
    renderPage();

    await click("Edit Anime");
    rename("Mine");
    api.stored = [];
    await refresh();

    expect(
      await screen.findByText("This workflow was deleted"),
    ).toBeInTheDocument();
    expect(nameInput()).toHaveValue("Mine");

    await click("Keep as a new workflow");
    expect(nameInput()).toHaveValue("Mine");
    await click("Save workflow");

    await waitFor(() => expect(received[0]?.name).toBe("Mine"));
    expect(await button("Create workflow")).toBeInTheDocument();
  });

  it("says that a saved workflow was deleted", async () => {
    server.use(
      http.put("/api/system/workflows/1", () =>
        HttpResponse.json("Workflow not found", { status: 404 }),
      ),
    );
    renderPage();

    await click("Edit Anime");
    rename("Mine");
    await click("Save workflow");

    expect(
      await screen.findByText("This workflow has been deleted."),
    ).toBeInTheDocument();
    expect(screen.getByText("This workflow was deleted")).toBeInTheDocument();
    expect(nameInput()).toHaveValue("Mine");
  });

  it("deletes a workflow after confirmation", async () => {
    const deletions: number[] = [];
    server.use(
      http.delete("/api/system/workflows/1", () => {
        deletions.push(1);
        api.stored = [];
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderPage();

    await click("Delete Anime");
    const dialog = await screen.findByRole("dialog");

    expect(dialog).toHaveTextContent("return to the default workflow");
    expect(dialog).toHaveTextContent("default workflow for new media");
    expect(deletions).toHaveLength(0);

    await userEvent.click(
      within(dialog).getByRole("button", { name: "Delete" }),
    );

    expect(
      await screen.findByText("No custom workflows yet"),
    ).toBeInTheDocument();
    expect(deletions).toHaveLength(1);
  });

  it("duplicates a custom workflow in the list", async () => {
    server.use(
      http.post("/api/system/workflows/1/duplicate", () => {
        api.stored = [...api.stored, { ...copy, name: "Anime (copy)" }];
        return HttpResponse.json(api.stored[1], { status: 201 });
      }),
    );
    renderPage();

    await click("Duplicate Anime");

    expect(await button("Edit Anime (copy)")).toBeInTheDocument();
  });

  it("opens an unsaved copy of the visible default workflow", async () => {
    const bodies: unknown[] = [];
    server.use(
      http.post(
        "/api/system/workflows/65535/duplicate",
        async ({ request }) => {
          bodies.push(await request.json());
          return HttpResponse.json({
            version: copy.version,
            name: copy.name,
            tag: null,
            attempts: copy.attempts,
            finalSteps: copy.finalSteps,
          });
        },
      ),
    );
    renderPage();

    await click("View default workflow");
    expect(
      screen.getByRole("heading", { name: defaultWorkflow.name }),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: "Movies" }));
    await click("Duplicate");

    expect(
      await screen.findByRole("heading", { name: "Create workflow" }),
    ).toBeInTheDocument();
    expect(nameInput()).toHaveValue(copy.name);
    expect(bodies).toEqual([{ mediaType: "movie", save: false }]);

    await click("Cancel");

    expect(await button("Edit Anime")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: `Edit ${copy.name}` }),
    ).not.toBeInTheDocument();
  });

  it("shows how many media use a workflow, also when deleting it", async () => {
    api.stored = [
      { ...customWorkflow, usage: { series: 2, movie: 1, sports: 0 } },
    ];
    renderPage();

    expect(
      await screen.findByText("Used by 2 series and 1 movie."),
    ).toBeInTheDocument();

    await click("Delete Anime");

    expect(
      await screen.findByText(/It is used by 2 series and 1 movie/),
    ).toBeInTheDocument();
  });

  it("asks before leaving with unsaved changes", async () => {
    const Page: FunctionComponent = () => (
      <>
        <Link to="/elsewhere">Leave page</Link>
        <SettingsWorkflowsView />
      </>
    );
    window.history.pushState({}, "", "/");
    const router = createBrowserRouter([
      { path: "/", element: <Page /> },
      { path: "/elsewhere", element: <p>Elsewhere</p> },
    ]);
    rawRender(
      <AllProviders>
        <RouterProvider router={router} />
      </AllProviders>,
    );

    await click("Edit Anime");
    rename("Mine");
    await userEvent.click(screen.getByRole("link", { name: "Leave page" }));

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("unsaved workflow edit");
    await userEvent.click(within(dialog).getByRole("button", { name: "Stay" }));
    expect(nameInput()).toHaveValue("Mine");
  });
});
