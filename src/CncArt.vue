<script setup lang="ts">
import MachineArt from "./MachineArt.vue";
</script>
<template>
  <MachineArt v-slot="{ paint }">
    <path
      d="M17 48L46 23Q49 20 55 20H179L152 48Z"
      :fill="paint('edge')"
      stroke="#a0b4c9"
    />
    <path d="M31 44L53 25H166L147 44Z" fill="#1a2d43" />
    <path d="M38 42L56 28h102l-14 14Z" fill="#415b76" />
    <path d="M53 42l18-14h16L69 42Z" fill="#cde4f9" opacity=".24" />
    <path
      d="M150 48L179 20L183 24V115L152 142Z"
      :fill="paint('side')"
      stroke="#526076"
    />
    <path
      d="M163 57l13-12v55l-13 12Z"
      :fill="paint('window')"
      stroke="#687990"
      stroke-width="1.4"
    />
    <path d="M165 60l9-9v16l-9 21Z" fill="#aecde6" opacity=".16" />
    <rect
      x="14"
      y="46"
      width="142"
      height="97"
      rx="6"
      :fill="paint('body')"
      stroke="#8c9cb0"
      stroke-width="1.3"
    />
    <path d="M19 47h131" stroke="#bccad8" stroke-width="1.5" />
    <rect
      x="22"
      y="55"
      width="125"
      height="64"
      rx="3"
      :fill="paint('window')"
      stroke="#0c1729"
      stroke-width="2.5"
    />
    <path d="M32 65h105" stroke="#94a8ba" stroke-width="6" />
    <path d="M30 59h109" stroke="#d3e8fa" stroke-width="2" />
    <path d="M34 69v34m101-34v34" stroke="#728ba6" stroke-width="6.5" />
    <path d="M28 112l16-16h83l15 16v4H28Z" fill="#8395ac" />
    <path d="M40 110l9-13h75l9 13z" fill="#c7d5e4" />
    <path d="M59 110l6-10h38l6 10v3H59z" :fill="paint('gold')" />
    <rect x="68" y="56" width="32" height="30" rx="4" fill="#172b42" />
    <rect x="73" y="58" width="22" height="31" rx="3" :fill="paint('gold')" />
    <path d="M74 63h20m-20 4h20" stroke="#915c2d" stroke-width="1.4" />
    <path d="M76 89h16l-4 6h-8Z" fill="#a8b9cf" />
    <path d="M84 94v8" stroke="#fff" stroke-width="2.4" />
    <path
      d="M24 57h42l-40 60h-2ZM120 57h15l-37 60H83Z"
      fill="#dcf8ff"
      opacity=".1"
    />
    <path d="M25 130h22" stroke="#9aaec6" stroke-width="2" />
    <rect x="109" y="124" width="25" height="13" rx="2" fill="#0e2035" />
    <path d="M113 128h15m-15 4h8" stroke="#8ad5ff" stroke-width="1.6" />
    <circle cx="144" cy="130.5" r="4" fill="#e39549" stroke="#f3c17c" />
  </MachineArt>
</template>
