<script setup lang="ts">
defineProps<{ openFrame?: boolean }>();
</script>
<template>
  <svg viewBox="0 0 180 154" aria-hidden="true">
    <defs>
      <linearGradient
        :id="openFrame ? 'steel' : 'graphite'"
        x1="0"
        x2="1"
        y1="0"
        y2="1"
      >
        <stop :stop-color="openFrame ? '#f6f8f9' : '#515d66'" />
        <stop offset="1" :stop-color="openFrame ? '#aab7bf' : '#222d34'" />
      </linearGradient>
    </defs>
    <ellipse cx="92" cy="139" rx="73" ry="9" fill="#243a39" opacity=".10" />
    <g v-if="openFrame" stroke-linejoin="round">
      <path
        d="M44 109V23Q44 17 50 17H135Q141 17 141 23V109"
        fill="none"
        stroke="#7c8b95"
        stroke-width="12"
      />
      <path
        d="M41 108V22Q41 16 47 16H132Q138 16 138 22V108"
        fill="none"
        stroke="#d5dfe3"
        stroke-width="10"
      />
      <path d="M39 105V22M135 22V105" stroke="#667580" stroke-width="3" />
      <path d="M25 111L45 94H139L158 111V132H25Z" fill="#98a6b1" />
      <rect x="20" y="112" width="137" height="23" rx="5" fill="url(#steel)" />
      <path d="M32 109L51 88H127L145 109V115H32Z" fill="#35434a" />
      <path d="M33 109L51 88H127L144 109Z" fill="#9a885d" />
      <rect x="23" y="49" width="132" height="11" rx="3" fill="#56636b" />
      <path d="M28 52H150" stroke="#c7d0d8" stroke-width="3" />
      <path
        d="M83 48C83 0 151 -21 147 52"
        stroke="#687981"
        stroke-width="3"
        fill="none"
      />
      <rect x="68" y="40" width="33" height="36" rx="6" fill="url(#steel)" />
      <rect x="73" y="47" width="23" height="21" rx="4" fill="#364148" />
      <circle
        cx="84.5"
        cy="57.5"
        r="7"
        stroke="#82919a"
        stroke-width="2"
        fill="#243137"
      />
      <path d="M80 76L85 83L90 76" fill="#735d32" />
      <rect x="125" y="115" width="27" height="17" rx="3" fill="#313c43" />
      <path d="M130 121H147M130 125H140" stroke="#a2dcbd" stroke-width="2" />
    </g>
    <g v-else>
      <path d="M31 20L54 8H149L130 20Z" fill="#808b93" />
      <path d="M130 20L149 8V122L130 138Z" fill="#273039" />
      <rect
        x="28"
        y="19"
        width="104"
        height="119"
        rx="4"
        fill="url(#graphite)"
      />
      <rect
        x="35"
        y="38"
        width="90"
        height="92"
        rx="2"
        stroke="#697780"
        fill="#142129"
      />
      <path d="M40 48H119V113H40Z" fill="#23353b" />
      <path
        d="M45 50H115M47 50V114M112 50V114"
        fill="none"
        stroke="#717e85"
        stroke-width="3"
      />
      <path d="M43 62H118" stroke="#869199" stroke-width="5" />
      <rect x="65" y="54" width="27" height="24" rx="4" fill="#55636c" />
      <circle cx="78" cy="66" r="7" fill="#19252d" />
      <path d="M43 111L55 96H104L116 111V115H43Z" fill="#9b916f" />
      <path d="M37 40H105L54 129H37Z" fill="#d9f4ff" opacity=".08" />
      <rect x="95" y="21" width="29" height="15" rx="2" fill="#0f1e24" />
      <path d="M99 26H119M99 30H109" stroke="#8fcfb7" stroke-width="2" />
      <path d="M37 28H57" stroke="#d0d9de" stroke-width="3" />
      <path d="M123 72V91" stroke="#99a4a9" stroke-width="4" />
    </g>
  </svg>
</template>
