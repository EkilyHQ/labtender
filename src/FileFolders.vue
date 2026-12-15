<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref } from "vue";
import {
  CheckCheck,
  ChevronRight,
  Folder,
  FolderInput,
  FolderPlus,
  Inbox,
  LoaderCircle,
  Pencil,
  Trash2,
  X,
} from "lucide-vue-next";
import {
  ALL_FILES,
  folderPath,
  type Folder as Directory,
  type Organization,
} from "./fileFolders";
import type { PrintFile } from "./fileLibrary";

const props = defineProps<{
  data: Organization;
  files: PrintFile[];
  offline: boolean;
}>();
const emit = defineEmits<{ changed: [data: Organization]; refresh: [] }>();
const location = defineModel<number>("location", { required: true });
const selection = defineModel<string[] | null>("selection", { required: true });
const byId = computed(() => new Map(props.data.folders.map((f) => [f.id, f])));
const trail = computed(() => folderPath(byId.value, location.value));
const children = computed(() =>
  location.value === 0
    ? []
    : props.data.folders.filter(
        (f) => f.parent === Math.max(0, location.value),
      ),
);
const childCounts = computed(() => {
  const counts = new Map<number, number>();
  for (const { parent } of props.data.folders)
    counts.set(parent, (counts.get(parent) ?? 0) + 1);
  return counts;
});
const stats = computed(() => {
  const counts = new Map<number, number>();
  for (const file of props.files) {
    const id = props.data.placements[file.sha256] ?? 0;
    counts.set(id, (counts.get(id) ?? 0) + 1);
  }
  return counts;
});
const mode = ref<"create" | "edit" | "move" | "remove">("create");
const titles = {
  create: "新建文件夹",
  edit: "编辑文件夹",
  move: "移动到",
  remove: "删除文件夹",
};
const folder = ref<Directory>();
const name = ref("");
const parent = ref(0);
const modal = ref<HTMLDialogElement>();
const input = ref<HTMLInputElement>();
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
      if (folder.value && path.some((p) => p.id === folder.value!.id))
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
  if (mode.value === "move")
    return selection.value?.some(
      (key) => (props.data.placements[key] ?? 0) !== parent.value,
    );
  if (mode.value === "remove") return canRemove.value;
  return !!name.value.trim();
});
async function open(action: "create" | "edit" | "move", item?: Directory) {
  folder.value = item;
  returnToMove.value = false;
  revision = props.data.revision;
  mode.value = action;
  name.value = item?.name ?? "";
  error.value = "";
  changedElsewhere.value = false;
  parent.value =
    item?.parent ?? (action === "move" ? 0 : Math.max(0, location.value));
  await nextTick();
  modal.value?.showModal();
  input.value?.focus();
  input.value?.select();
}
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
  const values =
    action === "move"
      ? { files: selection.value, parent: parent.value }
      : action === "remove"
        ? { id: folder.value!.id }
        : {
            id: folder.value?.id,
            name: name.value.trim(),
            parent: parent.value,
          };
  error.value = "";
  busy.value = true;
  try {
    const response = await fetch("/manage/files/folders", {
      method: "POST",
      signal: controller.signal,
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify({ action, revision, ...values }),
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
    emit("changed", data);
    if (action === "create" && returnToMove.value) {
      // The server assigns the new folder its creation revision.
      parent.value = revision = data.revision;
      returnToMove.value = false;
      mode.value = "move";
      return;
    }
    if (action === "move") selection.value = null;
    modal.value?.close();
  } catch {
    if (!controller.signal.aborted) error.value = "未能保存，请检查连接后重试";
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <div class="organization" role="region" aria-label="文件夹">
    <div class="folder-bar" :class="{ selecting: selection }">
      <nav aria-label="文件夹路径">
        <button
          :aria-current="location === ALL_FILES ? 'page' : undefined"
          @click="location = ALL_FILES"
        >
          全部文件
        </button>
        <template v-for="item of trail" :key="item.id">
          <ChevronRight aria-hidden="true" />
          <button
            :aria-current="location === item.id ? 'page' : undefined"
            @click="location = item.id"
          >
            {{ item.name }}
          </button>
        </template>
        <template v-if="location === 0"
          ><ChevronRight aria-hidden="true" /><b>未归类</b></template
        >
      </nav>
      <div class="actions" v-if="selection">
        <span aria-live="polite">已选 {{ selection.length }} 项</span>
        <button
          class="move"
          :disabled="!selection.length || offline"
          @click="open('move')"
        >
          <FolderInput />移动到
        </button>
        <button class="cancel" @click="selection = null">取消</button>
      </div>
      <div class="actions" v-else>
        <button :disabled="offline" @click="open('create')">
          <FolderPlus />新建文件夹
        </button>
        <button v-if="files.length" :disabled="offline" @click="selection = []">
          <CheckCheck />选择文件
        </button>
      </div>
    </div>
    <div class="folder-grid" v-if="children.length">
      <div v-for="item in children" :key="item.id" class="folder-tile">
        <button
          class="folder-open"
          :title="item.name"
          @click="location = item.id"
        >
          <Folder aria-hidden="true" />
          <span
            ><b>{{ item.name }}</b
            ><span class="count"
              ><template v-if="childCounts.has(item.id)"
                >子目录 {{ childCounts.get(item.id) }} · 文件
                {{ stats.get(item.id) ?? 0 }}</template
              ><template v-else
                >{{ stats.get(item.id) ?? 0 }} 个文件</template
              ></span
            ></span
          >
        </button>
        <button
          class="edit"
          :disabled="offline"
          :aria-label="'编辑文件夹 ' + item.name"
          title="编辑文件夹"
          @click="open('edit', item)"
        >
          <Pencil />
        </button>
      </div>
      <div v-if="location === ALL_FILES" class="folder-tile">
        <button class="folder-open unfiled" @click="location = 0">
          <Inbox aria-hidden="true" />
          <span
            ><b>未归类</b
            ><span class="count">{{ stats.get(0) ?? 0 }} 个文件</span></span
          >
        </button>
      </div>
    </div>
  </div>
  <dialog
    ref="modal"
    aria-labelledby="folder-title"
    @cancel="busy && $event.preventDefault()"
  >
    <form @submit.prevent="save">
      <div class="heading">
        <h2 id="folder-title">{{ titles[mode] }}</h2>
        <button
          type="button"
          class="icon"
          aria-label="关闭"
          :disabled="busy"
          @click="close"
        >
          <X />
        </button>
      </div>
      <template v-if="mode === 'remove'">
        <p>
          确定删除「{{ folder?.name }}」？其中的文件会{{
            folder?.parent ? "移到上一级文件夹" : "回到「未归类」"
          }}，原文件和打印任务都会保留。
        </p>
      </template>
      <template v-else>
        <p v-if="mode === 'move'">
          将选中的
          {{ selection?.length }} 个文件移至本看板的文件夹，打印队列不变。
        </p>
        <label v-else
          >文件夹名称<input
            ref="input"
            v-model="name"
            :disabled="busy"
            placeholder="输入名称"
            maxlength="64"
            required
        /></label>
        <label v-if="mode !== 'move'"
          >上级文件夹
          <select v-model="parent" :disabled="busy">
            <option :value="0">全部文件</option>
            <option
              v-for="target in destinations"
              :key="target.id"
              :value="target.id"
            >
              {{ target.name }}
            </option>
          </select>
        </label>
        <div
          v-else
          class="destinations"
          role="radiogroup"
          aria-label="目标文件夹"
        >
          <label
            v-for="target in [{ id: 0, name: '未归类' }, ...destinations]"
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
        {{ error || "看板连接中断，正在重新连接…" }}
      </p>
      <footer>
        <button
          v-if="mode === 'move'"
          class="new-destination"
          type="button"
          :disabled="busy || changedElsewhere"
          @click="createDestination"
        >
          <FolderPlus />新建文件夹
        </button>
        <button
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
        </button>
        <button type="button" class="cancel" @click="close" :disabled="busy">
          取消
        </button>
        <button
          type="submit"
          :class="mode === 'remove' ? 'danger' : 'move'"
          :disabled="!canSave"
        >
          <LoaderCircle class="spin" v-if="busy" />{{
            mode === "remove"
              ? "确认删除"
              : mode === "move"
                ? "移动"
                : mode === "create"
                  ? "创建"
                  : "保存"
          }}
        </button>
      </footer>
    </form>
  </dialog>
</template>
<style scoped>
.organization {
  display: contents;
}
.folder-bar.selecting {
  position: sticky;
  top: 0;
  z-index: 2;
  padding-block: 8px;
  background: var(--bg);
}
.folder-bar,
nav,
.actions,
button,
.heading,
footer,
.folder-tile,
.destinations label {
  display: flex;
  align-items: center;
  gap: 8px;
}
.folder-bar,
nav,
.actions {
  flex-wrap: wrap;
}
.folder-bar,
.heading {
  justify-content: space-between;
}
.folder-bar {
  margin-bottom: 12px;
}
nav {
  gap: 4px;
  font-size: 15px;
  min-width: 0;
}
nav button {
  color: var(--sub);
  font-weight: 500;
  padding: 4px 0;
  overflow-wrap: anywhere;
}
nav button[aria-current],
nav b {
  color: var(--ink);
  font-weight: 650;
}
nav button:hover {
  color: var(--accent);
}
nav svg {
  color: var(--sub);
}
svg {
  width: 16px;
  height: 16px;
  flex: none;
}
.actions,
footer {
  color: var(--sub);
  font-size: 13px;
}
.actions button,
footer button {
  min-height: 34px;
  padding: 6px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  color: var(--accent);
  background: var(--card);
  font-weight: 600;
}
.actions button:hover:enabled,
footer button:hover:enabled {
  border-color: var(--accent);
}
button:disabled {
  opacity: 0.52;
  cursor: default;
}
.folder-grid {
  margin-bottom: 18px;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(208px, 1fr));
  gap: clamp(12px, 1.6cqi, 20px);
}
.folder-tile {
  background: var(--card);
  border: 1px solid var(--line);
  box-shadow: var(--elevation);
  border-radius: 15px;
  padding-right: 7px;
  gap: 0;
}
.folder-tile:hover {
  border-color: var(--field-focus);
}
.folder-open {
  gap: 11px;
  flex: 1;
  min-width: 0;
  text-align: left;
  padding: 13px 0 13px 14px;
}
.folder-open svg {
  width: 29px;
  height: 29px;
  fill: var(--accent-soft);
  stroke: var(--accent);
  stroke-width: 1.65;
}
.unfiled svg {
  fill: none;
  stroke: var(--sub);
}
.folder-open span {
  min-width: 0;
}
.folder-open b {
  display: block;
  font-size: 14px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.folder-open .count {
  display: block;
  font-size: 12px;
  color: var(--sub);
  margin-top: 3px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.edit {
  padding: 8px;
  border-radius: 8px;
  color: var(--sub);
}
.edit svg {
  width: 14px;
  height: 14px;
}
.edit:hover:enabled {
  color: var(--accent);
  background: var(--accent-soft);
}
dialog {
  border: none;
  width: min(calc(100vw - 28px), 420px);
  max-width: none;
  max-height: calc(100dvh - 36px);
  color: var(--ink);
  padding: 0;
  border-radius: 20px;
  background: var(--card);
  box-shadow:
    0 18px 70px #050f2840,
    0 0 0 1px var(--line);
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
  color: var(--sub);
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
  color: var(--ink);
  border: 1px solid var(--field-line);
  border-radius: 10px;
  font-size: 14px;
  padding: 10px;
}
.destinations {
  max-height: min(42dvh, 320px);
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 12px;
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
  accent-color: var(--accent);
}
.destinations svg {
  color: var(--sub);
}
.destinations label:hover {
  background: var(--panel);
}
.destinations .chosen {
  color: var(--accent);
  background: var(--accent-soft);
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
  color: var(--alert);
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
button.cancel {
  color: var(--sub);
}
button.move,
button.danger {
  color: var(--button-ink);
  background: var(--button);
  border-color: transparent;
}
button.move:hover:enabled {
  background: var(--button-hover);
}
button.danger {
  background: #b52831;
  color: white;
}
@container files (max-width:485px) {
  .folder-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
  }
  .folder-open {
    padding: 11px 0 11px 10px;
    gap: 7px;
  }
  .folder-open svg {
    width: 22px;
    height: 22px;
  }
  .folder-open b {
    font-size: 13px;
  }
  .folder-open .count {
    font-size: 11px;
  }
  .folder-tile {
    padding-right: 3px;
  }
  .actions button {
    padding: 6px 8px;
    gap: 5px;
  }
}
@container files (max-width:310px) {
  .folder-grid {
    grid-template-columns: minmax(0, 1fr);
  }
  .actions {
    gap: 5px;
  }
}
</style>
