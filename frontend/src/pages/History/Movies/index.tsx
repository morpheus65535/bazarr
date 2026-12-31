import { FunctionComponent, useMemo } from "react";
import { Link } from "react-router";
import { Anchor, Badge, Text } from "@mantine/core";
import {
  faFileExcel,
  faInfoCircle,
  faRecycle,
} from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { useMovieAddBlacklist, useMovieHistoryPagination } from "@/apis/hooks";
import { MutateAction } from "@/components/async";
import { HistoryIcon } from "@/components/bazarr";
import Language from "@/components/bazarr/Language";
import StateIcon from "@/components/StateIcon";
import { AppColumnDef as ColumnDef } from "@/components/tables/features";
import TextPopover from "@/components/TextPopover";
import { useWorkflowColumns } from "@/pages/History/useWorkflowColumns";
import HistoryView from "@/pages/views/HistoryView";

const MoviesHistoryView: FunctionComponent = () => {
  const addToBlacklist = useMovieAddBlacklist();

  const query = useMovieHistoryPagination();
  const workflowColumns = useWorkflowColumns(query.data?.data);

  const columns = useMemo<ColumnDef<History.Movie>[]>(
    () => [
      {
        id: "action",
        cell: ({ row }) => (
          <HistoryIcon action={row.original.action}></HistoryIcon>
        ),
      },
      {
        header: "Name",
        accessorKey: "title",
        cell: ({ row }) => {
          const target = `/movies/${row.original.radarrId}`;
          return (
            <Anchor className="table-primary" component={Link} to={target}>
              {row.original.title}
            </Anchor>
          );
        },
      },
      {
        header: "Language",
        accessorKey: "language",
        cell: ({
          row: {
            original: { language },
          },
        }) => {
          if (language) {
            return (
              <Badge>
                <Language.Text value={language} long></Language.Text>
              </Badge>
            );
          } else {
            return null;
          }
        },
      },
      {
        header: "Score",
        accessorKey: "score",
      },
      {
        header: "Match",
        accessorKey: "matches",
        cell: (row) => {
          const { matches, dontMatches: dont } = row.row.original;
          if (matches.length || dont.length) {
            return (
              <StateIcon
                matches={matches}
                dont={dont}
                isHistory={true}
              ></StateIcon>
            );
          } else {
            return null;
          }
        },
      },
      ...workflowColumns,
      {
        header: "Date",
        accessorKey: "timestamp",
        cell: ({
          row: {
            original: { timestamp, parsedTimestamp },
          },
        }) => {
          if (timestamp) {
            return (
              <TextPopover text={parsedTimestamp}>
                <Text>{timestamp}</Text>
              </TextPopover>
            );
          } else {
            return null;
          }
        },
      },
      {
        header: "Info",
        accessorKey: "description",
        cell: ({
          row: {
            original: { description },
          },
        }) => {
          return (
            <TextPopover text={description}>
              <FontAwesomeIcon size="sm" icon={faInfoCircle}></FontAwesomeIcon>
            </TextPopover>
          );
        },
      },
      {
        header: "Upgradable",
        accessorKey: "upgradable",
        cell: ({
          row: {
            original: { upgradable },
          },
        }) => {
          if (upgradable) {
            return (
              <TextPopover text="This Subtitle File Is Eligible For An Upgrade.">
                <FontAwesomeIcon size="sm" icon={faRecycle}></FontAwesomeIcon>
              </TextPopover>
            );
          } else {
            return null;
          }
        },
      },
      {
        header: "Blacklist",
        accessorKey: "blacklisted",
        cell: ({ row }) => {
          const {
            blacklisted,
            radarrId,
            provider,
            subsId,
            language,
            subtitlesPath,
          } = row.original;

          if (subsId && provider && language) {
            return (
              <MutateAction
                label="Add to Blacklist"
                disabled={blacklisted}
                icon={faFileExcel}
                mutation={addToBlacklist}
                args={() => ({
                  id: radarrId,
                  form: {
                    provider,
                    subsId,
                    subtitlesPath,
                    language: language.code2,
                  },
                })}
              ></MutateAction>
            );
          } else {
            return null;
          }
        },
      },
    ],
    [addToBlacklist, workflowColumns],
  );

  return (
    <HistoryView name="Movies" query={query} columns={columns}></HistoryView>
  );
};

export default MoviesHistoryView;
