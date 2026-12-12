---
trigger: glob
globs: frontend/**
description: Apply when building or styling the Evidence OS React frontend and 3D Evidence Constellation.
---

# Frontend & Reading Room UX Rules

- Chat-first layout: one compact collapsible sidebar (`Ask`, `History`, `Library`, `Settings`), one central reading column, one large input. No card dashboards or decorative charts.
- Palette: warm off-white paper `#F6F3EE`, ink `#1C1B19`, charcoal `#141413`, slate `#5F6670`, ochre for citations, oxblood for conflicts, sage for supported. Support light and dark themes with WCAG 2.2 AA contrast.
- Self-host serif (Newsreader), sans (Inter/IBM Plex Sans), and monospace (JetBrains Mono) fonts.
- Use the OpenAPI-generated TypeScript client; never duplicate or drift API schemas manually.
- Render Markdown with raw HTML disabled, sanitized links, and blocked remote images.
- Lazy-load the 3D Evidence Constellation (`React Three Fiber` + `Drei`) behind a dynamic import so Three.js never enters the main chat bundle. Use real answer claims/passages/documents, instanced geometry, `frameloop="demand"`, capped DPR, clean disposal, and a keyboard-accessible 2D list fallback.

