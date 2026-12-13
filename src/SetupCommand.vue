<script setup lang="ts">
import { Check, Copy } from "lucide-vue-next";
import { onUnmounted, ref, watch } from "vue";

const props = defineProps<{ text: string; label: string }>();
const code = ref<HTMLElement>();
const status = ref("");
let timer: number | undefined;
function clear() {
  clearTimeout(timer);
  status.value = "";
}
watch(() => props.text, clear);
onUnmounted(clear);
async function copy() {
  const value = props.text;
  clear();
  let success = false;
  try {
    await navigator.clipboard.writeText(value);
    success = true;
  } catch {
    // LAN HTTP often lacks the secure-context Clipboard API.
    if (value !== props.text || !code.value) return;
    const selection = window.getSelection();
    selection?.selectAllChildren(code.value);
    try {
      success = document.execCommand("copy");
    } catch {
      /* keep the manual selection */
    }
    if (success) selection?.removeAllRanges();
  }
  if (value !== props.text) return;
  status.value = success ? "已复制" : "请手动复制";
  timer = window.setTimeout(clear, 3000);
}
</script>

<template>
  <div class="snippet">
    <code ref="code" dir="ltr">{{ text }}</code>
    <button type="button" :aria-label="'复制' + label" @click="copy">
      <component :is="status === '已复制' ? Check : Copy" aria-hidden="true" />
      <span aria-live="polite">{{ status || "复制" }}</span>
    </button>
  </div>
</template>

<style scoped>
.snippet {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  min-width: 0;
  background: var(--panel);
  border: 1px solid var(--line);
  padding: 8px 9px 8px 14px;
  border-radius: 11px;
}
code {
  min-width: 0;
  flex: 1;
  align-self: center;
  padding: 4px 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  user-select: all;
  font:
    12px/1.65 ui-monospace,
    "SFMono-Regular",
    Consolas,
    monospace;
}
button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  padding: 7px;
  border-radius: 7px;
  font-size: 12px;
  line-height: 1.4;
  font-weight: 600;
  color: var(--accent);
  flex: none;
}
button:hover {
  background: var(--accent-soft);
}
button svg {
  width: 14px;
  height: 14px;
}
@media (max-width: 540px) {
  .snippet {
    display: grid;
    gap: 0;
    padding: 6px 10px;
  }
  button {
    justify-self: end;
    min-height: 34px;
  }
}
</style>
