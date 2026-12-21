<script setup lang="ts">
import { computed, ref } from "vue";
import { Activity, Cloud, CloudOff, X } from "@lucide/vue";
import { Button } from "@/components/ui/button";

const props = defineProps<{
  note: string;
  label?: string;
  scope: string;
  warning?: boolean;
  showLabel?: boolean;
}>();
const dialog = ref<HTMLDialogElement>();
const open = ref(false);
const stale = computed(() =>
  /快照|上次|未同步|中断|离线|不完整|未返回/.test(props.note),
);
const summary = computed(
  () =>
    props.label ||
    (stale.value
      ? /快照|上次/.test(props.note)
        ? "快照"
        : "待同步"
      : "更新中"),
);
</script>
<template>
  <span class="sync-slot">
    <button
      type="button"
      class="sync-chip"
      :class="{ warn: warning || stale, expanded: showLabel }"
      :style="{ visibility: note || open ? 'visible' : 'hidden' }"
      :aria-label="scope + '同步详情 · ' + (note ? summary : '已更新')"
      aria-haspopup="dialog"
      @click="
        dialog?.showModal();
        open = true;
      "
    >
      <component :is="stale ? CloudOff : warning ? Activity : Cloud" />
      <span>{{ note ? summary : "已更新" }}</span>
    </button>

    <dialog
      ref="dialog"
      class="sync-popup"
      :aria-label="scope + '同步详情'"
      @close="open = false"
      @click.self="dialog?.close()"
    >
      <div v-if="open" class="p-5">
        <div class="flex items-center gap-2">
          <Activity class="text-primary" />
          <strong class="text-base">{{ scope }}同步详情</strong>
          <Button
            class="ml-auto"
            variant="ghost"
            size="icon"
            aria-label="关闭同步详情"
            @click="dialog?.close()"
            ><X
          /></Button>
        </div>
        <div class="mt-3 rounded-xl bg-muted px-4">
          <div
            class="sync-line"
            v-for="(line, i) in (note || '后台更新已结束').split(' · ')"
            :key="i"
          >
            {{ line }}
          </div>
        </div>
        <slot v-if="note" />
      </div>
    </dialog>
  </span>
</template>
<style scoped>
.sync-slot {
  display: inline-flex;
  flex: none;
  vertical-align: middle;
}
.sync-slot .sync-chip {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  width: 5.25rem;
  height: 1.65rem;
  border-radius: 999px;
  background: color-mix(in srgb, var(--primary) 10%, var(--card));
  color: var(--primary);
  font: 600 0.75rem/1 system-ui;
  white-space: nowrap;
  padding: 0;
  cursor: pointer;
  border: 0;
}
.sync-chip svg {
  width: 14px;
  height: 14px;
}
.sync-slot .sync-chip.warn {
  color: var(--warning);
  background: color-mix(in srgb, var(--warning) 10%, transparent);
}
.sync-chip:hover,
.sync-chip:focus-visible {
  outline: 2px solid currentColor;
  outline-offset: 2px;
}
.sync-popup {
  margin: auto;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 18px;
  background: var(--card);
  color: var(--foreground);
  width: min(23rem, 92vw);
  box-shadow: 0 16px 56px #10235330;
  font-size: 0.875rem;
  text-align: left;
  white-space: normal;
  font-weight: 400;
  line-height: 1.5;
}
.sync-popup::backdrop {
  background: #0f1d375c;
  backdrop-filter: blur(3px);
}
.sync-line {
  padding-block: 0.75rem;
  font-variant-numeric: tabular-nums;
}
.sync-line + .sync-line {
  border-top: 1px solid var(--border);
}
@media (max-width: 640px) {
  .sync-slot .sync-chip {
    font-size: 0.68rem;
    gap: 3px;
  }
  .sync-slot .sync-chip {
    width: 2rem;
    height: 1.8rem;
  }
  .sync-chip span {
    display: none;
  }
  .printer-head .sync-chip {
    width: 5rem;
  }
  .printer-head .sync-chip span {
    display: inline;
  }
}
.sync-slot .sync-chip.expanded {
  width: auto;
  padding-inline: 0.7rem;
}
.sync-chip.expanded span {
  display: inline;
}
</style>
