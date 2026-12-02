import userEvent from "@testing-library/user-event";
import { describe, expect, it, vitest } from "vitest";
import {
  useSportsEventsByLeagueId,
  useSportsSubtitleModification,
  useSubtitleInfos,
} from "@/apis/hooks";
import { useModals } from "@/modules/modals";
import { customRender, screen } from "@/tests";
import {
  useLanguageProfileBy,
  useProfileItemsToLanguages,
} from "@/utilities/languages";
import SportsUploadForm from "./SportsUploadForm";

vitest.mock("@/apis/hooks", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/apis/hooks")>();
  return {
    ...actual,
    useSportsEventsByLeagueId: vitest.fn(),
    useSportsSubtitleModification: vitest.fn(),
    useSubtitleInfos: vitest.fn(),
  };
});

vitest.mock("@/utilities/languages", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/utilities/languages")>();
  return {
    ...actual,
    useLanguageProfileBy: vitest.fn(),
    useProfileItemsToLanguages: vitest.fn(),
  };
});

vitest.mock("@/modules/modals", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/modules/modals")>();
  return { ...actual, useModals: vitest.fn() };
});

const league = { sportarrLeagueId: 4, profileId: 1 } as Item.SportsLeague;

const uploadTo = async (missingSince: string | null) => {
  const event = {
    sportsEventId: 12,
    sportarrLeagueId: 4,
    title: "UFC 300",
    season: 2024,
    episode: 1,
    subtitles: [],
    missingSince,
  } as unknown as Item.SportsEvent;
  const mutate = vitest.fn();
  vitest.mocked(useSportsEventsByLeagueId).mockReturnValue({
    data: [event],
  } as unknown as ReturnType<typeof useSportsEventsByLeagueId>);
  vitest.mocked(useSubtitleInfos).mockReturnValue({
    data: [{ filename: "UFC 300.en.srt", season: 2024, episode: 1 }],
  } as unknown as ReturnType<typeof useSubtitleInfos>);
  vitest.mocked(useSportsSubtitleModification).mockReturnValue({
    upload: { mutate },
  } as unknown as ReturnType<typeof useSportsSubtitleModification>);
  vitest.mocked(useLanguageProfileBy).mockReturnValue(undefined);
  vitest
    .mocked(useProfileItemsToLanguages)
    .mockReturnValue([
      { code2: "en", name: "English", hi: false, forced: false },
    ] as ReturnType<typeof useProfileItemsToLanguages>);
  vitest.mocked(useModals).mockReturnValue({
    closeSelf: vitest.fn(),
  } as unknown as ReturnType<typeof useModals>);

  customRender(
    <SportsUploadForm
      league={league}
      files={[new File(["1"], "UFC 300.en.srt")]}
    />,
  );
  await userEvent.click(screen.getByRole("button", { name: "Upload" }));

  return mutate;
};

describe("SportsUploadForm", () => {
  it("uploads a subtitle for a part on disk", async () => {
    expect(await uploadTo(null)).toHaveBeenCalledTimes(1);
  });

  it("uploads nothing for a part whose file is missing in Sportarr", async () => {
    expect(await uploadTo("2026-11-20T08:30:00Z")).not.toHaveBeenCalled();
  });
});
