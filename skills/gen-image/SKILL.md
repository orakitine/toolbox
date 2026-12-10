---
name: gen-image
description: Generate or edit images using AI image models. Currently supports Google Gemini (Nano Banana 3 by default for creation and editing with reference images, hard-mask edits, transparent PNGs and 8K; Nano Banana Pro on request). Provider-agnostic design. Use for image generation, visual content creation, or image editing tasks.
argument-hint: "[create|edit] [prompt or options]"
allowed-tools:
  - Bash
  - Read
---

Generate or edit images via AI image models. Generic — no style or domain knowledge. Higher-order skills build prompts and call the CLI scripts bundled here.

## Prerequisites

- `python3` must be available in PATH (no pip packages needed — stdlib only)
- `GEMINI_API_KEY` must be set. Add to one of:
  - Project `.env` (for project-level installs): `echo 'GEMINI_API_KEY=your-key' >> .env`
  - Global `~/.claude/.env` (for global installs): `echo 'GEMINI_API_KEY=your-key' >> ~/.claude/.env`
  - Or export directly: `export GEMINI_API_KEY=your-key`

API calls consume Google AI credits (Pro ~$0.134/img; Nano Banana 3 and 2.1 ~$0.034/img at 1K, ~$0.05 at 2K). Masks and transparency need Pillow (`python3 -c "import PIL"`); without it, masks must already be matching PNGs and the paste-back step is skipped. Imagen 4 was shut down in 2026. See [Google AI pricing](https://ai.google.dev/pricing).

## Variables

GI_CLI: python3 ./gemini-image.py                     # Path to the Gemini image CLI
DEFAULT_CREATE_MODEL: gemini-nano-banana-3           # Nano Banana 3 (stable, default since 2026-12-10). Refs: up to 4 character + 10 object, no style slot
DEFAULT_EDIT_MODEL: gemini-nano-banana-3             # Nano Banana 3. Edits keep the input's aspect ratio (pass --size to change)
ALT_MODEL: gemini-3-pro-image                         # Nano Banana Pro (~4x the price): use when you need 5 character refs or a separate style slot
REFS: --ref <img> (repeatable, max 14)                # Reference images sent as Image 1..N; name each one's role in the prompt
IMAGE_SIZE: --image-size 1K|2K|4K|8K                  # Default 1K. 8K = Nano Banana 3 only
FEATURE_MODEL: gemini-nano-banana-3                   # Picked automatically for --mask and --transparent
MASK: --mask <png>                                    # edit only. White = may change. Original pasted back outside it (--feather px, --no-composite)
TRANSPARENT: --transparent                            # create/edit: RGBA PNG with a real transparent background
PROMPT_FILE: --prompt-file <path>                     # Long prompts from a file instead of argv
DEFAULT_SIZE: 1280x960                                 # 4:3 landscape. Override with --size

## Workflow

1. **Check Prerequisites**
   - IF: `which python3` fails → report "python3 not found" and stop
   - IF: `./gemini-image.py` not found → report "gemini-image CLI missing" and stop
   - IF: API key not available → run `<GI_CLI> models` as a lightweight auth check. If it fails with "GEMINI_API_KEY not set", stop and tell the user:
     > GEMINI_API_KEY is not configured. Set it in one of:
     > - **Project-level:** add `GEMINI_API_KEY=your-key` to `./.env`
     > - **Global (recommended for personal use):** add `GEMINI_API_KEY=your-key` to `~/.claude/.env`
     > - **Shell:** `export GEMINI_API_KEY=your-key`
     >
     > Get your API key at: https://aistudio.google.com/apikey
   - Example: python3 found, gemini-image.py exists, API key valid → proceed
   - Tool: Bash

2. **Route Request**
   - IF: user asks to create an image → go to step 3
   - IF: user asks to edit an existing image → go to step 4
   - IF: user wants a cut-out / transparent background (icons, stickers, sprites) → step 3 with `--transparent`
   - IF: user asks about available models → run `<GI_CLI> models` and report results
   - IF: user asks to check remote API models → run `<GI_CLI> models --remote`
   - Example: "generate a sunset painting" → step 3 (create)
   - Example: "make the sky orange in photo.png" → step 4 (edit)
   - Example: "what models can I use?" → `<GI_CLI> models`
   - Tool: Bash `<GI_CLI> models [--remote] [--json]`

3. **Create Image (Text to Image)**
   - Generate a new image from a text prompt
   - IF: no `--model` → uses DEFAULT_CREATE_MODEL
   - IF: no `--size` → uses DEFAULT_SIZE
   - IF: no `--output` → saves as `output.png` in current directory
   - IF: safety filter triggers (empty response) → rephrase prompt to be more specific, less ambiguous
   - IF: rate limit (429) → wait and retry. retry once, or fall back to --model gemini-3-pro-image
   - Enrich vague prompts with specific details (style, lighting, composition, colors) before calling the API
   - Example: `<GI_CLI> create "a watercolor painting of a mountain lake at sunset" --output lake.png`
   - Example: `<GI_CLI> create "pixel art treasure chest, 32x32 sprite" --size 1024x1024 --output chest.png`
   - Example: `<GI_CLI> create "photo of a red sports car" --model gemini-2.0-flash-exp --output car.png`
   - Example (character consistency): `<GI_CLI> create --prompt-file p.txt --ref luna_sheet.png --ref cover.png --output m1.png`; the prompt says "Image 1 is Luna's model sheet (character reference); Image 2 is the style reference."
   - Example (transparent): `<GI_CLI> create "watercolor fox face, transparent background, only the character" --transparent --size 1024x1024 --output icon.png` → RGBA PNG, no keying needed
   - Tool: Bash `<GI_CLI> create <prompt>|--prompt-file <f> [--ref <img>]... [--output <path>] [--size <WxH>] [--image-size 1K|2K|4K|8K] [--model <id>] [--transparent]`

4. **Edit Image (Image + Instruction)**
   - Modify an existing image based on a text instruction
   - IF: the flaw is in one area (extra limb, stray text, a wrong object) → use a **masked edit** (step 4a). It changes only that area and leaves every other pixel as it was.
   - IF: the change is global (lighting, palette, style) → unmasked edit below. It re-renders the whole picture and adds slight grain each time, so edit the original rather than an edited copy.
   - IF: no `--model` → uses DEFAULT_EDIT_MODEL (or FEATURE_MODEL with `--mask`/`--transparent`)
   - Edits keep the input's aspect ratio unless `--size` is given
   - IF: no `--output` → saves as `edited.png`
   - IF: user wants to overwrite → set `--output` same as `--input`
   - Describe what to CHANGE, not what to keep. Good: "Make the sky orange." Bad: "Keep everything but change the sky."
   - Example: `<GI_CLI> edit "change the background to a beach" --input photo.png --output beach.png`
   - Example: `<GI_CLI> edit "remove the text overlay" --input screenshot.png --output clean.png`
   - Phrase edits as the desired end state ("Redraw X with ...; keep everything else exactly the same"), not "remove X". Removal edits tend to take parts of the surrounding image with them.
   - Tool: Bash `<GI_CLI> edit <instruction> --input <source> [--output <path>] [--model <id>]`

4a. **Masked Edit (only the masked area changes)**
   - Build the mask: `<GI_CLI> mask --input <source> --rect x,y,w,h [--ellipse x,y,w,h]... --output mask.png --preview preview.png`. Boxes are in pixels, or 0–1 fractions of the image when every value is ≤ 1. Leave a generous margin around the whole object.
   - Read `preview.png` (editable area tinted red) to confirm placement before paying for the edit
   - Edit: `<GI_CLI> edit "<end state of the masked area>" --input <source> --mask mask.png --output fixed.png`
   - The model may still nudge pixels outside the mask, so the CLI pastes the original back outside it with a soft edge (`--feather`, default 6px). The result keeps the input's exact size.
   - Because only the masked area changes, you can run several masked edits in a row without the picture degrading
   - Example: `<GI_CLI> mask --input cover.png --ellipse 0.55,0.30,0.2,0.25 --output m.png --preview p.png` → `<GI_CLI> edit "the fox has a single fluffy tail; snowy ground where the second tail was" --input cover.png --mask m.png --output cover-fixed.png`
   - Tool: Bash

5. **Inspect and Iterate**
   - Read the generated image to visually verify the result
   - Check for common AI artifacts: extra limbs, baked-in text, wrong colors, white borders, blur
   - IF: result needs small, local fixes → masked edit (step 4a) on the output
   - IF: result is fundamentally wrong → adjust prompt and `create` again
   - Example: Read output.png → spots extra finger → `<GI_CLI> edit "remove the extra finger on the left hand" --input output.png --output fixed.png`
   - Tool: Read (to view image), then Bash (to edit/recreate)

## Reference

- IF: need full CLI flags, supported sizes, or model details → read `reference/commands.md`
- IF: need to add a new provider → see `gemini-image.py` as the reference implementation contract
