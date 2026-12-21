<script lang="ts">
export type CacheStats = { used: number; limitMiB: number; originals: number };
</script>
<script setup lang="ts">
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { computed, ref, onBeforeUnmount } from "vue";
import {
  HardDrive,
  X,
  Boxes,
  CloudDownload,
  DatabaseBackup,
  Camera,
  ListOrdered,
  Clock3,
} from "@lucide/vue";
import { bytes } from "./fileLibrary";
const props = defineProps<{ stats?: CacheStats }>();
const emit = defineEmits<{ changed: [] }>();
const modal = ref<HTMLDialogElement>();
const limit = ref(0),
  saving = ref(false),
  error = ref("");
type Bucket = { count: number; used: number };
type Storage = {
  disk?: { total: number; free: number };
  cache?: CacheStats & Bucket;
  archive?: Bucket;
  queue?: Bucket;
  temporary?: Bucket;
  photos?: Bucket;
  replicas?: Bucket & { files: number; limit: number };
};
const detail = ref<Storage>();
const stats = computed(() => (detail.value ? detail.value.cache : props.stats));
const reading = ref(false);
const capacity = computed(() => (stats.value?.limitMiB ?? 0) * 1024 ** 2);
const label = computed(() => {
  const m = stats.value?.limitMiB ?? 0;
  return m % 1024 ? m + " MiB" : m / 1024 + " GiB";
});
const groups = computed(() => [
  {
    title: "本机归档",
    icon: Boxes,
    data: detail.value?.archive,
    unit: "个原件",
  },
  {
    title: "仅队列持有",
    icon: ListOrdered,
    data: detail.value?.queue,
    unit: "个原件",
  },
  {
    title: "远程缓存",
    icon: CloudDownload,
    data: stats.value,
    unit: "项",
    count: detail.value?.cache?.count,
    caption: stats.value && stats.value.originals + " 份原件",
  },
  {
    title: "容灾副本",
    icon: DatabaseBackup,
    data: detail.value?.replicas,
    unit: "个版本",
    caption: detail.value?.replicas && detail.value.replicas.files + " 个 3MF",
  },
  { title: "清床照片", icon: Camera, data: detail.value?.photos, unit: "张" },
  {
    title: "临时上传",
    icon: Clock3,
    data: detail.value?.temporary,
    unit: "个文件",
    caption: "内存",
  },
]);
let controller: AbortController | undefined;
onBeforeUnmount(() => controller?.abort());
async function open() {
  controller?.abort();
  const session = (controller = new AbortController());
  detail.value = undefined;
  limit.value = props.stats?.limitMiB ?? 2048;
  error.value = "";
  reading.value = true;
  modal.value?.showModal();
  try {
    const req = await fetch("/manage/files/storage", {
      cache: "no-store",
      signal: AbortSignal.any([session.signal, AbortSignal.timeout(7000)]),
    });
    if (!req.ok) throw Error();
    const row: Storage = await req.json();
    if (session.signal.aborted) return;
    detail.value = row;
    if (row.cache) limit.value = row.cache.limitMiB;
  } catch {
    if (!session.signal.aborted) error.value = "部分用量暂时无法读取";
  } finally {
    if (!session.signal.aborted) reading.value = false;
  }
}
async function save() {
  if (saving.value || !stats.value || reading.value) return;
  saving.value = true;
  try {
    const res = await fetch("/manage/files/cache", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify({ limitMiB: limit.value }),
    });
    if (!res.ok) throw Error();
    modal.value?.close();
    emit("changed");
  } catch {
    error.value = "无法保存缓存设置，请重试";
  } finally {
    saving.value = false;
  }
}
</script>
<template>
  <div class="cache-settings">
    <Button
      variant="ghost"
      size="icon"
      class="icon"
      aria-label="存储管理"
      title="存储管理"
      @click="open"
    >
      <HardDrive /><b>存储管理</b>
    </Button>
    <dialog
      ref="modal"
      aria-labelledby="cache-title"
      @cancel="saving && $event.preventDefault()"
    >
      <form @submit.prevent="save">
        <header>
          <h2 id="cache-title">存储管理</h2>
          <Button
            variant="ghost"
            size="icon"
            class="icon"
            type="button"
            aria-label="关闭"
            :disabled="saving"
            @click="modal?.close()"
          >
            <X />
          </Button>
        </header>
        <div class="drive flex items-center gap-2.5 tabular-nums">
          <span>本机磁盘剩余空间</span>
          <strong v-if="detail?.disk"
            >{{ bytes(detail.disk.free) }}
            <span>/ {{ bytes(detail.disk.total) }}</span></strong
          >
          <span v-else>{{ reading ? "读取中…" : "未知" }}</span>
        </div>
        <div class="records grid gap-3 my-4 border-b border-b-hairline pb-3.5">
          <div
            v-for="row in groups"
            :key="row.title"
            class="record flex items-center gap-2.5 tabular-nums"
          >
            <component :is="row.icon" aria-hidden="true" />
            <div>
              <b>{{ row.title }}</b>
              <span v-if="row.data">
                <template v-if="'count' in row.data"
                  >{{ row.data.count }} {{ row.unit
                  }}{{ row.caption ? " · " : "" }}</template
                >{{ row.caption }}
              </span>
            </div>
            <strong>{{
              row.data ? bytes(row.data.used) : reading ? "…" : "未知"
            }}</strong>
          </div>
        </div>
        <p>
          归档、队列与临时上传按内容依次去重。照片含回收站，副本按实际占用统计，含保留版本和传输中的文件。
        </p>
        <Card as="section" size="panel" v-if="stats">
          <div>
            <strong>远程缓存</strong
            ><span>{{ bytes(stats.used) }} / {{ label }}</span>
          </div>
          <progress :value="stats.used" :max="capacity" aria-label="缓存占用" />
          <label
            >容量上限（MiB）<Input
              v-model.number="limit"
              type="number"
              required
              min="1"
              max="65536"
              step="1"
              :disabled="saving || reading"
          /></label>
          <p :class="{ warn: limit * 1024 ** 2 < stats.used }">
            默认 2
            GiB，仅限制远程缓存。超过上限会先清理最久未使用的共享预览和缓存原件。归档、队列、容灾副本和清床照片不参与淘汰。
          </p>
        </Card>
        <p v-else-if="!reading" class="warn">缓存容量暂不可编辑</p>
        <p role="alert" v-if="error">{{ error }}</p>
        <footer>
          <Button
            variant="secondary"
            type="button"
            :disabled="saving"
            @click="modal?.close()"
          >
            取消
          </Button>
          <Button
            type="submit"
            class="apply"
            :disabled="!stats || reading || saving || limit === stats.limitMiB"
          >
            {{ saving ? "保存中…" : "保存" }}
          </Button>
        </footer>
      </form>
    </dialog>
  </div>
</template>
<style scoped>
.cache-settings > .icon {
  border: 1px solid var(--border);
  background: var(--card);
  box-shadow: var(--elevation);
}
.cache-settings > .icon:hover {
  background: var(--accent);
}
dialog {
  width: min(520px, calc(100% - 28px));
  border: 1px solid var(--border);
  border-radius: 20px;
  background: var(--card);
  color: var(--foreground);
  padding: 0;
  box-shadow: 0 18px 68px #0a203533;
}
dialog::backdrop {
  background: #0e1c3759;
  backdrop-filter: blur(4px);
}
form {
  padding: 20px;
}
header,
section div,
label,
footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
}
h2 {
  font-size: 18px;
  margin: 0;
}
section {
  margin: 16px 0;
  background: var(--muted);
  padding: 14px;
  border-radius: 12px;
}
progress {
  display: block;
  width: 100%;
  appearance: none;
  height: 6px;
  border: 0;
  border-radius: 8px;
  overflow: hidden;
  background: var(--border);
  margin: 12px 0;
  accent-color: var(--accent-foreground);
}
progress::-webkit-progress-bar {
  background: var(--border);
}
progress::-webkit-progress-value {
  background: var(--accent-foreground);
  border-radius: inherit;
}
progress::-moz-progress-bar {
  background: var(--accent-foreground);
  border-radius: inherit;
}
p,
span {
  font-size: 13px;
  color: var(--muted-foreground);
  line-height: 1.65;
}
p {
  margin: 9px 0 0;
}
input {
  min-width: 0;
  width: 92px;
  background: var(--card);
  color: inherit;
  border: 1px solid var(--input);
  border-radius: 9px;
  padding: 9px;
}
.warn,
[role="alert"] {
  color: var(--warning);
}
footer {
  margin-top: 20px;
  justify-content: flex-end;
}
footer button {
  background: var(--muted);
  border-radius: 10px;
  padding: 10px 18px;
}
.apply {
  background: var(--primary);
  color: var(--primary-foreground);
}
.cache-settings > .icon {
  border-radius: 999px;
  width: auto;
  gap: 7px;
  padding-inline: 12px;
  display: flex;
  align-items: center;
  color: var(--muted-foreground);
  font-size: 13px;
}
.cache-settings > .icon b {
  font-weight: 600;
}
.drive {
  justify-content: space-between;
  border-bottom: 1px solid var(--hairline);
  padding: 18px 0 14px;
  flex-wrap: wrap;
}
.drive strong {
  font-size: 17px;
}
.record {
  font-size: 14px;
}
.record svg {
  color: var(--accent-foreground);
  width: 16px;
  height: 16px;
  flex: none;
}
.record div {
  display: flex;
  gap: 6px 12px;
  align-items: baseline;
  flex-wrap: wrap;
}
.record span {
  font-size: 12px;
  line-height: 1.2;
}
.record strong {
  margin-left: auto;
  white-space: nowrap;
}
@media (max-width: 560px) {
  .cache-settings > .icon b {
    display: none;
  }
  .cache-settings > .icon {
    width: 36px;
    padding: 0;
  }
  .record div {
    flex-direction: column;
    gap: 2px;
  }
  form {
    padding: 15px;
  }
  .records {
    gap: 10px;
  }
}
</style>
