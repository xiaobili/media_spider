<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'

import { artColors, firstChar } from '@/lib/art'

const props = defineProps<{
  itemId: string
  title: string
  posterUrl?: string | null
  kindLabel?: string
}>()

const failed = shallowRef(false)
const colors = computed(() => artColors(props.itemId))
const showImage = computed(() => Boolean(props.posterUrl) && !failed.value)

watch(
  () => props.posterUrl,
  () => {
    failed.value = false
  },
)
</script>

<template>
  <div
    class="poster-art relative aspect-[2/3] overflow-hidden rounded-[11px]"
    :style="{ '--p1': colors[0], '--p2': colors[1] }"
  >
    <img
      v-if="showImage"
      :src="posterUrl ?? ''"
      :alt="title"
      class="absolute inset-0 h-full w-full object-cover"
      loading="lazy"
      decoding="async"
      @error="failed = true"
    />
    <template v-else>
      <span class="poster-initial">{{ firstChar(title) }}</span>
      <span v-if="kindLabel" class="poster-kind">{{ kindLabel }}</span>
    </template>
  </div>
</template>

<style scoped>
.poster-art {
  background:
    radial-gradient(120% 90% at 18% 8%, rgba(255, 255, 255, 0.18), transparent 58%),
    linear-gradient(150deg, var(--p1), var(--p2));
  isolation: isolate;
  box-shadow: 0 8px 22px rgba(0, 0, 0, 0.28);
}

.poster-art::after {
  content: '';
  position: absolute;
  inset: 0;
  pointer-events: none;
  background: linear-gradient(180deg, transparent 38%, rgba(0, 0, 0, 0.58));
  opacity: 0.35;
  background-image: repeating-linear-gradient(
    0deg,
    rgba(255, 255, 255, 0.05) 0 1px,
    transparent 1px 4px
  );
  mix-blend-mode: overlay;
}

.poster-initial {
  position: absolute;
  right: -0.06em;
  bottom: -0.16em;
  z-index: 1;
  font-size: 110px;
  line-height: 0.8;
  font-weight: 700;
  letter-spacing: -0.08em;
  color: rgba(255, 255, 255, 0.12);
}

.poster-kind {
  position: absolute;
  left: 10px;
  bottom: 10px;
  z-index: 2;
  font-size: 9.5px;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: rgba(255, 255, 255, 0.72);
  text-shadow: 0 1px 8px rgba(0, 0, 0, 0.5);
}
</style>
