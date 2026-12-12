import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import queryClient from "@/apis/queries";
import { subtitleContentsQueryKeys } from "@/apis/queries/keys";
import { createDefaultReducer } from "@/modules/socketio/reducer";
import { task } from "@/modules/task";
import { act, customRender, screen, waitFor } from "@/tests";
import server from "@/tests/mocks/node";
import TwoPointFitForm from "./TwoPointFit";

vi.mock("@/modules/task", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/modules/task")>();
  return { ...actual, task: { create: vi.fn() } };
});

const selection = {
  id: 1,
  seriesId: 10,
  subtitlesId: 2,
  type: "episode",
  language: "en",
  path: "/subtitles/sub.srt",
  hi: "False",
  forced: "False",
} satisfies FormType.ModifySubtitle;

const lineTime = (seconds: number): SubtitleContents.LineTime => ({
  hours: 0,
  minutes: 0,
  seconds,
  totalSeconds: seconds,
  microseconds: 0,
});

const subtitleLine = (
  index: number,
  content: string,
  seconds: number,
): SubtitleContents.Line => ({
  index,
  content,
  proprietary: "",
  start: lineTime(seconds),
  end: lineTime(seconds + 1),
});

describe("TwoPointFitForm", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("waits for fresh timestamps before initializing from a cached subtitle", async () => {
    queryClient.setQueryData(
      subtitleContentsQueryKeys.file(
        selection.type,
        selection.id,
        selection.path,
      ),
      {
        contents: [
          subtitleLine(1, "Old opening", 1),
          subtitleLine(2, "Old closing", 3),
        ],
        revision: 0,
      },
    );
    const subtitleRequest = Promise.withResolvers<void>();
    server.use(
      http.get("/api/subtitles/contents", async () => {
        await subtitleRequest.promise;
        return HttpResponse.json({
          data: [
            subtitleLine(1, "New opening", 5),
            subtitleLine(2, "New closing", 11),
          ],
        });
      }),
    );
    customRender(<TwoPointFitForm selections={[selection]} />);

    const alignButton = screen.getByRole("button", { name: "Align" });
    expect(alignButton).toBeDisabled();
    subtitleRequest.resolve();
    expect(
      await screen.findByDisplayValue("1: New opening"),
    ).toBeInTheDocument();

    await userEvent.setup().click(alignButton);

    expect(task.create).toHaveBeenCalledWith(
      selection.path,
      "Two-Point Fit",
      expect.any(Function),
      expect.objectContaining({
        action:
          "two_point_fit(rh=0,rm=0,rs=5,rms=0,oh=0,om=0,os=5,oms=0,from=6000,to=6000)",
      }),
    );
  });

  it("requires reselection of a changed anchor while keeping the unchanged anchor", async () => {
    const firstLine = subtitleLine(1, "Opening", 1);
    const lastLine = subtitleLine(2, "Closing", 3);
    server.use(
      http.get("/api/subtitles/contents", () =>
        HttpResponse.json({ data: [firstLine, lastLine] }),
      ),
    );
    customRender(<TwoPointFitForm selections={[selection]} />);
    const alignButton = screen.getByRole("button", { name: "Align" });
    await waitFor(() => expect(alignButton).toBeEnabled());

    server.use(
      http.get("/api/subtitles/contents", () =>
        HttpResponse.json({
          data: [subtitleLine(1, "Opening", 2), lastLine],
        }),
      ),
    );
    const episodeReducer = createDefaultReducer().find(
      (reducer) => reducer.key === "episode",
    );
    act(() => episodeReducer?.update?.([selection.id]));

    expect(
      await screen.findByText(/Reselect the affected lines/),
    ).toBeInTheDocument();
    expect(screen.getByDisplayValue("2: Closing")).toBeInTheDocument();
    expect(alignButton).toBeDisabled();

    const user = userEvent.setup();
    const [firstSelector] = screen.getAllByRole("combobox");
    firstSelector.focus();
    await user.keyboard("{ArrowDown}{Enter}");
    expect(firstSelector).toHaveValue("1: Opening");
    await user.click(alignButton);

    expect(task.create).toHaveBeenCalledWith(
      selection.path,
      "Two-Point Fit",
      expect.any(Function),
      expect.objectContaining({
        action:
          "two_point_fit(rh=0,rm=0,rs=2,rms=0,oh=0,om=0,os=2,oms=0,from=1000,to=1000)",
      }),
    );
  });
});
