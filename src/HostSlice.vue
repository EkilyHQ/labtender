<script setup lang="ts">
import { studioReady } from "./studioRequest";
import { logHealth } from "./studioHealth";
import { NativeSelect } from "@/components/ui/native-select";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { computed, onMounted, onBeforeUnmount, ref, watch } from "vue";
import {
  CheckCircle2,
  ChevronDown,
  Download,
  Layers3,
  LoaderCircle,
  Monitor,
  RefreshCw,
  Save,
} from "@lucide/vue";
import { sha256 } from "@noble/hashes/sha2.js";
import type {
  ResliceSource,
  SlicedFile,
  ReslicePreview,
  PreviewInfo,
} from "./fileLibrary";
import type { Device } from "./devices";
import type { Transport } from "./topology";
import { transportName } from "./topology";
import { maxFile } from "./jobUpload";

type Worker = {
  node: string;
  name: string;
  engine: string;
  provider: string;
  busy: boolean;
  compute?: {
    version: number;
    cores: number;
    cpu: number;
    memory: number;
  } | null;
  reslice?: boolean;
  transport: Transport | "local";
  presets: { model: string; diameter: string; quality: string }[];
};
type Result = {
  sha256: string;
  size: number;
  plate: number;
  warning: boolean;
  preview?: boolean;
  seconds?: number;
  grams?: number;
};
type Phase =
  | "input"
  | "uploading"
  | "waiting"
  | "sending"
  | "retrying"
  | "reconnecting"
  | "checking"
  | "slicing"
  | "verifying"
  | "interrupted"
  | "retrieving"
  | "ready";
const props = defineProps<{
  device?: Device;
  input?: File;
  initialPlate?: number;
  saved?: boolean;
  library?: ResliceSource;
  targets?: Device[];
  offline?: boolean;
}>();
const emit = defineEmits<{
  ready: [file: File, sha: string, plate: number];
  resliced: [device: string, sliced: SlicedFile];
  preview: [value?: ReslicePreview];
  compare: [];
  close: [];
  active: [value: boolean];
}>();
const originalModel = props.library?.slice?.model?.replace(/^Bambu Lab /, "");
const printers = computed(() =>
  (props.targets ?? []).filter(
    (d) =>
      !d.alternateOf &&
      d.canReprint &&
      d.meshOnline !== false &&
      d.kind === "3d",
  ),
);
const choice = ref(
  printers.value.find(
    (d) => d.model.replace(/^Bambu Lab /, "") === originalModel,
  )?.id ??
    printers.value[0]?.id ??
    "",
);
const targetDevice = computed(
  () => props.device ?? printers.value.find((d) => d.id === choice.value),
);
const model = computed(
  () =>
    targetDevice.value?.model.replace(/^Bambu Lab /, "") ??
    (choice.value.startsWith("model/") ? choice.value.slice(6) : ""),
);
const models = computed(() =>
  [
    ...new Set(allWorkers.value.flatMap((w) => w.presets.map((p) => p.model))),
  ].sort(),
);
const material = ref("source");
const allWorkers = ref<Worker[]>([]);
const workers = computed(() =>
  allWorkers.value.filter((w) =>
    w.presets.some((p) => p.model === model.value),
  ),
);
const automatic = computed<Worker | undefined>(() => {
  const rows = workers.value.filter((w) => w.compute?.version === 1);
  const first = rows[0];
  if (!first) return;
  const profiles = rows
    .filter((w) => w.provider === first.provider)
    .flatMap((w) => w.presets);
  return {
    ...first,
    name: "自动选择",
    node: "auto",
    busy: false,
    presets: profiles.filter(
      (p, index) =>
        profiles.findIndex(
          (s) => s.model === p.model && s.diameter === p.diameter,
        ) === index,
    ),
  };
});
const runningOn = ref(""),
  attempts = ref(0),
  progress = ref(0);
const selected = ref(""),
  file = computed(() => props.input),
  output = ref<File>();
const phase = ref<Phase>("input"),
  info = ref<Result>(),
  url = ref(""),
  error = ref("");
const loading = ref(false),
  plate = ref(props.library?.plate ?? props.initialPlate ?? 1),
  bed = ref(
    /光面|高温/.test(props.library?.slice?.bed ?? "") ? "smooth" : "textured",
  ),
  color = ref("#00ae42");
const known = computed(
  () => targetDevice.value?.readings?.nozzles?.[0]?.diameter,
);
const diameter = ref(
  String(known.value || props.library?.slice?.nozzles?.[0]?.diameter || 0.4),
);
watch(choice, () => {
  diameter.value = String(known.value || 0.4);
});
watch(workers, (rows) => {
  if (!selected.value || !worker.value) {
    const next = automatic.value ?? rows.find((w) => !w.busy) ?? rows[0];
    selected.value = next ? key(next) : "";
  }
});
const worker = computed(() =>
  selected.value === "auto"
    ? automatic.value
    : workers.value.find((w) => key(w) === selected.value),
);
const profiles = computed(
  () => worker.value?.presets.filter((p) => p.model === model.value) ?? [],
);
const profile = computed(() =>
  profiles.value.find((p) => p.diameter === diameter.value),
);
const isStl = computed(() => /\.stl$/i.test(file.value?.name || ""));
const saving = ref(false), savedDraft = ref(false);
let persistent = false;
const busy = computed(() => saving.value || (phase.value !== "input" && phase.value !== "ready"));
const enabled = computed(
  () =>
    !props.offline && !saving.value &&
    (file.value || props.library) &&
    worker.value &&
    !worker.value.busy &&
    !loading.value &&
    (isStl.value || props.library
      ? !!profile.value
      : Number.isInteger(plate.value) &&
        plate.value >= 1 &&
        plate.value <= 9999),
);
const note = {
  input: "",
  uploading: "正在发送模型",
  waiting: "等待切片",
  sending: "正在准备切片",
  retrying: "正在准备切片",
  reconnecting: "正在核对切片进度",
  checking: "正在检查模型和配置",
  slicing: "Bambu Studio 正在切片",
  verifying: "正在校验切片",
  retrieving: "正在取回结果",
  interrupted: "切片结果待确认",
  ready: "切片完成",
};
const key = (w: Worker) =>
  w.node === "auto" ? "auto" : w.node + "/" + w.provider;
const via = (w: Worker) =>
  w.transport === "local" ? "本机" : transportName(w.transport);
const remote = ref("");
const previewPhase = ref<"loading" | "ready" | "unavailable">();
const lifetime = new AbortController();
let controller: AbortController | undefined;
watch(busy, (v) => emit("active", v));
watch(profiles, (ps) => {
  if (ps.length && !ps.some((p) => p.diameter === diameter.value))
    diameter.value =
      ps.find((p) => p.diameter === "0.4")?.diameter ?? ps[0].diameter;
});
async function load() {
  if (loading.value) return;
  loading.value = true;
  error.value = "";
  try {
    const response = await fetch("/manage/slicing", {
      cache: "no-store",
      signal: AbortSignal.any([lifetime.signal, AbortSignal.timeout(8000)]),
    });
    const rows: Worker[] = await response.json();
    if (!response.ok || !Array.isArray(rows)) throw Error();
    allWorkers.value = rows.filter(
      (w) =>
        /^[0-9a-f]{32}$/.test(w.node) && (!props.library || w.reslice === true),
    );
    if (props.library && !choice.value && models.value.length)
      choice.value =
        "model/" +
        (models.value.find((x) => x === originalModel) ?? models.value[0]);
  } catch {
    allWorkers.value = [];
    selected.value = "";
    error.value = "暂时无法读取切片配置，请重试。";
  } finally {
    loading.value = false;
  }
}
function release(cancel = false) {
  const path = remote.value;
  remote.value = "";
  if (path && (cancel || !persistent))
    void fetch(path + "/cancel", {
      method: "POST",
      keepalive: true,
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: "{}",
    }).catch(() => {});
}
function reset(cancel = false) {
  controller?.abort();
  release(cancel);
  persistent = false;
  if (url.value) URL.revokeObjectURL(url.value);
  url.value = "";
  output.value = undefined;
  if (previewPhase.value) emit("preview");
  previewPhase.value = undefined;
  info.value = undefined;
  runningOn.value = "";
  attempts.value = progress.value = 0;
  phase.value = "input";
  error.value = "";
}
function newId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
}
async function digest(blob: Blob) {
  // LAN dashboards often run on HTTP without Web Crypto. Read bounded
  // chunks so the fallback yields to the UI, even on a mobile browser.
  let bytes: Uint8Array;
  if (crypto.subtle) {
    bytes = new Uint8Array(
      await crypto.subtle.digest("SHA-256", await blob.arrayBuffer()),
    );
  } else {
    const hash = sha256.create();
    const chunk = 512 * 1024;
    for (let offset = 0; offset < blob.size; offset += chunk) {
      hash.update(
        new Uint8Array(await blob.slice(offset, offset + chunk).arrayBuffer()),
      );
    }
    bytes = hash.digest();
  }
  return Array.from(bytes, (x) => x.toString(16).padStart(2, "0")).join("");
}
// Fetch only the selected result from its original worker. The verified
// download remains usable even when the optional path preview fails.
async function fetchPreview(
  path: string,
  result: Result,
  name: string,
  signal: AbortSignal,
) {
  previewPhase.value = "loading";
  try {
    const options = {
      cache: "no-store" as const,
      signal: AbortSignal.any([signal, AbortSignal.timeout(45000)]),
    };
    const reply = await fetch(path + "/preview", options);
    if (!reply.ok) throw Error();
    const meta: PreviewInfo = await reply.json();
    if (
      !meta.paths ||
      meta.sha256 !== result.sha256 ||
      meta.size !== result.size ||
      meta.plate !== result.plate
    )
      throw Error();
    const paths = await fetch(path + "/preview/paths", options);
    if (!paths.ok) throw Error();
    const motion = await paths.blob();
    if (!motion.size || motion.size > 40 * 1024 ** 2) throw Error();
    if (signal.aborted || remote.value !== path) return;
    emit("preview", { info: { ...meta, filename: name }, motion });
    previewPhase.value = "ready";
  } catch {
    if (!signal.aborted && remote.value === path)
      previewPhase.value = "unavailable";
  } finally {
    if (remote.value === path) release();
  }
}
function parameters(target: Worker) {
  const params = new URLSearchParams({
    provider: target.provider,
    model: model.value,
    format: props.library ? "mesh" : isStl.value ? "stl" : "3mf",
    plate: isStl.value ? "1" : String(plate.value),
  });
  if (isStl.value || props.library) {
    params.set("diameter", diameter.value);
    params.set("bed", bed.value);
    if (props.library) params.set("material", material.value);
    else params.set("color", color.value.slice(1).toUpperCase());
  }
  return params;
}
watch([plate, bed, diameter, material, color, file, model, selected, () => props.library],
  () => savedDraft.value = false);
async function saveDraft() {
  const target = worker.value;
  const input = props.library ?? file.value;
  if (!studioReady.value || !input || !target || !enabled.value || saving.value) return;
  saving.value = true;
  error.value = "";
  const id = newId(), params = parameters(target);
  try {
    const sha = "sha256" in input ? input.sha256 : await digest(input);
    const current = () => studioReady.value && input === (props.library ?? file.value)
      && !!worker.value && key(worker.value) === key(target)
      && params.toString() === parameters(worker.value).toString();
    if (!current()) return;
    // A missing save receipt never causes a second upload. The immutable
    // draft is visible through the same progress API after a route change.
    for (const delay of [0, 500, 1600]) {
      if (delay) await new Promise((resolve) => setTimeout(resolve, delay));
      if (lifetime.signal.aborted || !current()) return;
      const signal = AbortSignal.any([lifetime.signal, AbortSignal.timeout(delay ? 4500 : 145000)]);
      const response = await (delay
        ? fetch("/manage/compute/jobs/" + id, { cache: "no-store", signal })
        : fetch("/manage/studio/drafts/" + id + "?" + params, {
            method: "POST", cache: "no-store", signal,
            headers: { "X-Labtender": "manage", "X-Labtender-Filename": encodeURIComponent(input.name),
              "Content-Type": "sha256" in input ? "application/json" : "application/octet-stream" },
            body: "sha256" in input ? JSON.stringify({ sha256: sha }) : input,
          })).catch(() => null);
      if (!response || response.status >= 500 || response.status === 408 ||
          (delay && response.status === 404)) continue;
      if (!response.ok) break;
      const data = await response.json().catch(() => null);
      if (!data) continue;
      if (data.id !== id || !data.studio || data.phase !== "saved" || data.inputSha256 !== sha) break;
      savedDraft.value = current();
      return;
    }
    throw Error();
  } catch {
    error.value = "未能确认保存结果，请在任务中心核对。";
  } finally {
    saving.value = false;
  }
}
class IntegrityError extends Error {}
async function start(resume = false) {
  const target = worker.value,
    source = props.library ?? file.value;
  if (
    !target ||
    !source ||
    (resume && phase.value !== "interrupted") ||
    (!resume && (!enabled.value || phase.value !== "input"))
  )
    return;
  const c = (controller = new AbortController());
  error.value = "";
  const auto = target.node === "auto";
  if (!resume) {
    runningOn.value = "";
    attempts.value = progress.value = 0;
    persistent = studioReady.value;
    remote.value = auto || persistent
      ? "/manage/compute/jobs/" + newId()
      : (target.transport === "local"
          ? ""
          : "/manage/mesh/peer/" + target.node) +
        "/manage/slicing/jobs/" +
        newId();
  }
  const path = remote.value;
  const params = parameters(target);
  let post = !resume,
    readFailures = 0;
  const managed = auto || persistent;
  const ends = performance.now() + (managed ? 1240000 : 630000);
  try {
    phase.value = post ? "uploading" : "checking";
    const inputHash = "sha256" in source ? source.sha256 : await digest(source);
    const submit =
      props.library && !managed
        ? "/manage/files/reslice/" + path.split("/").pop()
        : path;
    while (!c.signal.aborted && performance.now() < ends) {
      let res: Response, data;
      try {
        res = await fetch(post ? submit + "?" + params.toString() : path, {
          method: post ? "POST" : "GET",
          cache: "no-store",
          ...(post
            ? {
                headers: {
                  "Content-Type": props.library
                    ? "application/json"
                    : "application/octet-stream",
                  "X-Labtender": "manage",
                  ...(persistent ? { "X-Labtender-Filename": encodeURIComponent(source.name), "X-Labtender-Studio": "1" } : {}),
                  ...(persistent && !auto ? { "X-Labtender-Worker": target.node } : {}),
                },
                body: "sha256" in source
                  ? JSON.stringify(
                      managed
                        ? { sha256: inputHash }
                        : { sha256: inputHash, node: target.node },
                    )
                  : source,
              }
            : {}),
          signal: AbortSignal.any([
            c.signal,
            AbortSignal.timeout(
              post ? (props.library ? 145000 : 95000) : 14000,
            ),
          ]),
        });
        if (res.status === 401 || res.status === 403) {
          logHealth("切片", "访问被拒绝 · HTTP " + res.status);
          remote.value = "";
          phase.value = "input";
          error.value = "当前没有切片权限，请检查工作室权限。";
          return;
        }
        if ([408, 500, 502, 503, 504].includes(res.status)) {
          logHealth("切片", "读取任务失败 · HTTP " + res.status);
          void res.body?.cancel().catch(() => {});
          throw Error();
        }
        // A dropped body after receiving headers is also an unknown receipt.
        data = await res.json();
      } catch {
        if (c.signal.aborted) return;
        // Even if the submit response is lost, only query the original ID.
        // Never resend the model or treat an ambiguous receipt as a new job.
        post = false;
        if (++readFailures > 2) throw Error();
        logHealth("切片", "正在核对原任务进度");
        phase.value = "reconnecting";
        await new Promise((resolve) => setTimeout(resolve, readFailures * 750));
        continue;
      }
      readFailures = 0;
      if (c.signal.aborted) return;
      if (!res.ok || data.phase === "failed" || data.phase === "cancelled") {
        if (res.status >= 500) throw Error();
        phase.value = "input";
        error.value =
          data.detail || data.message || "切片任务已失效，请检查文件后重试。";
        release();
        return;
      }
      if (
        !data.id ||
        data.id !== path.split("/").pop() ||
        data.inputSha256 !== inputHash
      )
        throw new IntegrityError();
      if (managed) {
        persistent = data.studio === true;
        runningOn.value = data.worker || "";
        attempts.value = data.attempts || 0;
        progress.value = data.progress || 0;
      }
      if (data.phase === "ready") {
        const result: Result = data.result;
        if (
          !result ||
          !/^[a-f0-9]{64}$/.test(result.sha256) ||
          !Number.isSafeInteger(result.size) ||
          result.size < 1 ||
          result.size > maxFile ||
          result.plate !== Number(params.get("plate"))
        )
          throw new IntegrityError();
        phase.value = "retrieving";
        const reply = await fetch(path + "/download", {
          cache: "no-store",
          signal: AbortSignal.any([c.signal, AbortSignal.timeout(65000)]),
        });
        if (!reply.ok) throw Error();
        const blob = await reply.blob();
        if (c.signal.aborted) return;
        if (!blob.size || blob.size !== result.size) throw new IntegrityError();
        const outputHash = await digest(blob);
        if (outputHash !== result.sha256) throw new IntegrityError();
        if (c.signal.aborted) return;
        const base = source.name
          .replace(/(?:\.gcode)?\.(3mf|stl)$/i, "")
          .slice(0, 75);
        const stem = props.library
          ? base + "-" + params.get("model") + "-" + diameter.value + "mm"
          : base;
        output.value = new File([blob], stem + ".gcode.3mf", {
          type: "application/octet-stream",
        });
        info.value = result;
        url.value = URL.createObjectURL(output.value);
        phase.value = "ready";
        if (props.library && result.preview === true) {
          void fetchPreview(path, result, output.value.name, c.signal);
        } else {
          if (props.library && result.preview === false)
            previewPhase.value = "unavailable";
          release();
        }
        return;
      }
      post = false;
      phase.value = [
        "waiting",
        "sending",
        "retrying",
        "reconnecting",
        "checking",
        "verifying",
        "retrieving",
      ].includes(data.phase)
        ? data.phase
        : "slicing";
      await new Promise((r) => setTimeout(r, 900));
    }
    if (!c.signal.aborted) throw Error();
  } catch (e) {
    if (c.signal.aborted) return;
    if (e instanceof IntegrityError) {
      phase.value = "input";
      error.value = "模型、盘号或切片文件校验不一致，已停止取回。请重新切片。";
      release();
      return;
    }
    phase.value = "interrupted";
    error.value = "暂时未取回结果。重新查询只读取原任务，不会重复切片。";
  }
}
function review() {
  if (!output.value || !info.value) return;
  const { sha256: sha, plate } = info.value;
  if (props.library) {
    if (targetDevice.value)
      emit("resliced", targetDevice.value.id, {
        file: output.value,
        sha,
        plate,
      });
  } else emit("ready", output.value, sha, plate);
}
onMounted(load);
onBeforeUnmount(() => {
  lifetime.abort();
  reset();
});
</script>

<template>
  <div class="slicing grid min-w-0 pb-5">
    <template v-if="phase === 'input'">
      <label class="plate" v-if="library"
        >目标打印机
        <NativeSelect v-model="choice" aria-label="重切目标打印机">
          <optgroup v-if="printers.length" label="工作室打印机">
            <option v-for="d in printers" :key="d.id" :value="d.id">
              {{ d.name }}
            </option>
          </optgroup>
          <optgroup v-if="models.length" label="仅导出切片">
            <option v-for="m in models" :key="m" :value="'model/' + m">
              Bambu Lab {{ m }} · 仅导出
            </option>
          </optgroup>
        </NativeSelect>
      </label>
      <div v-if="!workers.length" class="row host-label justify-between">
        <b>切片配置</b>
        <Button
          variant="link"
          size="inline"
          class="lookup"
          :disabled="loading"
          @click="load"
        >
          <RefreshCw :class="{ spin: loading }" />重新查找
        </Button>
      </div>
      <div
        v-if="loading && !workers.length"
        role="status"
        class="empty grid gap-2 bg-muted rounded-lg px-4.5 py-6 justify-items-center text-center"
      >
        正在读取切片配置…
      </div>
      <div
        v-else-if="!workers.length"
        class="empty grid gap-2 bg-muted rounded-lg px-4.5 py-6 justify-items-center text-center"
      >
        <Monitor /><b>暂时无法为 {{ model || "此模型" }} 切片</b>
        <p>
          <template v-if="!library && !saved"
            >可以先保存到文件库，稍后再切片。</template
          >
        </p>
        <details>
          <summary class="cursor-pointer">如何启用切片</summary>
          <p>
            在装有 Bambu Studio 的电脑上，打开「设置 → 工作室 → 本机 →
            主机插件」启用切片，再与当前主机配对。{{
              library ? "重切需要支持网格的新版插件。" : ""
            }}
          </p>
        </details>
      </div>
      <template v-else>
        <details class="advanced text-xs text-muted-foreground">
          <summary class="cursor-pointer">
            高级设置{{
              selected && selected !== "auto" && automatic
                ? " · 已指定切片主机"
                : ""
            }}
          </summary>
          <div
            class="host-pick mt-2 relative text-accent-foreground flex items-center"
          >
            <Monitor />
            <NativeSelect v-model="selected" aria-label="切片主机">
              <option v-if="automatic" value="auto">
                自动选择 · 按空闲资源分配
              </option>
              <option v-for="w in workers" :key="key(w)" :value="key(w)">
                {{ w.name }} · {{ via(w)
                }}{{
                  w.busy
                    ? " · 忙碌"
                    : w.compute
                      ? " · CPU " + w.compute.cpu + "%"
                      : ""
                }}
              </option>
            </NativeSelect>
            <ChevronDown />
          </div>
          <p v-if="selected === 'auto'" class="hint">
            按机型、喷嘴和主机负载匹配。模型仅发送给已配对或本机启用的切片插件。
          </p>
          <p v-else-if="worker?.busy" class="hint">
            这台主机正在切片，请换一台或稍后重新查找。
          </p>
          <Button variant="link" size="inline" :disabled="loading" @click="load"
            ><RefreshCw :class="{ spin: loading }" />重新查找</Button
          >
        </details>
        <p v-if="worker?.busy" class="hint">
          切片服务繁忙，请稍后重试或在高级设置中调整。
        </p>
        <template v-if="library || (file && isStl)">
          <div class="pair grid grid-cols-2 gap-3">
            <label
              >喷嘴直径<NativeSelect v-model="diameter" aria-label="喷嘴直径">
                <option
                  v-for="p in profiles"
                  :key="p.diameter"
                  :value="p.diameter"
                >
                  {{ p.diameter }} mm
                </option>
              </NativeSelect></label
            >
            <label
              >打印板<NativeSelect v-model="bed" aria-label="打印板">
                <option value="textured">纹理 PEI</option>
                <option value="smooth">光面 PEI</option>
              </NativeSelect></label
            >
          </div>
          <label v-if="library" class="plate"
            >耗材
            <NativeSelect v-model="material" aria-label="重切耗材">
              <option value="source">保留耗材编号和颜色</option>
              <option value="basic">全部改为 PLA Basic，保留原色</option>
            </NativeSelect>
          </label>
          <label v-else class="filament"
            ><span>耗材颜色</span
            ><input v-model="color" type="color" aria-label="耗材颜色" /><b
              >PLA Basic</b
            ><span>{{ color.toUpperCase() }}</span></label
          >
          <p class="hint">
            {{ profile?.quality }} 官方预设。{{
              library
                ? "沿用原盘排布，重建工艺，不沿用局部层高和自定义指令。"
                : "单件自动排布。"
            }}{{
              known && Number(diameter) !== known
                ? "所选喷嘴与当前设备不同。"
                : ""
            }}
          </p>
        </template>
        <template v-else-if="file">
          <label class="plate"
            >打印盘<Input
              type="number"
              min="1"
              max="9999"
              v-model.number="plate"
          /></label>
          <p class="hint">
            保留工程中的机型、材料、喷嘴、打印板和排布。机型不符时会停止切片。
          </p>
        </template>
        <p class="hint">仅提交可信模型。切片不会加入队列或开印。</p>
      </template>
    </template>
    <div
      v-else
      class="processing grid gap-2 bg-muted rounded-lg px-4.5 py-6 justify-items-center text-center min-w-0 wrap-anywhere"
      role="status"
    >
      <CheckCircle2 v-if="phase === 'ready'" /><Layers3
        v-else-if="phase === 'interrupted'"
      /><LoaderCircle v-else class="spin" />
      <b>{{ note[phase] }}</b>
      <span>{{ library?.name || file?.name }}</span>
      <details
        v-if="runningOn || worker?.node !== 'auto'"
        class="text-xs text-muted-foreground"
      >
        <summary class="cursor-pointer">执行详情</summary>
        {{ runningOn || worker?.name
        }}{{ attempts > 1 ? " · 第 " + attempts + " 次" : "" }}
      </details>
      <progress
        v-if="selected === 'auto' && busy"
        aria-label="切片阶段进度"
        max="100"
        :value="progress || undefined"
      ></progress>
      <span v-if="library"
        >{{ model }} · {{ diameter }} mm ·
        {{ bed === "textured" ? "纹理 PEI" : "光面 PEI" }}</span
      >
      <span v-if="info"
        >{{ info.grams != null ? info.grams + " g · " : ""
        }}{{ info.seconds ? Math.ceil(info.seconds / 60) + " 分钟 · " : "" }}第
        {{ info.plate }} 盘</span
      >
      <span v-if="previewPhase === 'loading'">正在读取新切片预览…</span>
      <span v-else-if="previewPhase === 'unavailable'" class="hint"
        >新切片暂时无法预览，可下载后在 Bambu Studio 查看。</span
      >
      <Button
        variant="link"
        size="inline"
        v-else-if="previewPhase === 'ready'"
        class="lookup view-result"
        @click="emit('compare')"
      >
        <Layers3 />查看新切片
      </Button>
      <a v-if="output" :href="url" :download="output.name"
        ><Download />下载切片</a
      >
      <p v-if="info?.warning" class="hint">
        切片软件返回警告，请在 Bambu Studio 中核实后再使用。
      </p>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <div class="actions flex justify-end items-center gap-2.5 pt-1.5">
      <Button v-if="saving" variant="secondary" disabled><LoaderCircle class="animate-spin" />保存中</Button>
      <template v-else-if="busy">
        <Button variant="secondary" @click="reset(true)">取消切片</Button>
        <Button v-if="persistent" variant="outline" @click="emit('close')">在后台继续</Button>
      </template>
      <Button variant="secondary" v-else-if="output" @click="reset()"
        >重新切片</Button
      >
      <Button variant="secondary" v-else @click="emit('close')">
        {{ saved ? "完成" : "取消" }}
      </Button>
      <Button v-if="studioReady && phase === 'input' && worker?.node === 'auto'"
        variant="outline" :disabled="!enabled || savedDraft" @click="saveDraft">
        <Save />{{ savedDraft ? "已存到任务中心" : "保存草稿" }}
      </Button>
      <Button
        v-if="phase === 'input' && (library || workers.length)"
        class="primary"
        :disabled="!enabled"
        @click="start()"
      >
        <Layers3 />开始切片
      </Button>
      <Button
        v-else-if="phase === 'interrupted'"
        class="primary"
        @click="start(true)"
      >
        重新查询
      </Button>
      <Button
        v-else-if="output && info && targetDevice"
        :disabled="offline"
        class="primary"
        @click="review"
      >
        查看并核对
      </Button>
    </div>
  </div>
</template>
<style scoped>
.slicing {
  gap: 13px;
}
.slicing > * {
  min-width: 0;
}
.host-label {
  margin-bottom: -6px;
}
.processing progress {
  accent-color: var(--accent-foreground);
  width: min(100%, 280px);
  height: 8px;
}
.processing a,
.actions button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  font-weight: 600;
}
.processing a {
  color: var(--accent-foreground);
}
.lookup {
  flex: none;
  font-size: 13px;
  min-height: 32px;
}
.lookup svg,
.processing a svg {
  width: 15px;
  height: 15px;
}
.empty,
.processing {
  line-height: 1.6;
}
@container (min-width: 906px) {
  .lookup.view-result {
    display: none;
  }
}
.processing {
  min-height: 185px;
  align-content: center;
}
.processing > svg,
.empty > svg {
  width: 30px;
  height: 30px;
  color: var(--accent-foreground);
}
.processing > span,
.empty p,
.hint {
  font-size: 13px;
  color: var(--muted-foreground);
  margin: 0;
  line-height: 1.55;
}
.host-pick svg {
  width: 17px;
  height: 17px;
  position: absolute;
  pointer-events: none;
  left: 13px;
}
.host-pick svg:last-child {
  left: auto;
  right: 13px;
  color: var(--muted-foreground);
}
select,
input[type="number"] {
  width: 100%;
  min-width: 0;
  font: inherit;
  font-size: 14px;
  color: var(--foreground);
  border: 1px solid var(--input);
  border-radius: 11px;
  padding: 10px 12px;
  min-height: 42px;
  background: var(--card);
}
.host-pick select {
  appearance: none;
  padding-inline: 39px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.pair label,
.plate {
  font-weight: 600;
  display: grid;
  gap: 6px;
  min-width: 0;
}
.filament {
  display: flex;
  gap: 9px;
  align-items: center;
  flex-wrap: wrap;
}
.filament span:last-child {
  color: var(--muted-foreground);
  font-size: 13px;
}
.filament input {
  border: 1px solid var(--input);
  background: var(--card);
  padding: 2px;
  width: 32px;
  height: 32px;
  border-radius: 50%;
  cursor: pointer;
  overflow: hidden;
}
.filament input::-webkit-color-swatch-wrapper {
  padding: 0;
}
.filament input::-webkit-color-swatch {
  border: none;
  border-radius: 50%;
}
.actions {
  flex-wrap: wrap;
}
.actions button {
  min-height: 42px;
  padding-inline: 15px;
}
@media (max-width: 480px) {
  .actions {
    gap: 6px;
  }
  .actions button {
    padding-inline: 10px;
  }
}
.actions button svg {
  width: 17px;
  height: 17px;
}
[role="alert"] {
  font-size: 13px;
  padding: 10px 12px;
  border-radius: 10px;
  color: var(--warning);
  background: var(--warning-soft);
  margin: 0;
}
</style>
