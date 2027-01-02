import BaseApi from "./base";
import client from "./client";

// Statuses whose body the caller reads itself: the validation errors.
const validationErrors = { silentErrorStatuses: [400] };

// This API exchanges JSON bodies with camel case keys, so it bypasses the form
// data helpers of BaseApi and needs no key conversion.
class WorkflowApi extends BaseApi {
  constructor() {
    super("/system/workflows");
  }

  async list() {
    return this.get<Workflow.List>("");
  }

  async capabilities() {
    return this.get<Workflow.Capabilities>("/capabilities");
  }

  async create(definition: Workflow.Definition) {
    const response = await client.axios.post<Workflow.Item>(
      this.prefix,
      definition,
      validationErrors,
    );
    return response.data;
  }

  async update(id: number, definition: Workflow.Definition) {
    const response = await client.axios.put<Workflow.Item>(
      `${this.prefix}/${id}`,
      definition,
      // A 404 means the workflow was deleted: the caller says so.
      { silentErrorStatuses: [400, 404] },
    );
    return response.data;
  }

  async remove(id: number) {
    await this.delete(`/${id}`);
  }

  // The definition of a copy, without saving it.
  async previewCopy(id: number, mediaType: Workflow.MediaType) {
    const response = await client.axios.post<Workflow.Definition>(
      `${this.prefix}/${id}/duplicate`,
      { mediaType, save: false },
    );
    return response.data;
  }

  // mediaType is required to copy the default workflow.
  async duplicate(id: number, mediaType?: Workflow.MediaType) {
    const response = await client.axios.post<Workflow.Item>(
      `${this.prefix}/${id}/duplicate`,
      mediaType ? { mediaType } : undefined,
      validationErrors,
    );
    return response.data;
  }
}

const workflowApi = new WorkflowApi();
export default workflowApi;
