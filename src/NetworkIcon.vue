<script setup lang="ts">
import { Activity } from "lucide-vue-next";
import PrinterArt from "./PrinterArt.vue";
import CncArt from "./CncArt.vue";
import PhotoArt from "./PhotoArt.vue";
import type { MappedDevice, Host } from "./topology";
const props = defineProps<{
  device?: MappedDevice;
  platform?: Host["platform"];
  relay?: boolean;
}>();
import { computed } from "vue";
const shape = computed(() => props.platform?.split(":")[0]);
const os = computed(() => props.platform?.split(":")[1]);
const color = computed(() =>
  os.value === "mac"
    ? "#117eaa"
    : os.value === "win"
      ? "#265bce"
      : os.value === "linux"
        ? "#ca541f"
        : "#647997",
);
</script>

<template>
  <svg v-if="relay" viewBox="0 0 60 60" fill="currentColor" aria-hidden="true">
    <circle
      v-for="i in 9"
      :key="i"
      :cx="14 + 16 * ((i - 1) % 3)"
      :cy="14 + 16 * Math.floor((i - 1) / 3)"
      r="6.4"
      :opacity="[4, 5, 6, 8].includes(i) ? 1 : 0.24"
    />
  </svg>
  <template v-else-if="device">
    <PrinterArt v-if="device.kind === '3d'" :open-frame="device.openFrame" />
    <PhotoArt v-else-if="device.kind === 'photo'" />
    <CncArt v-else-if="device.kind === 'cnc'" />
    <Activity class="sensor" v-else aria-hidden="true" />
  </template>
  <svg
    v-else
    viewBox="0 0 92 78"
    fill="none"
    aria-hidden="true"
    :data-host-icon="platform"
    stroke-linejoin="round"
  >
    <g v-if="shape === 'pi'">
      <path d="M7 45 39 17 84 31v7L51 67a5 5 0 0 1-5 1L7 54Z" fill="#106252" />
      <path
        d="M7 45 40 16a5 5 0 0 1 5-1l39 13-34 32a5 5 0 0 1-5 1L8 49q-3-1-1-4Z"
        fill="#22a374"
      />
      <path
        d="m39 19 21 6m-33 9 10 3 16-14M11 46l9 3 12-10m-3 14 13-12 22 7"
        stroke="#89d59a"
        stroke-width="1.6"
      />
      <path d="m13 39 24-22m-21 24 24-22" stroke="#293b44" stroke-width="4" />
      <path
        d="m13 37 24-22m-21 24 24-22"
        stroke="#ffd77a"
        stroke-width="2.2"
        stroke-dasharray="1.5 2"
      />
      <path d="m29 35 11-10 14 5v4L43 44l-14-5Z" fill="#162e43" />
      <path d="m29 35 11-10 14 5-11 10Z" fill="#34495c" />
      <path d="m28 47 5-5 7 2-5 6Zm13-25 4-4 7 2-4 4Z" fill="#26384b" />
      <g
        v-for="i in 2"
        :key="i"
        :transform="'translate(' + (i - 1) * 14 + ' ' + (1 - i) * 13 + ')'"
      >
        <path d="M43 40v15l15 5 11-10V35l-15-5Z" fill="#9cabb6" />
        <path d="m43 40 11-10 15 5-11 10Z" fill="#e3edf2" stroke="#b9cbd5" />
        <path d="M58 45v15l11-10V35Z" fill="#64768c" />
        <path d="m60 47 7-7m-7 13 7-7" stroke="#1f3047" stroke-width="3.5" />
      </g>
      <path d="m12 47 7-7 10 3v10l-7 7-10-4Z" fill="#879aae" />
      <path d="m12 47 7-7 10 3-7 7Z" fill="#dceaf2" />
      <path d="m14 51 6 2v4l-6-2Z" fill="#26394b" />
      <circle cx="39" cy="55" r="2.2" fill="#ffe694" />
    </g>
    <g v-else-if="shape === 'server'" transform="translate(5 0)">
      <g
        v-for="i in 2"
        :key="i"
        :transform="'translate(0 ' + (i - 1) * 24 + ')'"
      >
        <rect x="8" y="14" width="64" height="22" rx="5" fill="#324d69" />
        <rect x="9" y="12" width="62" height="20" rx="4" fill="#6685a5" />
        <rect x="15" y="18" width="30" height="8" rx="2" fill="#243856" />
        <path
          d="M21 20v4m5-4v4m5-4v4m5-4v4"
          stroke="#9bafc7"
          stroke-width="2"
        />
        <circle cx="55" cy="22" r="2.6" fill="#bbffda" />
        <circle cx="63" cy="22" r="2.6" fill="#f9cd76" />
      </g>
    </g>
    <g v-else-if="shape === 'laptop' || shape === 'desktop'">
      <path
        v-if="shape === 'desktop'"
        d="M39 50h14l2 14 10 3v4H27v-4l10-3Z"
        fill="#8fa6bc"
      />
      <rect x="9" y="8" width="74" height="49" rx="6" fill="#253955" />
      <rect x="13" y="12" width="66" height="40" rx="3" :fill="color" />
      <path d="M13 41 43 12h23L25 52h-9q-3 0-3-3Z" fill="white" opacity=".14" />
      <g v-if="shape === 'laptop'">
        <path d="M9 54h74l8 11q0 5-6 5H7q-6 0-6-5Z" fill="#657f99" />
        <path d="M9 54h74l8 11H1Z" fill="#ceddeb" />
        <path d="M15 56h62l3 5H12Z" fill="#7d96ae" />
        <path d="M37 62h18l2 3H35Z" fill="#a1b8cc" />
      </g>
    </g>
    <rect v-else x="17" y="10" width="58" height="58" rx="15" :fill="color" />
    <g
      :transform="
        shape === 'pi' || shape === 'server'
          ? 'translate(72 54) scale(.8)'
          : shape === 'unknown'
            ? 'translate(46 39) scale(1.38)'
            : 'translate(46 32)'
      "
    >
      <circle
        v-if="shape === 'pi' || shape === 'server'"
        r="21"
        :fill="color"
        stroke="white"
        stroke-width="3"
      />
      <path
        v-if="os === 'win'"
        fill="white"
        d="M-14-11-2-13V-1H-14ZM0-13 14-15V-1H0ZM-14 1H-2V13L-14 11ZM0 1H14V15L0 13Z"
      />
      <g v-else-if="os === 'mac'">
        <rect x="-15" y="-15" width="30" height="30" rx="5" fill="#80d7ff" />
        <path d="M3-15h7q5 0 5 5v20q0 5-5 5H2L0 3h-5Z" fill="#f5fbff" />
        <path
          d="M-8-7v4M8-7v4M-10 5Q0 13 10 5"
          stroke="#183353"
          stroke-width="2.3"
          stroke-linecap="round"
        />
      </g>
      <g v-else-if="os === 'linux'">
        <path
          d="M-9-6q0-11 9-11t9 11Q18 8 12 13H-12Q-18 8-9-6"
          fill="#18283c"
        />
        <ellipse cy="6" rx="9" ry="10" fill="white" />
        <ellipse
          v-for="x in [-3, 3]"
          :key="x"
          :cx="x"
          cy="-8"
          rx="2.5"
          ry="3.5"
          fill="white"
        />
        <path
          d="M-6-4 0-7 6-4 0 0ZM-14 14-8 9-3 16ZM14 14 8 9 3 16Z"
          fill="#ffce44"
        />
      </g>
      <path
        v-else
        d="M-8-7C-8-18 10-17 8-6Q8-3 0 2V5M0 11v1"
        stroke="white"
        stroke-width="4"
        stroke-linecap="round"
      />
    </g>
  </svg>
</template>
