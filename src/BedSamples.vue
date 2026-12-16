<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import {
  Camera,
  Check,
  ChevronLeft,
  ChevronRight,
  LoaderCircle,
  RefreshCw,
  Trash2,
  X,
} from "lucide-vue-next";

import { bedRequest } from "./bedRequest";
import BedImage from "./BedImage.vue";

const props = defineProps<{
  device: string;
  name: string;
  canCapture: boolean;
  initialId?: string;
}>();
const emit = defineEmits<{ close: [] }>();
const labels = { clear: "已清空", occupied: "有残留", uncertain: "看不清" };
const origins = {
  upload: "新建任务",
  history: "历史重打",
  queue: "队首任务",
  manual: "手动采集",
  printing: "打印中",
  ended: "结束后约 15 秒",
  after3: "结束后约 3 分钟",
  after15: "结束后约 15 分钟",
};
type Sample = {
  revision?: number;
  id: string;
  captured: number;
  label: keyof typeof labels | "pending";
  source: "mcp" | "web" | "auto";
  origin: keyof typeof origins;
  plate: number | null;
  bed: string | null;
};
const dialog = ref<HTMLDialogElement>();
const items = ref<Sample[]>([]);
const pending = computed(() =>
  items.value.filter((r) => r.label === "pending"),
);
const onlyPending = ref(!!props.initialId);
const shown = computed(() => (onlyPending.value ? pending.value : items.value));
const index = ref(0);
const current = computed(() => shown.value[index.value]);
const image = ref("");
const busy = ref(false);
const capturing = ref(false);
const limit = ref(0);
const error = ref("");
const feedback = ref("");
const controller = new AbortController();

function post(action: string, data: object = {}) {
  return bedRequest(props.device, action, data, controller.signal);
}

async function load(
  action: "list" | "photo" | "edit" | "capture",
  position = 0,
  label = "",
) {
  if (busy.value) return;
  if (
    label === "delete" &&
    !confirm(
      (current.value?.label !== "pending" ? "这张照片已有标注。" : "") +
        "移入回收站后可恢复照片和标注，30 天后永久删除，并同步清除已配对主机的副本。",
    )
  )
    return;
  busy.value = true;
  capturing.value = action === "capture";
  feedback.value = error.value = image.value = "";
  try {
    const selectedId = current.value?.id;
    if (action !== "photo") {
      const data = await post(
        action,
        label
          ? {
              id: current.value.id,
              revision: current.value.revision ?? 0,
              label,
            }
          : {},
      );
      items.value = data.items;
      limit.value = data.limit;
      if (label)
        feedback.value = label === "delete" ? "已移入回收站" : "标注已保存";
      if (action === "capture") feedback.value = "已保存";
      if (action === "list" && props.initialId && onlyPending.value) {
        position = pending.value.findIndex((r) => r.id === props.initialId);
        if (position < 0)
          throw Error("这张照片已处理或已移除，请关闭后刷新列表");
      } else if (
        action === "list" &&
        pending.value.length &&
        !onlyPending.value
      ) {
        position = items.value.findIndex((r) => r.label === "pending");
      } else if (label && label !== "delete" && !onlyPending.value) {
        position = items.value.findIndex((r) => r.id === selectedId);
      }
    }
    index.value = Math.max(0, Math.min(position, shown.value.length - 1));
    if (current.value)
      image.value = (await post("photo", { id: current.value.id })).image;
  } catch (e) {
    error.value =
      e instanceof Error && e.name === "Error"
        ? e.message
        : "无法确认标注结果，请重新加载";
  } finally {
    busy.value = false;
    capturing.value = false;
  }
}
function filter(value: boolean) {
  onlyPending.value = value;
  load("photo");
}
onMounted(() => {
  dialog.value?.showModal();
  load("list");
});
onBeforeUnmount(() => controller.abort());
</script>

<template>
  <dialog
    ref="dialog"
    aria-labelledby="bed-samples-title"
    @click.self="dialog?.close()"
    @close="emit('close')"
  >
    <div class="sheet">
      <div class="top">
        <h2 id="bed-samples-title">清床标注</h2>
        <button aria-label="关闭" @click="dialog?.close()"><X /></button>
      </div>
      <div class="body">
        <div class="controls">
          <strong>{{ name }}</strong>
          <div class="filter" v-if="items.length">
            <button
              :aria-pressed="!onlyPending"
              :disabled="busy"
              @click="filter(false)"
            >
              全部 {{ items.length }}
            </button>
            <button
              :aria-pressed="onlyPending"
              :disabled="busy"
              @click="filter(true)"
            >
              待标注 {{ pending.length }}
            </button>
          </div>
        </div>
        <div class="feedback" v-if="error" role="alert">
          {{ error
          }}<button class="secondary" @click="load('list')">
            <RefreshCw />重新加载
          </button>
        </div>
        <div v-else-if="busy" class="feedback" role="status">
          <LoaderCircle class="spin" />{{
            capturing ? "正在拍摄并加入工作室数据集…" : "正在读取本机照片…"
          }}
        </div>
        <template v-else-if="current">
          <BedImage
            :src="image"
            alt="本机保存的打印板照片"
            @error="error = '照片不可用'"
          />
          <div class="meta">
            <div>
              <b>{{
                new Date(current.captured * 1000).toLocaleString("zh-CN", {
                  hour12: false,
                })
              }}</b>
              <p>
                {{
                  current.source === "auto"
                    ? "自动采集"
                    : current.source === "mcp"
                      ? "MCP"
                      : "网页"
                }}
                · {{ origins[current.origin]
                }}<template v-if="current.plate">
                  · 第 {{ current.plate }} 盘</template
                >
              </p>
              <p v-if="current.bed">{{ current.bed }}</p>
            </div>
            <span v-if="current.label === 'pending'">待标注</span>
          </div>
          <p class="help">根据照片中的打印板状态标注。标注不会触发打印。</p>
          <div class="labels" role="group" aria-label="照片标注">
            <button
              v-for="(text, key) in labels"
              :key="key"
              :aria-pressed="current.label === key"
              @click="load('edit', index, key)"
            >
              <Check v-if="current.label === key" />{{ text }}
            </button>
          </div>
        </template>
        <div v-else class="feedback" role="status">
          <Camera />
          <strong>{{
            onlyPending ? "没有待标注的照片" : "还没有清床照片"
          }}</strong>
          <p v-if="!onlyPending">
            {{
              canCapture
                ? "可以手动拍照，也可以等待打印中或任务结束后自动采集。"
                : "开启留存并保存配置后，可在核对打印板时收集照片。只加入队列不会拍照。"
            }}
          </p>
        </div>
        <p v-if="feedback && !error" role="status" class="saved">
          {{ feedback }}
        </p>
        <p v-if="items.length && items.length >= limit" class="limit">
          已达
          {{ limit }} 张上限。请在文件回收站确认永久删除不需要的照片后继续。
        </p>
      </div>
      <footer>
        <button
          v-if="canCapture"
          title="拍照并加入工作室数据集"
          class="capture"
          @click="load('capture')"
          :disabled="busy || (limit > 0 && items.length >= limit)"
          aria-label="拍照并加入工作室数据集"
        >
          <Camera />拍照保存
        </button>
        <button
          v-if="current && !error"
          class="delete"
          aria-label="删除照片"
          :disabled="busy"
          @click="load('edit', index, 'delete')"
        >
          <Trash2 />
        </button>
        <span class="spacer"></span>
        <template v-if="current && !error">
          <button
            class="secondary"
            aria-label="上一张"
            :disabled="busy || index === 0"
            @click="load('photo', index - 1)"
          >
            <ChevronLeft />
          </button>
          <span>{{ index + 1 }} / {{ shown.length }}</span>
          <button
            class="secondary"
            aria-label="下一张"
            :disabled="busy || index + 1 >= shown.length"
            @click="load('photo', index + 1)"
          >
            <ChevronRight />
          </button>
        </template>
        <button v-else class="secondary" @click="dialog?.close()">关闭</button>
      </footer>
    </div>
  </dialog>
</template>

<style scoped src="./jobDialog.css"></style>
<style scoped>
dialog {
  width: min(620px, calc(100vw - 28px));
}
.controls,
.meta {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}
.controls strong {
  white-space: normal;
}
.controls {
  margin-bottom: 14px;
}
.filter {
  display: flex;
  gap: 3px;
  padding: 3px;
  background: var(--bg);
  border-radius: 11px;
}
.filter button {
  min-height: 30px;
  color: var(--sub);
  padding: 0 10px;
  font-size: 13px;
  border-radius: 8px;
}
.filter [aria-pressed="true"] {
  color: var(--accent);
  background: var(--card);
  box-shadow: var(--selection-shadow);
}

.meta {
  margin: 13px 0;
}
.meta p,
.help,
footer {
  color: var(--sub);
  font-size: 13px;
  line-height: 1.5;
}
.meta p {
  margin: 3px 0 0;
}
.meta span {
  background: var(--amber);
  color: var(--alert);
  padding: 4px 9px;
  font-size: 12px;
  border-radius: 9px;
}
.labels {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  margin-top: 8px;
}
.labels button {
  padding: 0 2px;
  border: 1px solid var(--line);
  background: var(--panel);
}
.labels button[aria-pressed="true"] {
  background: var(--accent-soft);
  color: var(--accent);
  border-color: var(--accent);
}
.labels svg {
  width: 16px;
}
.saved {
  margin-top: 10px;
  text-align: center;
  color: var(--positive);
  font-size: 13px;
}
.limit {
  color: var(--alert);
  font-size: 13px;
  margin-top: 14px;
}
footer button {
  padding: 0 11px;
}
footer .capture {
  color: var(--accent);
  background: var(--accent-soft);
}
footer .spacer {
  margin-right: auto;
}
footer {
  white-space: nowrap;
}
@media (max-width: 420px) {
  footer {
    gap: 6px;
  }
  footer button {
    padding: 0 9px;
  }
}
footer .delete {
  color: var(--danger);
  background: var(--danger-soft);
}
button:disabled {
  opacity: 0.45;
}
@media (max-width: 360px) {
  footer {
    gap: 5px;
  }
  footer button {
    padding-inline: 7px;
  }
  footer .capture svg {
    display: none;
  }
  .labels button {
    font-size: 13px;
    gap: 2px;
  }
  .labels svg {
    width: 13px;
  }
}
</style>
