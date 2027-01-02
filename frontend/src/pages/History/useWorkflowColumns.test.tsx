import { http, HttpResponse } from "msw/http";
import { customRender, screen } from "@/tests";
import server from "@/tests/mocks/node";
import { customWorkflow, workflowList } from "@/tests/mocks/workflows";
import MoviesHistoryView from "./Movies";
import SeriesHistoryView from "./Series";
import SportsHistoryView from "./Sports";

const entry = (title: string, overrides: Partial<History.Base> = {}) => ({
  action: 1,
  title,
  seriesTitle: title,
  leagueTitle: title,
  radarrId: 1,
  sonarrSeriesId: 1,
  sportarrLeagueId: 1,
  language: { code2: "en", name: "English" },
  timestamp: "now",
  parsed_timestamp: "today",
  description: "Description",
  matches: [],
  dont_matches: [],
  upgradable: false,
  blacklisted: false,
  workflowId: null,
  workflowName: null,
  workflowAttempt: null,
  ...overrides,
});

const serve = (
  path: string,
  entries: ReturnType<typeof entry>[],
  custom: Workflow.Item[] = [],
) => {
  server.use(
    http.get(path, () =>
      HttpResponse.json({ data: entries, total: entries.length }),
    ),
    http.get("/api/system/workflows", () =>
      HttpResponse.json({ ...workflowList, data: custom }),
    ),
  );
};

const header = () => screen.queryByRole("columnheader", { name: "Workflow" });

describe.each([
  ["series", "/api/episodes/history", SeriesHistoryView],
  ["movies", "/api/movies/history", MoviesHistoryView],
  ["sports", "/api/sports/history", SportsHistoryView],
])("Workflow column of the %s history", (_, path, View) => {
  it("should show the workflow name and the successful attempt", async () => {
    serve(path, [
      entry("First", {
        workflowId: 1,
        workflowName: "Anime",
        workflowAttempt: { id: "a1", source: "whisper" },
      }),
    ]);

    customRender(<View />);

    expect(await screen.findByText("Anime")).toBeInTheDocument();
    expect(screen.getByText("Whisper")).toBeInTheDocument();
    expect(header()).toBeInTheDocument();
  });

  it("should name a deleted workflow", async () => {
    serve(path, [entry("First", { workflowId: 7 })]);

    customRender(<View />);

    expect(await screen.findByText("Deleted workflow")).toBeInTheDocument();
  });

  it("should hide the column when only the default workflow is in play", async () => {
    serve(path, [
      entry("First"),
      entry("Second", {
        workflowId: 65535,
        workflowName: "Default workflow",
        workflowAttempt: { id: "providers", source: "providers" },
      }),
    ]);

    customRender(<View />);

    expect(await screen.findByText("Second")).toBeInTheDocument();
    expect(header()).not.toBeInTheDocument();
    expect(screen.queryByText("Default workflow")).not.toBeInTheDocument();
  });

  it("should show default workflow entries once a custom workflow exists", async () => {
    serve(
      path,
      [
        entry("First"),
        entry("Second", {
          workflowId: 65535,
          workflowName: "Default workflow",
        }),
      ],
      [customWorkflow],
    );

    customRender(<View />);

    expect(await screen.findByText("Default workflow")).toBeInTheDocument();
    expect(header()).toBeInTheDocument();
    // Older entries and manual picks have nothing more to show.
    expect(screen.queryByText("Subtitle providers")).not.toBeInTheDocument();
    expect(screen.queryByText("Deleted workflow")).not.toBeInTheDocument();
  });
});
