<script setup lang="ts">
import { NativeSelect } from "@/components/ui/native-select";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { RefreshCw, Upload, FileCheck2, ChevronRight, X } from "@lucide/vue";
import { date } from "./taskDetails";
import { manager } from "./studioRequest";
import { address, scopedId } from "./mesh";
const emit = defineEmits<{ close: []; linked: [] }>();
type Run = {
  record: number;
  printer: string;
  task: string;
  first: number;
  ended: number;
  revision: string;
  model: string;
  sha256: string | null;
  plate: number | null;
  conflict: string;
  removed: boolean;
  automatic: boolean;
  note: string;
};
type Slice = {
  sha256: string;
  name: string;
  aliases: string[];
  plates: number[];
  size: number;
};
type Match = {
  token: string;
  name: string;
  model: string;
  sha256: string;
  plates: number[];
};
type Peer = { node: string; name: string };
type List = { rows: Run[]; files: Slice[]; peers: Peer[]; partial: boolean };
const dialog = ref<HTMLDialogElement>(),
  source = ref(""),
  peers = ref<Peer[]>([]),
  list = ref<List>(),
  record = ref<number>(),
  search = ref(""),
  preview = ref<Match>(),
  plate = ref<number>(),
  busy = ref(""),
  error = ref(""),
  message = ref("");
const lifetime = new AbortController();
const base = computed(
  () =>
    (source.value ? address(scopedId(source.value, "owner")).base : "") +
    "/manage/history-links",
);
const run = computed(() =>
  list.value?.rows.find((r) => r.record === record.value),
);
const selected = computed(() => ({
  record: run.value?.record,
  revision: run.value?.revision,
}));
const files = computed(() => {
  const target = run.value;
  if (!target) return [];
  const candidate = target.task.toLowerCase().replace(/\.gcode\.3mf$/, "");
  const prefix = /-r[a-f0-9]{12}-([a-f0-9]{8})$/.exec(candidate)?.[1];
  const score = (f: Slice) => {
    const names = [f.name, ...f.aliases].map((n) => n.toLowerCase());
    if (
      ![...names, f.sha256].some((n) =>
        n.includes(search.value.trim().toLowerCase()),
      )
    )
      return -1;
    if (target.sha256) return target.sha256 === f.sha256 ? 3 : -1;
    if (prefix && f.sha256.startsWith(prefix)) return 2;
    return names.some((n) => n.replace(/\.gcode\.3mf$/, "") === candidate)
      ? 1
      : 0;
  };
  return (list.value?.files || [])
    .map((f) => ({ f, score: score(f) }))
    .filter((f) => f.score >= 0)
    .sort((a, b) => b.score - a.score);
});
function reset() {
  preview.value = undefined;
  plate.value = undefined;
  error.value = "";
  search.value = "";
}
async function load(preserve = false) {
  if (busy.value) return;
  if (!preserve) message.value = "";
  reset();
  list.value = undefined;
  busy.value = "正在查找缺少原件的历史任务…";
  try {
    const data = await manager<List>(base.value, lifetime.signal);
    if (!Array.isArray(data.rows) || !Array.isArray(data.files))
      throw Error("无法读取历史记录");
    if (!source.value) peers.value = data.peers;
    list.value = data;
    record.value = data.rows[0]?.record;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = "";
  }
}
async function inspect(file: File | string) {
  if (!run.value || busy.value) return;
  error.value = message.value = "";
  busy.value = "正在核对摘要、机型和盘号…";
  try {
    const url =
      typeof file === "string"
        ? "/inspect"
        : "/upload?" +
          new URLSearchParams({
            record: String(run.value.record),
            revision: run.value.revision,
          });
    const match = await manager<Match>(
      base.value + url,
      lifetime.signal,
      typeof file === "string" ? { ...selected.value, sha256: file } : file,
    );
    if (!match.token || !match.plates?.length || !match.sha256)
      throw Error("无法确认原件");
    preview.value = match;
    plate.value = match.plates.length === 1 ? match.plates[0] : undefined;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = "";
  }
}
function upload(e: Event) {
  const field = e.target as HTMLInputElement;
  const file = field.files?.[0];
  field.value = "";
  if (file) void inspect(file);
}
async function link() {
  if (!preview.value || !plate.value || !run.value || busy.value) return;
  error.value = "";
  busy.value = "正在保存关联…";
  const { token, sha256 } = preview.value;
  try {
    const result = await manager<{
      linked: boolean;
      record: number;
      sha256: string;
      plate: number;
    }>(base.value + "/confirm", lifetime.signal, {
      ...selected.value,
      token,
      sha256,
      plate: plate.value,
      confirm: true,
    });
    if (
      !result.linked ||
      result.record !== record.value ||
      result.sha256 !== sha256 ||
      result.plate !== plate.value
    )
      throw Error("未能确认关联结果，请刷新历史记录。");
    message.value = "已关联第 " + plate.value + " 盘，战报将在分析完成后刷新。";
    emit("linked");
    busy.value = "";
    await load(true);
  } catch (e) {
    error.value = (e as Error).message;
    preview.value = undefined;
  } finally {
    busy.value = "";
  }
}
onMounted(() => {
  dialog.value?.showModal();
  void load();
});
onBeforeUnmount(() => {
  lifetime.abort();
  dialog.value?.close();
});
</script>
<template>
  <dialog
    ref="dialog"
    aria-label="关联历史切片"
    @close="emit('close')"
    @click.self="dialog?.close()"
  >
    <div class="frame">
      <header>
        <h2>关联历史切片</h2>
        <Button
          variant="ghost"
          size="icon"
          class="icon"
          aria-label="关闭关联"
          @click="dialog?.close()"
        >
          <X />
        </Button>
      </header>
      <div class="body">
        <p>
          按主机列出所有已完成、缺少原件的历史任务。完整摘要、机型和盘号都匹配时会自动关联。手动补录只更新归档和统计，保留原打印记录。
        </p>
        <div class="row">
          <NativeSelect
            v-model="source"
            aria-label="历史任务主机"
            :disabled="!!busy"
            @change="load()"
          >
            <option value="">本机</option>
            <option v-for="p in peers" :key="p.node" :value="p.node">
              {{ p.name }}
            </option>
          </NativeSelect>
          <Button
            variant="link"
            size="inline"
            @click="load()"
            :disabled="!!busy"
            class="link"
          >
            <RefreshCw />刷新
          </Button>
        </div>
        <p v-if="message" class="success" role="status">{{ message }}</p>
        <p role="alert" v-if="error">{{ error }}</p>
        <p v-if="busy" role="status">{{ busy }}</p>
        <template v-if="list">
          <p v-if="!list.rows.length">这台主机没有待关联的历史任务。</p>
          <template v-else-if="run">
            <label
              >待关联 · {{ list.rows.length }} 盘
              <NativeSelect
                :disabled="!!busy"
                v-model="record"
                @change="
                  reset();
                  message = '';
                "
              >
                <option
                  v-for="r in list.rows"
                  :key="r.record"
                  :value="r.record"
                >
                  #{{ r.record }} · {{ r.printer }} · {{ date(r.first) }} ·
                  {{ r.task }}
                </option>
              </NativeSelect>
            </label>
            <div class="record rounded-lg p-3.5 mx-0 my-3.5 bg-muted">
              <b>{{ run.task || "未命名任务" }}</b>
              <p>
                {{ run.printer }} · {{ date(run.first) }} 开始{{
                  run.plate ? " · 第 " + run.plate + " 盘" : ""
                }}
              </p>
              <code v-if="run.sha256">SHA-256 {{ run.sha256 }}</code>
              <p v-if="run.conflict" role="alert">{{ run.conflict }}</p>
              <p v-else>
                {{
                  run.removed
                    ? "此前已移除归档，需手动核对。"
                    : run.note ||
                      (run.automatic
                        ? "等待可验证的原切片。"
                        : "缺少完整传输凭据，请核实原文件。")
                }}
              </p>
            </div>
            <template v-if="!run.conflict">
              <div
                v-if="preview"
                class="review rounded-lg p-3.5 mt-3.5 border border-border bg-card"
              >
                <b class="row"><FileCheck2 />{{ preview.name }}</b>
                <code>SHA-256 {{ preview.sha256 }}</code>
                <label
                  >{{ preview.model }} · 打印盘
                  <NativeSelect v-model="plate" :disabled="!!busy">
                    <option disabled :value="undefined">请选择原打印盘</option>
                    <option v-for="n in preview.plates" :key="n" :value="n">
                      第 {{ n }} 盘
                    </option>
                  </NativeSelect>
                </label>
                <p>请核实这是当时使用的切片和盘号。核对结果保留 3 分钟。</p>
                <div class="row">
                  <Button
                    variant="link"
                    size="inline"
                    :disabled="!!busy"
                    class="link"
                    @click="reset()"
                  >
                    重新选择
                  </Button>
                  <Button
                    :disabled="!!busy || !plate"
                    class="primary"
                    @click="link"
                  >
                    确认关联并补算
                  </Button>
                </div>
              </div>
              <template v-else>
                <div class="row">
                  <b>从文件库选择</b>
                  <label class="upload"
                    ><Upload />上传原切片<input
                      type="file"
                      accept=".3mf"
                      :disabled="!!busy"
                      @change="upload"
                  /></label>
                </div>
                <p>
                  文件名和短摘要只能提示候选。{{
                    source ? "此处列出所选主机的切片。" : ""
                  }}{{ list.partial ? "部分来源不可用。" : "" }}
                </p>
                <Input
                  type="search"
                  :disabled="!!busy"
                  aria-label="搜索切片"
                  v-model="search"
                  placeholder="搜索文件名或 SHA-256"
                />
                <div class="files overflow-auto">
                  <button
                    v-for="{ f, score } in files.slice(0, 80)"
                    :key="f.sha256"
                    :disabled="!!busy"
                    @click="inspect(f.sha256)"
                  >
                    <span
                      >{{ f.name
                      }}<small
                        ><b v-if="score"
                          >{{ score === 3 ? "完整摘要一致" : "候选" }} · </b
                        >{{ f.sha256.slice(0, 12) }}… ·
                        {{ (f.size / 1048576).toFixed(2) }} MiB ·
                        {{ f.plates.length }} 盘</small
                      ></span
                    ><ChevronRight />
                  </button>
                  <p v-if="!files.length">未找到匹配切片，可上传原始 3MF。</p>
                  <p v-if="files.length > 80">显示前 80 项，可搜索缩小范围。</p>
                </div>
              </template>
            </template>
          </template>
        </template>
      </div>
    </div>
  </dialog>
</template>
<style scoped>
@import "./ledgerDialog.css";
.link,
.upload,
.files button {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--accent-foreground);
  font-weight: 560;
}
.upload {
  cursor: pointer;
  position: relative;
  font-size: 13px;
}
.upload input {
  position: absolute;
  inset: 0;
  opacity: 0;
  cursor: pointer;
  width: 100%;
}
.upload:focus-within {
  outline: 2px solid var(--accent-foreground);
}
.row select {
  width: auto;
  max-width: 72%;
}
.row {
  justify-content: space-between;
  flex-wrap: wrap;
}
.record p,
.review p {
  margin: 6px 0;
}
code,
small {
  display: block;
  font-size: 12px;
  color: var(--muted-foreground);
  overflow-wrap: anywhere;
}
.review .row:first-child {
  justify-content: start;
  flex-wrap: nowrap;
}
.review code {
  margin: 8px 0;
}
.files {
  max-height: 31dvh;
}
.files button {
  width: 100%;
  justify-content: space-between;
  padding: 10px 4px;
  border-bottom: 1px solid var(--hairline);
  color: var(--foreground);
  font-weight: 500;
}
.files button:hover {
  background: var(--muted);
}
.files b {
  color: var(--success);
}
</style>
