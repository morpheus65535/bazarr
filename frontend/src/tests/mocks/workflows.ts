import { http, HttpResponse } from "msw/http";
import { DefaultWorkflowId } from "@/constants";

const noCondition: Workflow.ScoreCondition = {
  episode: null,
  movie: null,
  operator: "lte",
};

export const defaultWorkflow: Workflow.Item = {
  workflowId: DefaultWorkflowId,
  readOnly: true,
  version: 1,
  name: "Default workflow",
  tag: null,
  attempts: [
    {
      id: "providers",
      source: "providers",
      languages: null,
      triggers: ["scheduled", "import", "manual"],
      missingDays: 0,
      transforms: [],
      whisperLastResort: false,
      onlyIfNoSourceFrom: null,
    },
  ],
  finalSteps: [],
};

export const customWorkflow: Workflow.Item = {
  workflowId: 1,
  readOnly: false,
  version: 1,
  name: "Anime",
  tag: "anime",
  attempts: [
    {
      id: "a1",
      source: "providers",
      languages: ["fr"],
      triggers: ["scheduled"],
      missingDays: 7,
      transforms: [
        {
          id: "t1",
          type: "translate",
          from: "en",
          keepSource: true,
          required: true,
          maxScore: noCondition,
        },
      ],
    },
  ],
  finalSteps: [
    {
      id: "f1",
      type: "sync",
      required: false,
      maxScore: { episode: 90, movie: 70, operator: "lte" },
    },
  ],
};

export const workflowList: Workflow.List = {
  data: [],
  default: {
    series: defaultWorkflow,
    movie: defaultWorkflow,
    sports: defaultWorkflow,
  },
};

const available: Workflow.Availability = { available: true, reason: null };

export const workflowCapabilities: Workflow.Capabilities = {
  sources: {
    providers: available,
    embedded: available,
    whisper: available,
    existing: available,
  },
  transforms: {
    translate: { ...available, defaultSource: "en" },
    sync: available,
    mods: available,
    command: available,
  },
};

// Installed for every test. Override with server.use.
export const workflowHandlers = [
  http.get("/api/system/workflows", () => HttpResponse.json(workflowList)),
  http.get("/api/system/workflows/capabilities", () =>
    HttpResponse.json(workflowCapabilities),
  ),
];
