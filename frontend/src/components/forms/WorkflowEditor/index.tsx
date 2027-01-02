import { FunctionComponent } from "react";
import DefaultWorkflowView from "./DefaultWorkflowView";
import EditableWorkflowEditor from "./EditableWorkflowEditor";
import { WorkflowEditorProps } from "./types";

// Editor of a custom workflow, or read-only view of the default workflow with
// the same components. A new definition comes from createWorkflowDefinition
// in ./workflowDraft.
const WorkflowEditor: FunctionComponent<WorkflowEditorProps> = (props) =>
  props.readOnly ? (
    <DefaultWorkflowView {...props}></DefaultWorkflowView>
  ) : (
    <EditableWorkflowEditor {...props}></EditableWorkflowEditor>
  );

export default WorkflowEditor;
