<template>
  <!-- 无官方封面时使用分区色绘制海面与星轨，缩放时保持日轮位于画面右侧。 -->
  <svg viewBox="0 0 1440 240" class="absolute bottom-0 left-[80%] h-full w-auto max-w-none -translate-x-[77%] sm:left-[77%]" aria-hidden="true" focusable="false">
    <defs>
      <linearGradient id="edition-sky" x2="0" y2="1">
        <stop stop-color="var(--sd-card)" />
        <stop offset=".46" stop-color="var(--sd-ink-2)" stop-opacity=".27" />
        <stop offset=".98" stop-color="var(--sd-accent-ink)" />
      </linearGradient>
      <radialGradient id="edition-halo" cx=".77" cy=".83" r=".76" gradientTransform="translate(0 -.83) scale(1 2)">
        <stop stop-color="var(--sd-ink)" />
        <stop offset=".09" stop-color="var(--sd-accent-ink)" />
        <stop offset=".31" stop-color="var(--sd-accent)" stop-opacity=".45" />
        <stop offset=".7" stop-color="var(--sd-accent)" stop-opacity="0" />
      </radialGradient>
      <linearGradient id="edition-sea" x2="0" y2="1">
        <stop stop-color="var(--sd-muted)" />
        <stop offset=".44" stop-color="var(--sd-line)" />
        <stop offset="1" stop-color="var(--sd-bg)" />
      </linearGradient>
      <linearGradient id="edition-sun" x2="0" y2="1">
        <stop stop-color="var(--sd-ink)" />
        <stop offset="1" stop-color="color-mix(in srgb, var(--sd-ink) 58%, var(--sd-accent-ink))" />
      </linearGradient>
      <linearGradient id="edition-glare" x2="1" y2="0">
        <stop stop-color="var(--sd-accent)" stop-opacity="0" />
        <stop offset=".5" stop-color="var(--sd-accent-ink)" />
        <stop offset="1" stop-color="var(--sd-accent)" stop-opacity="0" />
      </linearGradient>
      <path id="edition-star" d="M0-5 1-1 4 0 1 1 0 5-1 1-4 0-1-1Z" />
    </defs>
    <path fill="var(--sd-chip)" d="M0 0h1440v240H0z" />
    <path fill="url(#edition-sky)" d="M0 0h1440v176H0z" />
    <path fill="url(#edition-halo)" d="M0 0h1440v180H0z" />
    <g fill="var(--sd-ink)" opacity=".7">
      <circle v-for="i in 84" :key="i" :cx="530 + i * 173 % 881" :cy="i * i * 13 % 112" :r="i % 3 === 1 ? .95 : .45" />
      <use href="#edition-star" x="920" y="57" /><use href="#edition-star" x="1195" y="33" />
      <use href="#edition-star" x="763" y="93" /><use href="#edition-star" x="1263" y="87" />
    </g>
    <g fill="none" stroke="var(--sd-ink)" stroke-width=".7">
      <path d="M536 159Q841 137 1085 0M836 0Q1158 148 1426 91" opacity=".24" />
      <circle cx="1109" cy="113" r="78" opacity=".48" />
      <circle cx="1109" cy="113" r="89" opacity=".18" stroke-dasharray="1 5" />
      <path d="M983 100 1101 21 990 98M935 98l41-24" opacity=".74" />
    </g>
    <circle cx="1109" cy="113" r="58" fill="url(#edition-sun)" />
    <g class="fill-ink" opacity=".54">
      <path d="m953 119 52-3 14-3 90 1-55 2-11 2Zm148-20 44-4 17 1 34-3 68 1-85 4-12 2Z" />
      <path d="m1153 124 85-5 48 1-31 3Zm-250 10 71-4 19 2 96-1Z" />
    </g>
    <!-- 远山与近岸 -->
    <path fill="var(--sd-muted)" opacity=".45" d="m600 103 148 29 70-31 42 20 47-11 50 15 22 0 71 28 23-5 24 7 23-5 16-5 14 3 28-14 19-2 30-13 28 8 63-40 122 28v60H600Z" />
    <path fill="var(--sd-faint)" d="m625 65 129 88 34-14 43 4 36-11 59 1 39 15 31-5 35 10 13-2 49 15 9-1 12 2 52-12 14-9 12-3 20-12 8 2 30-20 28-9 12-9 21 2 15-8 114-16v105H625Z" />
    <path fill="var(--sd-line)" d="m620 84 101 41 88-19 30-14 53 26 37 2 10 9 29 9 10 11 31 8 8 7 41 7 7 4H620Zm531 91 18-6 28-1 24-10 14-12 32-6 26-16 10-16 66-24 71-3v94Z" />
    <path fill="url(#edition-sea)" d="M0 175h1440v65H0z" />
    <path fill="url(#edition-glare)" opacity=".72" d="M948 175h322l-87 65h-148z" />
    <g fill="var(--sd-ink)">
      <path d="M908 175h357l-214 1 99 2-81 2 32 1-25 2h51l-21-2 48-2-27-2 21-1Zm148 12 34-2h43l32 2-69 1Zm30 9 16-2 25 1 15 3Zm-22 8 52-3 32 2-32 2Zm41 8 33-1-7 2Zm-24 8 20-1 29 2Z" />
      <path opacity=".59" d="m1020 192 32-2 63 1-71 2Zm68 32 22-1 17 2-35 2Zm40-36 65-1-38 2Zm-108 22 43-2 7 2Zm35 23 36-2 49 2Zm106-36 51-1-19 2Zm-98-13h-66l52-1Z" />
    </g>
    <path class="fill-canvas" d="m1440 56-76 38-22 30-31 3-6 16-54 14-9 10-32 3-19 11 70 3-34 4 69 1-19 10-57 6-24 11-66 24h310ZM0 0H420L566 46l40-11 43 9L674 47l71 39 66 11 11 14 27 11 18 25 25 6 19 16 30 1 19 7 37 0 14 7-25 2 24 4-60 4 22 5 31 7 21 23 39 11H0Z" />
    <g class="fill-canvas">
      <path d="m669 114 120 51 63 11 59 8 19 14 31 5 15 17 55 20H669Z" />
      <path d="m916 158 32-1 14 8 20 1 12 5 15 3 11 1 19 13-30-4-34 4-53-8Z" />
      <!-- 岸边的旅人 -->
      <circle cx="991" cy="140" r="3" />
      <path d="m989 141-3 9-2 9 3 1-2 9 2 1 4-10 2 11h2v-12l3-1-3-9-1-6Zm0 3q-8 4-11 10l-14 3 9 3q7 0 15-5Zm0 0q-8-1-12 3l-11 2q10 1 15-2Z" />
      <path d="M1157 85q7 1 9 5 2-6 10-8-7 4-9 11ZM1190 72q5 1 7 4 3-5 9-5-5 2-8 8ZM1146 76q4 0 5 3 1-3 6-4l-6 6Z" />
    </g>
  </svg>
</template>
