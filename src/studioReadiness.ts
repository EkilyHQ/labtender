import { computed, ref, watch } from "vue";
import { useDocumentVisibility } from "@vueuse/core";
import { manager, ManagementDenied } from "./studioRequest";

type Snapshot = {
  readinessKey?: string;
  revision: number;
  localWrites?: boolean;
};
type Signal = Required<Snapshot> & {
  quorumObserved: boolean;
  ready: true;
};

// Only mounted, visible management panels need this small local read. The
// signal can veto an edit. It cannot grant access, replay a command or replace
// a current board, a server-side barrier or a verified membership change.
export function useStudioReadiness(
  snapshot: () => Snapshot | undefined,
  readOnly: () => boolean,
  refresh: () => Promise<void>,
  invalidate: (reason?: ManagementDenied) => void,
) {
  const visible = useDocumentVisibility();
  const key = computed(() => snapshot()?.readinessKey);
  const denied = ref(false);
  const minimum = ref<number>();
  const waiting = computed(() =>
    denied.value || (minimum.value !== undefined &&
      ((snapshot()?.revision ?? -1) < minimum.value || readOnly())),
  );
  const unavailable = ref(false);
  const localPaused = ref(false);
  watch(
    [key, visible],
    ([scope, visibility], [old], cleanup) => {
      if (scope !== old) {
        denied.value = unavailable.value = localPaused.value = false;
        minimum.value = undefined;
      }
      if (!scope || visibility !== "visible") return;
      const controller = new AbortController();
      let timer: number;
      let refreshing = false;
      cleanup(() => {
        clearTimeout(timer);
        controller.abort();
      });
      const current = () => !controller.signal.aborted && key.value === scope;
      async function check() {
        try {
          const hint = await manager<Signal | { ready: false }>(
            "/manage/studio/readiness",
            AbortSignal.any([controller.signal, AbortSignal.timeout(1800)]),
          );
          if (!current()) return;
          if (!hint.ready || hint.readinessKey !== scope) {
            invalidate();
            return;
          }
          const view = snapshot();
          if (!view || hint.revision < view.revision) return;
          const returning = waiting.value || unavailable.value || readOnly();
          localPaused.value = !hint.localWrites;
          unavailable.value = false;
          denied.value = !hint.quorumObserved;
          if (denied.value) {
            minimum.value = undefined;
          } else if (returning && (readOnly() || hint.revision > view.revision)) {
            // Don't move the target when new log entries arrive mid-read.
            // Unblock on a matching snapshot without another poll interval.
            minimum.value ??= hint.revision;
            if (!refreshing) {
              refreshing = true;
              void refresh().finally(() => { refreshing = false; });
            }
          } else {
            minimum.value = undefined;
          }
        } catch (error) {
          if (!current()) return;
          if (error instanceof ManagementDenied) invalidate(error);
          else {
            minimum.value = undefined;
            unavailable.value = true;
          }
        } finally {
          if (current()) timer = window.setTimeout(check, 750);
        }
      }
      void check();
    },
    { immediate: true, flush: "sync" },
  );
  return { waiting, unavailable, localPaused };
}
