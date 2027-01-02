import { useEffect } from "react";

/**
 * Call a handler when Escape is pressed, unless a dialog or an open dropdown
 * (select, menu) takes the key.
 *
 * @param handler - What Escape does.
 */
export const useEscapeKey = (handler: () => void): void => {
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) {
        return;
      }

      if (
        document.querySelector(
          '[role="dialog"], [aria-haspopup][aria-expanded="true"]',
        )
      ) {
        return;
      }

      event.preventDefault();
      handler();
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [handler]);
};
