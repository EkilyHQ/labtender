import {
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
  type Ref,
} from "vue";
import type { Entry, EditMode } from "./fileFolders";
import { remember, seen } from "./fileFolders";
import type FileFolders from "./FileFolders.vue";
import { saveBlob } from "./dataset";
type Item = Entry & { plate?: number; size?: number };
export function useExplorer(
  entries: Ref<Item[]>,
  access: () => boolean,
  open: (item: Entry) => void,
  trash: () => boolean,
  feedback: Ref<string>,
  signal: AbortSignal,
) {
  const editor = ref<InstanceType<typeof FileFolders>>();
  const selection = ref<string[] | null>(null);
  const multi = ref(false);
  const focus = ref("");
  const downloads = ref(seen("transfers")),
    recent = ref(seen("recent"));
  const menu = ref<{ x: number; y: number }>();
  const dragTarget = ref<number>();
  const downloading = ref(false);
  let drag: string[] = [];
  const chosen = computed(() =>
    entries.value.filter((e) => selection.value?.includes(e.key)),
  );
  function reset() {
    selection.value = null;
    multi.value = false;
    focus.value = "";
    menu.value = undefined;
  }
  function clicked(key: string, event: MouseEvent) {
    (event.currentTarget as HTMLElement).focus({ preventScroll: true });
    const item = entries.value.find((i) => i.key === key);
    if (!item) return;
    if (
      !access() ||
      (!multi.value &&
        !trash() &&
        (event.detail === 0 ||
          window.matchMedia("(pointer: coarse), (max-width: 740px)").matches))
    ) {
      open(item);
      return;
    }
    const kept = selection.value ?? [];
    if (event.shiftKey && focus.value) {
      const keys = entries.value.map((e) => e.key);
      const a = keys.indexOf(focus.value),
        b = keys.indexOf(key);
      if (a >= 0) {
        selection.value = keys
          .slice(Math.min(a, b), Math.max(a, b) + 1)
          .slice(0, 512);
        return;
      }
    }
    focus.value = key;
    selection.value =
      event.metaKey || event.ctrlKey || multi.value
        ? kept.includes(key)
          ? kept.filter((k) => k !== key)
          : kept.concat(key).slice(0, 512)
        : [key];
    if (!selection.value.length && !multi.value) selection.value = null;
  }
  function dbl(key: string) {
    if (!access() || multi.value || trash()) return;
    const item = entries.value.find((i) => i.key === key);
    if (item) open(item);
  }
  function command(mode: EditMode, items = chosen.value, drop?: number) {
    menu.value = undefined;
    if (!access() || (!items.length && mode !== "create" && mode !== "empty"))
      return;
    editor.value?.open(mode, mode === "create" ? [] : items, drop);
  }
  function startDrag(key: string, event: DragEvent) {
    if (!access() || trash() || !event.dataTransfer) {
      event.preventDefault();
      return;
    }
    drag = selection.value?.includes(key) ? selection.value : [key];
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("application/x-labtender-file", "move");
  }
  function over(parent: number, event: DragEvent) {
    if (
      drag.length &&
      event.dataTransfer?.types.includes("application/x-labtender-file")
    ) {
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
      dragTarget.value = parent;
    }
  }
  function endDrag() {
    drag = [];
    dragTarget.value = undefined;
  }
  function drop(parent: number, event: DragEvent) {
    if (!drag.length || dragTarget.value !== parent) return;
    event.preventDefault();
    const list = entries.value.filter((e) => drag.includes(e.key));
    if (!list.some((e) => e.folder?.id === parent))
      command("move", list, parent);
    endDrag();
  }
  function context(key: string, event: MouseEvent) {
    if (!access()) return;
    event.preventDefault();
    if (!selection.value?.includes(key)) selection.value = [key];
    menu.value = {
      x: Math.max(6, Math.min(event.clientX, window.innerWidth - 190)),
      y: Math.max(6, Math.min(event.clientY, window.innerHeight - 320)),
    };
  }
  function dismiss() {
    menu.value = undefined;
  }
  function openChosen() {
    const row = chosen.value[0];
    if (row && !trash()) open(row);
    dismiss();
  }
  function downloaded(keys: string[]) {
    remember("transfers", keys);
    downloads.value = seen("transfers");
  }
  function visited(key: string) {
    remember("recent", [key]);
    recent.value = seen("recent");
  }
  async function bundle() {
    dismiss();
    const list = chosen.value;
    if (downloading.value || !list.length || list.some((i) => i.folder)) return;
    if (
      list.length > 100 ||
      list.reduce((n, item) => n + (item.size || 0), 0) > 128 * 1024 * 1024
    ) {
      feedback.value = "单次下载最多 100 个文件、128 MiB，请分批选择";
      return;
    }
    try {
      downloading.value = true;
      const response = await fetch("/manage/files/bundle", {
        signal: AbortSignal.any([signal, AbortSignal.timeout(180000)]),
        method: "POST",
        headers: {
          "X-Labtender": "manage",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          files: list.map((e) => ({
            sha256: e.key,
            plate: e.plate,
            name: e.name,
          })),
        }),
      });
      if (!response.ok)
        throw Error(
          (await response.json().catch(() => null))?.detail ||
            "部分原件不可用，未下载",
        );
      if (!response.headers.get("content-type")?.startsWith("application/zip"))
        throw Error("未收到完整文件");
      saveBlob(await response.blob(), "Labtender.zip");
      downloaded(list.map((e) => e.key));
      reset();
    } catch (e) {
      feedback.value = e instanceof Error ? e.message : "未能完成下载";
    } finally {
      downloading.value = false;
    }
  }
  function keydown(e: KeyboardEvent) {
    if (
      !access() ||
      document.querySelector("dialog[open]") ||
      (e.target as HTMLElement)?.closest(
        "input,select,textarea,[contenteditable]",
      )
    )
      return;
    if (e.key === "Escape" && (menu.value || selection.value)) {
      e.stopPropagation();
      e.preventDefault();
      if (menu.value) dismiss();
      else reset();
    } else if ((e.ctrlKey || e.metaKey) && e.key === "a") {
      e.preventDefault();
      selection.value = entries.value.slice(0, 512).map((e) => e.key);
      multi.value = true;
    } else if (e.key === "F2" && chosen.value.length === 1 && !trash()) {
      e.preventDefault();
      command(chosen.value[0].folder ? "edit" : "rename");
    } else if (e.key === "Delete" && chosen.value.length && !trash()) {
      e.preventDefault();
      command("trash");
    }
  }
  function outside(e: Event) {
    const el = e.target as HTMLElement;
    if (!el.closest?.(".file-menu")) dismiss();
    if (
      !multi.value &&
      el.closest?.(".library") &&
      !el.closest?.("button,.actions,.file-menu,dialog,.selected-items")
    )
      reset();
  }
  onMounted(() => {
    window.addEventListener("keydown", keydown, true);
    document.addEventListener("pointerdown", outside);
    window.addEventListener("resize", dismiss);
    window.addEventListener("scroll", dismiss, true);
  });
  onBeforeUnmount(() => {
    window.removeEventListener("keydown", keydown, true);
    document.removeEventListener("pointerdown", outside);
    window.removeEventListener("resize", dismiss);
    window.removeEventListener("scroll", dismiss, true);
  });
  watch(entries, (list) => {
    if (selection.value)
      selection.value = selection.value.filter((k) =>
        list.some((e) => e.key === k),
      );
  });
  return {
    editor,
    selection,
    multi,
    menu,
    chosen,
    downloads,
    recent,
    dragTarget,
    downloading,
    reset,
    clicked,
    dbl,
    command,
    startDrag,
    over,
    drop,
    endDrag,
    context,
    dismiss,
    openChosen,
    bundle,
    downloaded,
    visited,
  };
}
