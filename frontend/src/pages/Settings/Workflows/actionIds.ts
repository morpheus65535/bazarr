// Ids of the list actions, to give the focus back after an editor closes.
export const createActionId = "workflow-create-action";
export const viewDefaultActionId = "workflow-view-default";
export const editActionId = (id: number) => `workflow-edit-${id}`;
