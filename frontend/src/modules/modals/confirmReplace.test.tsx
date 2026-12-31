import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { customRender, screen, within } from "@/tests";
import { confirmReplace } from "./confirmReplace";

const openDialog = async () => {
  customRender(<div>Page</div>);
  // The modals provider listens once mounted.
  await screen.findByText("Page");
  const answer = confirmReplace("movie.en.srt");
  const dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveTextContent("movie.en.srt already exists. Replace it?");
  return { answer, dialog };
};

describe("confirmReplace", () => {
  it("resolves true when Replace is clicked", async () => {
    const { answer, dialog } = await openDialog();

    await userEvent.click(
      within(dialog).getByRole("button", { name: "Replace" }),
    );

    await expect(answer).resolves.toBe(true);
  });

  it("resolves false when Cancel is clicked", async () => {
    const { answer, dialog } = await openDialog();

    await userEvent.click(
      within(dialog).getByRole("button", { name: "Cancel" }),
    );

    await expect(answer).resolves.toBe(false);
  });
});
