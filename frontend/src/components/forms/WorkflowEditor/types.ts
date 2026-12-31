// Contract between the workflow editor and the page opening it. As with
// ProfileEditor, the page mounts one editor per session (give it a `key`) in
// place of the list. Unlike it, the editor's result is saved through the API at
// once. The editor is controlled by the page for data and requests: it neither
// fetches nor saves.

interface WorkflowEditorBaseProps {
  // Enabled languages, for the attempt filters and translation sources.
  languages: readonly Language.Info[];
  // Leaves the editor. In edit mode the editor first confirms discarding
  // changes, so the page only has to close.
  onCancel: () => void;
}

export interface EditableWorkflowEditorProps extends WorkflowEditorBaseProps {
  readOnly?: false;
  // Initial value of the draft: the saved workflow, or a new one. An Item can be
  // passed as is. Later changes of this prop are ignored.
  workflow: Workflow.Definition;
  // "Create workflow" or "Edit workflow". The page creates or updates on save.
  isCreating: boolean;
  // Warnings for unavailable sources and steps. Absent until loaded: no warning.
  capabilities?: Workflow.Capabilities;
  // Called with a definition which passed the editor's own validation.
  onSave: (definition: Workflow.Definition) => void;
  // The save is in progress.
  isSaving: boolean;
  // Errors of the last refused save, empty otherwise. A new array for each
  // refusal. `path` refers to the definition given to `onSave`.
  serverErrors: readonly Workflow.ValidationError[];
  onDirtyChange: (isDirty: boolean) => void;
}

// The default workflow. It has no availability warnings.
export interface ReadOnlyWorkflowEditorProps extends WorkflowEditorBaseProps {
  readOnly: true;
  // One view per media tab. The editor holds the selected tab.
  defaults: Workflow.List["default"];
  // Copies the workflow of the visible tab.
  onDuplicate: (mediaType: Workflow.MediaType) => void;
  isDuplicating: boolean;
  // Optional. Only `transforms.translate.defaultSource` is read, to name the
  // language the default workflow translates from (its steps have
  // `from: null`). No warning is shown.
  capabilities?: Workflow.Capabilities;
}

export type WorkflowEditorProps =
  EditableWorkflowEditorProps | ReadOnlyWorkflowEditorProps;
