<script setup lang="ts">
import MachineArt from "./MachineArt.vue";
defineProps<{ openFrame?: boolean }>();
</script>
<template>
  <MachineArt v-slot="{ paint }">
    <g v-if="openFrame">
      <path
        d="M49 122V32Q49 22 58 22H151Q161 22 161 32V111"
        stroke="#788ca2"
        stroke-width="13"
      />
      <path
        d="M44 119V33Q44 24 53 24H146Q154 24 154 33V113"
        stroke="#bbc9d7"
        stroke-width="13"
      />
      <path
        d="M43 119V32Q43 23 52 23H145Q153 23 153 32V112"
        stroke="#f4f8ff"
        stroke-width="10"
      />
      <path d="M42 116V35M152 32V113" stroke="#4f6278" stroke-width="4" />
      <path d="M41 116V35M151 32V113" stroke="#acbaca" stroke-width="1.5" />
      <path
        d="M103 62C113 -7 166 -3 170 65"
        stroke="#576879"
        stroke-width="4"
      />
      <path
        d="M104 62C113 -6 165 -2 169 65"
        stroke="#97aabc"
        stroke-width="1.4"
      />
      <path d="M100 59C110 13 85 12 72 16" stroke="#bbc4d3" stroke-width="3" />
      <path d="M16 121L45 102H181L156 122Z" :fill="paint('edge')" />
      <path d="M153 121L181 102V119Q181 123 178 125L154 142Z" fill="#8193aa" />
      <path d="M23 132h123v13H23Z" fill="#233447" />
      <rect
        x="14"
        y="120"
        width="143"
        height="22"
        rx="5"
        :fill="paint('steel')"
        stroke="#9aabba"
        stroke-width="1.2"
      />
      <path d="M19 121h131" stroke="white" stroke-width="1.6" />
      <path d="M26 129h23m-23 4h14" stroke="#929fb2" stroke-width="1.8" />
      <path d="M28 115L54 93H138L150 115V121H28Z" fill="#35465c" />
      <path
        d="M29 114L54 93H137L149 114Z"
        :fill="paint('gold')"
        stroke="#9e7345"
      />
      <path
        d="M33 114h114M46 109l10-10m74 0 5 10"
        stroke="#fee6af"
        stroke-width="1.2"
      />
      <rect
        x="125"
        y="120"
        width="29"
        height="19"
        rx="3"
        fill="#15263a"
        stroke="#495b70"
        stroke-width="1.3"
      />
      <path d="M130 125h18m-18 5h9" stroke="#8dd8ff" stroke-width="2" />
      <rect
        x="19"
        y="54"
        width="160"
        height="14"
        rx="3"
        :fill="paint('body')"
      />
      <path d="M25 56h149M25 62h149" stroke="#aab9ca" stroke-width="2" />
      <rect x="31" y="54" width="22" height="15" rx="3" :fill="paint('side')" />
      <path d="M89 78h18l-7 10h-4z" fill="#5e6d7e" />
      <path d="M94 88h8l-4 5z" fill="#cc8941" />
      <rect x="81" y="42" width="39" height="41" rx="7" fill="#8295ab" />
      <rect
        x="79"
        y="42"
        width="36"
        height="41"
        rx="7"
        :fill="paint('steel')"
        stroke="#b9c7d6"
      />
      <rect x="83" y="48" width="28" height="26" rx="5" fill="#2c4056" />
      <circle
        cx="97"
        cy="61"
        r="9"
        fill="#15263c"
        stroke="#99acbf"
        stroke-width="1.6"
      />
      <circle cx="97" cy="61" r="4" fill="#48617e" />
      <path d="M91 78h11" stroke="#7f91a5" stroke-width="2" />
    </g>
    <g v-else>
      <path
        d="M33 27L66 11H166L138 27Z"
        fill="#8194a9"
        stroke="#8fa2b5"
        stroke-width="1.2"
      />
      <path d="M48 24L69 14H149L131 24Z" fill="#3c516a" />
      <path d="M70 15h75l-13 7H57Z" fill="#203448" />
      <path
        d="M132 28L166 11Q169 10 169 15V121Q169 126 165 128L137 145Z"
        :fill="paint('side')"
        stroke="#546377"
        stroke-width="1.4"
      />
      <path
        d="M147 38l15-8v85l-15 9Z"
        fill="#15273a"
        stroke="#617389"
        stroke-width="1.2"
      />
      <path d="M149 42l11-6v21l-11 25Z" fill="#aecde6" opacity=".17" />
      <path d="M149 130l12-7" stroke="#6f7e92" stroke-width="1.5" />
      <rect
        x="30"
        y="26"
        width="111"
        height="119"
        rx="6"
        :fill="paint('body')"
        stroke="#71859d"
        stroke-width="1.4"
      />
      <path d="M35 27H136" stroke="#aab9cd" stroke-width="1.5" />
      <path d="M39 37h18m-18 4h9" stroke="#d7e2ed" stroke-width="1.8" />
      <rect
        x="101"
        y="30"
        width="29"
        height="18"
        rx="2.5"
        fill="#0c1c2d"
        stroke="#516579"
      />
      <path
        d="M106 35h19m-19 4h10m-10 4h6"
        stroke="#84d8ff"
        stroke-width="1.6"
      />
      <rect
        x="37"
        y="51"
        width="94"
        height="85"
        rx="2"
        :fill="paint('window')"
        stroke="#0a1729"
        stroke-width="2"
      />
      <path d="M45 57h78" stroke="#cfe7f8" stroke-width="2" />
      <path d="M46 61v59m76-59v59" stroke="#8399af" stroke-width="2.2" />
      <path d="M42 71h084m-84 5h84" stroke="#788ea6" stroke-width="2.4" />
      <rect x="73" y="64" width="23" height="24" rx="4" :fill="paint('edge')" />
      <circle cx="84.5" cy="75" r="6.3" fill="#172d40" />
      <path d="M80 88h9l-4.5 5Z" fill="#f0b55c" />
      <path d="M44 116l13-15h53l14 15v5H44Z" fill="#73849c" />
      <path d="M44 116l13-15h53l14 15Z" :fill="paint('gold')" />
      <path
        d="M39 53h56l-44 81H39ZM106 53h9l-45 81h-8Z"
        fill="#d2f2ff"
        opacity=".09"
      />
      <path d="M133 83v19" stroke="#becee2" stroke-width="3" />
    </g>
  </MachineArt>
</template>
