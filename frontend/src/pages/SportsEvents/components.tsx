import { FunctionComponent, useMemo, useState } from "react";
import { Badge, MantineColor, Menu, Tooltip } from "@mantine/core";
import { faSearch, faTrash } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { useSportsSubtitleModification } from "@/apis/hooks";
import Language from "@/components/bazarr/Language";
import { useModals } from "@/modules/modals";

interface Props {
  leagueId: number;
  eventId: number;
  missing?: boolean;
  // Sportarr cannot find the media file of the part.
  fileMissing?: boolean;
  subtitle: Subtitle;
}

export const SportsSubtitle: FunctionComponent<Props> = ({
  leagueId,
  eventId,
  missing = false,
  fileMissing = false,
  subtitle,
}) => {
  const { remove, download } = useSportsSubtitleModification();

  const modals = useModals();

  const [opened, setOpen] = useState(false);

  const isEmbedded = subtitle.path === null;

  const variant: MantineColor | undefined = useMemo(() => {
    if (opened && !isEmbedded) {
      return "highlight";
    } else if (missing) {
      return fileMissing ? "disabled" : "warning";
    } else if (isEmbedded) {
      return "disabled";
    }
  }, [fileMissing, isEmbedded, missing, opened]);

  // An embedded track lives inside the media file, so it can be neither
  // searched for nor deleted.
  // A search needs the media file too.
  const showSearch = missing && !fileMissing;
  const showDelete = !missing && !isEmbedded;

  const badge = (
    <Badge variant={variant}>
      <Language.Text value={subtitle} long={false}></Language.Text>
    </Badge>
  );

  if (missing && fileMissing) {
    return <Tooltip label="The file is missing in Sportarr">{badge}</Tooltip>;
  }

  if (!showSearch && !showDelete) {
    return badge;
  }

  return (
    <Menu
      withArrow
      withinPortal
      position="left-end"
      trigger="hover"
      onOpen={() => setOpen(true)}
      onClose={() => setOpen(false)}
    >
      <Menu.Target>{badge}</Menu.Target>
      <Menu.Dropdown>
        <Menu.Label>Actions</Menu.Label>
        {showSearch && (
          <Menu.Item
            leftSection={<FontAwesomeIcon icon={faSearch}></FontAwesomeIcon>}
            onClick={() => {
              void download.mutateAsync({
                leagueId,
                eventId,
                form: {
                  language: subtitle.code2,
                  hi: subtitle.hi,
                  forced: subtitle.forced,
                },
              });
            }}
          >
            Search
          </Menu.Item>
        )}
        {showDelete && (
          <Menu.Item
            color="danger"
            leftSection={<FontAwesomeIcon icon={faTrash}></FontAwesomeIcon>}
            onClick={() => {
              modals.openConfirmModal({
                title: "The following subtitles will be deleted",
                children: subtitle.path,
                labels: { confirm: "Delete", cancel: "Cancel" },
                confirmProps: { color: "red" },
                onConfirm: () => {
                  if (subtitle.path) {
                    void remove.mutateAsync({
                      leagueId,
                      eventId,
                      form: {
                        language: subtitle.code2,
                        hi: subtitle.hi,
                        forced: subtitle.forced,
                        path: subtitle.path,
                      },
                    });
                  }
                },
              });
            }}
          >
            Delete
          </Menu.Item>
        )}
      </Menu.Dropdown>
    </Menu>
  );
};
