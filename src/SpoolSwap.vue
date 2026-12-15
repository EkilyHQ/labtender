<script setup lang="ts">
import { TriangleAlert } from "lucide-vue-next";
import { computed } from "vue";

import { colorName, type FilamentColor } from "./filamentColors";
type Slot = FilamentColor & { id: number; label: string; remaining?: number };
type Move = { row: FilamentColor & { tool: number }; slot: Slot };
const props = defineProps<{
  ams: Move;
  external: Move;
  bays: (Slot | undefined)[];
}>();
const number = computed(() => Math.floor(props.ams.slot.id / 4) + 1);
function paint(value?: FilamentColor) {
  return value?.color && /^[a-f\d]{6}$/i.test(value.color)
    ? "#" + value.color
    : undefined;
}

function level(slot?: Slot) {
  const n = slot?.remaining;
  return typeof n === "number" && Number.isFinite(n) && n >= 0 && n <= 100
    ? n
    : undefined;
}
function spool(
  slot: Slot | undefined,
  color: FilamentColor | undefined = slot,
) {
  const amount = level(slot);
  // Filament volume is proportional to the wound annulus, not the radius.
  const radius =
    amount == null
      ? undefined
      : Math.sqrt(0.32 ** 2 + ((1 - 0.32 ** 2) * amount) / 100);
  return {
    name: paint(color) ? colorName(color!) : "颜色未知",
    amount,
    style: {
      "--fil": paint(color),
      "--diameter": radius == null ? undefined : radius * 100 + "%",
    },
  };
}
const rolls = computed(() =>
  props.bays.map((slot) =>
    slot?.id !== props.ams.slot.id
      ? spool(slot)
      : spool(slot, props.external.row),
  ),
);
const outside = computed(() => spool(props.external.slot, props.ams.row));
const x = computed(() => 41 + 66 * (props.ams.slot.id % 4));
</script>

<template>
  <section class="feed-notice" aria-label="换料示意">
    <strong>
      <TriangleAlert :size="17" aria-hidden="true" />
      请对调这两卷耗材
    </strong>
    <div class="diagram" aria-live="polite">
      <svg class="routes" viewBox="0 0 400 54" fill="none" aria-hidden="true">
        <g :style="{ '--fil': paint(ams.row) }">
          <path
            :d="`M362 50 Q362 6 318 6 H${x + 32} Q${x - 10} 6 ${x - 10} 50`"
          />
          <path :d="`M${x - 15} 44 l5 6 5 -6`" />
        </g>
        <g :style="{ '--fil': paint(external.row) }">
          <path
            :d="`M${x + 10} 50 Q${x + 10} 22 ${x + 38} 22 H314 Q342 22 342 50`"
          />
          <path d="M337 44 l5 6 5 -6" />
        </g>
      </svg>
      <div class="housing">
        <div
          v-for="(roll, i) in rolls"
          :key="i"
          class="bay"
          :class="{ chosen: bays[i]?.id === ams.slot.id }"
          :title="roll.name"
          :style="roll.style"
          :data-level="roll.amount ?? 'unknown'"
        >
          <div v-if="roll.style['--fil']" class="spindle">
            <div v-if="roll.amount !== 0" class="winding"></div>
          </div>
          <span v-else>?</span>
        </div>
      </div>
      <div
        class="stand"
        :style="outside.style"
        :data-level="outside.amount ?? 'unknown'"
      >
        <div class="reel">
          <div class="well">
            <div v-if="outside.amount !== 0" class="coil"></div>
          </div>
          <div class="hub"></div>
        </div>
      </div>
      <div class="legend">
        <div
          v-for="(roll, i) in rolls"
          :key="i"
          :class="{ marked: bays[i]?.id === ams.slot.id }"
        >
          <b>{{ i + 1 }}</b> {{ roll.name === "颜色未知" ? "未知" : roll.name }}
          <span>{{ roll.amount == null ? "未知" : roll.amount + "%" }}</span>
        </div>
      </div>
      <div class="marked">
        {{ outside.name
        }}<span>{{
          outside.amount == null ? "未知" : outside.amount + "%"
        }}</span>
      </div>
      <div class="caption">
        AMS {{ number }} <span>喷嘴 {{ ams.row.tool + 1 }}</span>
      </div>
      <div class="caption">
        {{ external.slot.label }} <span>喷嘴 {{ external.row.tool + 1 }}</span>
      </div>
    </div>
    <div class="directions">
      <div v-for="{ slot, row } in [ams, external]" :key="slot.id">
        <i :style="{ background: paint(row) }"></i>将{{ colorName(row) }}装入
        {{ slot.label }}
      </div>
    </div>
    <div class="footnote">
      换料后核对槽位并重新检查。要保持当前装料，请重新切片。
    </div>
  </section>
</template>

<style scoped>
section.feed-notice {
  container-type: inline-size;
  margin-top: 14px;
  --warning-line: color-mix(in srgb, var(--alert) 30%, transparent);
  background: color-mix(in srgb, var(--amber) 55%, var(--card));
  border: 1px solid var(--warning-line);
  border-radius: 16px;
  padding: 13px 14px;
  color: var(--ink);
  font-size: 13px;
}
.caption,
.directions,
.directions div {
  display: flex;
  align-items: center;
}
strong {
  display: flex;
  align-items: center;
  gap: 7px;
  color: var(--alert);
  font-size: 14px;
}
.diagram {
  display: grid;
  grid-template-columns: 70% 24%;
  justify-content: space-between;
  align-items: center;
  text-align: center;
  font-size: 12px;
  margin: 10px 0 12px;
}
.routes {
  height: auto;
  aspect-ratio: 400 / 54;
  grid-column: 1/-1;
  width: 100%;
  stroke-width: 2.1;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.routes g {
  stroke: color-mix(in srgb, var(--fil) 70%, var(--ink));
}
.housing,
.stand {
  height: 21cqw;
  display: grid;
  position: relative;
  align-items: center;
}
.housing,
.legend {
  grid-template-columns: repeat(4, minmax(0, 1fr));
  padding-inline: 2cqw;
}
.housing {
  height: 21cqw;
  padding-block: 1.3cqw;
  border-radius: 3cqw;
  background: #182232;
  box-shadow:
    inset 0 0 0 1px #9babbe44,
    0 3px 8px #11264512;
}
.bay {
  display: grid;
  position: relative;
  height: 100%;
  margin: 0 0.5cqw;
  border-radius: 1.9cqw;
  place-items: center;
  background: #101927;
  color: #8799ad;
}
.bay.chosen {
  background: color-mix(in srgb, var(--fil) 9%, #111b2c);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--fil) 78%, white);
}
.spindle {
  width: 6.1cqw;
  height: 84%;
  position: relative;
  display: grid;
  place-items: center;
  background: linear-gradient(
    transparent 34%,
    #536175 34% 66%,
    transparent 66%
  );
}
.spindle:before,
.spindle:after {
  content: "";
  position: absolute;
  inset-block: 0;
  width: clamp(1.5px, 0.62cqw, 3px);
  border-radius: 0.25cqw;
  background: #cad5e3;
}
.spindle:before {
  left: 0;
}
.spindle:after {
  right: 0;
}
.winding {
  width: calc(100% - 1.2cqw);
  height: calc(var(--diameter, 72%) * 0.94);
  background:
    repeating-linear-gradient(90deg, #fff1 0 1px, transparent 1px 3px),
    var(--fil);
}
.stand {
  justify-items: center;
}
.reel,
.well,
.coil,
.hub {
  position: absolute;
  aspect-ratio: 1;
  border-radius: 50%;
  display: grid;
  place-items: center;
}
.reel {
  height: 96%;
  background: #182232;
  box-shadow:
    0 0 0 2px var(--card),
    0 0 0 3px color-mix(in srgb, var(--fil) 72%, var(--ink));
}
.reel:before {
  content: "";
  position: absolute;
  inset: 4%;
  background: repeating-conic-gradient(
    #a3b6cc 0deg 1.6deg,
    transparent 1.6deg 15deg
  );
  mask: radial-gradient(
    closest-side,
    transparent 91%,
    black 92% 99%,
    transparent 100%
  );
}
.well {
  width: 78%;
  background: #0b1422;
}
.coil {
  width: var(--diameter, 72%);
  background:
    repeating-radial-gradient(transparent 0 2px, #fff2 2px 3px), var(--fil);
}
.hub {
  width: 26%;
  background: #172333;
  box-shadow: inset 0 0 0 0.6cqw #c6d3e3;
}
.hub:after {
  content: "";
  position: absolute;
  inset: 34%;
  background: #788da4;
  border-radius: 50%;
}
[data-level="unknown"] :is(.winding, .coil) {
  background:
    repeating-linear-gradient(-45deg, #fff5 0 1.5px, transparent 1.5px 5px),
    var(--fil);
}
.legend {
  display: grid;
}
.legend,
.marked {
  align-self: start;
  margin-top: 2cqw;
  overflow-wrap: anywhere;
}
.legend .marked {
  margin: 0;
}
.legend b {
  font-size: 10px;
  font-weight: 600;
  opacity: 0.75;
}
.marked {
  color: var(--accent);
  font-weight: 650;
}
.legend span,
.marked span {
  display: block;
  font-variant-numeric: tabular-nums;
  color: var(--sub);
  font-size: 11px;
  margin-top: 2px;
  font-weight: 500;
}
.caption {
  justify-content: center;
  gap: 5px;
  margin-top: 10px;
  font-weight: 650;
  font-size: 12px;
}
.caption span {
  color: var(--sub);
  font-weight: 400;
  font-size: 11px;
}
.directions {
  gap: 6px 18px;
  flex-wrap: wrap;
  border-top: 1px solid var(--warning-line);
  padding-top: 10px;
  font-weight: 600;
}
.directions div {
  gap: 6px;
}
i {
  width: 11px;
  height: 11px;
  border-radius: 50%;
  box-shadow: inset 0 0 0 1px #0002;
}
.footnote {
  display: block;
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--sub);
}
@container (max-width:360px) {
  .caption {
    flex-direction: column;
    gap: 1px;
  }
  .legend b {
    display: block;
  }
  .diagram {
    font-size: 11px;
  }

  .legend div {
    line-height: 16px;
  }

  .directions {
    font-size: 12px;
  }
  strong {
    font-size: 13px;
  }
}
</style>
