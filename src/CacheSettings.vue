<script lang="ts">
export type CacheStats = { used: number; limitMiB: number; originals: number };
</script>
<script setup lang="ts">
import { computed, ref } from "vue";
import { HardDrive, X } from "lucide-vue-next";
import { bytes } from "./fileLibrary";
const props = defineProps<{ stats: CacheStats }>();
const emit = defineEmits<{ changed: [] }>();
const modal = ref<HTMLDialogElement>();
const limit = ref(0),
  saving = ref(false),
  error = ref("");
const capacity = computed(() => props.stats.limitMiB * 1024 ** 2);
const label = computed(() =>
  props.stats.limitMiB % 1024
    ? props.stats.limitMiB + " MiB"
    : props.stats.limitMiB / 1024 + " GiB",
);
function open() {
  limit.value = props.stats.limitMiB;
  error.value = "";
  modal.value?.showModal();
}
async function save() {
  if (saving.value) return;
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
    <button
      class="icon"
      aria-label="本机缓存"
      :title="'本机缓存 · ' + bytes(stats.used) + ' / ' + label"
      @click="open"
    >
      <HardDrive />
    </button>
    <dialog
      ref="modal"
      aria-labelledby="cache-title"
      @cancel="saving && $event.preventDefault()"
    >
      <form @submit.prevent="save">
        <header>
          <h2 id="cache-title">本机缓存</h2>
          <button
            class="icon"
            type="button"
            aria-label="关闭"
            :disabled="saving"
            @click="modal?.close()"
          >
            <X />
          </button>
        </header>
        <section>
          <div>
            <strong>{{ bytes(stats.used) }} / {{ label }}</strong
            ><span>{{ stats.originals }} 份原件</span>
          </div>
          <progress :value="stats.used" :max="capacity" aria-label="缓存占用" />
          <p>
            这台主机上的浏览器共用缩略图和 3D
            预览。下载或新建任务时才缓存共享原件。断开连接或解除配对后，已缓存的内容仍可使用。
          </p>
        </section>
        <label
          >容量上限（MiB）<input
            v-model.number="limit"
            type="number"
            required
            min="1"
            max="65536"
            step="1"
            :disabled="saving"
        /></label>
        <p :class="{ warn: limit * 1024 ** 2 < stats.used }">
          超过上限会自动清理最久未用的缓存。本机归档和队列不受影响。
        </p>
        <p role="alert" v-if="error">{{ error }}</p>
        <footer>
          <button type="button" :disabled="saving" @click="modal?.close()">
            取消
          </button>
          <button class="apply" :disabled="saving || limit === stats.limitMiB">
            {{ saving ? "保存中…" : "保存" }}
          </button>
        </footer>
      </form>
    </dialog>
  </div>
</template>
<style scoped>
.cache-settings > .icon {
  border: 1px solid var(--line);
  background: var(--card);
  box-shadow: var(--elevation);
}
.cache-settings > .icon:hover {
  background: var(--accent-soft);
}
dialog {
  width: min(430px, calc(100% - 28px));
  border: 1px solid var(--line);
  border-radius: 20px;
  background: var(--card);
  color: var(--ink);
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
  background: var(--panel);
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
  background: var(--line);
  margin: 12px 0;
  accent-color: var(--accent);
}
progress::-webkit-progress-bar {
  background: var(--line);
}
progress::-webkit-progress-value {
  background: var(--accent);
  border-radius: inherit;
}
progress::-moz-progress-bar {
  background: var(--accent);
  border-radius: inherit;
}
p,
span {
  font-size: 13px;
  color: var(--sub);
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
  border: 1px solid var(--field-line);
  border-radius: 9px;
  padding: 9px;
}
.warn,
[role="alert"] {
  color: var(--alert);
}
footer {
  margin-top: 20px;
  justify-content: flex-end;
}
footer button {
  background: var(--panel);
  border-radius: 10px;
  padding: 10px 18px;
}
.apply {
  background: var(--button);
  color: var(--button-ink);
}
</style>
