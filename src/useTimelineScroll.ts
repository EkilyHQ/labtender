import { computed, onBeforeUnmount, ref, watch, type Ref } from "vue";
import type { timelineBounds } from "./timeline";

// The browser handles trackpads and touch inertia. Only the
// current time window is painted, so a long queue never needs a giant grid.
export function useTimelineScroll(
  bounds: Ref<ReturnType<typeof timelineBounds>>,
  width: Ref<number>,
  dismiss: () => void,
) {
  const scroller = ref<HTMLElement>();
  const pinned = ref<number>();
  const dragging = ref(false);
  const clamp = (time: number) =>
    Math.min(bounds.value.max, Math.max(bounds.value.min, time));
  const start = computed(() => clamp(pinned.value ?? bounds.value.home));
  const distance = computed(() => {
    const { min, max, span } = bounds.value;
    return Math.ceil(((max - min) * width.value) / span);
  });

  // scrollLeft can round to a device pixel. Keep button jumps and "now"
  // exact, and never write back in response to a native scroll.
  let written = 0;
  function sync() {
    const el = scroller.value;
    if (!el) return;
    const { min, max } = bounds.value;
    el.scrollLeft = (distance.value * (start.value - min)) / (max - min);
    written = el.scrollLeft;
  }
  watch(
    [
      scroller,
      distance,
      () => bounds.value.min,
      () => bounds.value.home,
      () => bounds.value.span,
    ],
    sync,
    { flush: "post" },
  );
  // Focus and scrollIntoView can recenter a button in this sticky viewport.
  // Keep that from changing the selected time without a horizontal gesture.
  let panning = false;
  function allowPan() {
    stopMotion();
    panning = true;
  }
  function wheel(event: WheelEvent) {
    if (event.ctrlKey) return;
    if (event.deltaX) return allowPan();
    if (!event.shiftKey || !event.deltaY) return;
    // Some browsers send Shift + wheel as a vertical delta.
    allowPan();
    if (!event.cancelable) return;
    event.preventDefault();
    const unit =
      event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? width.value : 1;
    scroller.value!.scrollLeft += event.deltaY * unit;
  }
  function endPan() {
    panning = false;
  }
  function scroll() {
    const el = scroller.value;
    if (!el || !distance.value || written === el.scrollLeft) return;
    if (!panning) return sync();
    const { min, max } = bounds.value;
    written = el.scrollLeft;
    pinned.value = clamp(min + (el.scrollLeft / distance.value) * (max - min));
    dismiss();
  }
  let frame = 0;
  let target: number | undefined;
  function stopMotion() {
    cancelAnimationFrame(frame);
    frame = 0;
    target = undefined;
  }
  onBeforeUnmount(stopMotion);

  function move(by?: number) {
    dismiss();
    endPan();
    const from = start.value;
    // Accumulate quick clicks against the destination, starting each
    // animation from the currently visible time.
    const to =
      by == null
        ? bounds.value.home
        : clamp((target ?? from) + by * bounds.value.step);
    stopMotion();
    const settle = () => {
      pinned.value = by == null ? undefined : clamp(to);
      stopMotion();
      sync();
    };
    if (from === to || matchMedia("(prefers-reduced-motion: reduce)").matches)
      return settle();

    target = to;
    const begin = performance.now();
    const tick = (now: number) => {
      const t = Math.max(0, (now - begin) / 260);
      if (t >= 1) return settle();
      pinned.value = from + (to - from) * (1 - (1 - t) ** 3);
      sync();
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
  }
  function zoom(hours: number) {
    stopMotion();
    if (pinned.value != null)
      pinned.value = start.value + (bounds.value.span - hours * 3600) / 2;
    dismiss();
  }

  let drag: { id: number; x: number; left: number } | undefined;
  let suppressClick = false;
  function down(event: PointerEvent) {
    suppressClick = false;
    if (
      event.pointerType !== "mouse" ||
      event.button !== 0 ||
      (event.target as Element).closest(".who")
    )
      return;
    stopMotion();
    drag = {
      id: event.pointerId,
      x: event.clientX,
      left: scroller.value!.scrollLeft,
    };
  }
  function dragMove(event: PointerEvent) {
    if (!drag || drag.id !== event.pointerId) return;
    if (!(event.buttons & 1)) return finish();
    const dx = event.clientX - drag.x;
    if (!dragging.value && Math.abs(dx) < 4) return;
    const el = scroller.value!;
    if (!dragging.value) {
      el.setPointerCapture(event.pointerId);
      dragging.value = suppressClick = true;
      dismiss();
    }
    allowPan();
    el.scrollLeft = drag.left - dx;
  }
  function finish() {
    drag = undefined;
    dragging.value = false;
  }
  function wasDrag(event: MouseEvent) {
    if (!suppressClick || !event.detail) return false;
    suppressClick = false;
    return true;
  }
  return {
    scroller,
    start,
    distance,
    dragging,
    scroll,
    allowPan,
    wheel,
    endPan,
    move,
    zoom,
    down,
    dragMove,
    finish,
    wasDrag,
  };
}
