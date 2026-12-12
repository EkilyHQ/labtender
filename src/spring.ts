import { onBeforeUnmount } from "vue";

const preference = window.matchMedia("(prefers-reduced-motion: reduce)");
export function reducedMotion() {
  return preference.matches;
}

// Exact critically damped solution. Reversing changes only the destination.
export class Spring {
  velocity = 0;
  constructor(public value: number) {}
  step(target: number, dt: number, frequency = 26) {
    const offset = this.value - target;
    const v = this.velocity + frequency * offset;
    const decay = Math.exp(-frequency * dt);
    this.value = target + (offset + v * dt) * decay;
    this.velocity = (this.velocity - frequency * v * dt) * decay;
    if (
      Math.abs(this.value - target) > 0.001 ||
      Math.abs(this.velocity) > 0.025
    )
      return false;
    this.value = target;
    this.velocity = 0;
    return true;
  }
}

export function useMotionFrame(step: (seconds: number) => boolean) {
  let frame = 0;
  function stop() {
    cancelAnimationFrame(frame);
    frame = 0;
  }
  function start() {
    if (frame) return;
    let last = performance.now();
    function tick(time: number) {
      const dt = reducedMotion() ? 2 : Math.max(0, time - last) / 1000;
      last = time;
      frame = step(dt) ? 0 : requestAnimationFrame(tick);
    }
    tick(last);
  }
  onBeforeUnmount(stop);
  return { start, stop };
}
