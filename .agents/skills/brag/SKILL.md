---
name: brag
description: Capture or render a live SuperInstall app demo into a crisp, lightweight README GIF (assets/demo.gif) and verify README embedding. Use when invoked with /brag or asked to create/update the README demo GIF.
---

# `/brag` — SuperInstall Demo GIF Skill

Turns a live screen recording or rendered launch clip of **SuperInstall** into an optimized, dark-theme-friendly `assets/demo.gif` (< 8 MB) and ensures it is embedded in `README.md`.

## Prerequisites

- `ffmpeg` installed (`sudo apt install ffmpeg`)
- Optional for automated Wayland recording: `wf-recorder`
- Optional for scripted motion video generation before GIF conversion: `npx hyperframes`

## Workflow

1. **Capture or Supply a Demo Video (`10–15s`)**
   Show the core unified workflow in action:
   - Drag & drop a `.tar.gz` / `.zip` / `.AppImage` onto SuperInstall
   - Confirm the detected App Name & ranked ELF binary in the confirmation dialog
   - Verify the installed app in Ubuntu's Applications menu
   - Remove it cleanly with 1-click uninstall from the Manage tab

   Either:
   - Pass an existing screen recording (`demo.mp4`):
     ```bash
     ./scripts/make_demo_gif.sh path/to/demo.mp4
     ```
   - Or let the helper script capture your active Ubuntu session (`wf-recorder` on Wayland / `ffmpeg x11grab` on X11):
     ```bash
     ./scripts/make_demo_gif.sh --record-sec 12
     ```

2. **Two-Pass Palette Conversion (`< 8 MB`)**
   `scripts/make_demo_gif.sh` runs two-pass `ffmpeg`:
   - Pass 1: `palettegen=stats_mode=diff`
   - Pass 2: `paletteuse=dither=bayer:bayer_scale=3` at `14 fps` and `900px` width
   - Supports optional `--start <sec>` and `--duration <sec>` trimming flags to cut leading/trailing idle frames.
   - Automatically steps down fps/width if the output exceeds **8 MB** (safely below GitHub's 10 MB README limit).
   - Cleans up temporary `palette.png` and raw capture artifacts automatically on exit.

3. **Verify `README.md` Hero Embed**
   Confirm `README.md` includes:
   ```markdown
   ![SuperInstall Demo](assets/demo.gif)
   ```
   and check `git status` to ensure no temporary `.mp4` or `palette.png` files are tracked.
