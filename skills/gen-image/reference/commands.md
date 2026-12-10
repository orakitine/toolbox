# gemini-image CLI Command Reference

Full command list for the `gemini-image` CLI. All commands support `--json` for raw JSON output.

## Image Generation

| Command | Description | Example |
|---------|-------------|---------|
| `create <prompt>` | Text → image | `gemini-image create "sunset over mountains" --output sunset.png` |
| `edit <instruction>` | Image + instruction → modified image | `gemini-image edit "make sky blue" --input photo.png --output fixed.png` |
| `mask` | Build a mask (white = editable) sized to an image | `gemini-image mask --input photo.png --rect 0.1,0.1,0.3,0.2 --output m.png --preview p.png` |

Create flags: `--output <path>`, `--size <WxH>`, `--model <id>`, `--ref <img>` (repeatable, max 14), `--image-size 1K|2K|4K|8K`, `--prompt-file <path>`, `--transparent`
Edit flags: `--input <source>` (sent as Image 1), `--mask <png>` (Image 2), `--output <path>`, `--model <id>`, `--ref <img>` (after input/mask), `--size <WxH>` (default: the input's own aspect ratio), `--image-size`, `--prompt-file`, `--transparent`, `--feather <px>` (default 6), `--no-composite`
Mask flags: `--input <img>`, `--rect x,y,w,h` / `--ellipse x,y,w,h` (repeatable; pixels, or 0–1 fractions when every value ≤ 1), `--output <png>`, `--preview <png>`

`--mask` and `--transparent` need Nano Banana 3 and select it when `--model` is not given. API shape (generateContent, v1beta): the input and mask parts carry `imageMetadata.referenceType` `BASE_IMAGE` / `MASK`; the mask must be a PNG of the same pixel size (white > 127 = editable; the CLI normalises it). Transparency is `generationConfig.imageConfig.background: "TRANSPARENT"` (also `AUTO`, `OPAQUE`) and returns `image/png`. The API does not promise unmasked pixels are untouched, so `edit --mask` pastes the original back outside the mask unless `--no-composite` is given.

Reference images are sent in order before the prompt text. Name each one's role in the prompt ("Image 1 is Luna's model sheet; Image 2 is the style reference"). Real mime types are sniffed, so JPEG bytes saved under a `.png` name are fine.

## Utility

| Command | Description | Example |
|---------|-------------|---------|
| `models` | List available models (local registry) | `gemini-image models` |
| `models --remote` | Query Gemini API for all available models | `gemini-image models --remote` |
| `help` | Show usage information | `gemini-image help` |

## Models

| Model ID | Name | Capabilities | Notes |
|----------|------|-------------|-------|
| `gemini-nano-banana-3` | Nano Banana 3 (stable, 2026-12-08) | create, edit, mask, transparent, 8K | **Default for create + edit.** ~$0.034/img 1K, ~$0.05 2K, ~$0.113 4K, ~$0.34 8K. Refs: 4 character + 10 object, no style slot. Thinking on by default. |
| `gemini-3-pro-image` | Nano Banana Pro (stable) | create, edit | Previous default. ~$0.134/img (1K/2K). 14 refs: 5 character, 6 object, 3 style. |
| `gemini-nano-banana-2.1` | Nano Banana 2.1 | create, edit | GA 2026-10-06. ~$0.034/img at 1K. Cheaper fallback. |
| `gemini-3.1-flash-image` | Nano Banana 2 | create, edit | Flash tier; reported shutdown 2026-10-29 (unconfirmed). |
| `gemini-3-pro-image-preview` | Nano Banana Pro (preview) | create, edit | Deprecated; use `gemini-3-pro-image`. |
| `gemini-2.5-flash-image` | Nano Banana | create, edit | Legacy; shutdown announced. |

Imagen 4 (`imagen-4.0-*`) was shut down in 2026.

## Supported Sizes

Sizes are specified as `WIDTHxHEIGHT` and mapped to the nearest supported aspect ratio:

| Aspect | Example Size | Use Case |
|--------|-------------|----------|
| 4:3 | `1280x960` | Landscape, cover art (default) |
| 3:4 | `960x1280` | Portrait |
| 1:1 | `1024x1024` | Square, icons |
| 16:9 | `1536x864` | Widescreen |
| 9:16 | `864x1536` | Mobile, stories |

Also supported: 3:2, 2:3, 4:5, 5:4, 21:9 (nearest match is chosen). Output resolution is set separately with `--image-size` (8K is Nano Banana 3 only and slow; allow a few minutes).

## Global Flags

| Flag | Purpose |
|------|---------|
| `--json` | Raw JSON output (for scripting/parsing) |

## Environment

| Variable | Purpose |
|----------|---------|
| `GEMINI_API_KEY` | Required. Google AI Studio API key. Loaded from environment, `./.env`, or `~/.claude/.env`. |
