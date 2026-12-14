import { useNavigate } from "react-router";
import {
  Spotlight,
  SpotlightActionData,
  SpotlightActionGroupData,
  SpotlightProps,
  useSpotlight,
} from "@mantine/spotlight";
import { describe, expect, it, vitest } from "vitest";
import { useServerSearch } from "@/apis/hooks";
import { CustomRouteObject } from "@/Router/type";
import { useRouteItems } from "@/Router/useRouteItems";
import { customRender } from "@/tests";
import AppSpotlight from "./AppSpotlight";

vitest.mock("react-router", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react-router")>();
  return { ...actual, useNavigate: vitest.fn() };
});

vitest.mock("@/Router/useRouteItems", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("@/Router/useRouteItems")>();
  return { ...actual, useRouteItems: vitest.fn() };
});

// The real spotlight renders its actions only while it is open. Capture the
// actions it receives instead.
vitest.mock("@mantine/spotlight", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@mantine/spotlight")>();
  return {
    ...actual,
    useSpotlight: vitest.fn(),
    Spotlight: vitest.fn(() => null),
  };
});

vitest.mock("@/apis/hooks", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/apis/hooks")>();
  return { ...actual, useServerSearch: vitest.fn() };
});

vitest.mock("@/utilities", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/utilities")>();
  return { ...actual, useDebouncedValue: vitest.fn((v) => v) };
});

const mockUseNavigate = vitest.mocked(useNavigate);
const mockUseRouteItems = vitest.mocked(useRouteItems);
const mockUseSpotlight = vitest.mocked(useSpotlight);
const mockUseServerSearch = vitest.mocked(useServerSearch);
const mockSpotlight = vitest.mocked(
  Spotlight as unknown as (props: SpotlightProps) => null,
);

describe("AppSpotlight sports results", () => {
  it("links a league result to the league page", () => {
    const navigate = vitest.fn();
    mockUseNavigate.mockReturnValue(navigate);
    mockUseRouteItems.mockReturnValue([] as CustomRouteObject[]);
    mockUseSpotlight.mockReturnValue({ query: "ufc" } as ReturnType<
      typeof useSpotlight
    >);
    mockUseServerSearch.mockReturnValue({
      data: [
        { sonarrSeriesId: 1, title: "UFC Embedded", year: "2020", poster: "" },
        {
          sportarrLeagueId: 7,
          title: "UFC",
          sport: "Fighting",
          poster: null,
        },
      ],
    } as unknown as ReturnType<typeof useServerSearch>);

    customRender(<AppSpotlight />);

    const actions = mockSpotlight.mock.calls.at(-1)?.[0].actions ?? [];
    const groups = actions as SpotlightActionGroupData[];
    const sports = groups.find((item) => item.group === "Sports");
    const media = groups.find((item) => item.group === "Series & Movies");
    const league = sports?.actions[0] as SpotlightActionData | undefined;

    expect(media?.actions.map((item) => item.id)).toEqual(["/series/1"]);
    expect(sports?.actions).toHaveLength(1);
    expect(league).toMatchObject({
      id: "/sports/7",
      label: "UFC (Fighting)",
      description: "League",
    });

    league?.onClick?.({} as React.MouseEvent<HTMLButtonElement>);

    expect(navigate).toHaveBeenCalledWith("/sports/7");
  });
});
