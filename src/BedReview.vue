<script setup lang="ts">
import { Button } from "@/components/ui/button";
import { photoLabels } from "./dataset";
import { route } from "./mesh";

import { onBeforeUnmount, onMounted, ref } from "vue";
import {
  AlertCircle,
  CameraOff,
  Check,
  CircleHelp,
  Clock3,
  LoaderCircle,
  Printer,
  RefreshCw,
} from "@lucide/vue";

import BedImage from "./BedImage.vue";
import BedPrediction from "./BedPrediction.vue";
import type { Prediction } from "./bedAI";

type Inspection = {
  check: string;
  expiresIn: number;
  image?: string;
  capturedAt: number | null;
  saving: boolean;
  prediction?: Prediction;
  sampleSaved?: boolean;
  sampleWarning?: string;
};
const props = defineProps<{
  deviceId: string;
  token: string;
  guidance?: string;
  printer: string;
  filename: string;
  plate: number;
  bed: string;
  slots: string[];
}>();
const emit = defineEmits<{
  back: [];
  invalid: [message: string];
  start: [key: string];
}>();
const current = ref<Inspection>();
const checked = ref(false);
const status = ref<
  "loading" | "ready" | "occupied" | "uncertain" | "expired" | "failed"
>("loading");
const notice = ref("");
const busy = ref(false);
const showImage = ref(false);
const body = ref<HTMLElement>();
let expiry = 0;
let submitted = false;
let controller: AbortController | undefined;
const time = (stamp: number) =>
  new Date(stamp * 1000).toLocaleTimeString("zh-CN", { hour12: false });

async function request(label?: "occupied" | "uncertain") {
  if (busy.value) return;
  const check = current.value?.check;
  if (label && !check) return;
  busy.value = true;
  checked.value = false;
  notice.value = "";
  clearTimeout(expiry);
  if (!label) {
    current.value = undefined;
    status.value = "loading";
    showImage.value = false;
    if (body.value) body.value.scrollTop = 0;
  }
  const c = (controller = new AbortController());
  const timeout = window.setTimeout(() => c.abort(), 17000);
  try {
    const response = await fetch(
      route(props.deviceId, "/manage/reprint/bed" + (label ? "/label" : "")),
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Labtender": "manage",
        },
        body: JSON.stringify({
          token: props.token,
          ...(label ? { check, label } : {}),
        }),
        signal: c.signal,
      },
    );
    const data = await response.json();
    if (c.signal.aborted) return;
    if (!response.ok) {
      emit(
        "invalid",
        typeof data.detail === "string"
          ? data.detail
          : "无法核对打印板，请重新检查",
      );
      return;
    }
    if (label)
      notice.value =
        data.sampleWarning ||
        (data.sampleSaved ? "标注已保存到工作室数据集" : "未保存照片");
    if (label === "occupied") {
      current.value = undefined;
      status.value = "occupied";
      return;
    }
    if (!data.check || !(data.expiresIn > 0)) throw Error();
    current.value = data;
    status.value = label || "ready";
    expiry = window.setTimeout(() => {
      checked.value = false;
      current.value = undefined;
      status.value = "expired";
    }, data.expiresIn * 1000);
  } catch {
    status.value = "failed";
    current.value = undefined;
    if (label) notice.value = "未确认标注结果，请在「选项」中查看记录。";
  } finally {
    busy.value = false;
    clearTimeout(timeout);
  }
}

function start() {
  if (!current.value || !checked.value || busy.value || submitted) return;
  submitted = true;
  emit("start", current.value.check);
}
onMounted(() => request());
onBeforeUnmount(() => {
  controller?.abort();
  clearTimeout(expiry);
  if (submitted || !current.value) return;
  // Best-effort disposal when leaving the review. The server also expires checks.
  void fetch(route(props.deviceId, "/manage/reprint/bed/discard"), {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
    body: JSON.stringify({ token: props.token, check: current.value.check }),
    keepalive: true,
  }).catch(() => {});
});
</script>

<template>
  <div ref="body" class="body review">
    <div class="summary">
      <strong>{{ printer }} · 第 {{ plate }} 盘</strong>
      <p>{{ filename.replace(/\.gcode\.3mf$/i, "") }}</p>
      <p>{{ bed }} · {{ slots.join("、") }}</p>
    </div>
    <div
      v-if="status === 'loading'"
      class="waiting justify-center text-muted-foreground"
      role="status"
    >
      <LoaderCircle class="spin" />正在获取打印板新画面…
    </div>
    <template v-else>
      <template v-if="current?.image">
        <BedImage
          :src="current.image"
          alt="本次核对的打印板画面"
          @load="showImage = true"
          @error="showImage = false"
        />
        <div class="caption justify-between">
          <span
            ><Clock3 />{{
              current.capturedAt ? time(current.capturedAt) : ""
            }}
            拍摄</span
          >
          <Button
            variant="link"
            size="inline"
            :disabled="busy"
            @click="request()"
          >
            <RefreshCw />重新拍摄
          </Button>
        </div>
        <BedPrediction
          v-if="showImage && current.prediction"
          :prediction="current.prediction"
        />
        <div
          class="labels grid grid-cols-3 gap-2"
          role="group"
          aria-label="画面中的打印板状态"
        >
          <Button
            variant="outline"
            class="bg-muted aria-pressed:border-success aria-pressed:bg-success-soft aria-pressed:text-success"
            :aria-pressed="checked"
            :disabled="busy || !showImage"
            @click="checked = !checked"
          >
            <Check />{{ photoLabels.clear }}
          </Button>
          <Button
            variant="outline"
            class="bg-muted"
            :disabled="busy || !showImage"
            @click="request('occupied')"
          >
            <AlertCircle />{{ photoLabels.occupied }}
          </Button>
          <Button
            variant="outline"
            class="bg-muted"
            :disabled="busy"
            @click="request('uncertain')"
          >
            <CircleHelp />{{ photoLabels.uncertain }}
          </Button>
        </div>
        <p class="hint">
          {{
            current.saving
              ? "照片会加入工作室数据集。「安全」在开印确认时保存，其他标注立即保存。"
              : "画面仅供本次核对，不保存照片。"
          }}
        </p>
      </template>
      <template v-else>
        <div class="warning m-0" role="status">
          <AlertCircle v-if="status === 'occupied'" /><CameraOff v-else />
          <div>
            <strong v-if="status === 'occupied'"
              >打印板有残留，请清理后重新拍摄。</strong
            >
            <strong v-else-if="status === 'expired'"
              >核对已过期，请重新拍摄。</strong
            >
            <strong v-else-if="status === 'failed'"
              >核对失败，请检查连接后重新拍摄。</strong
            >
            <strong v-else-if="status === 'uncertain'"
              >画面看不清，请到设备旁核对或重新拍摄。</strong
            >
            <strong v-else>未取得新画面，请到设备旁核对打印板。</strong>
            <p v-if="notice">{{ notice }}</p>
            <p v-else-if="current">本次不保存照片。</p>
          </div>
        </div>
        <Button
          variant="link"
          size="inline"
          class="retry"
          :disabled="busy"
          @click="request()"
        >
          <RefreshCw />重新拍摄
        </Button>
      </template>
      <label v-if="current && !current.image" class="onsite">
        <input type="checkbox" v-model="checked" :disabled="busy" />
        我已在现场确认打印板清空并装好
      </label>
      <p v-if="current" class="confirm">
        {{
          guidance ||
          "请本人确认打印板已清空并装好，耗材和槽位正确，再开始打印。"
        }}
      </p>
    </template>
  </div>
  <footer>
    <Button
      variant="secondary"
      class="secondary"
      @click="emit('back')"
      :disabled="busy && status !== 'loading'"
    >
      上一步
    </Button>
    <Button
      class="primary"
      :disabled="busy || !current || !checked"
      @click="start"
    >
      <Printer />开始打印
    </Button>
  </footer>
</template>

<style scoped src="./jobDialog.css"></style>
<style scoped>
.summary {
  display: grid;
  gap: 3px;
  margin: 0 0 14px;
}
.review strong {
  white-space: normal;
}
.summary p,
.caption,
.hint,
.confirm {
  margin: 0;
  color: var(--muted-foreground);
  font-size: 13px;
  line-height: 1.5;
}

.caption,
.caption span,
.onsite,
.waiting {
  display: flex;
  align-items: center;
  gap: 6px;
}
.caption {
  min-height: 41px;
}
.caption button,
.retry {
  color: var(--accent-foreground);
  font-size: 13px;
  min-height: 40px;
  padding: 0 2px;
}
.caption svg,
.retry svg,
.labels svg {
  width: 16px;
  height: 16px;
}
.labels {
  margin: 3px 0 10px;
}
.labels button {
  padding-inline: 4px;
  gap: 5px;
}
.labels button:hover {
  border-color: var(--ring);
}
.hint {
  font-size: 12px;
}
.confirm {
  margin-top: 14px;
  border-top: 1px solid var(--hairline);
  padding-top: 12px;
  color: var(--foreground);
}
.waiting {
  min-height: 150px;
}
.warning strong {
  margin: 0;
  font-size: 14px;
  line-height: 1.5;
  color: inherit;
}
.warning p {
  margin: 4px 0 0;
}
.retry {
  margin: 2px 0 8px auto;
}
.onsite {
  gap: 9px;
  cursor: pointer;
  font-weight: 550;
}
.onsite input {
  flex: none;
  width: 18px;
  height: 18px;
  margin: 0;
  accent-color: var(--primary);
}
@media (max-width: 400px) {
  .labels {
    gap: 5px;
  }
  .labels button {
    font-size: 13px;
    gap: 4px;
  }
  footer {
    justify-content: space-between;
  }
}
@media (max-width: 360px) {
  .labels button svg {
    display: none;
  }
}
</style>
