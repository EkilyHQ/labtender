<script setup lang="ts">
import FileArt from "./FileArt.vue";
import type { PrintFile } from "./fileLibrary";
import MaterialSample from "./MaterialSample.vue";
import ChatSpool from "./ChatSpool.vue";
import { computed } from "vue";
import { ChevronRight, FileBox, Spool, Printer } from "@lucide/vue";
import PrinterArt from "./PrinterArt.vue";
import PhotoArt from "./PhotoArt.vue";
import CncArt from "./CncArt.vue";
import type { Device } from "./devices";
import type { LinkCard } from "./chat";
const props = defineProps<{
  card: LinkCard;
  device?: Device;
  label: string;
  selecting?: boolean;
  cover?: {
    file: PrintFile;
    base: string;
    plate: number;
    unavailable: Set<string>;
  };
}>();
const quantity = computed(() => {
  if (!props.selecting || props.card.type !== "material") return "";
  const t = props.device?.materials?.find((t) => t.label === props.card.key);
  if (!props.device?.online) return "快照";
  const n = t?.remaining;
  return n != null && n >= 0 && n <= 100 ? "余量 " + n + "%" : "余量未知";
});
const meta = computed(() => {
  const { type, label, key } = props.card;
  const parts = label.split(" · ");
  const d = props.device;
  const name = d?.name;
  const host = d?.meshHost;
  const source = name && label.endsWith(" · " + name) ? name : undefined;
  const short = source ? label.slice(0, -source.length - 3) : label;
  if (type === "file")
    return {
      title: label,
      sub: label.match(/\.([a-zA-Z0-9]{1,10})$/)?.[1]?.toUpperCase() || "文件",
      icon: FileBox,
    };
  if (type === "task")
    return {
      title: source ? short : parts[0],
      sub: source || parts.slice(1).join(" · ") || name,
      icon: FileBox,
    };
  if (type === "device")
    return {
      title: parts[0],
      sub: parts.slice(1).join(" · ") || host || d?.model,
      icon: Printer,
    };
  const clean = short.replace(/ · #[a-f0-9]{6}(?= · |$)/i, "");
  const slot = /^(roll|source|ribbon):/.test(key) ? clean.split(" · ")[0] : key;
  const text = clean.startsWith(slot + " · ")
    ? clean.slice(slot.length + 3)
    : clean;
  const fields = text.split(" · ");
  const title = source
    ? text
    : fields.slice(0, fields.length > 2 ? 2 : 1).join(" · ");
  return {
    title,
    sub: [slot, source || fields.slice(title.split(" · ").length).join(" · ")]
      .filter(Boolean)
      .join(" · "),
    icon: Spool,
  };
});
</script>
<template>
  <button
    class="reference resource-tile"
    :data-type="card.type"
    :aria-label="label + ' · ' + card.label"
    :title="card.label"
  >
    <span class="art">
      <component
        v-if="card.type === 'device' && device"
        :is="
          device.kind === 'photo'
            ? PhotoArt
            : device.kind === 'cnc'
              ? CncArt
              : PrinterArt
        "
        :open-frame="device.openFrame"
      />
      <FileArt
        v-else-if="cover"
        v-bind="cover"
        :use="cover.file.uses[0]"
        memory
      /><MaterialSample
        v-else-if="
          card.type === 'material' && /^(source|roll|ribbon):/.test(card.key)
        "
        :ribbon="
          card.key.startsWith('ribbon:') || card.label.startsWith('色带 · ')
        "
        :color="card.label.match(/#([0-9a-f]{6})/i)?.[1]"
      /><ChatSpool
        v-else-if="card.type === 'material'"
        :label="card.label"
      /><component v-else :is="meta.icon" :stroke-width="1.65" />
    </span>
    <span class="body">
      <span class="kicker"
        >{{ quantity || label }}
        <span v-if="card.type === 'task'">#{{ card.key }}</span>
        <span
          class="presence"
          v-if="card.type === 'device' && device"
          :class="{ online: device.online }"
          >{{ device.online ? "在线" : "离线" }}</span
        ></span
      >
      <strong>{{ meta.title }}</strong>
      <span v-if="meta.sub" class="context-line">{{ meta.sub }}</span> </span
    ><ChevronRight class="chev" />
  </button>
</template>
<style scoped src="./resourceTile.css"></style>
<style scoped>
button.reference {
  --tone: var(--primary);
  display: flex;
  gap: 12px;
  width: 360px;
  max-width: 100%;
  height: 114px;
  overflow: hidden;
  cursor: pointer;
}
button.reference.choice {
  width: 100%;
  height: 104px;
}
.art img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}
[data-type="material"] .art {
  background: transparent;
}
.art {
  flex: none;
  width: 54px;
  height: 54px;
  display: grid;
  place-items: center;
  border-radius: 15px;
  color: var(--tone);
  background: color-mix(in srgb, var(--tone) 12%, var(--card));
}
.art svg {
  width: 29px;
  height: 29px;
}
[data-type="device"] .art svg:not(.lucide) {
  width: 48px;
  height: 48px;
}
.art .thread-spool {
  width: 48px;
  height: 48px;
}
.body {
  grid-template-columns: minmax(0, 1fr);
  white-space: normal;
  flex: 1;
  min-width: 0;
  display: grid;
  gap: 3px;
}
.kicker,
.context-line {
  font-size: 12px;
  line-height: 1.45;
  color: var(--muted-foreground);
  overflow-wrap: anywhere;
}
.kicker {
  display: flex;
  gap: 8px;
  align-items: center;
  font-weight: 600;
  color: color-mix(in srgb, var(--tone) 84%, var(--foreground));
}
.kicker span {
  color: var(--muted-foreground);
  font-size: 11px;
  font-weight: 500;
}
.presence:before {
  content: "";
  display: inline-block;
  width: 6px;
  height: 6px;
  background: currentColor;
  border-radius: 50%;
  margin: 0 5px 1px 0;
}
.presence.online:before {
  background: #12aa81;
}
strong,
.context-line {
  min-width: 0;
  white-space: normal;
  overflow-wrap: anywhere;
}
strong,
.context-line {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
strong {
  font-size: 14px;
  line-height: 1.4;
  overflow-wrap: anywhere;
  font-weight: 650;
}
.chev {
  width: 16px;
  color: var(--muted-foreground);
  flex: none;
}
@media (max-width: 600px) {
  button.reference {
    width: 100%;
    padding: 11px;
    gap: 9px;
  }
  .art {
    width: 38px;
    height: 38px;
    border-radius: 11px;
  }
  .art .thread-spool {
    width: 36px;
    height: 36px;
  }
  .art svg,
  [data-type="device"] .art svg:not(.lucide) {
    max-width: 90%;
    max-height: 90%;
  }
  .chev {
    display: none;
  }
}
</style>
