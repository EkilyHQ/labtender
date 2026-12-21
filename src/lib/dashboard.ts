import { createApp, type Component } from "vue";

// WebKit does not focus buttons on pointer clicks. Set the return target
// before showModal() records it, without moving the dashboard scroll position.
function focusDialogTrigger(event: MouseEvent) {
  const trigger =
    event.target instanceof Element
      ? event.target.closest<HTMLButtonElement>(
          'button[aria-haspopup="dialog"]',
        )
      : null;
  if (trigger && trigger !== document.activeElement && !trigger.disabled) {
    trigger.focus({ preventScroll: true });
  }
}

export function mountDashboard(component: Component) {
  const container = document.getElementById("app")!;
  // A Vue capture handler timestamps every click and can suppress the target
  // handler on coarse clocks. Only set the focus target on native capture.
  container.addEventListener("click", focusDialogTrigger, true);
  createApp(component).mount(container);
}
