import { FunctionComponent, useEffect, useMemo } from "react";
import {
  Alert,
  Button,
  Card,
  Divider,
  Group,
  LoadingOverlay,
  NumberInput,
  Stack,
} from "@mantine/core";
import { useForm } from "@mantine/form";
import { isEqual } from "lodash";
import { useSubtitleAction, useSubtitleContents } from "@/apis/hooks";
import { Selector } from "@/components/inputs";
import { useModals, withModal } from "@/modules/modals";
import { task } from "@/modules/task";
import { useSelectorOptions } from "@/utilities";

const TaskName = "Two-Point Fit";

const convertToAction = (
  r: { hour: number; min: number; sec: number; ms: number }, // offset to zero
  o: { hour: number; min: number; sec: number; ms: number }, // offset
  s: { from: number; to: number }, // scale
) =>
  `two_point_fit(rh=${r.hour},rm=${r.min},rs=${r.sec},rms=${r.ms},oh=${o.hour},om=${o.min},os=${o.sec},oms=${o.ms},from=${s.from},to=${s.to})`;

const totalMs = (t: { hour: number; min: number; sec: number; ms: number }) =>
  t.hour * 3600000 + t.min * 60000 + t.sec * 1000 + t.ms;

const lineStartMs = (t: SubtitleContents.LineTime) =>
  t.totalSeconds * 1000 + Math.round(t.microseconds / 1000);

const lineStartToTime = (t: SubtitleContents.LineTime) => ({
  hour: t.hours,
  min: t.minutes,
  sec: t.seconds,
  ms: Math.round(t.microseconds / 1000),
});

const resolveAnchor = (
  linesByIndex: ReadonlyMap<number, SubtitleContents.Line>,
  selectedLine: SubtitleContents.Line | null,
) => {
  if (selectedLine === null) {
    return null;
  }

  const currentLine = linesByIndex.get(selectedLine.index);
  return currentLine && isEqual(currentLine, selectedLine) ? currentLine : null;
};

interface Props {
  selections: FormType.ModifySubtitle[];
  onSubmit?: VoidFunction;
}

const TwoPointFitForm: FunctionComponent<Props> = ({
  selections,
  onSubmit,
}) => {
  const { mutateAsync } = useSubtitleAction();
  const modals = useModals();

  const { query, isCurrentRevision } = useSubtitleContents(selections[0]);
  const lines = useMemo(() => query.data?.contents ?? [], [query.data]);
  const linesByIndex = useMemo(
    () => new Map(lines.map((line) => [line.index, line])),
    [lines],
  );
  const isContentsUnavailable =
    query.isFetching ||
    query.isError ||
    query.isPaused ||
    query.isStale ||
    !isCurrentRevision();

  const form = useForm({
    initialValues: {
      first: {
        line: null as SubtitleContents.Line | null,
        to: { hour: 0, min: 0, sec: 0, ms: 0 },
      },
      last: {
        line: null as SubtitleContents.Line | null,
        to: { hour: 0, min: 0, sec: 0, ms: 0 },
      },
    },
    validate: {
      first: {
        line: (v) => (v == null ? "Please select a line" : null),
      },
      last: {
        line: (v, values) => {
          if (v == null) return "Please select a line";
          if (values.first.line != null && v.index === values.first.line.index)
            return "Must be a different line than the first";
          return null;
        },
      },
    },
  });

  // Preselect default lines when data loads
  useEffect(() => {
    if (
      isContentsUnavailable ||
      lines.length === 0 ||
      form.values.first.line !== null
    ) {
      return;
    }

    const firstLine = lines.length < 50 ? lines[0] : lines[9];
    const lastLine =
      lines.length < 50 ? lines[lines.length - 1] : lines[lines.length - 10];

    form.setValues({
      first: { line: firstLine, to: lineStartToTime(firstLine.start) },
      last: { line: lastLine, to: lineStartToTime(lastLine.start) },
    });
  }, [form, isContentsUnavailable, lines]);

  const firstLine = resolveAnchor(linesByIndex, form.values.first.line);
  const lastLine = resolveAnchor(linesByIndex, form.values.last.line);
  const isFirstLineStale =
    form.values.first.line !== null && firstLine === null;
  const isLastLineStale = form.values.last.line !== null && lastLine === null;
  const isAlignDisabled =
    isContentsUnavailable || firstLine === null || lastLine === null;

  const wrongOrder = useMemo(() => {
    const { first, last } = form.values;
    if (first.line == null || last.line == null) return false;
    return lineStartMs(first.line.start) >= lineStartMs(last.line.start);
  }, [form.values]);

  const decimals = lines.length.toString().length;
  const options = useSelectorOptions(
    lines,
    (v) =>
      `${String(v.index).padStart(decimals, "0")}: ${String(
        v.content,
      ).replaceAll("\n", " ")}`,
    (v) => String(v.index),
  );

  return (
    <form
      onSubmit={form.onSubmit(({ first, last }) => {
        const firstAnchor = resolveAnchor(linesByIndex, first.line);
        const lastAnchor = resolveAnchor(linesByIndex, last.line);
        if (
          isContentsUnavailable ||
          !isCurrentRevision() ||
          firstAnchor === null ||
          lastAnchor === null
        ) {
          return;
        }

        const r = {
          hour: firstAnchor.start.hours,
          min: firstAnchor.start.minutes,
          sec: firstAnchor.start.seconds,
          ms: Math.round(firstAnchor.start.microseconds / 1000),
        };

        const scale = {
          from: totalMs(last.to) - totalMs(first.to),
          to: lineStartMs(lastAnchor.start) - lineStartMs(firstAnchor.start),
        };

        const action = convertToAction(r, first.to, scale);

        selections.forEach((s) =>
          task.create(
            s.path ?? s.mediaTitle ?? "Unknown subtitle",
            TaskName,
            mutateAsync,
            {
              action,
              form: s,
            },
          ),
        );

        onSubmit?.();
        modals.closeSelf();
      })}
    >
      <LoadingOverlay
        visible={query.isLoading}
        zIndex={1000}
        overlayProps={{ radius: "sm", blur: 2 }}
      />
      <Stack>
        <Alert>
          Select two sentences and the time for when they should appear. This
          will fit (offset and scale) every sentence.
        </Alert>
        {query.isError && (
          <Alert color="danger">Unable to load subtitle contents.</Alert>
        )}
        {(isFirstLineStale || isLastLineStale) && (
          <Alert color="warning">
            Subtitle contents changed. Reselect the affected lines before
            aligning.
          </Alert>
        )}
        {wrongOrder && (
          <Alert color="warning" variant="filled">
            The first sentence appears after the last sentence in the subtitle
            file. Are the selections correct?
          </Alert>
        )}
        <Card>
          <Stack gap="md">
            <header>First sentence</header>
            <Alert variant="outline">
              The closer to the beginning, the better.
            </Alert>
            <Stack gap="0">
              <Selector
                {...options}
                disabled={isContentsUnavailable}
                {...form.getInputProps("first.line")}
                value={firstLine}
                onChange={(line: SubtitleContents.Line | null) => {
                  form.setFieldValue("first.line", line);
                  if (line) {
                    form.setFieldValue("first.to", lineStartToTime(line.start));
                  }
                }}
              ></Selector>
            </Stack>

            <Stack gap="0">
              <Group align="end" gap="xs" wrap="nowrap">
                <NumberInput
                  label="hour"
                  min={0}
                  {...form.getInputProps("first.to.hour")}
                ></NumberInput>
                <NumberInput
                  min={0}
                  label="min"
                  {...form.getInputProps("first.to.min")}
                ></NumberInput>
                <NumberInput
                  min={0}
                  label="sec"
                  {...form.getInputProps("first.to.sec")}
                ></NumberInput>
                <NumberInput
                  min={0}
                  label="ms"
                  {...form.getInputProps("first.to.ms")}
                ></NumberInput>
              </Group>
            </Stack>
          </Stack>
        </Card>

        <Card>
          <Stack gap="md">
            <header>Last sentence</header>
            <Alert variant="outline">The closer to the end, the better.</Alert>
            <Stack gap="0">
              <Selector
                {...options}
                disabled={isContentsUnavailable}
                {...form.getInputProps("last.line")}
                value={lastLine}
                onChange={(line: SubtitleContents.Line | null) => {
                  form.setFieldValue("last.line", line);
                  if (line) {
                    form.setFieldValue("last.to", lineStartToTime(line.start));
                  }
                }}
              ></Selector>
            </Stack>

            <Stack gap="0">
              <Group align="end" gap="xs" wrap="nowrap">
                <NumberInput
                  min={0}
                  label="hour"
                  {...form.getInputProps("last.to.hour")}
                ></NumberInput>
                <NumberInput
                  min={0}
                  label="min"
                  {...form.getInputProps("last.to.min")}
                ></NumberInput>
                <NumberInput
                  min={0}
                  label="sec"
                  {...form.getInputProps("last.to.sec")}
                ></NumberInput>
                <NumberInput
                  min={0}
                  label="ms"
                  {...form.getInputProps("last.to.ms")}
                ></NumberInput>
              </Group>
            </Stack>
          </Stack>
        </Card>

        <Divider></Divider>
        <Button disabled={isAlignDisabled} type="submit">
          Align
        </Button>
      </Stack>
    </form>
  );
};

export const TwoPointFitModal = withModal(
  TwoPointFitForm,
  "two-point-alignment",
  {
    title: "Two-Point Fit",
  },
);

export default TwoPointFitForm;
