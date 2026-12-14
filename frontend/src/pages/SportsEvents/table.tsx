import React, { forwardRef, useEffect, useMemo } from "react";
import { Badge, Group, Text, Tooltip } from "@mantine/core";
import { faBookmark as farBookmark } from "@fortawesome/free-regular-svg-icons";
import { faBookmark, faHistory } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { Action, GroupTable } from "@/components";
import { AudioList } from "@/components/bazarr";
import { SportsEventHistoryModal } from "@/components/modals";
import {
  AppColumnDef as ColumnDef,
  AppTable as TableInstance,
} from "@/components/tables/features";
import TextPopover from "@/components/TextPopover";
import { useModals } from "@/modules/modals";
import { BuildKey } from "@/utilities";
import { SportsSubtitle } from "./components";

interface Props {
  events: Item.SportsEvent[] | null;
  disabled?: boolean;
  onAllRowsExpandedChanged: (isAllRowsExpanded: boolean) => void;
}

const Table = forwardRef<TableInstance<Item.SportsEvent> | null, Props>(
  ({ events, disabled, onAllRowsExpandedChanged }, ref) => {
    const tableRef =
      ref as React.MutableRefObject<TableInstance<Item.SportsEvent> | null>;

    const modals = useModals();

    const SubtitlesCell = React.memo(
      ({ event }: { event: Item.SportsEvent }) => {
        const leagueId = event.sportarrLeagueId;

        const elements = useMemo(() => {
          const eventId = event.sportsEventId;

          const missing = event.missingSubtitles.map((val, idx) => (
            <SportsSubtitle
              missing
              fileMissing={!!event.missingSince}
              key={BuildKey(idx, val.code2, "missing")}
              leagueId={leagueId}
              eventId={eventId}
              subtitle={val}
            ></SportsSubtitle>
          ));

          const subtitles = event.subtitles.map((val, idx) => (
            <SportsSubtitle
              key={BuildKey(idx, val.code2, "valid")}
              leagueId={leagueId}
              eventId={eventId}
              subtitle={val}
            ></SportsSubtitle>
          ));

          return [...missing, ...subtitles];
        }, [event, leagueId]);

        return (
          <Group gap="xs" wrap="nowrap">
            {elements}
          </Group>
        );
      },
    );

    const columns = useMemo<ColumnDef<Item.SportsEvent>[]>(
      () => [
        {
          id: "monitored",
          cell: ({
            row: {
              original: { monitored },
            },
          }) => {
            return (
              <Tooltip
                label={
                  monitored
                    ? "Monitored in Sportarr"
                    : "Unmonitored in Sportarr"
                }
              >
                <FontAwesomeIcon icon={monitored ? faBookmark : farBookmark} />
              </Tooltip>
            );
          },
        },
        {
          header: "",
          accessorKey: "season",
          cell: ({
            row: {
              original: { season },
            },
          }) => {
            return <Text span>Season {season}</Text>;
          },
        },
        {
          header: "Event",
          accessorKey: "episode",
        },
        {
          header: "Title",
          accessorKey: "title",
          cell: ({
            row: {
              original: { sceneName, title, partName, missingSince },
            },
          }) => {
            // Most events are a single file. A multi part event names each
            // file, an undercard and a main card for example.
            const label = partName ? `${title} - ${partName}` : title;
            const name = (
              <TextPopover text={sceneName}>
                <Text className="table-primary">{label}</Text>
              </TextPopover>
            );

            if (!missingSince) {
              return name;
            }

            // Sportarr keeps a missing file for a grace period. The part
            // keeps its subtitles until the file comes back.
            return (
              <Group gap="xs" wrap="nowrap">
                {name}
                <Tooltip
                  label={`Missing in Sportarr since ${new Date(missingSince).toLocaleDateString()}`}
                >
                  <Badge variant="warning">Missing</Badge>
                </Tooltip>
              </Group>
            );
          },
        },
        {
          header: "Date",
          accessorKey: "broadcastDate",
          cell: ({
            row: {
              original: { broadcastDate },
            },
          }) => {
            return (
              <Text className="table-no-wrap">
                {broadcastDate?.slice(0, 10) ?? ""}
              </Text>
            );
          },
        },
        {
          header: "Audio",
          accessorKey: "audioLanguage",
          cell: ({
            row: {
              original: { audioLanguage },
            },
          }) => <AudioList audios={audioLanguage}></AudioList>,
        },
        {
          header: "Subtitles",
          accessorKey: "missingSubtitles",
          cell: ({ row: { original } }) => {
            return <SubtitlesCell event={original} />;
          },
        },
        {
          header: "Actions",
          cell: ({ row }) => {
            return (
              <Group gap="xs" wrap="nowrap">
                <Action
                  label="History"
                  disabled={disabled}
                  onClick={() => {
                    const { title, partName } = row.original;
                    const label = partName ? `${title} - ${partName}` : title;
                    modals.openContextModal(
                      SportsEventHistoryModal,
                      {
                        event: row.original,
                      },
                      {
                        title: `History - ${label}`,
                      },
                    );
                  }}
                  icon={faHistory}
                ></Action>
              </Group>
            );
          },
        },
      ],
      [disabled, modals, SubtitlesCell],
    );

    const maxSeason = useMemo(
      () =>
        events?.reduce<number>(
          (prev, curr) => Math.max(prev, curr.season),
          0,
        ) ?? 0,
      [events],
    );

    useEffect(() => {
      tableRef?.current?.setExpanded(() => ({ [`season:${maxSeason}`]: true }));
    }, [tableRef, maxSeason]);

    return (
      <GroupTable
        columns={columns}
        data={events ?? []}
        instanceRef={tableRef}
        onAllRowsExpandedChanged={onAllRowsExpandedChanged}
        initialState={{
          sorting: [
            { id: "season", desc: true },
            { id: "episode", desc: true },
          ],
          grouping: ["season"],
        }}
        tableStyles={{ emptyText: "No Event Found For This League" }}
      ></GroupTable>
    );
  },
);

export default Table;
