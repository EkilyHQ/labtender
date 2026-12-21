<script setup lang="ts">
import { listing, photoRows } from "./dataset";
import SyncBadge from "./SyncBadge.vue";
import { NativeSelect } from "@/components/ui/native-select";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import {
  ref,
  shallowRef,
  computed,
  onMounted,
  onBeforeUnmount,
  watch,
  nextTick,
} from "vue";
import {
  ChevronLeft,
  ChevronRight,
  Folder,
  ArchiveRestore,
  RefreshCw,
  ArrowUpRight,
  Check,
  AlertCircle,
  CircleHelp,
  Database,
  CloudCheck,
  Download,
  Trash2,
  X,
  Camera,
  LoaderCircle,
  FolderMinus,
  FolderPlus,
  Image as Photo,
  ChevronDown,
} from "@lucide/vue";
import {
  labels,
  origins,
  date,
  post,
  identity,
  saveBlob,
  phases,
  type Action,
  type DatasetRow,
  type BedLabel,
  type Source,
} from "./dataset";
import StudioImage from "./StudioImage.vue";
import { AccessChanged, readModel, syncText } from "./viewCache";
import BedModels from "./BedModels.vue";
import BedPrediction from "./BedPrediction.vue";
const cameras = shallowRef<Record<string, string>>({});
const revision = ref(0);
const props = defineProps<{
  mode: "studio" | "files" | "trash";
  picking?: boolean;
  initial?: string;
  connections: string;
  offline: boolean;
}>();
const emit = defineEmits<{
  pick: [source: { node: string; id: string }];
  folders: [];
  dataset: [key?: string];
}>();
const studio = computed(() => props.mode === "studio");
const files = computed(() => props.mode === "files");
const trash = computed(() => props.mode === "trash");
const sources = shallowRef<Source[]>([]),
  days = ref(30);
// Private photo edits require a direct, live owner. A device relay cannot
// authorize an old image, even if the viewer stays open during a link change.
const direct = computed(() => new Set(props.connections.split(",")));
const availableSources = computed(() =>
  sources.value.map((s) =>
    s.writable && (props.offline || (!s.local && !direct.value.has(s.node)))
      ? { ...s, writable: false, online: false, status: "offline" as const }
      : s,
  ),
);
const phase = ref<"read" | "write" | "export" | "">(""),
  error = ref(""),
  notice = ref("");
const location = ref(""),
  device = ref(""),
  status = ref(""),
  page = ref(0);
const choice = ref<string[]>([]),
  current = ref(""),
  ready = ref(""),
  modal = ref<HTMLDialogElement>();
const controller = new AbortController();
const count = 24;
const batch = ref(0);
const actions = [
  { id: "clear", icon: Check },
  { id: "occupied", icon: AlertCircle },
  { id: "uncertain", icon: CircleHelp },
] as const;
const rows = computed(() =>
  photoRows(availableSources.value, trash.value, studio.value),
);
const place = (r: DatasetRow) => r.host.place || r.host.name;
const deviceKey = (r: DatasetRow) => r.host.node + "/" + r.device;
const locations = computed(() => [...new Set(rows.value.map(place))]);
const devices = computed(() => {
  const result = new Map<string, { count: number; row: DatasetRow }>();
  for (const r of rows.value)
    if (!location.value || place(r) === location.value) {
      const k = deviceKey(r),
        old = result.get(k);
      if (old) old.count++;
      else result.set(k, { count: 1, row: r });
    }
  return result;
});
const local = computed(() => sources.value.find((s) => s.local));
const pending = computed(
  () => rows.value.filter((r) => r.label === "pending").length,
);
const opened = computed(() => rows.value.find((r) => r.key === current.value));
const today = Date.now() / 1000;
const search = ref(""),
  since = ref(0);
const visible = computed(() =>
  rows.value.filter(
    (r) =>
      (!since.value || r.captured >= since.value) &&
      (!search.value ||
        [r.task?.name, r.printer, r.host.name]
          .join(" ")
          .toLowerCase()
          .includes(search.value.trim().toLowerCase())) &&
      (!location.value || place(r) === location.value) &&
      (!device.value || deviceKey(r) === device.value) &&
      (!status.value ||
        (status.value === "excluded" ? r.excluded : r.label === status.value)),
  ),
);
const chunk = computed(() =>
  visible.value.slice(page.value * count, (page.value + 1) * count),
);
const checked = computed(() =>
  visible.value.filter((r) => choice.value.includes(r.key)),
);
const folders = computed(() => files.value && !device.value);
const incomplete = computed(() =>
  availableSources.value.filter((s) => !s.writable),
);
const allSelected = computed(
  () =>
    chunk.value.length &&
    chunk.value.every((r) => choice.value.includes(r.key)),
);
watch([search, since, device, status, location, () => props.mode], () => {
  page.value = batch.value = 0;
  choice.value = [];
  notice.value = "";
});
watch(location, () => (device.value = ""));
watch(visible, (list) => {
  if (batch.value * 100 >= list.length) batch.value = 0;
  if (page.value * count >= list.length)
    page.value = Math.max(0, Math.ceil(list.length / count) - 1);
});
function choose(item: DatasetRow) {
  const selected = choice.value;
  if (selected.includes(item.key))
    choice.value = selected.filter((k) => k !== item.key);
  else if (selected.length < 100) choice.value = [...selected, item.key];
  else notice.value = "一次最多选择 100 张照片";
}
function selectPage() {
  const keys = chunk.value.map((r) => r.key);
  if (allSelected.value)
    choice.value = choice.value.filter((k) => !keys.includes(k));
  else choice.value = [...new Set(choice.value.concat(keys))].slice(0, 100);
}
async function close() {
  modal.value?.close();
  current.value = "";
  ready.value = "";
}
async function open(key: string) {
  if (!key || !rows.value.some((r) => r.key === key)) return close();
  if (key !== current.value) ready.value = "";
  current.value = key;
  error.value = "";
  await nextTick();
  if (modal.value && !modal.value.open) modal.value.showModal();
  // A disabled action button loses keyboard focus between two labels.
  modal.value?.focus({ preventScroll: true });
}
function next(offset: number) {
  const i = visible.value.findIndex((r) => r.key === current.value);
  const item = visible.value[i + offset];
  if (item) open(item.key);
}
const pos = computed(() =>
  visible.value.findIndex((r) => r.key === current.value),
);
function shortcuts(event: KeyboardEvent) {
  if (
    event.altKey ||
    event.ctrlKey ||
    event.metaKey ||
    phase.value ||
    (event.target as Element)?.closest?.("dialog") !== modal.value
  )
    return;
  if (event.key === "ArrowLeft") next(-1);
  if (event.key === "ArrowRight") next(1);
  if (
    studio.value &&
    !event.repeat &&
    opened.value?.host.writable &&
    ready.value === current.value &&
    ["1", "2", "3"].includes(event.key)
  ) {
    const value = actions[Number(event.key) - 1].id;
    if (opened.value.label !== value) change(value, [opened.value]);
  }
}
const restoring = ref(false),
  savedAt = ref(0);
const indexKey = "/manage/dataset/list";
// Keep only a small listing for navigation. Never store images, annotation
// history, edit revisions, backup receipts or writable flags in the view cache.

let refreshJob: AbortController | undefined;
let individual = false;
function interruptRead() {
  refreshJob?.abort();
  refreshJob = undefined;
  restoring.value = false;
}
function discardAccess() {
  refreshJob?.abort();
  readModel(indexKey).forget();
  sources.value = [];
  savedAt.value = 0;
  choice.value = [];
  void close();
}
async function source(node: string, signal: AbortSignal) {
  const reply = await post("list", { node }, signal, "progress");
  const next: Source = (await reply.json()).source;
  if (
    next?.node !== node ||
    next.local !== (node === local.value?.node) ||
    (next.writable && !next.local && next.status !== "live") ||
    !Array.isArray(next.items)
  )
    throw new AccessChanged("照片来源已变化，请刷新");
  return next;
}
function commitListing() {
  if (!sources.value.some((s) => s.placeholder)) {
    savedAt.value = 0;
    readModel(indexKey).remember(listing(sources.value));
  }
  revision.value++;
  if (!devices.value.has(device.value) && device.value) device.value = "";
  if (current.value && !opened.value) close();
}
async function read(job?: AbortController, edited?: string[]) {
  const signal = job?.signal ?? controller.signal;
  const model = readModel(indexKey);
  if (job && !sources.value.length) {
    const prior = model.previous();
    if (prior) {
      savedAt.value = prior.at;
      sources.value = prior.data;
    }
  }
  try {
    if (edited && individual) {
      // Only a host whose listing has finished can be edited. Other hosts
      // continue loading independently and never replace this host's rows.
      for (const node of edited) {
        const next = await source(node, signal);
        if (signal.aborted) return;
        if (!model.current()) throw new AccessChanged("访问范围已改变，请刷新");
        sources.value = sources.value.map((s) => (s.node === node ? next : s));
      }
      commitListing();
      return;
    }
    const body = await (
      await post("list", {}, signal, job ? "first" : undefined)
    ).json();
    if (signal.aborted) return;
    if (!model.current()) throw new AccessChanged("访问范围已改变，请刷新");
    if (
      !Array.isArray(body.sources) ||
      !body.sources.every((s: Source) => Array.isArray(s.items))
    )
      throw Error("暂时无法读取照片目录");
    days.value = body.retentionDays ?? 30;
    individual = Array.isArray(body.pending);
    if (job && body.refreshing) {
      // Show verified replicas immediately. Keep old placeholders only
      // for hosts still awaiting a reply and still in this studio.
      const known = new Map(listing(sources.value).map((s) => [s.node, s]));
      sources.value = body.sources.map((s: Source) =>
        s.status === "pending" &&
        !s.replica &&
        !s.items.length &&
        known.has(s.node)
          ? known.get(s.node)
          : s,
      );
      if (!sources.value.some((s) => s.placeholder)) savedAt.value = 0;
      restoring.value = true;
      if (!individual) {
        // Older dashboards return a single complete second response.
        await read();
        return;
      }
      const pending = sources.value
        .filter((s) => !s.local && !s.writable && body.pending.includes(s.node))
        .map((s) => s.node);
      // Unlock the already verified sources. Pending ones stay read-only.
      phase.value = "";
      async function collect() {
        while (pending.length && !signal.aborted) {
          const node = pending.shift()!;
          let next: Source;
          try {
            next = await source(node, signal);
          } catch (cause) {
            if (signal.aborted) return;
            if (cause instanceof AccessChanged) throw cause;
            const old = sources.value.find((s) => s.node === node)!;
            next = { ...old, writable: false, status: "error" };
          }
          if (signal.aborted) return;
          if (!model.current())
            throw new AccessChanged("访问范围已改变，请刷新");
          sources.value = sources.value.map((s) =>
            s.node === node ? next : s,
          );
        }
      }
      await Promise.all([collect(), collect()]);
      if (signal.aborted) return;
    } else {
      sources.value = body.sources;
    }
    if (!job || phase.value !== "write") commitListing();
  } catch (e) {
    if (signal.aborted) return;
    job?.abort();
    if (e instanceof AccessChanged) {
      discardAccess();
    } else {
      // An unverified owner cannot authorize another edit. Other confirmed
      // sources keep working when only the edited host is unreachable.
      sources.value = sources.value.map((s) =>
        edited && individual && !edited.includes(s.node)
          ? s
          : { ...s, writable: false },
      );
    }
    throw e;
  }
}
const failure = (e: unknown) =>
  e instanceof Error ? e.message : "读取失败，请刷新后重试";
async function refresh() {
  if (phase.value || refreshJob) return;
  const job = (refreshJob = new AbortController());
  error.value = "";
  phase.value = "read";
  choice.value = [];
  try {
    await read(job);
  } catch (e) {
    if (job === refreshJob) error.value = failure(e);
  } finally {
    if (job === refreshJob) {
      refreshJob = undefined;
      restoring.value = false;
      if (phase.value === "read") phase.value = "";
    }
  }
}
function confirmAction(action: Action, list: DatasetRow[]) {
  const n = list.length,
    labeled = list.filter((r) => r.label !== "pending").length;
  if (action === "trash")
    return confirm(
      "将 " +
        n +
        " 张照片移入回收站？" +
        (labeled ? "其中 " + labeled + " 张已有标注。" : "") +
        "文件和数据集会同时隐藏这些照片，" +
        days.value +
        " 天内可恢复照片和标注。",
    );
  if (action === "purge")
    return confirm(
      "永久删除 " +
        n +
        " 张照片和标注历史？其中 " +
        labeled +
        " 张已有标注。已配对主机将在同步时清除相关副本，离线主机需等重新连接。此操作无法撤销。",
    );
  if (action === "exclude")
    return confirm(
      "将 " + n + " 张照片移出数据集？文件和标注记录保留，不再参与标注和训练。",
    );
  return true;
}
async function change(action: Action, list: DatasetRow[]) {
  if (
    !list.length ||
    phase.value ||
    list.some((r) => !r.host.writable) ||
    !confirmAction(action, list)
  )
    return;
  const before = current.value,
    queue = visible.value.slice(pos.value + 1).map((r) => r.key);
  const grouped = new Map<string, DatasetRow[]>();
  for (const r of list)
    grouped.set(r.host.node, [...(grouped.get(r.host.node) ?? []), r]);
  readModel(indexKey).forget();
  phase.value = "write";
  error.value = notice.value = "";
  let saved = 0;
  try {
    for (const [node, items] of grouped) {
      await post(
        "edit",
        { node, value: action, changes: items.map(identity) },
        controller.signal,
      );
      saved += items.length;
    }
    choice.value = [];
    await read(undefined, [...grouped.keys()]);
    notice.value =
      action === "trash"
        ? "已移入回收站"
        : action === "restore"
          ? "已恢复原照片及标注"
          : action === "purge"
            ? "来源记录已永久删除，副本将在同步时清除"
            : action === "exclude"
              ? "已移出数据集，可在「按设备浏览」中重新加入"
              : action === "include"
                ? "已加入数据集"
                : "标注已保存";
    if (before && action in labels) {
      // A label may remove this photo from the active filter. Advance by
      // stable identity so a change in the list never skips the next photo.
      const keys = new Set(visible.value.map((r) => r.key));
      const n = queue.find((key) => keys.has(key));
      if (n) await open(n);
      else if (!keys.has(before)) close();
    } else if (before) close();
  } catch (e) {
    const msg = (saved ? "已处理 " + saved + " 张。" : "") + failure(e);
    choice.value = [];
    if (e instanceof AccessChanged) discardAccess();
    else if (saved < list.length)
      await read(undefined, [...grouped.keys()]).catch(() => {});
    error.value = msg;
  } finally {
    phase.value = "";
    await nextTick();
    if (modal.value?.open && !modal.value.contains(document.activeElement))
      modal.value.focus({ preventScroll: true });
  }
}
async function download(list: DatasetRow[]) {
  if (!list.length || phase.value) return;
  phase.value = "export";
  error.value = "";
  try {
    if (files.value && list.length === 1) {
      const r = list[0],
        res = await post(
          "image",
          { node: r.host.node, id: r.id },
          controller.signal,
        );
      saveBlob(await res.blob(), "bed-" + r.id + ".jpg");
    } else {
      const res = await post(
        "export",
        {
          files: files.value,
          selection: list.map((r) => ({ ...identity(r), node: r.host.node })),
        },
        controller.signal,
      );
      saveBlob(await res.blob(), "bed-samples.zip");
    }
  } catch (e) {
    if (e instanceof AccessChanged) discardAccess();
    error.value = failure(e);
  } finally {
    phase.value = "";
  }
}
const manualWritable = computed(() =>
  checked.value.every((r) => r.host.writable),
);
let timer: number;
function resume() {
  if (!document.hidden && !choice.value.length && !current.value)
    void refresh();
}
watch([() => props.connections, () => props.offline], () => {
  // Restoring the route alone must not re-enable an old edit revision.
  sources.value = availableSources.value;
  if (!props.offline && !choice.value.length && !current.value) void refresh();
});
onMounted(async () => {
  await refresh();
  if (props.initial) {
    if (rows.value.some((r) => r.key === props.initial))
      await open(props.initial);
    else if (!error.value) notice.value = "照片已移出数据集或来源不可用";
  }
  if (controller.signal.aborted) return;
  timer = window.setInterval(resume, 45000);
  document.addEventListener("visibilitychange", resume);
  window.addEventListener("online", resume);
});
onBeforeUnmount(() => {
  interruptRead();
  controller.abort();
  clearInterval(timer);
  document.removeEventListener("visibilitychange", resume);
  window.removeEventListener("online", resume);
});
defineExpose({ refresh });
</script>
<template>
  <Card
    as="section"
    size="panel"
    class="photos text-foreground text-sm min-w-0"
    :class="{ trash }"
  >
    <div v-if="studio" class="row title">
      <h2>清床照片</h2>
      <SyncBadge
        scope="照片"
        :note="
          savedAt
            ? syncText({
                oldest: savedAt,
                refreshing: phase === 'read' || restoring ? 1 : 0,
              })
            : restoring
              ? '已显示本机和已同步的照片，后台更新中'
              : ''
        "
      />
      <button
        v-if="!picking"
        class="push"
        :disabled="!!phase"
        @click="emit('folders')"
      >
        按设备浏览</button
      ><Button
        variant="ghost"
        size="icon"
        class="icon"
        :disabled="!!phase || restoring"
        aria-label="刷新数据集"
        @click="refresh"
      >
        <RefreshCw :class="{ spin: phase === 'read' || restoring }" />
      </Button>
    </div>
    <div v-if="studio && local && !picking" class="summary">
      <div>
        <Camera /><strong>{{ rows.length }}</strong
        ><span>全部照片</span>
      </div>
      <Button
        variant="link"
        size="inline"
        @click="status = status === 'pending' ? '' : 'pending'"
        :aria-pressed="status === 'pending'"
      >
        <AlertCircle /><strong>{{ pending }}</strong
        ><span>待标注</span>
      </Button>
      <div>
        <Check /><strong>{{ rows.length - pending }}</strong
        ><span>已标注</span>
      </div>
      <div>
        <Database /><strong
          >{{ availableSources.filter((s) => s.writable).length
          }}<small> / {{ sources.length }}</small></strong
        ><span>在线来源</span>
      </div>
    </div>
    <details class="health" v-if="studio && local && !picking">
      <summary>
        <CloudCheck /><strong>数据备份</strong>
        <span
          v-if="
            !local.items.some((r) => r.shared) &&
            local.purged &&
            local.copies?.length &&
            local.copies.every((c) => c.status === 'verified')
          "
          >本机删除记录已同步</span
        >
        <span
          v-else-if="
            local.items.some((r) => r.shared) &&
            local.copies?.some((c) => c.status === 'verified' && c.different)
          "
          class="safe"
          >本机照片已在异地备份</span
        >
        <span
          v-else-if="
            local.items.some((r) => r.shared) &&
            local.copies?.some((c) => c.status === 'verified')
          "
          class="safe"
          >本机照片已备份</span
        >
        <span v-else-if="!local.items.some((r) => r.shared)">{{
          local.purged ? "请核对删除记录同步状态" : "本机暂无共享照片"
        }}</span>
        <span v-else-if="!local.copies?.length">尚无配对备份主机</span>
        <span v-else>本机照片尚未确认备份</span>
        <ChevronDown class="push" />
      </summary>
      <div v-for="copy in local.copies" :key="copy.node" class="copy">
        <b>{{ local.name }} → {{ copy.name }}</b>
        <span>{{ copy.place }}{{ copy.different ? " · 异地" : "" }}</span>
        <span :class="{ safe: copy.status === 'verified' }"
          >{{ phases[copy.status]
          }}{{
            !copy.online && copy.status !== "offline" ? " · 离线" : ""
          }}</span
        >
        <span v-if="copy.lastSync">{{ date(copy.lastSync) }}</span>
      </div>
      <div class="copy" v-for="source in sources.slice(1)" :key="source.node">
        <b>{{ source.name }} → 本机</b>
        <span>{{
          source.backup
            ? phases[source.backup]
            : source.status && source.status !== "live"
              ? phases[source.status]
              : "等待同步"
        }}</span>
        <span v-if="source.lastSync">{{ date(source.lastSync) }}</span>
      </div>
      <p>
        开启「保存清床照片」后，新照片自动共享和备份。经授权迁移的旧照片会保留标注并共享，其余旧照片仍只在本机显示。恢复点由兼容主机校验，照片标注不代替本人开印确认。
      </p>
    </details>
    <BedModels
      v-if="studio && local && !picking"
      :revision="revision"
      @models="cameras = $event"
    />
    <div v-if="!studio" class="crumb">
      <button v-if="device" aria-label="返回照片目录" @click="device = ''">
        <ChevronLeft />
      </button>
      <Button variant="link" size="inline" @click="device = ''">
        <Camera />{{ trash ? "回收站中的清床照片" : "清床照片" }}
      </Button>
      <template v-if="device"
        ><ChevronRight /><b>{{ devices.get(device)?.row.printer }}</b></template
      >
      <span>{{ visible.length }} 张</span>
      <SyncBadge
        scope="照片"
        :note="
          savedAt
            ? syncText({
                oldest: savedAt,
                refreshing: phase === 'read' || restoring ? 1 : 0,
              })
            : restoring
              ? '已显示本机和已同步的照片，后台更新中'
              : ''
        "
      />
      <Button
        variant="link"
        size="inline"
        v-if="files"
        class="push"
        @click="emit('dataset')"
      >
        在数据集中打开 <ArrowUpRight />
      </Button>
    </div>
    <p v-if="trash" class="hint">
      照片移入回收站
      {{ days }}
      天后永久删除，已配对主机会在同步时清除相应副本。离线主机在重新连接后处理。
    </p>
    <p
      v-for="s in restoring || savedAt ? [] : incomplete"
      :key="s.node"
      class="warning"
    >
      {{ s.name }} ·
      {{ s.status && s.status !== "live" ? phases[s.status] : "暂不可用"
      }}{{ s.replica ? "，显示只读恢复点" : "，暂未读取照片" }}
    </p>
    <div class="notice" v-if="error && !current" role="alert">
      {{ error
      }}<Button variant="link" size="inline" @click="refresh">刷新</Button>
    </div>
    <div class="notice success" v-if="notice && !current" role="status">
      {{ notice }}
    </div>
    <div class="filters" v-if="studio">
      <template v-if="picking">
        <input
          class="border rounded-md px-3 h-9 min-w-0"
          placeholder="搜索照片或设备"
          v-model="search"
        />
        <NativeSelect v-model="since" aria-label="照片时间"
          ><option :value="0">全部时间</option>
          <option v-for="n in [1, 7, 30]" :key="n" :value="today - n * 86400">
            最近 {{ n }} 天
          </option></NativeSelect
        >
      </template>
      <NativeSelect v-model="location" aria-label="筛选地点">
        <option value="">所有地点</option>
        <option v-for="name in locations" :key="name" :value="name">
          {{ name }}
        </option>
      </NativeSelect>
      <NativeSelect v-model="device" aria-label="筛选照片设备">
        <option value="">全部设备</option>
        <option v-for="[key, dev] of devices" :key="key" :value="key">
          {{ dev.row.printer }} · {{ dev.row.host.name }}
        </option>
      </NativeSelect>
      <NativeSelect v-model="status" aria-label="标注状态">
        <option value="">全部状态</option>
        <option v-for="(name, label) in labels" :value="label" :key="label">
          {{ name }}
        </option>
      </NativeSelect>
      <span class="push">共 {{ visible.length }} 张</span>
      <NativeSelect
        v-if="!picking && visible.length > 100 && !choice.length"
        v-model="batch"
        aria-label="导出范围"
      >
        <option
          v-for="n in Math.ceil(visible.length / 100)"
          :key="n"
          :value="n - 1"
        >
          第 {{ (n - 1) * 100 + 1 }}–{{ Math.min(n * 100, visible.length) }} 张
        </option>
      </NativeSelect>
      <Button
        variant="link"
        size="inline"
        v-if="!picking && !choice.length"
        :disabled="!visible.length || !!phase"
        @click="download(visible.slice(batch * 100, (batch + 1) * 100))"
      >
        <Download />导出
      </Button>
    </div>
    <div v-if="folders && devices.size" class="dirs grid gap-3.5">
      <Button
        variant="link"
        size="inline"
        v-for="[key, d] of devices"
        :key="key"
        @click="device = key"
      >
        <Folder />
        <div>
          <b>{{ d.row.printer }}</b><span
            >{{ d.row.host.name }} · {{ d.count }} 张</span
          >
        </div>
        <ChevronRight class="push" />
      </Button>
    </div>
    <template v-else-if="!folders && visible.length">
      <div v-if="!picking" class="bulk min-h-8.5">
        <label
          ><input
            type="checkbox"
            :checked="!!allSelected"
            @change="selectPage"
          />
          {{
            checked.length ? "已选 " + checked.length + " 张" : "选择本页"
          }}</label
        >
        <template v-if="checked.length">
          <Button
            variant="link"
            size="inline"
            v-if="!trash"
            :disabled="!!phase"
            @click="download(checked)"
          >
            <Download />{{ studio ? "导出" : "下载" }}
          </Button>
          <template v-if="manualWritable">
            <template v-if="!trash">
              <Button
                variant="link"
                size="inline"
                v-if="checked.some((r) => !r.excluded)"
                :disabled="!!phase"
                @click="
                  change(
                    'exclude',
                    checked.filter((r) => !r.excluded),
                  )
                "
              >
                <FolderMinus />移出数据集
              </Button>
              <Button
                variant="link"
                size="inline"
                v-if="checked.some((r) => r.excluded)"
                :disabled="!!phase"
                @click="
                  change(
                    'include',
                    checked.filter((r) => r.excluded),
                  )
                "
              >
                <FolderPlus />加入数据集
              </Button>
              <Button
                variant="link"
                size="inline"
                class="remove"
                :disabled="!!phase"
                @click="change('trash', checked)"
              >
                <Trash2 />移入回收站
              </Button>
            </template>
            <template v-else>
              <Button
                variant="link"
                size="inline"
                :disabled="!!phase"
                @click="change('restore', checked)"
              >
                <ArchiveRestore />恢复
              </Button>
              <Button
                variant="link"
                size="inline"
                class="remove"
                :disabled="!!phase"
                @click="change('purge', checked)"
              >
                <Trash2 />永久删除
              </Button>
            </template>
          </template>
          <span v-else>只读副本</span>
          <Button
            variant="link"
            size="inline"
            class="push"
            :disabled="!!phase"
            @click="choice = []"
          >
            取消
          </Button>
        </template>
      </div>
      <div class="gallery grid gap-3.5">
        <article
          v-for="r in chunk"
          :key="r.key"
          :class="{ selected: choice.includes(r.key) }"
        >
          <input
            v-if="!picking"
            class="pick"
            :disabled="r.host.placeholder"
            type="checkbox"
            :aria-label="'选择 ' + r.printer + ' ' + date(r.captured)"
            :checked="choice.includes(r.key)"
            @change="choose(r)"
          />
          <button
            class="shot"
            :class="{ choice: picking }"
            :disabled="r.host.placeholder"
            @click="
              picking
                ? emit('pick', { node: r.host.node, id: r.id })
                : choice.length
                  ? choose(r)
                  : open(r.key)
            "
          >
            <span class="screen block relative"
              ><span
                v-if="r.host.placeholder"
                class="placeholder flex gap-1.5 items-center justify-center h-full text-muted-foreground"
                ><Photo />上次记录</span
              ><StudioImage v-else :item="r" /><span
                class="tag bg-muted text-muted-foreground rounded-sm text-2xs font-semibold px-2 py-1"
                :class="r.label"
                >{{ r.excluded ? "已移出" : labels[r.label] }}</span
              ></span
            >
            <span class="body px-3.5 py-3 grid gap-1">
              <b>{{ r.printer }}</b><span
                >{{ r.host.name
                }}{{
                  !r.shared ? " · 仅本机" : !r.host.writable ? " · 只读" : ""
                }}</span
              >
              <span>{{ date(r.captured) }}</span>
              <span v-if="r.trashed" class="remove"
                >{{ date(r.trashed + days * 86400) }} 后清除</span
              >
            </span>
          </button>
        </article>
      </div>
      <div class="pages justify-center" v-if="visible.length > count">
        <button :disabled="!page" aria-label="上一页" @click="page--">
          <ChevronLeft /></button
        >{{ page + 1 }} / {{ Math.ceil(visible.length / count)
        }}<button
          :disabled="(page + 1) * count >= visible.length"
          aria-label="下一页"
          @click="page++"
        >
          <ChevronRight />
        </button>
      </div>
    </template>
    <div
      v-else-if="!error"
      class="placeholder flex gap-1.5 items-center justify-center h-full text-muted-foreground"
      role="status"
    >
      <LoaderCircle v-if="phase === 'read'" class="spin" /><Photo v-else />
      {{
        phase === "read"
          ? "正在读取照片…"
          : trash
            ? "暂无已删除照片"
            : rows.length
              ? "没有符合筛选条件的照片"
              : "暂无清床照片"
      }}
      <span v-if="!trash && !rows.length && !phase"
        >在设备详情中开启「保存清床照片」，之后拍摄的照片会自动加入工作室数据集。</span
      >
    </div>
    <dialog
      ref="modal"
      aria-label="清床照片详情"
      @cancel="phase ? $event.preventDefault() : close()"
      @keydown="shortcuts"
    >
      <template v-if="opened">
        <header>
          <div>
            <h2>{{ opened.printer }}</h2>
            <span>{{ opened.host.name }} · {{ date(opened.captured) }}</span>
          </div>
          <Button
            variant="ghost"
            size="icon"
            class="icon push"
            :disabled="!!phase"
            aria-label="关闭"
            @click="close"
          >
            <X />
          </Button>
        </header>
        <div class="viewer">
          <StudioImage :item="opened" full @ready="ready = $event" />
          <div class="strip mt-3">
            <button
              :disabled="pos <= 0 || !!phase"
              aria-label="上一张"
              @click="next(-1)"
            >
              <ChevronLeft />
            </button>
            <span>{{ pos + 1 }} / {{ visible.length }}</span>
            <button
              :disabled="pos >= visible.length - 1 || !!phase"
              aria-label="下一张"
              @click="next(1)"
            >
              <ChevronRight />
            </button>
            <span class="push">{{
              origins[opened.origin] || opened.origin
            }}</span>
            <b
              class="tag bg-muted text-muted-foreground rounded-sm text-2xs font-semibold px-2 py-1"
              :class="opened.label"
              >{{ labels[opened.label] }}</b
            >
          </div>
          <p
            v-if="
              opened.task?.record ||
              opened.task?.entry ||
              opened.bed ||
              opened.plate
            "
            class="hint"
          >
            {{
              [
                opened.task.record ? "历史任务 #" + opened.task.record : "",
                opened.task.entry ? "队列项 #" + opened.task.entry : "",
                opened.plate ? "第 " + opened.plate + " 盘" : "",
                opened.bed,
                opened.task.sha256?.slice(0, 12),
              ]
                .filter(Boolean)
                .join(" · ")
            }}
          </p>
          <BedPrediction
            v-if="studio && opened.host.local && cameras[opened.device]"
            :key="opened.key"
            :photo="opened"
            :camera="cameras[opened.device]"
          />
          <div v-if="studio && opened.host.writable" class="choices">
            <button
              v-for="(a, i) in actions"
              :key="a.id"
              :disabled="!!phase || ready !== current || opened.label === a.id"
              :aria-pressed="opened.label === a.id"
              @click="change(a.id, [opened])"
            >
              <component :is="a.icon" />{{ labels[a.id] }}<kbd>{{ i + 1 }}</kbd>
            </button>
          </div>
          <p v-if="!opened.host.writable" class="hint">
            来源主机不可用，当前照片只读。
          </p>
          <details v-if="opened.history.length" :key="opened.id">
            <summary>
              标注历史 · {{ opened.history.length }} 条
              <ChevronDown class="push" />
            </summary>
            <div
              v-for="(entry, i) in [...opened.history].reverse()"
              :key="i"
              class="copy"
            >
              <b>{{ labels[entry.label] }}</b><span>{{ entry.actor }}</span
              ><span>{{ date(entry.at) }}</span>
            </div>
          </details>
          <p v-if="error" role="alert" class="warning">
            {{ error
            }}<Button variant="link" size="inline" @click="refresh"
              >刷新</Button
            >
          </p>
          <p v-else-if="notice" role="status" class="success">{{ notice }}</p>
        </div>
        <footer>
          <template v-if="!trash">
            <Button
              variant="soft"
              v-if="files && !opened.excluded"
              class="accent"
              @click="emit('dataset', opened.key)"
            >
              在数据集中打开 <ArrowUpRight />
            </Button>
            <Button
              variant="link"
              size="inline"
              :disabled="!!phase"
              @click="download([opened])"
            >
              <Download />{{ studio ? "导出" : "下载" }}
            </Button>
            <template v-if="opened.host.writable">
              <Button
                variant="link"
                size="inline"
                :disabled="!!phase"
                @click="
                  change(opened.excluded ? 'include' : 'exclude', [opened])
                "
              >
                {{ opened.excluded ? "加入数据集" : "移出数据集" }}
              </Button>
              <Button
                variant="link"
                size="inline"
                class="remove"
                :disabled="!!phase"
                @click="change('trash', [opened])"
              >
                <Trash2 />删除
              </Button>
            </template>
          </template>
          <template v-else-if="opened.host.writable">
            <Button
              variant="soft"
              class="accent"
              :disabled="!!phase"
              @click="change('restore', [opened])"
            >
              <ArchiveRestore />恢复
            </Button>
            <Button
              variant="link"
              size="inline"
              class="remove"
              :disabled="!!phase"
              @click="change('purge', [opened])"
            >
              <Trash2 />永久删除
            </Button>
          </template>
        </footer>
      </template>
    </dialog>
  </Card>
</template>
<style scoped>
.placeholder {
  font-size: 0.83rem;
  background: var(--soft, var(--card));
}

.photos {
  container: photos / inline-size;
}
.photos
  :is(
    button:not(.icon),
    label,
    summary,
    .filters,
    .strip,
    .bulk,
    .copy,
    .crumb,
    .pages,
    header,
    footer,
    .choices,
    .notice
  ) {
  display: flex;
  align-items: center;
  gap: 8px;
}
.photos :is(.copy, .filters, .bulk, .crumb, footer, .notice) {
  flex-wrap: wrap;
}
button {
  font-size: inherit;
  color: inherit;
}
.photos button:not(.shot, .icon):enabled:hover,
summary:hover {
  color: var(--accent-foreground);
}
.photos svg {
  width: 17px;
  height: 17px;
  flex: none;
}
.summary {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 17px;
  padding: 17px 0;
  box-shadow: var(--elevation);
}
.summary > div,
.photos .summary > button:not(.icon) {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 3px 10px;
  align-items: center;
  padding: 0 clamp(10px, 2.4cqi, 26px);
  text-align: left;
}
.summary > * + * {
  border-left: 1px solid var(--border);
}
.summary svg {
  grid-row: 1/3;
  width: 35px;
  height: 35px;
  background: var(--accent);
  color: var(--accent-foreground);
  border-radius: 11px;
  padding: 8px;
}
.summary > :nth-child(2) svg {
  background: var(--warning-soft);
  color: var(--warning);
}
.summary > :nth-child(3) svg {
  background: var(--success-soft);
  color: var(--success);
}
.summary > :nth-child(4) svg {
  background: var(--queue-soft);
  color: var(--queue-ink);
}
.summary strong {
  font-size: 23px;
  line-height: 1.1;
}
.summary small,
.summary span,
.copy span,
.filters span,
.hint,
.crumb span,
.strip span,
header span,
.placeholder span {
  font-size: 13px;
  color: var(--muted-foreground);
}
.summary button[aria-pressed="true"] span {
  color: var(--accent-foreground);
  font-weight: 600;
}
.health {
  margin-top: 14px;
}
details {
  border: 1px solid var(--border);
  border-radius: 13px;
  background: var(--card);
  padding: 0 16px;
  font-size: 13px;
}
details summary {
  list-style: none;
  cursor: pointer;
  min-height: 45px;
  color: var(--muted-foreground);
}
summary::-webkit-details-marker {
  display: none;
}
details[open] summary > svg:last-child {
  transform: rotate(180deg);
}
summary :is(strong, svg:first-child) {
  color: var(--foreground);
  flex: none;
}
details p,
.hint {
  color: var(--muted-foreground);
  font-size: 13px;
  line-height: 1.65;
}
.photos .copy {
  border-top: 1px solid var(--hairline);
  gap: 7px 16px;
  padding: 9px 0;
  overflow-wrap: anywhere;
}
.copy span:last-child {
  margin-left: auto;
}
.safe,
.copy span.safe,
.success {
  color: var(--success);
}
.crumb,
.filters,
.bulk,
.pages,
.choices {
  margin-block: 15px;
}
.crumb button {
  color: var(--accent-foreground);
  font-weight: 600;
  padding: 4px 0;
}
.crumb b {
  overflow-wrap: anywhere;
}
.bulk label {
  color: var(--muted-foreground);
  cursor: pointer;
}
.photos input[type="checkbox"] {
  accent-color: var(--accent-foreground);
  width: 16px;
  height: 16px;
  cursor: pointer;
  margin: 0;
}
.photos :is(.filters, .choices, .bulk, footer, .pages) button,
select {
  border-radius: 10px;
  border: 1px solid var(--input);
  background: var(--card);
  padding: 9px 12px;
  color: var(--foreground);
  min-width: 0;
  max-width: 100%;
  font-size: 13px;
  font-weight: 550;
}
select {
  max-width: min(210px, 32%);
  font-weight: 400;
}
.filters button,
.photos .choices button[aria-pressed="true"],
.photos footer .accent {
  color: var(--accent-foreground);
  border-color: var(--accent-foreground);
  background: var(--accent);
  opacity: 1;
}
.photos .remove,
.photos button.remove:enabled:hover {
  color: var(--destructive);
}
.warning,
.notice {
  color: var(--warning);
  background: var(--warning-soft);
  border-radius: 10px;
  padding: 11px 14px;
  margin: 12px 0;
  font-size: 13px;
  overflow-wrap: anywhere;
}
.notice.success {
  color: var(--success);
  background: var(--success-soft);
}
.gallery,
.dirs {
  grid-template-columns: repeat(auto-fill, minmax(min(222px, 100%), 1fr));
}
.dirs button,
article {
  min-width: 0;
  overflow: hidden;
  text-align: left;
  background: var(--card);
  border-radius: 16px;
  border: 1px solid var(--border);
  box-shadow: var(--elevation);
  position: relative;
}
.dirs button {
  padding: 16px;
}
.dirs button > svg:first-child {
  width: 32px;
  height: 32px;
  color: var(--accent-foreground);
  fill: var(--accent);
}
.dirs div {
  display: grid;
  min-width: 0;
  gap: 5px;
}
.dirs div span,
.body span {
  font-size: 12px;
  color: var(--muted-foreground);
}
.photos .shot:not(.icon) {
  display: block;
  text-align: left;
  width: 100%;
  padding: 0;
}
article:hover,
.dirs button:hover,
article.selected {
  border-color: var(--accent-foreground);
}
article.selected {
  box-shadow: 0 0 0 2px var(--accent);
}
article:focus-within {
  outline: 2px solid var(--accent-foreground);
}
.pick {
  position: absolute;
  left: 10px;
  top: 10px;
  z-index: 1;
  box-shadow: 0 1px 4px #08133030;
  border-radius: 4px;
}
.screen {
  aspect-ratio: 16/10;
}
.screen .tag {
  position: absolute;
  right: 9px;
  top: 9px;
}
.tag.pending {
  background: var(--warning-soft);
  color: var(--warning);
}
.tag.clear {
  background: var(--success-soft);
  color: var(--success);
}
.tag.occupied {
  background: var(--destructive-soft);
  color: var(--destructive);
}
.body > *,
.dirs div > * {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.body .remove {
  color: var(--destructive);
}
.placeholder {
  display: grid;
  justify-items: center;
  gap: 10px;
  text-align: center;
  color: var(--muted-foreground);
  padding: 42px 12px;
}
.photos.trash {
  margin-top: 16px;
}
.photos.trash .crumb {
  margin-block: 0 6px;
}
.photos.trash .hint {
  margin: 0;
}
.photos.trash .placeholder {
  padding-block: 24px 12px;
}
.photos.trash .placeholder svg {
  color: var(--accent-foreground);
  width: 30px;
  height: 30px;
}
.placeholder svg {
  width: 32px;
  height: 32px;
}
dialog {
  max-width: none;
  padding: 0;
  width: min(690px, calc(100vw - 24px));
  max-height: 94dvh;
  background: var(--card);
  color: var(--foreground);
  border: 1px solid var(--border);
  border-radius: 20px;
  box-shadow: 0 16px 60px #0813323a;
}
dialog::backdrop {
  background: #0d1e3a60;
  backdrop-filter: blur(4px);
}
header,
footer,
.viewer {
  padding: 16px 20px;
}
header {
  border-bottom: 1px solid var(--border);
}
header div {
  min-width: 0;
}
h2 {
  font-size: 18px;
  margin: 0 0 5px;
  overflow-wrap: anywhere;
}
.strip button {
  padding: 7px;
  border-radius: 9px;
  background: var(--muted);
}
.choices button {
  flex: 1;
  justify-content: center;
}
kbd {
  font: inherit;
  color: var(--muted-foreground);
  font-size: 11px;
  padding: 2px 5px;
  border-radius: 5px;
  background: var(--muted);
}
footer {
  border-top: 1px solid var(--border);
  justify-content: flex-end;
}
@container photos (max-width:655px) {
  .photos .summary > * svg {
    display: none;
  }
  .summary > div,
  .photos .summary > button:not(.icon) {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 6px;
    padding-inline: 10px;
  }
  .summary strong {
    font-size: 20px;
  }
  .summary span {
    font-size: 12px;
  }
  .summary small {
    font-size: 11px;
  }
  .photos .filters {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 8px;
  }
  select {
    max-width: 100%;
    padding-inline: 5px;
  }
  .filters span {
    grid-column: span 2;
    margin-left: 0;
  }
  .filters button {
    justify-content: center;
  }
  .gallery {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
  }
  .body {
    padding: 10px;
  }
  .body span {
    font-size: 11px;
  }
  .tag {
    font-size: 11px;
  }
  .dirs {
    grid-template-columns: 1fr;
  }
  .photos .choices button {
    padding: 10px 4px;
    gap: 4px;
  }
  .choices kbd {
    display: none;
  }
  header,
  footer,
  .viewer {
    padding: 13px;
  }
  .strip span,
  .strip .tag {
    font-size: 11px;
  }
  .strip svg {
    width: 15px;
    height: 15px;
  }
  .copy span:last-child {
    margin-left: 0;
  }
}
</style>
