<script setup lang="ts">
import { guardPending } from "./operationNotice";
import { logHealth, useDelayed } from "./studioHealth";
import { NativeSelect } from "@/components/ui/native-select";
import { Button } from "@/components/ui/button";
import { address, route as nodeRoute } from "./mesh";

import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  ScanLine,
  ChevronDown,
  Clock3,
  Download,
  FileBox,
  LoaderCircle,
  ListPlus,
  Printer,
  RefreshCw,
  X,
} from "@lucide/vue";
import JobPreview from "./JobPreview.vue";
import { libraryUrl, type PreviewInfo, type SlicedFile } from "./fileLibrary";
import { archiveUrl, queueDownload, taskAsset } from "./taskDetails";
import FileDownload from "./FileDownload.vue";
import SpoolSwap from "./SpoolSwap.vue";
import HostSlice from "./HostSlice.vue";
import JobFile from "./JobFile.vue";
import BedReview from "./BedReview.vue";
import { discard, maxFile, uploadFile, type Upload } from "./jobUpload";
import { editQueue } from "./printQueue";
import { type Device, type PrintQueue, active, duration } from "./devices";
import { colorName, type FilamentColor } from "./filamentColors";

type Choice = FilamentColor & { id: number; label: string; profile: string };
type Filament = FilamentColor & {
  index: number;
  type: string;
  tool: number;
  grams: number;
  materialName?: string;
  profile: string;
  choices: Choice[];
  suggested: number | null;
  otherNozzle?: { label: string; number: number };
};
type Preview = {
  token: string | null;
  canQueue?: boolean;
  saveBedPhotos?: boolean;
  bedGuidance?: string;
  printer: string;
  plate: number;
  bed: string;
  nozzles: number[];
  filename: string;
  model?: string;
  image?: string;
  preview?: PreviewInfo;
  cover: boolean;
  grams?: number;
  seconds?: number;
  storage: "ftps" | "internal";
  reasons: string[];
  filaments: Filament[];
};
const receipts = {
  started: ["打印机已开始执行任务", "可在当前任务中查看进度。"],
  accepted: ["打印机已接收请求", "请查看当前任务，确认打印机开始工作。"],
  rejected: ["打印机拒绝了请求", "请在打印机上检查提示和局域网控制权限。"],
  uncertain: [
    "尚未确认是否开印",
    "请先查看打印机和当前任务，避免重复发送。系统不会自动重试。",
  ],
};
const props = defineProps<{
  device: Device;
  record?: number | null;
  entry?: number;
  library?: { sha256: string; plate: number; projectName?: string };
  sliced?: SlicedFile;
}>();
const creating = props.record === undefined;
const file = ref<Upload>();
const modelInput = ref<File>();
const slicing = computed(() => !!modelInput.value);
const modelName = ref("");
const wrongModel = computed(
  () =>
    !!modelName.value &&
    modelName.value.replace(/^Bambu Lab /, "") !==
      props.device.model.replace(/^Bambu Lab /, ""),
);
const firstPlate = ref(1);
const saving = ref(false),
  saved = ref("");
async function saveModel() {
  const input = modelInput.value;
  if (!input || saving.value || saved.value) return;
  saving.value = true;
  error.value = "";
  try {
    const response = await fetch("/manage/files/projects", {
      method: "POST",
      headers: {
        "X-Labtender": "manage",
        "Content-Type": "application/octet-stream",
        "X-Labtender-Filename": encodeURIComponent(input.name),
      },
      body: input,
      signal: AbortSignal.timeout(70000),
    });
    const data = await response.json();
    if (!response.ok || typeof data.added !== "boolean")
      throw Error(
        typeof data.detail === "string" ? data.detail : "无法保存工程",
      );
    saved.value = data.added ? "已保存到文件库" : "文件库中已有此模型";
  } catch (e) {
    error.value =
      e instanceof Error && e.name === "Error"
        ? e.message
        : "保存结果未确认，请先核对文件列表";
  } finally {
    saving.value = false;
  }
}
const inProgress = ref(false);
const source = ref<{ url: string; name: string }>();
function releaseSource() {
  if (source.value) URL.revokeObjectURL(source.value.url);
  source.value = undefined;
}
const plate = ref<number>();
const emit = defineEmits<{
  close: [];
  added: [queue: PrintQueue];
  queue: [queue: PrintQueue];
}>();
const modal = ref<HTMLDialogElement>();
const preview = ref<Preview | null>(null);
const uploadedPreview = computed(() => {
  const info = preview.value?.preview;
  if (file.value && info && info.plate === plate.value)
    return {
      device: props.device.id,
      upload: file.value.upload,
      info,
      image: preview.value?.image,
    };
});
const queueAsset = computed(() => props.device.studioPlan
  ? taskAsset(props.device.printQueue?.items.find(t => t.id === props.entry)?.taskId)
  : undefined);
const original = computed(() =>
  props.record != null
    ? archiveUrl(props.record, props.device.id) + "/download"
    : props.library && !source.value
      ? libraryUrl(props.library.sha256, props.library.plate) + "/download"
      : props.entry != null
        ? queueAsset.value ? queueAsset.value + "/download" : queueDownload(props.device.id, props.entry)
        : undefined,
);
const choices = ref<(number | null)[]>([]);
const reviewing = ref(false);
const sampleNotice = ref("");
const phase = ref<
  "pick" | "uploading" | "checking" | "ready" | "sending" | "done"
>(creating ? "pick" : "checking");
const split = computed(
  () =>
    creating && !!preview.value && !reviewing.value && phase.value === "ready",
);
const result = ref<keyof typeof receipts>("uncertain");
const error = ref("");
const adding = ref(false);
const canAdd = computed(
  () =>
    props.entry == null &&
    preview.value?.canQueue &&
    props.device.printQueue &&
    !props.device.printQueue.readOnly &&
    !props.device.queueError &&
    !error.value,
);
guardPending(() =>
  phase.value === "sending" ? "print" : adding.value ? "queue" : undefined,
);
const waiting = useDelayed(
  () => phase.value === "uploading" || phase.value === "checking",
);
const locked = computed(() => phase.value === "sending" || adding.value);
async function enqueue() {
  if (!canAdd.value || locked.value || phase.value !== "ready") return;
  adding.value = true;
  clearTimeout(expiry);
  try {
    const queue = await editQueue(
      props.device,
      file.value
        ? { upload: file.value.upload, plate: plate.value! }
        : { record: props.record! },
    );
    file.value = undefined;
    emit("added", queue);
  } catch (e) {
    error.value = (e as Error).message;
    reviewing.value = false;
  } finally {
    adding.value = false;
  }
}
const blocked = computed(() => !preview.value?.token || !!error.value);
// A physical swap is only useful when both original colors have one clear destination.
const swapHint = computed(() => {
  const rows = preview.value?.filaments ?? [];
  const missing = rows.filter((row) => row.suggested == null);
  if (missing.length !== 2) return;
  const [a, b] = missing;
  if (
    !a.otherNozzle ||
    !b.otherNozzle ||
    a.type !== b.type ||
    a.tool === b.tool ||
    a.otherNozzle.number !== b.tool + 1 ||
    b.otherNozzle.number !== a.tool + 1
  )
    return;

  function destination(row: Filament, other: Filament) {
    if (!other.color) return;
    const matches = row.choices.filter((slot) => slot.color === other.color);
    if (matches.length !== 1) return;
    const slot = matches[0];
    if (
      slot.label !== other.otherNozzle?.label ||
      (slot.profile && other.profile && slot.profile !== other.profile) ||
      rows.some((r) => r.suggested === slot.id)
    )
      return;
    return slot;
  }
  const first = destination(a, b),
    second = destination(b, a);
  if (!first || !second || first.id === second.id) return;
  return [
    { row: a, slot: first },
    { row: b, slot: second },
  ];
});
const spoolSwap = computed(() => {
  const ams = swapHint.value?.find(({ slot }) => slot.id >= 0 && slot.id < 16);
  const external = swapHint.value?.find(
    ({ slot }) => slot.id === 254 || slot.id === 255,
  );
  if (!ams || !external) return;
  const slots = preview.value!.filaments.flatMap((row) => row.choices);
  const start = Math.floor(ams.slot.id / 4) * 4;
  return {
    ams,
    external,
    bays: Array.from({ length: 4 }, (_, i) =>
      slots.find((slot) => slot.id === start + i),
    ),
  };
});
const ready = computed(
  () =>
    !blocked.value &&
    phase.value === "ready" &&
    choices.value.every((x) => x !== null),
);
const selected = (row: Filament, index: number) =>
  row.choices.find((c) => c.id === choices.value[index]);
const changed = (row: Filament, index: number) => {
  const choice = selected(row, index);
  return (
    choice &&
    (!row.color ||
      choice.color !== row.color ||
      (row.profile && choice.profile !== row.profile))
  );
};
let expiry: number, controller: AbortController | undefined;
async function choose(
  input: File,
  expectedSha?: string,
  expectedPlate?: number,
) {
  if (locked.value || saving.value) return;
  modelInput.value = undefined;
  modelName.value = "";
  firstPlate.value = 1;
  saved.value = "";
  inProgress.value = false;
  clearTimeout(expiry);
  releaseSource();
  discard(props.device.id, file.value?.upload);
  file.value = undefined;
  plate.value = undefined;
  preview.value = null;
  reviewing.value = false;
  error.value = "";
  phase.value = "pick";
  if (
    !expectedSha &&
    input.size &&
    input.size <= maxFile &&
    /\.stl$/i.test(input.name)
  ) {
    modelInput.value = input;
    return;
  }
  if (!input.size || input.size > maxFile || !/\.3mf$/i.test(input.name)) {
    error.value = "请选择 24 MiB 以内的 3MF 或 STL 文件";
    return;
  }
  const c = (controller = new AbortController());
  const timer = window.setTimeout(() => c.abort(), 70000);
  phase.value = "uploading";
  try {
    const data = await uploadFile(props.device.id, input, c.signal);
    if (data.project) {
      if (c.signal.aborted) return;
      if (expectedSha) throw Error("文件尚未切片，请重新切片");
      modelInput.value = input;
      modelName.value = data.model;
      firstPlate.value = data.plates[0];
      phase.value = "pick";
      return;
    }
    if (c.signal.aborted) {
      discard(props.device.id, data.upload);
      return;
    }
    if (
      expectedSha &&
      (data.sha256 !== expectedSha ||
        !expectedPlate ||
        !data.plates.includes(expectedPlate))
    ) {
      discard(props.device.id, data.upload);
      throw Error("切片校验结果不符，请重新切片");
    }
    source.value = { url: URL.createObjectURL(input), name: input.name };
    file.value = data;
    phase.value = "pick";
    if (data.plates.length === 1 || expectedPlate) {
      plate.value = expectedPlate ?? data.plates[0];
      await check();
    }
  } catch (e) {
    error.value =
      e instanceof Error && e.name === "Error"
        ? e.message
        : "无法上传文件，请稍后重试";
    phase.value = "pick";
  } finally {
    clearTimeout(timer);
  }
}

function close() {
  if (!locked.value && !saving.value) modal.value?.close();
}
async function post(route: "prepare" | "start", body: unknown) {
  const c = (controller = new AbortController());
  const timer = window.setTimeout(
    () => c.abort(),
    route === "prepare" ? 15000 : 100000,
  );
  try {
    const response = await fetch(
      nodeRoute(props.device.id, "/manage/reprint/" + route),
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Labtender": "manage",
        },
        body: JSON.stringify(body),
        signal: c.signal,
      },
    );
    if (response.status === 401 || response.status === 403) {
      error.value = "当前没有打印权限";
      return;
    }
    if (response.status >= 500 || response.status === 408) {
      logHealth(
        "打印",
        (route === "start" ? "发送" : "核对") +
          "失败 · HTTP " +
          response.status,
      );
      throw Error();
    }
    const data = await response.json();
    if (response.ok) return data;
    if (
      typeof data.detail === "string" &&
      [400, 404, 409].includes(response.status)
    ) {
      error.value = data.detail;
      return;
    }
    throw Error();
  } finally {
    clearTimeout(timer);
  }
}
function invalidate(message: string) {
  if (phase.value !== "ready" || blocked.value) return;
  reviewing.value = false;
  error.value = message;
}
async function check() {
  clearTimeout(expiry);
  reviewing.value = false;
  preview.value = null;
  error.value = "";
  phase.value = "checking";
  try {
    const plan: Preview | undefined = await post("prepare", {
      device: address(props.device.id).id,
      ...(file.value
        ? { upload: file.value.upload, plate: plate.value }
        : { record: props.record, entry: props.entry }),
    });
    if (plan && !controller?.signal.aborted) {
      preview.value = plan;
      choices.value = plan.filaments.map((row) => row.suggested);
      if (plan.token)
        expiry = window.setTimeout(
          () => invalidate("确认已过期，请重新检查"),
          175000,
        );
    }
  } catch {
    error.value = "读取切片或设备状态失败，请重新检查";
  } finally {
    phase.value = "ready";
  }
}
async function start(check: string) {
  if (!ready.value || !reviewing.value || !check || locked.value) return;
  clearTimeout(expiry);
  phase.value = "sending";
  try {
    const data = await post("start", {
      token: preview.value?.token,
      slots: choices.value,
      check,
      cleared: true,
      confirmed: true,
    });
    if (error.value) {
      reviewing.value = false;
      phase.value = "ready";
      return;
    }
    sampleNotice.value =
      data?.sampleWarning ||
      (data?.sampleSaved ? "清床照片已标注并加入工作室数据集。" : "");
    if (data?.queue) emit("queue", data.queue);
    if (data?.queueError) error.value = "未能更新队列，请核对打印机和队列。";
    if (data && Object.hasOwn(receipts, data.status))
      result.value = data.status;
  } catch {
    result.value = "uncertain";
  }
  phase.value = "done";
}
watch(
  () => props.device.printQueue?.items[0]?.id,
  (head) => {
    if (props.entry != null && head !== props.entry)
      invalidate("队首任务已变化，请关闭后重新核对");
  },
);
watch(
  () =>
    JSON.stringify([
      props.device.online,
      active(props.device),
      props.device.errors,
      props.device.name,
      props.device.readings?.nozzles?.map((n) => [
        n.index,
        n.diameter,
        n.material,
      ]),
      props.device.materials.map((m) => [m.label, m.type, m.status, m.color]),
    ]),
  () => invalidate("设备状态或耗材已变化，请重新检查"),
);
async function fromLibrary(input: { sha256: string; plate: number }) {
  const c = (controller = new AbortController());
  phase.value = "uploading";
  try {
    if (props.library?.projectName) {
      const res = await fetch(
        libraryUrl(input.sha256, input.plate) + "/download",
        { signal: c.signal },
      );
      if (!res.ok) throw Error("暂时无法读取模型原件");
      const blob = await res.blob();
      if (c.signal.aborted) return;
      modelInput.value = new File([blob], props.library.projectName);
      firstPlate.value = input.plate;
      saved.value = "已保存到文件库";
      phase.value = "pick";
      return;
    }
    const { id, node } = address(props.device.id);
    const response = await fetch("/manage/files/stage", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      signal: AbortSignal.any([c.signal, AbortSignal.timeout(145000)]),
      body: JSON.stringify({
        sha256: input.sha256,
        plate: input.plate,
        device: id,
        node,
      }),
    });
    if (response.status >= 500) {
      logHealth("文件", "读取原件失败 · HTTP " + response.status);
      throw Error("暂时无法读取原件，请稍后重试");
    }
    const data = await response.json();
    if (!response.ok)
      throw Error(
        typeof data.detail === "string"
          ? data.detail
          : "无法读取原件，请刷新后重试",
      );
    if (
      c.signal.aborted ||
      data.sha256 !== input.sha256 ||
      !data.plates?.includes(input.plate)
    ) {
      discard(props.device.id, data.upload);
      throw Error("暂存文件或打印盘不匹配，请重新选择");
    }
    file.value = data;
    plate.value = input.plate;
    await check();
  } catch (e) {
    error.value =
      e instanceof Error && e.name === "Error"
        ? e.message
        : "暂时无法读取原件，请稍后重试";
    phase.value = "pick";
  }
}
onMounted(() => {
  modal.value?.showModal();
  if (props.sliced)
    void choose(props.sliced.file, props.sliced.sha, props.sliced.plate);
  else if (props.library) void fromLibrary(props.library);
  else if (!creating) check();
});
onBeforeUnmount(() => {
  releaseSource();
  clearTimeout(expiry);
  controller?.abort();
  if (!locked.value) discard(props.device.id, file.value?.upload);
  modal.value?.close();
});
</script>

<template>
  <dialog
    ref="modal"
    :class="{ split }"
    aria-labelledby="print-again"
    @cancel.prevent="close"
    @close="emit('close')"
    @click.self="close"
  >
    <div class="sheet">
      <div class="top">
        <h2 id="print-again">
          {{
            reviewing && phase === "ready"
              ? "核对打印板"
              : creating
                ? "新建任务"
                : entry
                  ? "核对队首任务"
                  : "重新打印"
          }}
        </h2>
        <Button
          variant="ghost"
          size="icon"
          aria-label="关闭"
          :disabled="locked || saving"
          @click="close"
        >
          <X />
        </Button>
      </div>
      <div
        v-if="phase === 'uploading' || phase === 'checking'"
        v-show="waiting"
        class="feedback"
        role="status"
      >
        <LoaderCircle class="spin" />{{
          phase === "uploading" ? "正在识别文件…" : "正在核对切片和设备状态…"
        }}
      </div>
      <div v-else-if="adding" class="feedback" role="status">
        <LoaderCircle class="spin" />正在加入队列…
      </div>
      <div v-else-if="locked" class="feedback" role="status">
        <LoaderCircle class="spin" />
        <strong>{{
          record != null && preview?.storage === "internal"
            ? "正在核对打印文件…"
            : "正在传输、校验并发送请求…"
        }}</strong>
        <span>请保持页面打开，等待 {{ device.name }} 确认。</span>
      </div>
      <div
        v-else-if="phase === 'done'"
        class="feedback"
        role="status"
        :class="result"
      >
        <CheckCircle2 v-if="result === 'started' || result === 'accepted'" />
        <AlertCircle v-else />
        <strong>{{ receipts[result][0] }}</strong>
        <span>{{ receipts[result][1] }}</span>
        <span v-if="error">{{ error }}</span>
        <span v-if="sampleNotice">{{ sampleNotice }}</span>
      </div>
      <BedReview
        v-else-if="reviewing && preview?.token"
        :token="preview.token"
        :guidance="preview.bedGuidance"
        :printer="device.meshNode ? device.name : preview.printer"
        :device-id="device.id"
        :filename="preview.filename"
        :plate="preview.plate"
        :bed="preview.bed"
        :slots="preview.filaments.map((row, i) => selected(row, i)!.label)"
        @back="reviewing = false"
        @invalid="invalidate"
        @start="start"
      />
      <div v-else class="body">
        <div class="model-pane">
          <template v-if="creating">
            <div class="file-target">
              <b v-if="split">模型详情</b>
              <span v-else><Printer />{{ device.name }}</span>
              <JobFile
                v-if="(file || slicing) && !inProgress && !saving"
                unified
                replace
                @file="choose"
              />
            </div>
            <div
              v-if="modelInput && !inProgress"
              class="project-summary flex items-center gap-3 flex-wrap p-4 border border-border rounded-lg bg-muted mx-0 my-3"
            >
              <FileBox aria-hidden="true" />
              <div>
                <b>{{ modelInput.name }}</b><span class="model-type"
                  >{{ modelName ? modelName + " · " : "" }}未切片</span
                >
              </div>
              <span v-if="saved" role="status"
                ><CheckCircle2 />{{ saved }}</span
              >
              <Button
                variant="link"
                size="inline"
                v-else
                type="button"
                :disabled="saving"
                @click="saveModel"
              >
                {{ saving ? "保存中…" : "保存到文件库" }}
              </Button>
            </div>
            <HostSlice
              v-if="modelInput && !wrongModel"
              :input="modelInput"
              :initial-plate="firstPlate"
              :saved="!!saved"
              :device="device"
              @ready="choose"
              @active="inProgress = $event"
              @close="close"
            />
            <p v-else-if="modelInput" class="help">
              工程机型与当前设备不符。可以先保存到文件库，再选择
              {{ modelName }} 切片。
            </p>
            <JobFile v-else-if="!file" unified @file="choose" />
            <label class="plates" v-else-if="file.plates.length > 1">
              选择打印盘
              <span class="picker relative min-w-0">
                <NativeSelect v-model="plate" @change="check">
                  <option disabled :value="undefined">请选择打印盘</option>
                  <option v-for="n in file.plates" :key="n" :value="n">
                    第 {{ n }} 盘
                  </option>
                </NativeSelect>
                <ChevronDown />
              </span>
            </label>
            <p v-if="!file && !slicing" class="help">
              自动识别文件。已有切片可直接核对打印配置，模型可以在工作室切片或保存到文件库。请仅上传可信文件。
            </p>
          </template>
          <template v-if="preview">
            <div class="file-info gap-3.5">
              <JobPreview
                v-if="uploadedPreview"
                :key="uploadedPreview.upload + ':' + uploadedPreview.info.plate"
                :base="uploadedPreview"
                :layer="null"
                hide-meta
              />
              <div
                v-else
                class="thumb grid place-items-center flex-none w-16 rounded-lg bg-muted text-accent-foreground border border-border"
              >
                <img
                  v-if="preview.cover && (preview.image || record != null)"
                  :src="
                    preview.image ||
                    nodeRoute(
                      device.id,
                      '/api/v1/print-history/' + record + '/archive/cover',
                    )
                  "
                  alt=""
                />
                <template v-else
                  ><FileBox /><span v-if="split">切片未附预览图</span></template
                >
              </div>
              <div>
                <strong :title="preview.filename">{{
                  record == null
                    ? preview.filename.replace(/-[0-9a-f]{8}\.gcode\.3mf$/i, "")
                    : preview.filename.replace(/\.gcode\.3mf$/i, "")
                }}</strong>
                <div class="facts flex-wrap text-muted-foreground text-xs">
                  <span>第 {{ preview.plate }} 盘</span>
                  <span v-if="preview.grams"
                    >{{ +preview.grams.toFixed(2) }} g</span
                  >
                  <span v-if="preview.seconds"
                    ><Clock3 />{{
                      duration(Math.ceil(preview.seconds / 60))
                    }}</span
                  >
                </div>
              </div>
            </div>
            <dl>
              <div>
                <dt>{{ creating ? "切片机型" : "打印机" }}</dt>
                <dd>
                  {{
                    device.meshNode
                      ? device.name
                      : creating
                        ? preview.model
                        : preview.printer
                  }}
                </dd>
              </div>
              <div>
                <dt>打印板</dt>
                <dd>{{ preview.bed }}</dd>
              </div>
              <div>
                <dt>切片喷嘴</dt>
                <dd>{{ preview.nozzles.join(" / ") }} mm</dd>
              </div>
            </dl>
            <a
              v-if="split && source"
              :href="source.url"
              :download="source.name"
              class="download"
              title="下载完整的原始 3MF 文件"
              ><Download :size="16" />下载模型</a
            >
            <FileDownload
              v-else-if="original"
              :href="original"
              :name="preview.filename"
            />
          </template>
        </div>
        <div class="config-pane">
          <div v-if="split" class="file-target">
            <b>打印配置</b><span><Printer />{{ device.name }}</span>
          </div>
          <div
            v-if="error || preview?.reasons.length"
            class="warning"
            role="alert"
          >
            <AlertCircle />
            <div>
              <p v-if="error">{{ error }}</p>
              <template v-else
                ><p v-for="reason in preview?.reasons" :key="reason">
                  {{ reason }}
                </p></template
              >
            </div>
          </div>
          <template v-if="preview && (!blocked || (record == null && !error))">
            <SpoolSwap
              v-if="spoolSwap"
              :key="preview.filename"
              v-bind="spoolSwap"
            />
            <div v-else-if="swapHint" class="feed-notice">
              <b>保留原切片，请对调这两卷耗材</b>
              <div v-for="{ row, slot } in swapHint" :key="row.index">
                将{{ colorName(row) }}装入 {{ slot.label }}（喷嘴
                {{ row.tool + 1 }}）
              </div>
              换料后核对槽位配置并重新检查。保留当前装料则需重新切片。
            </div>
            <div
              v-else-if="preview.filaments.some((row) => row.otherNozzle)"
              class="feed-notice"
            >
              <b>原色在另一支喷嘴上</b>
              <template v-for="row in preview.filaments" :key="row.index">
                <div v-if="row.otherNozzle">
                  {{ colorName(row) }}在{{ row.otherNozzle.label }}（喷嘴
                  {{ row.otherNozzle.number }}），切片指定喷嘴
                  {{ row.tool + 1 }}。
                </div>
              </template>
              要保留原色，请调整装料后重新检查，或按当前装料重新切片。
            </div>
            <div class="headings grid items-center gap-2.5 text-xs">
              <b>切片耗材</b><b>{{ blocked ? "当前匹配" : "打印槽位" }}</b>
            </div>
            <div
              v-for="(row, index) in preview.filaments"
              :key="row.index"
              class="mapping grid items-center gap-2.5 px-0 py-1.5 text-xs"
            >
              <div class="original gap-2">
                <i
                  :style="{
                    backgroundColor: row.color ? '#' + row.color : undefined,
                  }"
                />
                <div>
                  <b
                    >{{ row.materialName || row.type }} ·
                    {{ colorName(row) }}</b
                  >
                  <small
                    ><template v-if="preview.nozzles.length > 1"
                      >喷嘴 {{ row.tool + 1 }} · </template
                    >{{ +row.grams.toFixed(2) }} g</small
                  >
                </div>
              </div>
              <ArrowRight />
              <div
                v-if="blocked"
                class="match flex items-center gap-2 min-h-9 px-2.5 py-1.5 text-muted-foreground bg-muted rounded-md"
              >
                <template v-if="selected(row, index)">
                  <i
                    :style="{
                      backgroundColor: row.color ? '#' + row.color : undefined,
                    }"
                  />
                  {{ selected(row, index)?.label }} ·
                  {{ colorName(selected(row, index)!) }}
                </template>
                <span v-else-if="row.choices.length"
                  >未匹配原色 · {{ row.choices.length }} 个同材质槽位</span
                >
                <span v-else>暂无可用槽位</span>
              </div>
              <div v-else class="picker relative min-w-0">
                <i
                  v-if="selected(row, index)"
                  :style="{
                    backgroundColor: selected(row, index)?.color
                      ? '#' + selected(row, index)?.color
                      : undefined,
                  }"
                />
                <NativeSelect
                  v-model="choices[index]"
                  :aria-label="row.type + ' ' + colorName(row) + ' 的打印槽位'"
                >
                  <option disabled :value="null">
                    {{ row.choices.length ? "请选择同材质槽位" : "无可用槽位" }}
                  </option>
                  <option
                    v-for="slot in row.choices"
                    :key="slot.id"
                    :value="slot.id"
                  >
                    {{ slot.label }} · {{ colorName(slot) }}
                  </option>
                </NativeSelect>
                <ChevronDown />
              </div>
            </div>
            <p class="note" v-if="!blocked && preview.filaments.some(changed)">
              已选耗材与原切片不同，请核对颜色和材料规格。
            </p>
            <p
              class="note"
              v-else-if="
                !blocked &&
                choices.some(
                  (id, i) => id === null && !preview?.filaments[i]?.otherNozzle,
                )
              "
            >
              缺少原色，请手动选择同材质槽位。
            </p>
            <p v-if="!blocked" class="before-check">
              核对打印板时将获取新画面。{{
                preview.saveBedPhotos
                  ? "照片将加入工作室数据集。"
                  : "本次不保存照片。"
              }}
            </p>
          </template>
        </div>
      </div>
      <footer v-if="phase === 'pick' && (!slicing || wrongModel)">
        <Button
          variant="secondary"
          class="secondary"
          :disabled="saving"
          @click="close"
        >
          {{ saved ? "完成" : "取消" }}
        </Button>
      </footer>
      <div
        v-if="phase === 'ready' && !reviewing && canAdd"
        class="queue-note text-2xs text-muted-foreground"
      >
        加入队列后，需手动确认清板和耗材才会开印。
      </div>
      <footer
        v-if="phase === 'ready' && !reviewing"
        :class="{ queueable: canAdd }"
      >
        <Button variant="secondary" class="secondary" @click="close"
          >取消</Button
        >
        <Button
          :variant="blocked ? 'default' : 'soft'"
          v-if="canAdd"
          class="add"
          :class="{ primary: blocked }"
          @click="enqueue"
        >
          <ListPlus />加入队列
        </Button>
        <Button
          :variant="canAdd ? 'secondary' : 'default'"
          v-if="blocked"
          :class="{ retry: canAdd }"
          @click="check"
        >
          <RefreshCw />重新检查
        </Button>
        <Button
          v-else
          class="primary"
          :disabled="!ready"
          @click="reviewing = true"
        >
          <ScanLine />核对打印板
        </Button>
      </footer>
      <footer v-if="phase === 'done'">
        <Button class="primary" @click="close">知道了</Button>
      </footer>
    </div>
  </dialog>
</template>
<style scoped src="./jobDialog.css"></style>
<style scoped>
.project-summary > svg {
  color: var(--accent-foreground);
  width: 24px;
}
.project-summary div {
  flex: 1 1 180px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.project-summary .model-type {
  display: block;
  color: var(--muted-foreground);
  margin-top: 5px;
}
.project-summary button,
.project-summary > span {
  display: flex;
  gap: 5px;
  align-items: center;
  color: var(--accent-foreground);
  font-size: 14px;
  font-weight: 600;
}
.project-summary button {
  background: var(--card);
  padding: 9px 12px;
  border-radius: 10px;
  box-shadow: var(--selection-shadow);
}
.project-summary span svg {
  width: 16px;
}
dialog.split:has(.job.large) {
  width: 100vw;
  height: 100dvh;
  margin: 0;
  border-radius: 0;
  overflow: hidden;
}
.split:has(.job.large)
  :is(
    .top,
    .file-target,
    .plates,
    .config-pane,
    .queue-note,
    footer,
    .download
  ) {
  display: none;
}
.split .file-info:has(.job) {
  padding-top: 0;
  gap: 6px;
}
.split .model-pane:has(.job) .file-target {
  margin-bottom: 0;
}
.split .file-target b {
  color: var(--foreground);
  font-size: 15px;
  white-space: nowrap;
}
.split .file-target {
  min-height: 32px;
  padding-bottom: 0;
  margin-bottom: 12px;
}
.split .file-info {
  flex-direction: column;
  align-items: stretch;
}
.split .thumb {
  width: 100%;
  height: clamp(150px, 31dvh, 320px);
  aspect-ratio: auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  background:
    radial-gradient(var(--border) 0.8px, transparent 1px) center / 14px 14px,
    var(--muted);
  color: var(--muted-foreground);
  font-size: 13px;
}
.split .thumb img {
  padding: 10px;
}
.split dl {
  border-bottom: none;
}
.download {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  padding: 9px 14px;
  font-size: 14px;
  font-weight: 600;
  background: var(--accent);
  color: var(--accent-foreground);
  border-radius: 10px;
  text-decoration: none;
}
.download:hover {
  background: var(--border);
}
.split .config-pane {
  border-top: 1px solid var(--hairline);
  margin-top: 16px;
  padding-top: 16px;
}
@media (min-width: 860px) {
  dialog.split {
    width: min(100vw - 48px, 1020px);
  }
  .split .sheet {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    grid-template-rows: auto minmax(0, 1fr) auto;
  }
  .split .top,
  .split .body {
    grid-column: 1 / -1;
  }
  .split footer {
    grid-column: 2;
  }
  .split .queue-note {
    align-self: center;
    padding: 0 0 0 var(--pad);
  }
  .split .body {
    display: grid;
    grid-template-columns: minmax(0, 46fr) minmax(0, 54fr);
    padding: 0;
    overflow: hidden;
    border-block: 1px solid var(--hairline);
  }
  .split .model-pane,
  .split .config-pane {
    margin: 0;
    min-height: 0;
    overflow-y: auto;
    overscroll-behavior: contain;
    border-top: none;
    padding: 18px var(--pad);
  }
  .split .config-pane {
    border-left: 1px solid var(--hairline);
  }
  .split .thumb {
    height: clamp(165px, 35dvh, 345px);
  }
}

.file-info,
.facts,
.facts span,
.original {
  display: flex;
  align-items: center;
}
.plates {
  display: grid;
  align-items: center;
  gap: 12px;
  grid-template-columns: auto minmax(0, 1fr);
  padding-bottom: 12px;
}
.plates svg {
  width: 16px;
  height: 16px;
  color: var(--muted-foreground);
}
.file-info {
  padding: 4px 0 14px;
}
.file-info > div:last-child {
  min-width: 0;
}
.file-info strong {
  white-space: normal;
  word-break: break-all;
  display: block;
  overflow-wrap: anywhere;
  font-size: 16px;
}
.thumb {
  aspect-ratio: 1;
}
.thumb img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}
.thumb svg {
  width: 25px;
  height: 25px;
}
.facts {
  gap: 3px 12px;
  margin-top: 3px;
}
.facts span {
  gap: 4px;
}
.facts svg {
  width: 14px;
  height: 14px;
}
dl {
  margin: 0;
  display: grid;
  gap: 8px;
  padding-block: 14px;
  border-block: 1px solid var(--hairline);
}
dl div {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 16px;
}
dt,
small {
  color: var(--muted-foreground);
}
dd {
  margin: 0;
  text-align: right;
  font-weight: 550;
}
.headings,
.mapping {
  grid-template-columns: minmax(0, 1fr) 16px minmax(0, 1.48fr);
}
div.feed-notice {
  margin-top: 12px;
  color: var(--warning);
  font-size: 13px;
  line-height: 1.6;
}
.headings {
  margin: 16px 0 3px;
}
.headings b:last-child {
  grid-column: 3;
}
.mapping svg {
  width: 16px;
  height: 16px;
  color: var(--muted-foreground);
}
.match span {
  color: var(--warning);
}
.original b {
  font-weight: 550;
}
small {
  display: block;
  font-size: 12px;
}
i {
  flex: none;
  width: 17px;
  height: 17px;
  border: 1px solid #7083a66b;
  background: var(--background);
}
.picker svg,
.picker i {
  position: absolute;
  right: 10px;
  top: 50%;
  translate: 0 -50%;
  pointer-events: none;
}
.picker i {
  left: 12px;
  right: auto;
}
select {
  width: 100%;
  min-width: 0;
  min-height: 42px;
  appearance: none;
  cursor: pointer;
  border: 1px solid var(--input);
  border-radius: 11px;
  background: var(--muted);
  padding: 5px 30px 5px 12px;
  text-overflow: ellipsis;
}
i + select {
  padding-left: 37px;
}
select:focus-visible {
  outline: 2px solid var(--accent-foreground);
  outline-offset: 1px;
}
.note {
  margin: 6px 0 0;
  color: var(--warning);
  font-size: 13px;
}
.before-check {
  color: var(--muted-foreground);
  font-size: 13px;
  padding-top: 12px;
  margin-top: 12px;
  border-top: 1px solid var(--hairline);
}
.queue-note {
  padding: 14px var(--pad) 0;
}
.add:not(.primary) {
  background: var(--queue-soft);
  color: var(--queue-ink);
}
.add:not(.primary):hover {
  background: color-mix(in srgb, var(--queue-ink) 10%, var(--queue-soft));
}
.add.primary {
  order: 1;
}
@media (max-width: 470px) {
  .headings,
  .mapping {
    grid-template-columns: minmax(0, 1fr);
    gap: 6px;
  }
  .headings b:last-child,
  .mapping > svg {
    display: none;
  }
  .original div {
    display: flex;
    gap: 5px 12px;
    align-items: baseline;
    justify-content: space-between;
    flex: 1;
    flex-wrap: wrap;
  }
  .picker select {
    font-size: 16px;
  }
  .mapping + .mapping {
    padding-top: 10px;
  }
  .thumb {
    width: 52px;
  }
  footer {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr);
    padding-block: 14px max(14px, env(safe-area-inset-bottom));
  }
  footer.queueable {
    display: flex;
    gap: 6px;
  }
  .queueable button {
    padding-inline: 7px;
    gap: 4px;
    font-size: 13px;
    white-space: nowrap;
  }
  .queueable button:not(:first-child) {
    flex: 1;
  }
  .queueable svg {
    display: none;
  }
  footer button:only-child {
    grid-column: 1/-1;
  }
}
</style>
