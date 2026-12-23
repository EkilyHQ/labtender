<script setup lang="ts">
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import { Button } from "@/components/ui/button";
import { computed, nextTick, onBeforeUnmount, ref } from "vue";
import {
  Folder,
  ShieldCheck,
  FolderPlus,
  Inbox,
  LoaderCircle,
  Trash2,
  X,
} from "@lucide/vue";
import {
  folderPath,
  type EditMode,
  type Entry,
  type Organization,
} from "./fileFolders";
const props = defineProps<{
  data: Organization;
  offline: boolean;
  location: number;
}>();
const emit = defineEmits<{
  changed: [data: Organization];
  refresh: [];
  done: [];
  error: [text: string];
}>();
const byId = computed(() => new Map(props.data.folders.map((f) => [f.id, f])));
const mode = ref<EditMode>("create");
const entries = ref<Entry[]>([]);
const folder = computed(() => entries.value[0]?.folder);
const titles = {
  create: "新建文件夹",
  edit: "编辑文件夹",
  move: "移动到",
  remove: "删除文件夹",
  pin: "置顶",
  unpin: "取消置顶",
  rename: "重命名",
  trash: "移入回收站",
  restore: "恢复项目",
  purge: "永久删除",
  empty: "清空 3MF 回收站",
};
const deleting = computed(
  () => mode.value === "purge" || mode.value === "empty",
);
const protection = computed(() => {
  const all = mode.value === "empty";
  const selected = new Set(entries.value.map((e) => e.key));
  const folders = new Set(entries.value.map((e) => e.folder?.id));
  let queue = 0,
    pending = 0,
    printing = 0;
  for (const [sha, refs] of Object.entries(props.data.references ?? {})) {
    const parents = folderPath(byId.value, props.data.placements[sha] ?? 0);
    const hidden =
      props.data.trash?.[sha] || parents.some((f) => props.data.hidden?.[f.id]);
    if (
      all
        ? !hidden
        : !selected.has(sha) &&
          (!parents.some((f) => folders.has(f.id)) || !!props.data.trash?.[sha])
    )
      continue;
    queue += refs.queue ?? 0;
    pending += refs.pending ?? 0;
    printing += refs.printing ?? 0;
  }
  return [
    queue && queue + " 个排队任务",
    pending && pending + " 个待开印任务",
    printing && printing + " 个正在打印的任务",
  ]
    .filter(Boolean)
    .join("、");
});
const name = ref("");
const parent = ref(0);
const modal = ref<HTMLDialogElement>();
const input = ref<InstanceType<typeof Input>>();
const error = ref("");
const busy = ref(false);
const changedElsewhere = ref(false);
const returnToMove = ref(false);
const controller = new AbortController();
onBeforeUnmount(() => controller.abort());
let revision = 0;
const destinations = computed(() =>
  props.data.folders
    .flatMap((f) => {
      const path = folderPath(byId.value, f.id);
      if (
        path.some(
          (p) =>
            props.data.hidden?.[p.id] ||
            entries.value.some((e) => e.folder?.id === p.id),
        )
      )
        return [];
      return [{ id: f.id, name: path.map((p) => p.name).join(" / ") }];
    })
    .sort((a, b) => a.name.localeCompare(b.name, "zh")),
);
const canRemove = computed(
  () => !props.data.folders.some((f) => f.parent === folder.value?.id),
);
const canSave = computed(() => {
  if (busy.value || props.offline || changedElsewhere.value) return false;
  if (deleting.value) return !props.data.referenceError;
  if (mode.value === "move")
    return entries.value.some(
      (e) =>
        (e.folder?.parent ?? props.data.placements[e.key] ?? 0) !==
        parent.value,
    );
  if (mode.value === "trash" || mode.value === "restore")
    return !!entries.value.length;
  if (mode.value === "remove") return canRemove.value;
  return !!name.value.trim();
});
async function open(action: EditMode, items: Entry[] = [], drop?: number) {
  if (busy.value) return;
  entries.value = items;
  returnToMove.value = false;
  revision = props.data.revision;
  mode.value = action;
  name.value = items[0]?.name ?? "";
  error.value = "";
  changedElsewhere.value = false;
  parent.value =
    drop ?? (action === "move" ? 0 : (folder.value?.parent ?? props.location));
  if (drop !== undefined || action === "pin" || action === "unpin") {
    if (canSave.value) await save();
    if (error.value) emit("error", error.value);
    return;
  }
  await nextTick();
  modal.value?.showModal();
  input.value?.focus();
  input.value?.select();
}
defineExpose({ open });
async function createDestination() {
  returnToMove.value = true;
  mode.value = "create";
  name.value = error.value = "";
  await nextTick();
  input.value?.focus();
}
function close() {
  if (!busy.value) modal.value?.close();
}
async function save() {
  if (!canSave.value) return;
  const action = mode.value;
  const files = entries.value.filter((e) => !e.folder).map((e) => e.key);
  const folders = entries.value.flatMap((e) => (e.folder ? [e.folder.id] : []));
  const payload =
    action === "move"
      ? {
          action: folders.length ? "relocate" : "move",
          files,
          parent: parent.value,
          ...(folders.length ? { folders } : {}),
        }
      : action === "empty"
        ? { action }
        : action === "trash" ||
            action === "restore" ||
            action === "purge" ||
            action === "pin" ||
            action === "unpin"
          ? { action, folders, files }
          : action === "rename"
            ? { action, sha: entries.value[0].key, name: name.value.trim() }
            : action === "remove"
              ? { action, id: folder.value?.id }
              : {
                  action,
                  id: action === "edit" ? folder.value?.id : undefined,
                  name: name.value.trim(),
                  parent: parent.value,
                };
  busy.value = true;
  error.value = "";
  try {
    const response = await fetch("/manage/files/folders", {
      method: "POST",
      signal: controller.signal,
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify({ revision, ...payload }),
    });
    if (response.status === 409 || response.status === 404) {
      changedElsewhere.value = true;
      error.value = "文件夹已更新，请关闭窗口后重试";
      emit("refresh");
      return;
    }
    const data = await response.json();
    if (!response.ok) {
      error.value =
        typeof data.detail === "string"
          ? data.detail
          : "未能保存，请检查管理权限";
      return;
    }
    if (action === "create" && returnToMove.value) {
      const created = (data as Organization).folders.find(
        (f) => !byId.value.has(f.id),
      );
      emit("changed", data);
      if (!created) {
        error.value = "无法确认新文件夹，请刷新";
        return;
      }
      parent.value = created.id;
      revision = data.revision;
      returnToMove.value = false;
      mode.value = "move";
      return;
    }
    emit("changed", data);
    if (data.cleanup) {
      emit("refresh");
      const { deleted, skipped, protected: refs } = data.cleanup;
      emit(
        "error",
        "已清理 " +
          deleted +
          " 个文件" +
          (skipped
            ? "，跳过 " +
              skipped +
              " 项。" +
              (Object.keys(refs).length
                ? "任务仍在使用相关文件，请在任务结束后重试。"
                : "请先处理已单独移入回收站的子项。")
            : ""),
      );
    }
    emit("done");
    modal.value?.close();
  } catch {
    if (!controller.signal.aborted)
      error.value = "保存结果未确认，请先检查文件夹内容";
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <dialog
    ref="modal"
    aria-labelledby="folder-title"
    @cancel="busy && $event.preventDefault()"
  >
    <form @submit.prevent="save">
      <div class="heading justify-between">
        <h2 id="folder-title">{{ titles[mode] }}</h2>
        <Button
          variant="ghost"
          size="icon"
          type="button"
          class="icon"
          aria-label="关闭"
          :disabled="busy"
          @click="close"
        >
          <X />
        </Button>
      </div>
      <p v-if="data.referenceError" role="alert">
        任务引用暂时无法核对，已暂停永久删除。
      </p>
      <div
        v-if="(mode === 'trash' || deleting) && protection"
        class="protection flex items-start gap-2.5 px-3.5 py-3 rounded-lg border border-border"
        role="status"
      >
        <ShieldCheck aria-hidden="true" />
        <div>
          <strong
            >{{
              entries.length === 1 && !folder && mode !== "empty"
                ? "该文件"
                : "所选文件"
            }}正在被 {{ protection }} 使用</strong
          >
          <span>{{
            deleting
              ? "清理会跳过仍在使用的文件和所在文件夹。"
              : "移入回收站不会影响打印。所有相关任务结束或移除后才能永久删除。"
          }}</span>
        </div>
      </div>
      <p v-if="deleting">
        {{
          mode === "empty"
            ? "清理回收站中的所有 3MF 文件和文件夹？"
            : "永久删除选中的 " + entries.length + " 项？"
        }}<template v-if="data.studio">工作室中的文件和共享副本将被清除，打印记录和各主机独立保管的原件会保留。</template>
        <template v-else>本机归档原件将无法恢复，历史记录保留。不会删除照片、其他主机的文件和容灾副本。</template>
      </p>
      <p v-else-if="mode === 'trash'">
        将选中的
        {{ entries.length }}
        项移入回收站？文件夹内的内容会一起隐藏。{{ data.studio ? "工作室" : "本机" }}归档保留 30
        天，到期仅清理没有任务引用的项目。
      </p>
      <p v-else-if="mode === 'restore'">
        恢复
        {{ entries.length }}
        项到原目录。原目录仍在回收站时，文件将回到工作室文件根目录。
      </p>
      <label v-else-if="mode === 'rename'"
        >文件名称<Input
          v-model="name"
          ref="input"
          maxlength="180"
          required
          :disabled="busy"
      /></label>
      <template v-else-if="mode === 'remove'">
        <p>
          确定删除「{{ folder?.name }}」？其中的文件会{{
            folder?.parent ? "移到上一级文件夹" : "回到工作室文件根目录"
          }}，原文件和打印任务都会保留。
        </p>
      </template>
      <template v-else>
        <p v-if="mode === 'move'">
          将选中的
          {{ entries.length }} 项移至本机文件夹，打印队列不变。
        </p>
        <label v-else
          >文件夹名称<Input
            ref="input"
            v-model="name"
            :disabled="busy"
            placeholder="输入名称"
            maxlength="64"
            required
        /></label>
        <label v-if="mode !== 'move'"
          >上级文件夹
          <NativeSelect v-model="parent" :disabled="busy">
            <option :value="0">工作室文件</option>
            <option
              v-for="target in destinations"
              :key="target.id"
              :value="target.id"
            >
              {{ target.name }}
            </option>
          </NativeSelect>
        </label>
        <div
          v-else
          class="destinations overflow-auto border border-border rounded-lg"
          role="radiogroup"
          aria-label="目标文件夹"
        >
          <label
            v-for="target in [{ id: 0, name: '工作室文件' }, ...destinations]"
            :key="target.id"
            :class="{ chosen: parent === target.id }"
          >
            <component :is="target.id ? Folder : Inbox" aria-hidden="true" />
            <span>{{ target.name }}</span>
            <input
              type="radio"
              name="target"
              :value="target.id"
              v-model="parent"
              :disabled="busy"
            />
          </label>
        </div>
      </template>
      <p v-if="mode === 'edit' && !canRemove">
        此文件夹下还有子目录，移出后可删除。
      </p>
      <p v-if="error || offline" class="failure" role="alert">
        {{ error || "暂时无法保存，请稍后再试。" }}
      </p>
      <footer>
        <Button
          variant="soft"
          v-if="mode === 'move'"
          class="new-destination"
          type="button"
          :disabled="busy || changedElsewhere"
          @click="createDestination"
        >
          <FolderPlus />新建文件夹
        </Button>
        <Button
          variant="destructive"
          v-if="mode === 'edit'"
          type="button"
          class="remove"
          :disabled="busy || !canRemove"
          :title="!canRemove ? '请先移出子文件夹' : '删除文件夹'"
          @click="
            mode = 'remove';
            error = '';
          "
        >
          <Trash2 />删除
        </Button>
        <Button
          variant="secondary"
          type="button"
          class="cancel"
          @click="close"
          :disabled="busy"
        >
          取消
        </Button>
        <Button
          type="submit"
          :variant="mode === 'remove' || deleting ? 'confirm' : 'default'"
          :disabled="!canSave"
        >
          <LoaderCircle class="spin" v-if="busy" />{{
            deleting
              ? mode === "empty"
                ? "确认清空"
                : "永久删除"
              : mode === "trash"
                ? "移入回收站"
                : mode === "restore"
                  ? "恢复"
                  : mode === "remove"
                    ? "确认删除"
                    : mode === "move"
                      ? "移动"
                      : mode === "create"
                        ? "创建"
                        : "保存"
          }}
        </Button>
      </footer>
    </form>
  </dialog>
</template>
<style scoped>
.protection {
  background: color-mix(in srgb, var(--accent-foreground) 8%, var(--card));
  line-height: 1.6;
  font-size: 14px;
}
.protection svg {
  flex: none;
  width: 19px;
  height: 19px;
  margin-top: 2px;
  color: var(--accent-foreground);
}
.protection span {
  display: block;
  color: var(--muted-foreground);
  font-size: 13px;
  margin-top: 3px;
}

button,
.heading,
footer,
.destinations label {
  display: flex;
  align-items: center;
  gap: 8px;
}
button {
  font-size: 14px;
}
button svg {
  width: 16px;
  height: 16px;
}
dialog {
  border: none;
  width: min(calc(100vw - 28px), 420px);
  max-width: none;
  max-height: calc(100dvh - 36px);
  color: var(--foreground);
  padding: 0;
  border-radius: 20px;
  background: var(--card);
  box-shadow:
    0 18px 70px #050f2840,
    0 0 0 1px var(--border);
}
dialog::backdrop {
  background: #09142a66;
  backdrop-filter: blur(4px);
}
form {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 16px;
  padding: 20px;
}
h2,
p {
  margin: 0;
}
h2 {
  font-size: 18px;
}
p {
  color: var(--muted-foreground);
  font-size: 14px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
label {
  font-size: 14px;
  font-weight: 550;
}
input:not([type="radio"]),
select {
  display: block;
  width: 100%;
  min-width: 0;
  margin-top: 7px;
  background: var(--card);
  color: var(--foreground);
  border: 1px solid var(--input);
  border-radius: 10px;
  font-size: 14px;
  padding: 10px;
}
.destinations {
  max-height: min(42dvh, 320px);
}
.destinations label {
  font-weight: 500;
  gap: 10px;
  padding: 11px 14px;
  cursor: pointer;
}
.destinations label + label {
  border-top: 1px solid var(--hairline);
}
.destinations span {
  overflow-wrap: anywhere;
}
.destinations input {
  margin-left: auto;
  accent-color: var(--accent-foreground);
}
.destinations svg {
  color: var(--muted-foreground);
}
.destinations label:hover {
  background: var(--muted);
}
.destinations .chosen {
  color: var(--accent-foreground);
  background: var(--accent);
}
.chosen svg {
  color: inherit;
}
footer {
  justify-content: flex-end;
}
footer button {
  min-height: 38px;
  font-size: 14px;
  padding-inline: 16px;
}
footer .remove,
.failure {
  color: var(--warning);
}
footer .remove,
footer .new-destination {
  margin-right: auto;
  padding-inline: 8px;
}
footer .new-destination {
  padding-inline: 0;
  border: none;
}
@media (max-width: 365px) {
  form {
    padding: 16px;
  }
  footer button {
    padding-inline: 10px;
    font-size: 13px;
  }
  footer .new-destination {
    gap: 4px;
  }
}
</style>
