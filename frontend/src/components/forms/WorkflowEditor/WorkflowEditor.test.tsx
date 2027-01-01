import { fireEvent, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vitest } from "vitest";
import { customRender, screen } from "@/tests";
import {
  customWorkflow,
  defaultWorkflow,
  workflowCapabilities,
} from "@/tests/mocks/workflows";
import WorkflowEditor from "./index";
import { EditableWorkflowEditorProps } from "./types";
import { createWorkflowDefinition } from "./workflowDraft";

const languages: Language.Info[] = [
  { code2: "en", name: "English" },
  { code2: "fr", name: "French" },
];

const renderEditor = (overrides: Partial<EditableWorkflowEditorProps> = {}) => {
  const props: EditableWorkflowEditorProps = {
    workflow: customWorkflow,
    languages,
    isCreating: false,
    capabilities: workflowCapabilities,
    onSave: vitest.fn(),
    isSaving: false,
    serverErrors: [],
    onCancel: vitest.fn(),
    onDirtyChange: vitest.fn(),
    ...overrides,
  };

  const view = customRender(<WorkflowEditor {...props}></WorkflowEditor>);

  return {
    ...view,
    props,
    rerenderWith: (next: Partial<EditableWorkflowEditorProps>) =>
      view.rerender(<WorkflowEditor {...props} {...next}></WorkflowEditor>),
  };
};

const nameInput = () => screen.getByRole("textbox", { name: "Workflow name" });
const save = () =>
  userEvent.click(screen.getByRole("button", { name: "Save workflow" }));
const savedDefinition = (props: EditableWorkflowEditorProps) =>
  vitest.mocked(props.onSave).mock.calls[0][0];

const openAddMenu = async (name: string) => {
  await userEvent.click(screen.getByRole("button", { name }));
  return screen.findByRole("menu");
};

describe("WorkflowEditor", () => {
  it("shows the attempts, their steps and what they mean", () => {
    renderEditor();

    expect(screen.getByRole("group", { name: "Attempt 1" })).toBeVisible();
    expect(screen.getByText("Only French")).toBeInTheDocument();
    expect(screen.getByText("Scheduled only")).toBeInTheDocument();
    expect(
      screen.getByText("Translate from English to the wanted language."),
    ).toBeInTheDocument();
    expect(screen.getByText("What this means")).toBeInTheDocument();
    expect(
      screen.getByText(
        /search your providers for an English subtitle and translate it/,
      ),
    ).toBeInTheDocument();
  });

  it("saves a definition with exactly the keys of the API", async () => {
    const { props } = renderEditor();

    fireEvent.change(nameInput(), { target: { value: " Renamed " } });
    await save();

    const { readOnly, workflowId, ...definition } = customWorkflow;

    expect(readOnly).toBe(false);
    expect(workflowId).toBe(1);
    expect(savedDefinition(props)).toStrictEqual({
      ...definition,
      name: "Renamed",
    });
  });

  it("never saves the read-only keys of the default workflow", async () => {
    const { props } = renderEditor({
      workflow: { ...defaultWorkflow, name: "Copy" },
      isCreating: true,
    });

    await save();

    expect(Object.keys(savedDefinition(props).attempts[0]).sort()).toEqual([
      "id",
      "languages",
      "missingDays",
      "source",
      "transforms",
      "triggers",
    ]);
    expect(savedDefinition(props)).not.toHaveProperty("workflowId");
  });

  it("reports issues after the first save attempt and focuses the first", async () => {
    const { props } = renderEditor({
      workflow: createWorkflowDefinition(),
      isCreating: true,
    });

    expect(screen.queryByText(/issue to fix/)).not.toBeInTheDocument();

    await save();

    expect(await screen.findByText("1 issue to fix")).toBeInTheDocument();
    expect(screen.getByText("Give this workflow a name.")).toBeInTheDocument();
    expect(nameInput()).toHaveFocus();
    expect(props.onSave).not.toHaveBeenCalled();

    fireEvent.change(nameInput(), { target: { value: "Anime" } });

    expect(screen.queryByText(/issue to fix/)).not.toBeInTheDocument();
  });

  it("edits score thresholds, required and the source to keep", async () => {
    const { props } = renderEditor();

    fireEvent.change(
      screen.getByRole("textbox", {
        name: "Final step 1 episodes and sports score",
      }),
      { target: { value: "80" } },
    );
    await userEvent.click(
      screen.getByRole("switch", { name: "Final step 1 required" }),
    );
    await userEvent.click(
      screen.getByRole("switch", {
        name: "Attempt 1 step 1 keep the source subtitle",
      }),
    );
    await save();

    const definition = savedDefinition(props);

    expect(definition.finalSteps[0]).toStrictEqual({
      id: "f1",
      type: "sync",
      required: true,
      maxScore: { episode: 80, movie: 70, operator: "lte" },
    });
    expect(definition.attempts[0].transforms[0]).toMatchObject({
      type: "translate",
      keepSource: false,
    });
  });

  it("offers a translation only once per attempt and never as a final step", async () => {
    renderEditor();

    const attemptMenu = await openAddMenu("Add step");

    expect(
      within(attemptMenu).queryByRole("menuitem", { name: /Translate/ }),
    ).not.toBeInTheDocument();
    expect(
      within(attemptMenu).getByRole("menuitem", { name: /Run command/ }),
    ).toBeInTheDocument();

    await userEvent.keyboard("{Escape}");

    const finalMenu = await openAddMenu("Add final step");

    expect(
      within(finalMenu).queryByRole("menuitem", { name: /Translate/ }),
    ).not.toBeInTheDocument();
  });

  it("runs the command of the settings in a new command step", async () => {
    const { props } = renderEditor();

    const menu = await openAddMenu("Add final step");
    await userEvent.click(
      within(menu).getByRole("menuitem", { name: /Run command/ }),
    );

    expect(
      screen.queryByRole("textbox", { name: "Final step 2 command" }),
    ).not.toBeInTheDocument();
    await save();

    expect(savedDefinition(props).finalSteps[1]).toMatchObject({
      type: "command",
      command: null,
    });
  });

  it("keeps the written command while the settings one is chosen", async () => {
    renderEditor();

    const menu = await openAddMenu("Add final step");
    await userEvent.click(
      within(menu).getByRole("menuitem", { name: /Run command/ }),
    );
    const choose = (label: string) =>
      userEvent.click(
        within(
          screen.getByRole("radiogroup", {
            name: "Final step 2 command source",
          }),
        ).getByText(label),
      );
    const textbox = () =>
      screen.getByRole("textbox", { name: "Final step 2 command" });

    await choose("Write here");
    fireEvent.change(textbox(), { target: { value: "long script" } });
    await choose("As in the settings");
    await choose("Write here");

    expect(textbox()).toHaveValue("long script");
  });

  it("requires the text of a command written in the step", async () => {
    const { props } = renderEditor();

    const menu = await openAddMenu("Add final step");
    await userEvent.click(
      within(menu).getByRole("menuitem", { name: /Run command/ }),
    );
    await userEvent.click(
      within(
        screen.getByRole("radiogroup", {
          name: "Final step 2 command source",
        }),
      ).getByText("Write here"),
    );
    await save();

    expect(
      await screen.findByText(
        "Write the command to run, or use the one of the settings.",
      ),
    ).toBeInTheDocument();
    expect(props.onSave).not.toHaveBeenCalled();

    fireEvent.change(
      screen.getByRole("textbox", { name: "Final step 2 command" }),
      { target: { value: 'echo "{{subtitles}}"' } },
    );
    await save();

    expect(savedDefinition(props).finalSteps[1]).toStrictEqual({
      id: "f2",
      type: "command",
      command: 'echo "{{subtitles}}"',
      required: false,
      maxScore: { episode: null, movie: null, operator: "lte" },
    });
  });

  it("gives an existing subtitle attempt a translation it cannot lose", async () => {
    const { props } = renderEditor({
      workflow: createWorkflowDefinition("Existing"),
    });

    await userEvent.click(
      screen.getByRole("combobox", { name: "Attempt 1 source" }),
    );
    await userEvent.click(
      await screen.findByRole("option", { name: "An existing subtitle" }),
    );

    expect(
      screen.getByRole("button", {
        name: "Attempt 1 step 1: Existing subtitles must be translated",
      }),
    ).toBeDisabled();

    await save();

    expect(savedDefinition(props).attempts[0]).toMatchObject({
      source: "existing",
      transforms: [{ id: "t1", type: "translate", from: null }],
    });
  });

  it("warns about unavailable sources and steps", async () => {
    renderEditor({
      workflow: {
        ...createWorkflowDefinition("Warnings"),
        attempts: [
          {
            ...createWorkflowDefinition().attempts[0],
            source: "whisper",
          },
        ],
        finalSteps: [
          {
            id: "f1",
            type: "mods",
            mods: ["OCR_fixes"],
            required: false,
            maxScore: { episode: null, movie: null, operator: "lte" },
          },
          {
            id: "f2",
            type: "sync",
            required: false,
            maxScore: { episode: null, movie: null, operator: "lte" },
          },
        ],
      },
      capabilities: {
        ...workflowCapabilities,
        sources: {
          ...workflowCapabilities.sources,
          whisper: { available: false, reason: "Whisper is not enabled." },
        },
        transforms: {
          ...workflowCapabilities.transforms,
          mods: {
            available: false,
            reason: "No subtitle modification is selected.",
          },
          sync: { available: false, reason: "Sync is broken." },
        },
      },
    });

    expect(
      screen.getAllByText(
        "Whisper is not enabled. This attempt will be skipped.",
      ),
    ).toHaveLength(2);
    expect(
      screen.getAllByText("Sync is broken. This step will be skipped."),
    ).toHaveLength(2);
    expect(
      screen.queryByText(/No subtitle modification is selected/),
    ).not.toBeInTheDocument();
  });

  it("shows the errors of a refused save until their field changes", async () => {
    const { props, rerenderWith } = renderEditor();

    fireEvent.change(nameInput(), { target: { value: "Taken" } });
    await save();

    rerenderWith({
      serverErrors: [
        {
          path: ["name"],
          itemId: null,
          code: "duplicate_value",
          message: "This name is already used.",
        },
      ],
    });

    expect(
      await screen.findByText("This name is already used."),
    ).toBeInTheDocument();
    await waitFor(() => expect(nameInput()).toHaveFocus());
    expect(props.onSave).toHaveBeenCalledTimes(1);

    fireEvent.change(nameInput(), { target: { value: "Free" } });

    expect(
      screen.queryByText("This name is already used."),
    ).not.toBeInTheDocument();
  });

  it("confirms before removing an attempt with steps", async () => {
    const { props } = renderEditor();

    await userEvent.click(
      screen.getByRole("button", { name: "Remove Attempt 1" }),
    );

    const modal = await screen.findByRole("dialog");
    await userEvent.click(
      within(modal).getByRole("button", { name: "Remove" }),
    );

    await waitFor(() =>
      expect(
        screen.queryByRole("group", { name: "Attempt 1" }),
      ).not.toBeInTheDocument(),
    );

    await save();

    expect(await screen.findByText("Add at least one attempt.")).toBeVisible();
    expect(props.onSave).not.toHaveBeenCalled();
  });

  it("adds and reorders attempts", async () => {
    const { props } = renderEditor();

    await userEvent.click(
      screen.getByRole("button", { name: "Add another attempt" }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Move Attempt 2 up" }),
    );
    await save();

    expect(savedDefinition(props).attempts.map((value) => value.id)).toEqual([
      "a2",
      "a1",
    ]);
  });

  it("cancels at once when nothing changed", async () => {
    const { props } = renderEditor();

    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(props.onCancel).toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("asks to confirm before discarding changes on Escape", async () => {
    const { props } = renderEditor();

    fireEvent.change(nameInput(), { target: { value: "Changed" } });
    await waitFor(() =>
      expect(props.onDirtyChange).toHaveBeenLastCalledWith(true),
    );
    await userEvent.keyboard("{Escape}");

    const modal = await screen.findByRole("dialog");
    await userEvent.click(
      within(modal).getByRole("button", { name: "Discard" }),
    );

    expect(props.onCancel).toHaveBeenCalled();
  });
});

describe("WorkflowEditor read-only", () => {
  const translatingDefault: Workflow.Item = {
    ...defaultWorkflow,
    attempts: [
      { ...defaultWorkflow.attempts[0], whisperLastResort: true },
      {
        id: "embedded-translate",
        source: "embedded",
        languages: null,
        triggers: ["scheduled", "import", "manual"],
        missingDays: 0,
        transforms: [
          {
            id: "embedded-translate-step",
            type: "translate",
            from: null,
            keepSource: false,
            required: false,
            maxScore: { episode: null, movie: null, operator: "lte" },
          },
        ],
        whisperLastResort: false,
        onlyIfNoSourceFrom: "providers",
      },
    ],
    finalSteps: [
      {
        id: "sync",
        type: "sync",
        required: false,
        maxScore: { episode: 90, movie: null, operator: "lte" },
      },
    ],
  };

  const renderDefault = () => {
    const onDuplicate = vitest.fn();
    const onCancel = vitest.fn();

    customRender(
      <WorkflowEditor
        readOnly
        defaults={{
          series: translatingDefault,
          movie: defaultWorkflow,
          sports: defaultWorkflow,
        }}
        languages={languages}
        capabilities={workflowCapabilities}
        onDuplicate={onDuplicate}
        isDuplicating={false}
        onCancel={onCancel}
      ></WorkflowEditor>,
    );

    return { onCancel, onDuplicate };
  };

  it("shows the default workflow as text with its hidden rules and settings", () => {
    renderDefault();

    const panel = screen.getByRole("tabpanel");

    expect(within(panel).queryByRole("textbox")).not.toBeInTheDocument();
    expect(
      within(panel).queryByRole("button", { name: /Remove/ }),
    ).not.toBeInTheDocument();
    expect(
      within(panel).getAllByText(
        /including embedded subtitles and Whisper when they are enabled/,
      ),
    ).toHaveLength(1);
    expect(
      within(panel).getAllByText(/Whisper subtitle is used as a last resort/)
        .length,
    ).toBeGreaterThan(0);
    expect(
      within(panel).getByText("Only if no source subtitle was found online."),
    ).toBeInTheDocument();
    expect(
      within(panel).getByText(
        "The extracted track in English is removed once translated. A file you already had is never removed.",
      ),
    ).toBeInTheDocument();
    expect(
      within(panel).getByRole("link", { name: "Audio synchronization" }),
    ).toHaveAttribute("href", "/settings/subtitles/processing");
    expect(
      within(panel).queryByText(/will be skipped/),
    ).not.toBeInTheDocument();
  });

  it("duplicates the visible tab", async () => {
    const { onDuplicate } = renderDefault();

    await userEvent.click(screen.getByRole("tab", { name: "Movies" }));
    await userEvent.click(screen.getByRole("button", { name: "Duplicate" }));

    expect(onDuplicate).toHaveBeenCalledWith("movie");
  });

  it("closes on Escape", async () => {
    const { onCancel } = renderDefault();

    await userEvent.keyboard("{Escape}");

    expect(onCancel).toHaveBeenCalled();
  });
});
