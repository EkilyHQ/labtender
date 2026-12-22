import { onBeforeUnmount, ref } from "vue";
import { logHealth } from "./studioHealth";

// A lost connection can remove the dialog that would normally display the
// receipt. Keep only the action type outside it. Never save or replay a body.
export const interruptedAction = ref("");
export function guardPending(action: () => "print" | "queue" | undefined) {
  onBeforeUnmount(() => {
    const kind = action();
    if (!kind) return;
    interruptedAction.value =
      kind === "print"
        ? "尚未确认是否开印。请先核对打印机和队列，避免重复发送。"
        : "未能确认队列更新。请先核对队列，避免重复操作。";
    logHealth(kind === "print" ? "打印" : "队列", "等待回执时操作窗口已关闭");
  });
}
