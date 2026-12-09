/**
 * Keyboard activation for non-button clickable containers (role="button"):
 * Enter/Space trigger the handler, ignoring keys bubbling from nested controls.
 */
export function activateOnKey(handler) {
  return (event) => {
    if (event.target !== event.currentTarget) return;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      handler(event);
    }
  };
}
