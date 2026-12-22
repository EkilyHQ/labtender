<script setup lang="ts">
import { guardPending } from "./operationNotice";
import { Button } from "@/components/ui/button";
import { address, route } from "./mesh";

import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import {
  AlertCircle,
  CheckCircle2,
  LoaderCircle,
  Printer,
  X,
} from "@lucide/vue";
import { media, type Device } from "./devices";
import JobFile from "./JobFile.vue";
import { discard, maxFile, uploadFile } from "./jobUpload";

const props = defineProps<{ device: Device }>();
const emit = defineEmits<{ close: [] }>();
const modal = ref<HTMLDialogElement>();
const source = ref("");
const fill = ref(false);
const landscape = ref(false);
const busy = ref(false);
const sending = ref(false);
const receipt = ref<"accepted" | "uncertain">();
const error = ref("");
let submitted = false;
guardPending(() => (submitted && sending.value ? "print" : undefined));
const paper = computed(() => props.device.media);
const unavailable = computed(() => {
  const d = props.device;
  if (!d.online) return "照片打印机离线，请连接后再试";
  if (d.accepting !== true || d.errors.length || d.ribbon === 0)
    return "打印机暂不能接收照片，请检查相纸、色带和设备状态";
  if (!["na_index-4x6_4x6in", "oe_photo_3x3in"].includes(paper.value || ""))
    return "请装入 4 × 6 或 3 × 3 英寸相纸后再试";
  return "";
});
let image: ImageBitmap | undefined;
let photo: Blob | undefined;
let controller: AbortController | undefined;
let revision = 0;

function reset() {
  revision++;
  image?.close();
  image = undefined;
  photo = undefined;
  URL.revokeObjectURL(source.value);
  source.value = "";
  busy.value = false;
  fill.value = false;
  error.value = "";
}

async function choose(file: File) {
  if (sending.value) return;
  reset();
  if (
    !["image/jpeg", "image/png", "image/webp"].includes(file.type) ||
    !file.size ||
    file.size > maxFile
  ) {
    error.value = "请选择 24 MiB 以内的 JPEG、PNG 或 WebP 图片";
    return;
  }
  const id = revision;
  busy.value = true;
  try {
    const decoded = await createImageBitmap(file, {
      imageOrientation: "from-image",
    });
    if (id !== revision) {
      decoded.close();
      return;
    }
    if (decoded.width * decoded.height > 64_000_000) {
      decoded.close();
      throw Error();
    }
    image = decoded;
    await render(false);
  } catch {
    if (id === revision) {
      error.value = "无法读取图片，请换一张分辨率不超过 6400 万像素的照片";
      busy.value = false;
    }
  }
}

async function render(crop: boolean) {
  if (!image || sending.value) return;
  const id = ++revision;
  busy.value = true;
  fill.value = crop;
  error.value = "";
  photo = undefined;
  const square = paper.value === "oe_photo_3x3in";
  const w = square ? 900 : 1200,
    h = square ? 900 : 1800;
  const rotate = !square && image.width > image.height;
  const width = rotate ? h : w,
    height = rotate ? w : h;
  const scale = (crop ? Math.max : Math.min)(
    width / image.width,
    height / image.height,
  );
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d");
  if (ctx) {
    ctx.fillStyle = "white";
    ctx.fillRect(0, 0, w, h);
    ctx.translate(w / 2, h / 2);
    if (rotate) ctx.rotate(Math.PI / 2);
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(
      image,
      (-image.width * scale) / 2,
      (-image.height * scale) / 2,
      image.width * scale,
      image.height * scale,
    );
    const blob = await new Promise<Blob | null>((resolve) =>
      canvas.toBlob(resolve, "image/jpeg", 0.96),
    );
    if (id !== revision) return;
    if (blob && blob.type === "image/jpeg") {
      photo = blob;
      URL.revokeObjectURL(source.value);
      source.value = URL.createObjectURL(blob);
      landscape.value = rotate;
    }
  }
  if (!photo) error.value = "无法生成打印预览，请重新选择图片";
  busy.value = false;
}

function close() {
  if (!sending.value) modal.value?.close();
}

async function start() {
  if (
    sending.value ||
    busy.value ||
    unavailable.value ||
    !photo ||
    !paper.value ||
    receipt.value
  )
    return;
  const c = (controller = new AbortController());
  const timer = window.setTimeout(() => c.abort(), 100000);
  const device = props.device.id,
    media = paper.value;
  error.value = "";
  sending.value = true;
  submitted = false;
  try {
    const { upload } = await uploadFile(device, photo, c.signal, media);
    if (
      c.signal.aborted ||
      unavailable.value ||
      paper.value !== media ||
      device !== props.device.id
    ) {
      discard(device, upload);
      throw Error("设备或相纸已变化，请重新检查");
    }
    submitted = true;
    const res = await fetch(route(device, "/manage/jobs/photo/start"), {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify({
        device: address(device).id,
        upload,
        confirmed: true,
      }),
      signal: c.signal,
    });
    if (res.status === 403) {
      error.value = "当前没有打印权限";
      return;
    }
    const data = await res.json();
    if (
      !res.ok &&
      [400, 404, 409].includes(res.status) &&
      typeof data.detail === "string"
    ) {
      error.value = data.detail;
      return;
    }
    receipt.value =
      res.ok && data.status === "accepted" ? "accepted" : "uncertain";
  } catch (e) {
    if (submitted) receipt.value = "uncertain";
    else
      error.value =
        e instanceof Error && e.name === "Error"
          ? e.message
          : "暂时无法上传照片，请稍后重试";
  } finally {
    clearTimeout(timer);
    sending.value = false;
  }
}
watch(paper, () => {
  if (!receipt.value && (busy.value || image)) {
    reset();
    error.value = "相纸规格已变化，请重新选择照片";
  }
});
onMounted(() => modal.value?.showModal());
onBeforeUnmount(() => {
  controller?.abort();
  reset();
  modal.value?.close();
});
</script>
<template>
  <dialog
    ref="modal"
    aria-labelledby="photo-title"
    @close="emit('close')"
    @cancel.prevent="close"
    @click.self="close"
  >
    <div class="sheet">
      <div class="top">
        <h2 id="photo-title">新建任务</h2>
        <Button
          variant="ghost"
          size="icon"
          aria-label="关闭"
          :disabled="sending"
          @click="close"
        >
          <X />
        </Button>
      </div>
      <div v-if="sending" class="feedback" role="status">
        <LoaderCircle class="spin" />正在核对相纸并发送照片…
      </div>
      <div v-else-if="receipt" class="feedback" :class="receipt" role="status">
        <template v-if="receipt === 'accepted'">
          <CheckCircle2 /><strong>打印机已接收照片</strong>
          <span>可在 {{ device.name }} 的任务列表中查看进度。</span>
        </template>
        <template v-else>
          <AlertCircle /><strong>尚未确认是否接收</strong>
          <span
            >请先查看打印机和任务列表，避免重复发送。系统不会自动重试。</span
          >
        </template>
      </div>
      <div v-else class="body">
        <div class="file-target">
          <span><Printer />{{ device.name }}</span
          ><JobFile v-if="source" photo replace @file="choose" />
        </div>
        <template v-if="!unavailable">
          <div v-if="busy && !source" class="feedback" role="status">
            <LoaderCircle class="spin" />正在准备预览…
          </div>
          <JobFile v-else-if="!source" photo @file="choose" />
          <template v-else>
            <div
              class="preview grid place-items-center bg-background border border-border p-3.5"
            >
              <div
                class="paper"
                :class="{ landscape, square: paper === 'oe_photo_3x3in' }"
              >
                <img :src="source" alt="打印范围预览" />
              </div>
            </div>
            <div class="fit segments my-3.5" role="group" aria-label="打印范围">
              <Button
                variant="segment"
                class="min-w-0 flex-1 px-1"
                :aria-pressed="!fill"
                :disabled="busy"
                @click="render(false)"
              >
                完整显示
              </Button>
              <Button
                variant="segment"
                class="min-w-0 flex-1 px-1"
                :aria-pressed="fill"
                :disabled="busy"
                @click="render(true)"
              >
                居中铺满
              </Button>
            </div>
          </template>
          <p class="details">{{ media(device) }} · 300 dpi · 1 张</p>
          <p class="help" v-if="!source">
            照片会先在本机生成打印预览，确认后再发送。
          </p>
          <p class="help" v-else>
            {{
              fill
                ? "超出相纸的部分将被裁切。"
                : "保留整张照片，比例不同时会留白。"
            }}
          </p>
        </template>
        <div v-if="unavailable || error" class="warning" role="alert">
          <AlertCircle />{{ unavailable || error }}
        </div>
      </div>
      <footer v-if="!sending">
        <Button v-if="receipt" class="primary" @click="close">知道了</Button>
        <template v-else>
          <Button variant="secondary" class="secondary" @click="close"
            >取消</Button
          >
          <Button
            v-if="source && !unavailable"
            class="primary"
            :disabled="busy || !photo"
            @click="start"
          >
            <Printer />确认打印
          </Button>
        </template>
      </footer>
    </div>
  </dialog>
</template>
<style scoped src="./jobDialog.css"></style>
<style scoped>
.preview {
  border-radius: 16px;
}
.paper {
  position: relative;
  width: min(100%, 25dvh, 240px);
  aspect-ratio: 2/3;
  box-shadow: 0 2px 10px #10275424;
}
.square {
  width: min(100%, 36dvh, 320px);
  aspect-ratio: 1;
}
.landscape {
  width: min(100%, 50dvh);
  aspect-ratio: 3/2;
}
.paper img {
  display: block;
  width: 100%;
  height: 100%;
}
.landscape img {
  position: absolute;
  top: 50%;
  left: 50%;
  width: 66.6667%;
  max-width: none;
  height: 150%;
  transform: translate(-50%, -50%) rotate(-90deg);
}
.details {
  font-weight: 550;
  text-align: center;
  margin-top: 14px;
}
.help {
  margin-top: 5px;
  text-align: center;
}
</style>
