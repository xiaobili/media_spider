# MediaSpider Frontend

Vue 3 + TypeScript SPA for the MediaSpider media library. UI follows
`frontend-prototype.html`; server data comes from the FastAPI backend.

## Commands

```bash
npm install
npm run dev        # Vite dev server, /api proxies to VITE_API_TARGET or :8080
npm run build      # vue-tsc + vite build -> dist/
npm run typecheck  # vue-tsc --noEmit
npm run test       # Vitest watch
npm run test:run   # Vitest one-shot
npm run gen:api    # openapi-typescript from backend/tests/contracts/openapi.json
```

During local development, point Vite at a non-default backend:

```bash
VITE_API_TARGET=http://127.0.0.1:18080 npm run dev
```

In production, FastAPI serves `dist/` from `MEDIASPIDER_STATIC_DIR`
(default `/app/static`), with SPA fallback for non-API routes.

## Stack

- Vue 3.5 `<script setup lang="ts">`, Composition API.
- Vue Router 5, Pinia 4, TanStack Query 5.
- Tailwind CSS 4 + DaisyUI 5, custom dark theme `mediaspider`.
- Vitest 5 + Vue Test Utils 2.

## Layout

```
src/
  api/          fetch client, generated OpenAPI types, query helpers
  components/   shell, posters, review workbench, settings sections
  composables/  SSE run events, debounce
  layouts/      AppShell
  lib/          pure mapping/formatting/template helpers
  pages/        Login / Home / Library / Item / Review / Activity / Settings
  stores/       auth / ui
  styles/       Tailwind entry + daisyUI theme + global utilities
```

`npm run gen:api` requires the backend OpenAPI snapshot to be current.
