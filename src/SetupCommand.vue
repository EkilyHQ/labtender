<script setup lang="ts">
import { Button } from "@/components/ui/button";
import { Check, Copy } from "@lucide/vue";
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
  <div
    class="snippet flex min-w-0 items-start gap-3 rounded-lg border border-border bg-muted py-2 pl-3.5 pr-2.5 max-[541px]:grid max-[541px]:gap-0 max-[541px]:px-2.5 max-[541px]:py-1.5"
  >
    <code
      class="min-w-0 flex-1 self-center select-all font-mono text-2xs leading-[1.65] whitespace-pre-wrap wrap-anywhere py-1"
      ref="code"
      dir="ltr"
      >{{ text }}</code
    >
    <Button
      variant="ghost"
      size="xs"
      class="min-h-8 gap-1.5 p-2 text-accent-foreground max-[541px]:justify-self-end max-[541px]:min-h-[34px] [&_svg]:size-3.5"
      type="button"
      :aria-label="'复制' + label"
      @click="copy"
    >
      <component :is="status === '已复制' ? Check : Copy" aria-hidden="true" />
      <span aria-live="polite">{{ status || "复制" }}</span>
    </Button>
  </div>
</template>
