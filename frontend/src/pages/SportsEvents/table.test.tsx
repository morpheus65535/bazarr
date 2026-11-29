import { createRef } from "react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vitest } from "vitest";
import { SportsEventHistoryModal } from "@/components/modals";
import { AppTable as TableInstance } from "@/components/tables/features";
import { useModals } from "@/modules/modals";
import { customRender, screen } from "@/tests";
import Table from "./table";

vitest.mock("@/modules/modals", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/modules/modals")>();
  return { ...actual, useModals: vitest.fn() };
});

const mockUseModals = vitest.mocked(useModals);

const createEvent = (
  overrides: Partial<Item.SportsEvent> = {},
): Item.SportsEvent =>
  ({
    sportsEventId: 12,
    sportarrLeagueId: 4,
    title: "UFC 300",
    partName: null,
    partNumber: 0,
    season: 2024,
    episode: 1,
    monitored: true,
    path: "/sports/ufc/ufc-300.mkv",
    sceneName: "UFC.300",
    broadcastDate: "2024-04-13",
    audioLanguage: [],
    subtitles: [],
    missingSubtitles: [],
    ...overrides,
  }) as Item.SportsEvent;

const mountTable = (event: Item.SportsEvent) => {
  const openContextModal = vitest.fn();
  mockUseModals.mockReturnValue({
    openContextModal,
  } as unknown as ReturnType<typeof useModals>);

  customRender(
    <Table
      ref={createRef<TableInstance<Item.SportsEvent>>()}
      events={[event]}
      onAllRowsExpandedChanged={vitest.fn()}
    />,
  );

  return openContextModal;
};

describe("SportsEvents table", () => {
  it("names the part in the history modal title", async () => {
    const event = createEvent({ partName: "Main Card" });
    const openContextModal = mountTable(event);

    await userEvent.click(screen.getByRole("button", { name: "History" }));

    expect(openContextModal).toHaveBeenCalledWith(
      SportsEventHistoryModal,
      { event },
      { title: "History - UFC 300 - Main Card" },
    );
  });

  it("marks a part whose file Sportarr cannot find", async () => {
    mountTable(createEvent({ missingSince: "2026-11-20T08:30:00Z" }));

    await userEvent.hover(screen.getByText("Missing"));

    const since = new Date("2026-11-20T08:30:00Z").toLocaleDateString();
    expect(
      await screen.findByText(`Missing in Sportarr since ${since}`),
    ).toBeInTheDocument();
  });

  it("offers no subtitle search while the file is missing", async () => {
    mountTable(
      createEvent({
        missingSince: "2026-11-20T08:30:00Z",
        missingSubtitles: [
          { code2: "fr", name: "French", hi: false, forced: false },
        ] as Item.SportsEvent["missingSubtitles"],
      }),
    );

    await userEvent.hover(screen.getByText("fr"));

    expect(
      await screen.findByText("The file is missing in Sportarr"),
    ).toBeInTheDocument();
    expect(screen.queryByText("Search")).not.toBeInTheDocument();
  });

  it("shows no marker for a part on disk", () => {
    mountTable(createEvent());

    expect(screen.queryByText("Missing")).not.toBeInTheDocument();
  });

  it("uses the event title alone for a single file event", async () => {
    const event = createEvent();
    const openContextModal = mountTable(event);

    await userEvent.click(screen.getByRole("button", { name: "History" }));

    expect(openContextModal).toHaveBeenCalledWith(
      SportsEventHistoryModal,
      { event },
      { title: "History - UFC 300" },
    );
  });
});
