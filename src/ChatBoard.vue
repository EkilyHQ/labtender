<script setup lang="ts">
import ChatSpool from "./ChatSpool.vue";
import { computed, ref, onMounted, onUnmounted, watch, nextTick } from "vue";
import {
  MessageCircle,
  Activity,
  Megaphone,
  ImagePlus,
  FolderOpen,
  Camera,
  Printer,
  Layers,
  Send,
  X,
  Bold,
  Italic,
  Code,
  LoaderCircle,
} from "@lucide/vue";
import { Button } from "@/components/ui/button";
import { Spool } from "@lucide/vue";
import ChatReference from "./ChatReference.vue";
import ChatLightbox from "./ChatLightbox.vue";
import NetworkIcon from "./NetworkIcon.vue";
import { address, scopedId, route } from "./mesh";
import { post } from "./dataset";
import Files from "./Files.vue";
import Materials from "./Materials.vue";
import DeviceCard from "./DeviceCard.vue";
import PrintHistory from "./PrintHistory.vue";
import StudioPhotos from "./StudioPhotos.vue";
import type { SharedNode } from "./mesh";
import type { TaskTarget, Entry } from "./taskDetails";
import type { Device } from "./devices";
import {
  channels,
  type Channel,
  type Message,
  type LinkCard,
  type useChat,
} from "./chat";
const props = defineProps<{
  link?: string;
  chat: ReturnType<typeof useChat>;
  devices: Device[];
  nodes: SharedNode[];
  connections: string;
  offline: boolean;
  catalogDevices: Device[];
  eta: (d: Device) => string;
}>();
const emit = defineEmits<{
  show: [id: string];
  file: [sha: string];
  task: [value: TaskTarget];
}>();
const { info, failed, events, mark, count, refresh } = props.chat;
const names = { studio: "工作室", events: "设备动态", board: "公告板" };
const icons = { studio: MessageCircle, events: Activity, board: Megaphone };
const cards = {
  file: FolderOpen,
  device: Printer,
  task: Layers,
  material: Spool,
};
const labels = {
  file: "工作室文件",
  device: "设备",
  task: "打印任务",
  material: "耗材",
};
const channel = ref<Channel>("studio"),
  rows = ref<Message[]>([]),
  feed = ref<HTMLElement>(),
  more = ref(false),
  error = ref(""),
  readError = ref<"older" | "latest">(),
  loading = ref(false),
  sending = ref(false),
  draft = ref(""),
  image = ref(""),
  attach = ref<LinkCard>(),
  input = ref<HTMLInputElement>(),
  platform = ref<Record<string, string>>({});
const supply = ref<LinkCard>();
const target = ref<LinkCard>(),
  photo = ref(""),
  picker = ref(""),
  working = ref(false);
const modal = ref<HTMLDialogElement>();
watch(
  () => !!(picker.value || target.value),
  (open) => {
    if (open) modal.value?.showModal();
    else modal.value?.close();
  },
  { flush: "post" },
);
const controller = new AbortController();
const signal = controller.signal;
const drafts = new Map<
  Channel,
  { text: string; image: string; card?: LinkCard; retry: string; nonce: string }
>();
watch(channel, (next, prior) => {
  drafts.set(prior, {
    text: draft.value,
    image: image.value,
    card: attach.value,
    retry,
    nonce,
  });
  const entry = drafts.get(next);
  draft.value = entry?.text || "";
  image.value = entry?.image || "";
  attach.value = entry?.card;
  retry = entry?.retry || "";
  nonce = entry?.nonce || "";
});
watch(
  () => info.value?.epoch,
  () => {
    drafts.clear();
    draft.value = "";
    image.value = "";
    attach.value = undefined;
    retry = "";
    nonce = "";
  },
);
const muted = computed(() => channel.value === "events" && !events.value);
const newest = computed(() => rows.value.at(-1)?.seq || 0);
function acknowledge() {
  const el = feed.value;
  if (
    info.value?.enabled &&
    !document.hidden &&
    el &&
    el.scrollHeight - el.scrollTop - el.clientHeight < 32
  )
    mark(channel.value, newest.value, info.value.epoch);
}
let cycle = 0;
async function load(older = false) {
  const epoch = info.value?.epoch,
    c = channel.value;
  if (!epoch || muted.value || loading.value) return;
  const generation = ++cycle;
  loading.value = true;
  try {
    const before = older ? rows.value[0]?.seq : 0;
    const res = await fetch("/manage/chat?channel=" + c + "&before=" + before, {
      cache: "no-store",
      signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
    });
    if (generation !== cycle) return;
    if (res.status === 401 || res.status === 403) {
      info.value = undefined;
      return;
    }
    if (!res.ok) throw Error();
    const data = await res.json();
    if (generation !== cycle || data.epoch !== epoch) return;
    const el = feed.value,
      h = el?.scrollHeight || 0;
    const follow =
      !older &&
      (!rows.value.length || !el || h - el.scrollTop - el.clientHeight < 60);
    const list: Message[] = data.items.reverse();
    if (older || readError.value === "latest") readError.value = undefined;
    if (!older && data.more && list[0]?.seq > newest.value) rows.value = [];
    if (older || !rows.value.length) more.value = !!data.more;
    if (older) rows.value = [...list, ...rows.value];
    else rows.value.push(...list.filter((m) => m.seq > newest.value));
    await nextTick();
    if (el) {
      if (older) el.scrollTop += el.scrollHeight - h;
      else if (follow) el.scrollTop = el.scrollHeight;
    }
    acknowledge();
  } catch {
    if (generation === cycle) readError.value = older ? "older" : "latest";
  } finally {
    if (generation === cycle) loading.value = false;
  }
}
function reset() {
  supply.value = undefined;
  cycle++;
  loading.value = false;
  rows.value = [];
  more.value = false;
  readError.value = undefined;
  error.value = "";
  picker.value = "";
  target.value = undefined;
  photo.value = "";
  load();
}
watch([channel, () => info.value?.epoch, muted], reset, { immediate: true });
// A status poll can report the same high-water mark after a lost history
// response. Recover on the next successful poll without resending any draft.
watch(info, (status) => {
  if (
    status?.enabled &&
    (readError.value === "latest" ||
      status.channels[channel.value] > newest.value)
  )
    void load();
});
async function hardware() {
  try {
    const nodes = await (await fetch("/manage/nodes", { signal })).json();
    const here = nodes[0];
    for (const node of [
      here,
      ...(here.sharing?.peers || []).map((p: any) => p.detail || p.lastHost),
    ]) {
      if (!node) continue;
      const { model = "", os = "" } = node.hardware || {};
      const pi = /raspberry pi/i.test(model);
      platform.value[node.nodeId] =
        (pi
          ? "pi"
          : /book|thinkpad|notebook|laptop/i.test(model)
            ? "laptop"
            : "desktop") +
        ":" +
        (pi || /linux|debian|ubuntu/i.test(os)
          ? "linux"
          : /windows/i.test(os)
            ? "win"
            : /macos/i.test(os)
              ? "mac"
              : "unknown");
    }
  } catch {}
}
onMounted(() => {
  hardware();
  document.addEventListener("visibilitychange", acknowledge);
});
onUnmounted(() => {
  controller.abort();
  document.removeEventListener("visibilitychange", acknowledge);
});
let retry = "",
  nonce = "";
async function send() {
  const c = channel.value,
    epoch = info.value?.epoch;
  if (
    working.value ||
    sending.value ||
    !epoch ||
    c === "events" ||
    (!draft.value.trim() && !image.value && !attach.value)
  )
    return;
  const body = {
    channel: c,
    text: draft.value.trim(),
    image: image.value,
    card: attach.value,
    epoch,
  };
  if (JSON.stringify(body) !== retry) {
    retry = JSON.stringify(body);
    nonce = Array.from(crypto.getRandomValues(new Uint8Array(16)), (v) =>
      v.toString(16).padStart(2, "0"),
    ).join("");
  }
  sending.value = true;
  error.value = "";
  try {
    const res = await fetch("/manage/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify({ ...body, nonce }),
      signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
    });
    if (!res.ok) throw Error();
    retry = "";
    draft.value = "";
    image.value = "";
    attach.value = undefined;
    await refresh();
    await load();
    await nextTick();
    if (feed.value) feed.value.scrollTop = feed.value.scrollHeight;
    acknowledge();
  } catch {
    error.value = "发送未确认，保留了内容，可重试";
  } finally {
    sending.value = false;
  }
}
async function convert(file: Blob, active: AbortSignal = signal) {
  if (
    file.size > 20 * 1024 * 1024 ||
    !/^image\/(jpeg|png|webp)$/.test(file.type)
  )
    throw Error();
  const bmp = await createImageBitmap(file);
  try {
    const canvas = document.createElement("canvas");
    for (const width of [1440, 960, 640, 400]) {
      const k = Math.min(1, width / Math.max(bmp.width, bmp.height));
      canvas.width = Math.max(1, Math.round(bmp.width * k));
      canvas.height = Math.max(1, Math.round(bmp.height * k));
      canvas
        .getContext("2d")!
        .drawImage(bmp, 0, 0, canvas.width, canvas.height);
      const jpeg = canvas.toDataURL("image/jpeg", 0.78).split(",")[1];
      if (jpeg && jpeg.length <= 380000) {
        active.throwIfAborted();
        image.value = jpeg;
        return;
      }
    }
    throw Error();
  } finally {
    bmp.close();
  }
}
async function picture(f?: File) {
  if (!f) return;
  working.value = true;
  error.value = "";
  try {
    await convert(f);
  } catch {
    error.value = "请选择 20 MB 以内的 JPEG、PNG 或 WebP 图片";
  } finally {
    working.value = false;
    if (input.value) input.value.value = "";
  }
}
function deviceCard(d: Device): LinkCard {
  const a = address(d.id);
  return {
    node: a.node || info.value!.node,
    device: a.id,
    type: "device",
    label: d.name,
    key: "",
  };
}
const query = ref(""),
  problem = ref(""),
  printer = ref(""),
  since = ref(0);
const now = ref(Date.now() / 1000);
const printers = computed(() =>
  props.catalogDevices.filter((d) => d.kind === "3d" || d.kind === "photo"),
);
const chosenPrinter = computed(
  () => printers.value.find((d) => d.id === printer.value) ?? printers.value[0],
);
const deviceResults = computed(() =>
  props.catalogDevices.filter((d) =>
    d.name.toLowerCase().includes(query.value.trim().toLowerCase()),
  ),
);
function pick(kind: string) {
  picker.value = kind;
}
let selection: AbortSignal = signal;
watch(
  picker,
  (_, prev, invalidate) => {
    query.value = problem.value = "";
    printer.value = printers.value[0]?.id || "";
    since.value = 0;
    now.value = Date.now() / 1000;
    const job = new AbortController();
    selection = job.signal;
    invalidate(() => job.abort());
  },
  { flush: "sync" },
);
function choose(c: LinkCard) {
  attach.value = { ...c, label: c.label.slice(0, 250) };
  picker.value = "";
}
function pickTask(r: Entry) {
  const d = chosenPrinter.value;
  if (d && Number.isSafeInteger(r.id) && r.id > 0)
    choose({
      ...deviceCard(d),
      type: "task",
      key: String(r.id),
      label: (r.task || "未命名任务") + " · " + d.name,
    });
}
async function sharePhoto(p: { node: string; id: string }) {
  const active = selection;
  working.value = true;
  try {
    await convert(
      await (await post("image", { node: p.node, id: p.id }, active)).blob(),
      active,
    );
    picker.value = "";
  } catch {
    if (!active.aborted) problem.value = "照片暂时不可用";
  } finally {
    working.value = false;
  }
}
function resolveDevice(c?: LinkCard) {
  if (!c || c.type === "file") return;
  const id =
    c.node === info.value?.node ? c.device : scopedId(c.node, c.device);
  const match = props.devices.find((d) => d.id === id);
  if (match?.alternateOf && match.entityId && c.type === "device")
    return props.catalogDevices.find((d) => d.entityId === match.entityId) ?? match;
  return match;
}
const current = computed(() => resolveDevice(target.value));
const editor = ref<HTMLTextAreaElement>();
const marks = [
  { icon: Bold, mark: "**", label: "加粗" },
  { icon: Italic, mark: "*", label: "斜体" },
  { icon: Code, mark: "`", label: "行内代码" },
];
function format(mark: string) {
  const el = editor.value;
  if (!el || sending.value || draft.value.length + 2 * mark.length > 3000)
    return;
  const a = el.selectionStart,
    b = el.selectionEnd;
  el.setRangeText(mark + el.value.slice(a, b) + mark, a, b);
  draft.value = el.value;
  el.focus();
  el.setSelectionRange(a + mark.length, b + mark.length);
}
// Render only these inline marks. All message content remains Vue text.
function inline(text: string) {
  return text
    .split(/(\*\*[^*\n]+\*\*|\*[^*\n]+\*|`[^`\n]+`)/g)
    .map((part, i) => {
      if (i % 2 === 0) return { tag: "span", text: part };
      const tag = part.startsWith("**")
        ? "strong"
        : part.startsWith("*")
          ? "em"
          : "code";
      const n = tag === "strong" ? 2 : 1;
      return { tag, text: part.slice(n, -n) };
    });
}

// Cards are references, never permissions. Translate the old installation's
// record only when a single verified mapping exists.
let opening: AbortController | undefined;
onUnmounted(() => opening?.abort());
async function openStudio(
  type: "task" | "device", node: string, device: string, key: string,
  label: string, signal: AbortSignal,
) {
  if (!props.devices.some((d) => d.studioPhysical)) return false;
  const params = new URLSearchParams({ node, device });
  if (type === "task") {
    if (!/^[1-9]\d{0,15}$/.test(key) || !Number.isSafeInteger(Number(key))) return false;
    params.set("record", key);
  }
  try {
    const response = await fetch("/manage/studio/resolve?" + params, { cache: "no-store", signal });
    if (!response.ok) return false;
    const result = await response.json();
    if (signal.aborted || !result?.physical) return false;
    const row = props.catalogDevices.find((d) => d.studioPhysical === result.physical);
    if (!row) return false;
    if (type === "device") emit("show", row.id);
    else if (Number.isSafeInteger(result.id) && result.id >= 2 ** 48)
      emit("task", { kind: "record", device: row.id, record: result.id, task: result.task || label });
    else return false;
    target.value = undefined;
    return true;
  } catch {
    return false;
  }
}

async function open(c: LinkCard) {
  opening?.abort();
  const request = opening = new AbortController();
  if (c.type === "task" || c.type === "device") {
    const found = await openStudio(c.type, c.node, c.device, c.key, c.label, request.signal);
    if (request.signal.aborted || found) return;
    if (resolveDevice(c)?.studioPhysical || (c.type === "task" && Number(c.key) >= 2 ** 48)) {
      target.value = c;
      return;
    }
  }
  supply.value = undefined;
  if (c.type === "material" && /^(roll|source|ribbon):/.test(c.key)) {
    supply.value = c;
    return;
  }
  if (c.type === "file") {
    emit("file", c.key);
    return;
  }
  target.value = c;
  if (!current.value) return;
  if (c.type === "device") {
    emit("show", current.value.id);
    target.value = undefined;
  }
  if (c.type === "task") {
    emit("task", {
      kind: "record",
      record: Number(c.key),
      device: current.value.id,
      task: c.label,
    });
    target.value = undefined;
  }
}
const tray = computed(() =>
  current.value?.materials?.find((t) => t.label === target.value?.key),
);
const time = (at: number) =>
  new Date(at).toLocaleString("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
const src = (seq: number) =>
  "/manage/chat/image/" + seq + "?epoch=" + info.value?.epoch;
const gallery = ref<{ src: string; caption: string }[]>([]);
function view(seq: number) {
  gallery.value = rows.value
    .filter((m) => m.image)
    .map((m) => ({ src: src(m.seq), caption: m.name + " · " + time(m.at) }));
  photo.value = src(seq);
}

const linkNotice = ref("");
const linkReady = ref(false);
onMounted(() => {
  linkReady.value = true;
});
let consumed = "";
watch(
  [
    () => (linkReady.value ? props.link : undefined),
    () => info.value?.node,
    () => info.value?.enabled,
    () => props.devices.map((d) => d.id).join(","),
  ],
  async ([path, local, enabled], _, invalidate) => {
    if (!path || path === "chat") {
      consumed = "";
      supply.value = undefined;
      target.value = undefined;
      return;
    }
    if (consumed === path) return;
    consumed = "";
    if (!local || !enabled) {
      linkNotice.value = "等待工作室身份验证";
      return;
    }
    const cancel = new AbortController();
    invalidate(() => cancel.abort());
    target.value = undefined;
    linkNotice.value = "链接无效或目标暂不可用";
    try {
      if (/^file\/[0-9a-f]{64}$/.test(path)) {
        emit("file", path.slice(5));
        return;
      }
      let [type, node, device, extra] = path.split("/");
      if (extra !== undefined) return;
      let key = "";
      if (type === "material") {
        if (
          device !== undefined ||
          !node ||
          !/^[a-zA-Z0-9_-]{1,1600}$/.test(node)
        )
          return;
        const bytes = Uint8Array.from(
          atob(node.replace(/-/g, "+").replace(/_/g, "/")),
          (c) => c.charCodeAt(0),
        );
        const parts = JSON.parse(
          new TextDecoder("utf-8", { fatal: true }).decode(bytes),
        );
        if (
          !Array.isArray(parts) ||
          parts.length !== 3 ||
          !parts.every((v) => typeof v === "string" && v.length <= 250)
        )
          return;
        [node, device, key] = parts;
      }
      if (
        !node ||
        !/^[a-f0-9]{32}$/.test(node) ||
        !device ||
        !/^[\w-]{1,96}$/.test(device)
      )
        return;
      const id = (d: string) => (node === local ? d : scopedId(node!, d));
      if (type === "task" || type === "device") {
        const mapped = await openStudio(type, node, type === "device" ? device : "",
          type === "task" ? device : "", "", cancel.signal);
        if (cancel.signal.aborted) return;
        if (mapped) {
          consumed = path;
          linkNotice.value = "";
          return;
        }
      }
      if (type === "task") {
        if (!/^[1-9]\d{0,13}$/.test(device)) return;
        const source = props.devices.find(
          (d) => address(d.id).node === (node === local ? "" : node),
        );
        if (!source || source.studioPhysical) return;
        linkNotice.value = "正在读取任务详情…";
        const reply = await fetch(
          route(source.id, "/api/v1/print-history/" + device),
          { signal: cancel.signal, cache: "no-store" },
        );
        if (!reply.ok) throw Error();
        const entry: Entry = await reply.json();
        if (cancel.signal.aborted) return;
        if (
          entry.id !== Number(device) ||
          !/^[\w-]{1,96}$/.test(entry.device) ||
          !props.devices.some((d) => d.id === id(entry.device))
        )
          throw Error();
        linkNotice.value = "";
        consumed = path;
        open({
          type,
          node,
          device: entry.device,
          key: device,
          label: entry.task,
        });
      } else if (type === "device" || type === "material") {
        const d = props.devices.find((d) => d.id === id(device!));
        if (!d && type !== "material") return;
        linkNotice.value = "";
        consumed = path;
        open({
          type,
          node,
          device,
          key,
          label: (d?.name || "耗材") + (key ? " · " + key : ""),
        });
      }
    } catch {
      if (!cancel.signal.aborted) linkNotice.value = "链接无效或目标暂不可用";
    }
  },
  { immediate: true, flush: "post" },
);
</script>
<template>
  <div class="chat-board">
    <p role="status" v-if="linkNotice && link !== 'chat'">{{ linkNotice }}</p>
    <div class="flex items-center justify-between gap-3">
      <h1>聊天</h1>
      <span v-if="info?.enabled" class="text-xs text-muted-foreground"
        >工作室成员可见</span
      >
    </div>
    <div
      v-if="!info?.enabled"
      class="bg-card rounded-2xl p-8 text-center border"
    >
      {{
        failed
          ? "聊天暂不可用"
          : info
            ? "加入工作室后即可聊天"
            : "正在读取工作室…"
      }}
      <Button
        variant="soft"
        @click="failed ? refresh() : emit('show', 'settings')"
        >{{ failed ? "重试" : "工作室设置" }}</Button
      >
    </div>
    <section
      v-else
      class="chat-shell bg-card border rounded-2xl overflow-hidden"
    >
      <div class="flex items-center gap-1 border-b p-3">
        <Button
          v-for="c in channels"
          :key="c"
          :disabled="sending || working"
          :variant="channel === c ? 'soft' : 'ghost'"
          size="sm"
          @click="channel = c"
          ><component :is="icons[c]" />{{ names[c]
          }}<b v-if="count(c)">{{ count(c) }}</b></Button
        >
      </div>
      <div ref="feed" class="feed" @scroll="acknowledge">
        <div
          v-if="channel === 'events'"
          class="flex justify-between text-xs text-muted-foreground mb-4"
        >
          打印完成、设备故障和低余量提醒<label
            ><input type="checkbox" v-model="events" /> 显示动态</label
          >
        </div>
        <div
          v-if="channel === 'board'"
          class="text-muted-foreground text-xs mb-4"
        >
          公告长期保留，所有成员都可发布。
        </div>
        <Button
          v-if="more"
          variant="ghost"
          @click="load(true)"
          :disabled="loading"
          >更早的消息</Button
        >
        <div class="empty-chat" v-if="!rows.length">
          <component :is="icons[channel]" class="size-9" />{{
            muted
              ? "已隐藏设备动态"
              : loading
                ? "正在加载…"
                : channel === "events"
                  ? "暂无设备动态"
                  : channel === "board"
                    ? "暂无公告"
                    : "还没有消息，打个招呼吧"
          }}
        </div>
        <article v-for="m in rows" :key="m.seq" :class="{ mine: m.mine }">
          <NetworkIcon
            class="avatar"
            :platform="platform[m.node] || 'unknown:unknown'"
          />
          <div class="bubble">
            <div class="author">
              {{ m.name }} <time>{{ time(m.at) }}</time>
            </div>
            <div class="message" v-if="m.text">
              <component
                v-for="(part, i) in inline(m.text)"
                :key="i"
                :is="part.tag"
                >{{ part.text }}</component
              >
            </div>
            <ChatReference
              v-if="m.card"
              :card="m.card"
              :device="resolveDevice(m.card)"
              :label="labels[m.card.type]"
              @click="open(m.card)"
            />
            <button v-if="m.image" class="thumb" @click="view(m.seq)">
              <img
                class="photo"
                :src="src(m.seq)"
                loading="lazy"
                alt="查看分享图片"
              />
            </button>
          </div>
        </article>
      </div>
      <div
        v-if="error || readError === 'older' || (readError && !rows.length)"
        role="alert"
        class="px-4 py-2 text-sm text-destructive"
      >
        {{ error || "聊天记录读取失败，请重试" }}
        <Button
          v-if="readError"
          variant="ghost"
          @click="load(readError === 'older')"
          >重试读取</Button
        >
      </div>
      <div v-if="channel !== 'events'" class="composer border-t p-3">
        <div class="flex flex-wrap gap-1">
          <Button
            v-for="m in marks"
            :key="m.label"
            variant="ghost"
            size="sm"
            :aria-label="m.label"
            :title="m.label"
            :disabled="sending"
            @mousedown.prevent
            @click="format(m.mark)"
            ><component :is="m.icon"
          /></Button>

          <Button
            variant="ghost"
            size="sm"
            :disabled="sending || working"
            @click="input?.click()"
            ><ImagePlus />图片</Button
          >
          <input
            ref="input"
            hidden
            type="file"
            accept="image/jpeg,image/png,image/webp"
            @change="picture(($event.target as HTMLInputElement).files?.[0])"
          />
          <Button
            variant="ghost"
            size="sm"
            :disabled="sending || working"
            @click="pick('photos')"
            ><Camera />打印照片</Button
          >
          <Button
            v-for="(icon, k) in cards"
            :key="k"
            variant="ghost"
            size="sm"
            :disabled="sending || working"
            @click="pick(k)"
            ><component :is="icon" />{{ labels[k] }}</Button
          >
        </div>
        <div class="flex items-center gap-2 text-xs" v-if="image || attach">
          <img
            v-if="image"
            class="size-12 object-cover rounded"
            :src="'data:image/jpeg;base64,' + image"
          /><ChatSpool
            v-if="attach?.type === 'material'"
            :label="attach.label"
            class="size-9 shrink-0"
          /><span>{{ attach?.label }}</span
          ><Button
            variant="ghost"
            :disabled="sending"
            aria-label="移除附件"
            @click="
              image = '';
              attach = undefined;
            "
            ><X
          /></Button>
        </div>
        <div class="flex items-end gap-2 mt-2">
          <textarea
            ref="editor"
            v-model="draft"
            :disabled="sending"
            maxlength="3000"
            rows="2"
            class="flex-1 min-w-0 p-3 bg-muted rounded-xl resize-none text-sm"
            :placeholder="
              channel === 'board' ? '发布工作室公告' : '发消息给工作室…'
            "
            @keydown.enter.exact="
              (e) => {
                if (!e.isComposing) {
                  e.preventDefault();
                  send();
                }
              }
            "
          ></textarea>
          <Button
            :disabled="
              sending || working || (!draft.trim() && !image && !attach)
            "
            @click="send"
            ><Send />{{ channel === "board" ? "发布" : "发送" }}</Button
          >
        </div>
      </div>
    </section>
    <ChatLightbox
      v-if="photo"
      :images="gallery"
      :start="photo"
      @close="photo = ''"
    />
    <Materials
      v-if="supply"
      :key="supply.node + supply.key"
      :reference="supply"
      :local-node="info?.node"
      :nodes="nodes"
      :connections="connections"
      :offline="offline"
      @dismiss="supply = undefined"
    />
    <dialog
      ref="modal"
      :class="{ picking: picker }"
      @cancel="
        picker = '';
        target = undefined;
      "
    >
      <div class="flex items-center justify-between">
        <strong>{{
          target
            ? "连接详情"
            : picker === "photos"
              ? "分享打印照片"
              : labels[picker as keyof typeof labels]
        }}</strong><Button
          variant="ghost"
          aria-label="关闭"
          @click="
            picker = '';
            target = undefined;
          "
          ><X
        /></Button>
      </div>
      <div v-if="target" class="grid gap-3 py-4">
        <p v-if="target.type === 'material'">
          旧分享只记录了槽位，无法确认原耗材。
        </p>
        <strong>{{ target.label }}</strong>
        <p>
          {{
            !current
              ? "设备暂不可用"
              : tray
                ? "当前槽位 · " +
                  (tray.materialName || tray.type) +
                  " · " +
                  (tray.remaining ?? "未知") +
                  "%"
                : "槽位暂无读数"
          }}
        </p>
        <Button v-if="current" @click="emit('show', current.id)"
          >查看设备</Button
        >
      </div>
      <div v-else-if="picker && info" class="picker-body">
        <Files
          v-if="picker === 'file'"
          picking
          manage
          :offline="offline"
          :devices="devices"
          :connections="connections"
          @pick="
            (key, label) =>
              choose({ type: 'file', node: '', device: '', key, label })
          "
        />
        <Materials
          v-else-if="picker === 'material'"
          picking
          :nodes="nodes"
          :local-node="info.node"
          :connections="connections"
          :offline="offline"
          @pick="choose"
        />
        <template v-else-if="picker === 'photos'">
          <p>发送压缩副本，原照片删除后聊天副本仍保留。</p>
          <p role="status">{{ working ? "正在读取照片…" : problem }}</p>
          <StudioPhotos
            mode="studio"
            picking
            :offline="offline"
            :inert="working"
            :connections="connections"
            @pick="sharePhoto"
          />
        </template>
        <template v-else>
          <div class="flex flex-wrap gap-2 mb-4">
            <input
              class="min-w-0 flex-1 border rounded-lg p-2"
              v-model="query"
              :placeholder="picker === 'task' ? '搜索打印任务' : '搜索设备'"
            />
            <template v-if="picker === 'task'">
              <select
                class="max-w-full border rounded-lg p-2"
                aria-label="打印机"
                v-model="printer"
              >
                <option v-for="d in printers" :key="d.id" :value="d.id">
                  {{ d.name }}
                </option>
              </select>
              <select
                class="border rounded-lg p-2"
                aria-label="时间"
                v-model="since"
              >
                <option :value="0">全部时间</option>
                <option
                  v-for="n in [1, 7, 30, 90]"
                  :key="n"
                  :value="now - n * 86400"
                >
                  最近 {{ n }} 天
                </option>
              </select>
            </template>
          </div>
          <template v-if="picker === 'task'">
            <ul v-if="chosenPrinter">
              <PrintHistory
                :key="chosenPrinter.id"
                :device="chosenPrinter.id"
                :device-name="chosenPrinter.name"
                :active="false"
                :photo="chosenPrinter.kind === 'photo'"
                picking
                :query="query"
                :since="since"
                :now="now"
                @pick="pickTask"
              />
            </ul>
            <p v-else>暂无打印机</p>
          </template>
          <div v-else class="grid gap-3 md:grid-cols-2">
            <DeviceCard
              v-for="d in deviceResults"
              :key="d.id"
              class="choice"
              :device="d"
              :eta="eta(d)"
              @click="choose(deviceCard(d))"
            />
            <p v-if="!deviceResults.length">暂无匹配设备</p>
          </div>
        </template>
      </div>
    </dialog>
  </div>
</template>
<style scoped>
.chat-board {
  display: flex;
  flex-direction: column;
  gap: 18px;
  height: calc(100dvh - 64px);
  min-height: 460px;
}
.chat-shell {
  display: flex;
  flex: 1;
  min-height: 0;
  flex-direction: column;
}
.feed {
  overflow: auto;
  flex: 1;
  padding: 22px;
  overflow-anchor: none;
}
article {
  display: flex;
  gap: 12px;
  align-items: flex-start;
  margin-bottom: 20px;
}
article.mine {
  flex-direction: row-reverse;
}
.avatar {
  width: 40px;
  height: 40px;
  background: var(--muted);
  padding: 5px;
  border-radius: 50%;
  flex: none;
}
.bubble {
  max-width: min(75%, 680px);
  display: grid;
  justify-items: start;
  gap: 6px;
  min-width: 0;
}
.mine .bubble {
  justify-items: end;
}
.author {
  font-size: 13px;
  font-weight: 600;
}
.author time {
  font-weight: 400;
  color: var(--muted-foreground);
  margin-left: 6px;
  font-size: 11px;
}
.message {
  padding: 11px 15px;
  border-radius: 4px 16px 16px;
  background: var(--muted);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: 14px;
  line-height: 1.6;
}
.mine .message {
  background: var(--primary);
  color: var(--primary-foreground);
  border-radius: 16px 4px 16px 16px;
}
.message code {
  background: #8089a633;
  padding: 2px 5px;
  border-radius: 5px;
  font-size: 0.93em;
}
.mine .message code {
  background: #0002;
}
.bubble:has(.reference) {
  width: 360px;
}
.bubble {
  grid-template-columns: minmax(0, 1fr);
}
.thumb {
  cursor: zoom-in;
  max-width: 100%;
  min-width: 0;
}
.photo {
  max-height: 220px;
  max-width: min(100%, 340px);
  border-radius: 14px;
}
.empty-chat {
  display: grid;
  place-items: center;
  align-content: center;
  height: 85%;
  gap: 12px;
  color: var(--muted-foreground);
}
dialog {
  position: fixed;
  inset: 0;
  margin: auto;
  width: min(90vw, 520px);
  max-height: 75dvh;
  overflow: auto;
  border-radius: 18px;
  background: var(--card);
  color: var(--foreground);
  padding: 20px;
  z-index: 99;
  box-shadow: 0 0 0 100vmax #0b193d55;
}
dialog.picking {
  width: min(94vw, 1120px);
  max-height: 92dvh;
}
.picker-body {
  max-height: 72dvh;
  overflow: auto;
  min-width: 0;
  padding: 4px;
}
@media (max-width: 700px) {
  .chat-board {
    height: calc(100dvh - 94px);
  }
  .feed {
    padding: 12px;
  }
  .chat-shell button:not(.reference, .thumb) {
    font-size: 12px;
    padding: 7px;
    gap: 4px;
  }
  .chat-shell button svg {
    width: 14px;
  }
}
</style>
