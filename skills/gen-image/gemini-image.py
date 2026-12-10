#!/usr/bin/env python3
"""
gemini-image — CLI for image generation and editing via Google Gemini APIs.

Designed to be driven by Claude Code skills.
All output is human-readable by default, JSON with --json.

Usage: python3 gemini-image.py <command> [options]

Environment: GEMINI_API_KEY (required)

Key resolution order:
  1. GEMINI_API_KEY in environment (explicit export, CI, etc.)
  2. ./.env in current working directory
  3. ~/.claude/.env (global fallback for personal keys)
"""

import base64
import json
import os
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path


API_BASE = "https://generativelanguage.googleapis.com/v1beta"

# Model registry — single source of truth for supported models
MODELS = {
    "gemini-nano-banana-3": {
        "name": "Nano Banana 3",
        "api": "gemini",
        "capabilities": ["create", "edit", "mask", "transparent", "8K"],
        "notes": "Stable (2026-12-08). Same price as 2.1 (~$0.034/img 1K, ~$0.05 2K, $0.34 8K). Only model with hard-mask edits (edit --mask), native transparent PNGs (--transparent) and 8K. Refs: up to 4 character + 10 object, no style slot. Default for create + edit since 2026-12-10 (more detail than Pro in a 5-image A/B; Pro kept the edge on covers and mood).",
    },
    "gemini-3-pro-image": {
        "name": "Nano Banana Pro (Gemini 3 Pro Image)",
        "api": "gemini",
        "capabilities": ["create", "edit"],
        "notes": "Stable. Previous default (until 2026-12-10). Up to 14 refs (5 character, 6 object, 3 style). ~$0.134/img at 1K or 2K. Use via --model when you need 5 character refs or a separate style slot, or for moody low-light scenes.",
    },
    "gemini-nano-banana-2.1": {
        "name": "Nano Banana 2.1",
        "api": "gemini",
        "capabilities": ["create", "edit"],
        "notes": "Stable (GA 2026-10-06). ~1/4 the price of Pro (~$0.034/img at 1K); strong multi-turn consistency. Up to 10 object + 4 character refs. Good fallback.",
    },
    "gemini-3.1-flash-image": {
        "name": "Nano Banana 2 (Gemini 3.1 Flash Image)",
        "api": "gemini",
        "capabilities": ["create", "edit"],
        "notes": "Stable flash tier. Reported shutdown 2026-10-29 (unconfirmed); prefer nano-banana-2.1.",
    },
    "gemini-3-pro-image-preview": {
        "name": "Nano Banana Pro (preview)",
        "api": "gemini",
        "capabilities": ["create", "edit"],
        "notes": "DEPRECATED preview ID (earliest shutdown 2026-06-25). Use gemini-3-pro-image.",
    },
    "gemini-2.5-flash-image": {
        "name": "Nano Banana (Gemini 2.5 Flash Image)",
        "api": "gemini",
        "capabilities": ["create", "edit"],
        "notes": "LEGACY, shutdown announced. Use gemini-nano-banana-2.1 or gemini-3-pro-image.",
    },
}
# Imagen 4 (imagen-4.0-*) was shut down in 2026; call_imagen is kept only for
# any future :predict model passed explicitly via --model.

DEFAULT_CREATE_MODEL = "gemini-nano-banana-3"
DEFAULT_EDIT_MODEL = "gemini-nano-banana-3"
# Masked edits and transparent output exist only on Nano Banana 3, so those
# flags switch to it automatically unless --model names another model.
FEATURE_MODEL = "gemini-nano-banana-3"
IMAGE_SIZES = ("1K", "2K", "4K", "8K")
MAX_REFS = 14


# ── .env loading ──────────────────────────────────────────────────────────────

def load_env(path):
    if not os.path.exists(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip("\"'")
            if key not in os.environ:
                os.environ[key] = val


# Load .env files: project first, then global fallback
load_env(".env")
load_env(os.path.join(Path.home(), ".claude", ".env"))


# ── Helpers ───────────────────────────────────────────────────────────────────

def get_api_key():
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        print("Error: GEMINI_API_KEY not set", file=sys.stderr)
        print("Set it in one of:", file=sys.stderr)
        print("  1. Environment variable (export GEMINI_API_KEY=...)", file=sys.stderr)
        print("  2. ./.env (project-level)", file=sys.stderr)
        print("  3. ~/.claude/.env (global fallback)", file=sys.stderr)
        print("", file=sys.stderr)
        print("Get your API key at: https://aistudio.google.com/apikey", file=sys.stderr)
        sys.exit(1)
    return key


def parse_args(args):
    """Parse --flag value pairs and positional args, matching el.py convention."""
    flags = {}
    positional = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("--"):
            key = arg[2:]
            if i + 1 < len(args) and not args[i + 1].startswith("--"):
                if key == "ref":
                    # Repeatable; a single value may also be comma-separated.
                    flags.setdefault("ref", []).extend(
                        v for v in args[i + 1].split(",") if v)
                elif key in ("rect", "ellipse"):
                    # Repeatable mask boxes; each value is one "x,y,w,h".
                    flags.setdefault(key, []).append(args[i + 1])
                else:
                    flags[key] = args[i + 1]
                i += 2
            else:
                flags[key] = "true"
                i += 1
        else:
            positional.append(arg)
            i += 1
    return flags, positional


def get_aspect_ratio(w, h):
    """Map WxH to nearest supported Gemini aspect ratio."""
    ratio = w / h
    supported = ["1:1", "3:2", "2:3", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9"]
    def val(r):
        a, b = r.split(":")
        return int(a) / int(b)
    return min(supported, key=lambda r: abs(val(r) - ratio))


def parse_size(size_str):
    """Parse WIDTHxHEIGHT string, return (w, h) or exit on error."""
    parts = size_str.split("x")
    if len(parts) != 2:
        print(f"Invalid size: {size_str}. Use format WIDTHxHEIGHT (e.g., 1280x960)", file=sys.stderr)
        sys.exit(1)
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        print(f"Invalid size: {size_str}. Width and height must be integers.", file=sys.stderr)
        sys.exit(1)


def resolve_model(model_id, command):
    """Validate model supports the requested command. Warn if unknown."""
    if model_id in MODELS:
        info = MODELS[model_id]
        if command not in info["capabilities"]:
            supported = ", ".join(info["capabilities"])
            print(f"Error: {model_id} does not support '{command}' (supports: {supported})", file=sys.stderr)
            sys.exit(1)
        return info["api"]
    # Unknown model — let the API decide, guess API type from name
    print(f"Warning: Unknown model '{model_id}', attempting anyway...", file=sys.stderr)
    return "imagen" if "imagen" in model_id else "gemini"


def api_get(url):
    """GET from Gemini API, return parsed JSON."""
    api_key = get_api_key()
    req = urllib.request.Request(
        url,
        headers={"x-goog-api-key": api_key},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        print(f"API error ({e.code}): {body}", file=sys.stderr)
        sys.exit(1)


def api_request(url, payload):
    """POST to Gemini API, return parsed JSON."""
    api_key = get_api_key()
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        print(f"API error ({e.code}): {body}", file=sys.stderr)
        sys.exit(1)


def sniff_mime(data):
    """Detect the real image type. Files are often JPEG bytes under a .png name."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def load_image_part(path_str):
    """Read an image file into a Gemini inlineData part (correct mime type)."""
    path = Path(path_str).resolve()
    if not path.exists():
        print(f"Image not found: {path}", file=sys.stderr)
        sys.exit(1)
    data = path.read_bytes()
    return {"inlineData": {"mimeType": sniff_mime(data), "data": base64.b64encode(data).decode()}}


def resolve_prompt(flags, positional):
    """Prompt from positional arg, --prompt, or --prompt-file (avoids huge shell args)."""
    if "prompt-file" in flags:
        return Path(flags["prompt-file"]).read_text()
    return positional[0] if positional else flags.get("prompt")


def resolve_image_size(flags, model=None):
    size = flags.get("image-size", "1K").upper()
    if size not in IMAGE_SIZES:
        print(f"Invalid --image-size {size}. Use one of: {', '.join(IMAGE_SIZES)}", file=sys.stderr)
        sys.exit(1)
    if size == "8K" and model:
        require_capability(model, "8K", "--image-size 8K")
    return size


def require_capability(model, cap, flag):
    """Stop early when a known model lacks a feature (unknown models pass through)."""
    info = MODELS.get(model)
    if info and cap not in info["capabilities"]:
        print(f"Error: {flag} needs a model with '{cap}' support (e.g. {FEATURE_MODEL}); {model} lacks it.", file=sys.stderr)
        sys.exit(1)


def png_size(data):
    """Width/height of PNG bytes, or None if not a PNG."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def image_dims(path):
    """Pixel size of an image file. Uses Pillow when present (handles JPEG)."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            return im.size
    except ImportError:
        return png_size(Path(path).read_bytes())


def write_image(image_bytes, output_path):
    """Write image bytes to file, creating parent dirs as needed."""
    path = Path(output_path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(image_bytes)
    kb = len(image_bytes) / 1024
    return str(path), kb


# ── API Backends ──────────────────────────────────────────────────────────────

def call_imagen(prompt, model, aspect_ratio, sample_count=1):
    """Imagen API — text to image."""
    url = f"{API_BASE}/models/{model}:predict"
    data = api_request(url, {
        "instances": [{"prompt": prompt}],
        "parameters": {"sampleCount": sample_count, "aspectRatio": aspect_ratio},
    })
    predictions = data.get("predictions", [])
    if not predictions or "bytesBase64Encoded" not in predictions[0]:
        print(f"No image in Imagen response: {json.dumps(data, indent=2)}", file=sys.stderr)
        sys.exit(1)
    return base64.b64decode(predictions[0]["bytesBase64Encoded"])


def call_gemini(prompt, model, image_parts=None, aspect_ratio=None, image_size=None, background=None):
    """Gemini generateContent API — text to image, reference-guided generation, or editing.

    image_parts: inlineData parts placed before the text, in order. For an edit
    the first one is the image being edited; the rest are references. Refer to
    them in the prompt as "Image 1", "Image 2", ... in that order.
    """
    url = f"{API_BASE}/models/{model}:generateContent"
    parts = list(image_parts or [])
    parts.append({"text": prompt})

    gen_config = {"responseModalities": ["IMAGE", "TEXT"]}
    # Gemini image models honor aspect ratio + resolution via
    # generationConfig.imageConfig (Imagen uses :predict — see call_imagen).
    image_config = {}
    if aspect_ratio:
        image_config["aspectRatio"] = aspect_ratio
    if image_size:
        image_config["imageSize"] = image_size
    if background:
        # AUTO | TRANSPARENT | OPAQUE (Nano Banana 3). TRANSPARENT returns an RGBA PNG.
        image_config["background"] = background
    if image_config:
        gen_config["imageConfig"] = image_config

    data = api_request(url, {
        "contents": [{"parts": parts}],
        "generationConfig": gen_config,
    })

    candidates = data.get("candidates", [])
    if not candidates:
        print(f"No candidates in Gemini response: {json.dumps(data, indent=2)}", file=sys.stderr)
        sys.exit(1)

    res_parts = candidates[0].get("content", {}).get("parts", [])
    # Thinking models can return interim "thought" images; skip them and keep
    # the final image.
    for part in res_parts:
        if part.get("thought"):
            continue
        inline = part.get("inlineData", {})
        if inline.get("mimeType", "").startswith("image/"):
            return base64.b64decode(inline["data"])

    for part in res_parts:
        if "text" in part:
            print(f"Model returned text instead of image: {part['text']}", file=sys.stderr)
            sys.exit(1)

    print(f"No image in Gemini response: {json.dumps(data, indent=2)}", file=sys.stderr)
    sys.exit(1)


# ── Commands ──────────────────────────────────────────────────────────────────

def cmd_models(flags, positional):
    if "remote" in flags:
        cmd_models_remote(flags)
        return

    if "json" in flags:
        print(json.dumps(MODELS, indent=2))
        return

    print("Available Models (local registry):\n")
    for model_id, info in MODELS.items():
        caps = ", ".join(info["capabilities"])
        print(f"  {model_id}")
        print(f"    {info['name']} — {caps}")
        print(f"    {info['notes']}")
        default_tags = []
        if model_id == DEFAULT_CREATE_MODEL:
            default_tags.append("default for create")
        if model_id == DEFAULT_EDIT_MODEL:
            default_tags.append("default for edit")
        if default_tags:
            print(f"    [{', '.join(default_tags)}]")
        print()
    print("  Tip: use --remote to query the API for all available models")


def cmd_models_remote(flags):
    """Fetch models from the Gemini API and show image-capable ones."""
    print("Fetching models from Gemini API...", file=sys.stderr)
    data = api_get(f"{API_BASE}/models")
    models = data.get("models", [])

    # Filter for image-relevant models (generateContent or predict)
    image_models = []
    for m in models:
        methods = m.get("supportedGenerationMethods", [])
        model_id = m.get("name", "").replace("models/", "")
        desc = m.get("description", "")
        display_name = m.get("displayName", model_id)

        # Include models that support generateContent (potential image gen) or predict (Imagen)
        has_generate = "generateContent" in methods
        has_predict = "predict" in methods
        if not has_generate and not has_predict:
            continue

        # Tag if it's in our local registry
        local = MODELS.get(model_id)
        image_models.append({
            "model_id": model_id,
            "display_name": display_name,
            "description": desc,
            "methods": methods,
            "in_local_registry": local is not None,
        })

    if "json" in flags:
        print(json.dumps(image_models, indent=2))
        return

    print(f"\nModels from API ({len(image_models)} with generateContent/predict):\n")
    for m in image_models:
        tag = " [local]" if m["in_local_registry"] else ""
        methods = ", ".join(m["methods"])
        print(f"  {m['model_id']}{tag}")
        print(f"    {m['display_name']} — {methods}")
        if m["description"]:
            print(f"    {m['description'][:120]}")
        print()


def cmd_create(flags, positional):
    prompt = resolve_prompt(flags, positional)
    if not prompt:
        print("Usage: gemini-image create <prompt>|--prompt-file <f> [--ref <img>]... [--output <path>] [--size <WxH>] [--image-size 1K|2K|4K] [--model <id>]", file=sys.stderr)
        sys.exit(1)
    refs = flags.get("ref", [])
    if len(refs) > MAX_REFS:
        print(f"Too many --ref images ({len(refs)}); max {MAX_REFS}.", file=sys.stderr)
        sys.exit(1)
    transparent = "transparent" in flags
    model = flags.get("model", FEATURE_MODEL if transparent else DEFAULT_CREATE_MODEL)
    if transparent:
        require_capability(model, "transparent", "--transparent")
    image_size = resolve_image_size(flags, model)
    if model == FEATURE_MODEL and len(refs) > 4:
        print(f"Note: {model} takes up to 4 character refs + 10 object refs (no style slot). "
              f"You sent {len(refs)}; make sure no more than 4 are character sheets.", file=sys.stderr)
    size = flags.get("size", "1280x960")
    output = flags.get("output", "output.png")
    w, h = parse_size(size)
    aspect_ratio = get_aspect_ratio(w, h)
    api_type = resolve_model(model, "create")

    print(f"Creating image...", file=sys.stderr)
    print(f"  Model: {model}", file=sys.stderr)
    print(f"  Size: {size} (aspect ratio: {aspect_ratio}, image size: {image_size})", file=sys.stderr)
    if transparent:
        print(f"  Background: TRANSPARENT (RGBA PNG)", file=sys.stderr)
    for n, r in enumerate(refs, 1):
        print(f"  Ref Image {n}: {r}", file=sys.stderr)
    print(f"  Output: {output}", file=sys.stderr)
    print(f"  Prompt: {prompt[:150]}{'...' if len(prompt) > 150 else ''}", file=sys.stderr)

    start = time.time()

    if api_type == "imagen":
        if refs:
            print("Error: Imagen models do not accept reference images.", file=sys.stderr)
            sys.exit(1)
        image_bytes = call_imagen(prompt, model, aspect_ratio)
    else:
        image_parts = [load_image_part(r) for r in refs]
        image_bytes = call_gemini(prompt, model, image_parts, aspect_ratio, image_size,
                                  background="TRANSPARENT" if transparent else None)
        if transparent and not png_size(image_bytes):
            print("Warning: asked for transparency but the API did not return a PNG.", file=sys.stderr)

    path, kb = write_image(image_bytes, output)
    elapsed = time.time() - start

    if "json" in flags:
        print(json.dumps({"model": model, "output": path, "refs": refs, "transparent": transparent, "size_kb": round(kb, 1), "elapsed_s": round(elapsed, 1)}))
    else:
        print(f"Done: {path} ({kb:.0f} KB, {elapsed:.1f}s)")


def load_mask_bytes(mask_path, base_dims):
    """Return mask PNG bytes matching the base image's pixel size.

    The API wants a binary PNG the same size as BASE_IMAGE (white = editable).
    With Pillow present, any mask image is normalised (grayscale, resized,
    thresholded at 127); without it, the file must already be a matching PNG.
    """
    path = Path(mask_path).resolve()
    if not path.exists():
        print(f"Mask not found: {path}", file=sys.stderr)
        sys.exit(1)
    try:
        from PIL import Image
        import io
        with Image.open(path) as im:
            m = im.convert("L")
            if base_dims and m.size != tuple(base_dims):
                print(f"  Mask resized {m.size[0]}x{m.size[1]} -> {base_dims[0]}x{base_dims[1]}", file=sys.stderr)
                m = m.resize(tuple(base_dims), Image.NEAREST)
            m = m.point(lambda v: 255 if v > 127 else 0)
            if not m.getbbox():
                print("Error: mask has no white (editable) pixels.", file=sys.stderr)
                sys.exit(1)
            buf = io.BytesIO()
            m.save(buf, "PNG")
            return buf.getvalue()
    except ImportError:
        data = path.read_bytes()
        dims = png_size(data)
        if not dims:
            print("Error: --mask must be a PNG (install Pillow to auto-convert).", file=sys.stderr)
            sys.exit(1)
        if base_dims and dims != tuple(base_dims):
            print(f"Error: mask is {dims[0]}x{dims[1]} but the input is {base_dims[0]}x{base_dims[1]} (install Pillow to auto-resize).", file=sys.stderr)
            sys.exit(1)
        return data


def composite_outside_mask(original_path, result_bytes, mask_bytes, feather):
    """Paste the model's pixels back only inside the mask (soft edge), so every
    pixel outside it is the untouched original. Returns PNG bytes, or None
    when Pillow is unavailable."""
    try:
        from PIL import Image, ImageFilter
        import io
    except ImportError:
        return None
    with Image.open(original_path) as o:
        orig = o.convert("RGBA") if o.mode in ("RGBA", "LA", "P") else o.convert("RGB")
    res = Image.open(io.BytesIO(result_bytes)).convert(orig.mode)
    if res.size != orig.size:
        res = res.resize(orig.size, Image.LANCZOS)
    mask = Image.open(io.BytesIO(mask_bytes)).convert("L")
    if feather > 0:
        # Grow the mask by the feather width first, so the blur fades outward
        # and the whole white area is still fully replaced.
        mask = mask.filter(ImageFilter.MaxFilter(feather * 2 + 1))
        mask = mask.filter(ImageFilter.GaussianBlur(feather / 2))
    out = Image.composite(res, orig, mask)
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


def cmd_edit(flags, positional):
    prompt = resolve_prompt(flags, positional)
    if not prompt:
        print("Usage: gemini-image edit <instruction>|--prompt-file <f> --input <source> [--mask <png>] [--ref <img>]... [--output <path>] [--size <WxH>] [--image-size 1K|2K|4K|8K] [--model <id>]", file=sys.stderr)
        sys.exit(1)

    input_path = flags.get("input")
    if not input_path:
        print("Error: --input <source_image> is required for edit", file=sys.stderr)
        sys.exit(1)

    resolved_input = Path(input_path).resolve()
    if not resolved_input.exists():
        print(f"Input file not found: {resolved_input}", file=sys.stderr)
        sys.exit(1)

    mask_path = flags.get("mask")
    transparent = "transparent" in flags
    feature = bool(mask_path or transparent)
    model = flags.get("model", FEATURE_MODEL if feature else DEFAULT_EDIT_MODEL)
    if mask_path:
        require_capability(model, "mask", "--mask")
    if transparent:
        require_capability(model, "transparent", "--transparent")
    output = flags.get("output", "edited.png")
    api_type = resolve_model(model, "edit")

    if api_type == "imagen":
        print("Error: Imagen models do not support editing. Use a Gemini model.", file=sys.stderr)
        sys.exit(1)

    refs = flags.get("ref", [])
    n_inputs = 2 if mask_path else 1
    if len(refs) + n_inputs > MAX_REFS:
        print(f"Too many images ({len(refs) + n_inputs}); max {MAX_REFS} including the input (and mask).", file=sys.stderr)
        sys.exit(1)
    image_size = resolve_image_size(flags, model)
    # Keep the frame: aspect ratio from --size if given, else from the input
    # image itself (unset, edits drift to the model's own ratio).
    base_dims = image_dims(str(resolved_input))
    if "size" in flags:
        aspect_ratio = get_aspect_ratio(*parse_size(flags["size"]))
    elif base_dims:
        aspect_ratio = get_aspect_ratio(*base_dims)
    else:
        aspect_ratio = get_aspect_ratio(1280, 960)

    print(f"Editing image...", file=sys.stderr)
    print(f"  Model: {model}", file=sys.stderr)
    print(f"  Input (Image 1): {input_path}", file=sys.stderr)
    if mask_path:
        print(f"  Mask (Image 2): {mask_path}  (white = editable)", file=sys.stderr)
    for n, r in enumerate(refs, n_inputs + 1):
        print(f"  Ref Image {n}: {r}", file=sys.stderr)
    print(f"  Aspect ratio: {aspect_ratio}, image size: {image_size}", file=sys.stderr)
    print(f"  Output: {output}", file=sys.stderr)
    print(f"  Instruction: {prompt[:150]}{'...' if len(prompt) > 150 else ''}", file=sys.stderr)

    start = time.time()

    base_part = load_image_part(str(resolved_input))
    image_parts = [base_part]
    mask_bytes = None
    if mask_path:
        mask_bytes = load_mask_bytes(mask_path, base_dims)
        base_part["imageMetadata"] = {"referenceType": "BASE_IMAGE"}
        image_parts.append({
            "inlineData": {"mimeType": "image/png", "data": base64.b64encode(mask_bytes).decode()},
            "imageMetadata": {"referenceType": "MASK"},
        })
    image_parts += [load_image_part(r) for r in refs]
    image_bytes = call_gemini(prompt, model, image_parts, aspect_ratio, image_size,
                              background="TRANSPARENT" if transparent else None)

    composited = False
    if mask_bytes and "no-composite" not in flags:
        feather = int(flags.get("feather", "6"))
        merged = composite_outside_mask(str(resolved_input), image_bytes, mask_bytes, feather)
        if merged is None:
            print("Note: Pillow not installed; skipped pasting the original back outside the mask.", file=sys.stderr)
        else:
            image_bytes, composited = merged, True

    path, kb = write_image(image_bytes, output)
    elapsed = time.time() - start

    if "json" in flags:
        print(json.dumps({"model": model, "input": str(resolved_input), "mask": mask_path, "composited": composited, "output": path, "size_kb": round(kb, 1), "elapsed_s": round(elapsed, 1)}))
    else:
        extra = " — outside-mask pixels are the original" if composited else ""
        print(f"Done: {path} ({kb:.0f} KB, {elapsed:.1f}s){extra}")


def parse_box(spec, dims):
    """'x,y,w,h' in pixels, or as fractions of the image when every value is <= 1."""
    try:
        vals = [float(v) for v in spec.split(",")]
    except ValueError:
        vals = []
    if len(vals) != 4:
        print(f"Invalid box '{spec}'. Use x,y,w,h (pixels, or 0-1 fractions).", file=sys.stderr)
        sys.exit(1)
    if all(v <= 1 for v in vals):
        W, H = dims
        vals = [vals[0] * W, vals[1] * H, vals[2] * W, vals[3] * H]
    x, y, w, h = (int(round(v)) for v in vals)
    return x, y, x + w, y + h


def cmd_mask(flags, positional):
    """Build an edit mask (white = editable) sized to an input image."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        print("Error: the mask command needs Pillow (pip install pillow).", file=sys.stderr)
        sys.exit(1)
    input_path = flags.get("input")
    rects, ellipses = flags.get("rect", []), flags.get("ellipse", [])
    if not input_path or not (rects or ellipses):
        print("Usage: gemini-image mask --input <img> (--rect x,y,w,h | --ellipse x,y,w,h)... [--output mask.png] [--preview preview.png]", file=sys.stderr)
        sys.exit(1)
    with Image.open(input_path) as base:
        dims = base.size
        preview_base = base.convert("RGB")
    mask = Image.new("L", dims, 0)
    draw = ImageDraw.Draw(mask)
    for r in rects:
        draw.rectangle(parse_box(r, dims), fill=255)
    for e in ellipses:
        draw.ellipse(parse_box(e, dims), fill=255)
    output = flags.get("output", "mask.png")
    Path(output).resolve().parent.mkdir(parents=True, exist_ok=True)
    mask.save(output, "PNG")
    print(f"Mask: {Path(output).resolve()} ({dims[0]}x{dims[1]})")
    preview = flags.get("preview")
    if preview:
        tint = Image.new("RGB", dims, (255, 0, 80))
        shown = Image.composite(Image.blend(preview_base, tint, 0.45), preview_base, mask)
        shown.save(preview)
        print(f"Preview: {Path(preview).resolve()} (editable area tinted red)")


# ── Main ──────────────────────────────────────────────────────────────────────

HELP = """gemini-image — Gemini image generation and editing CLI

Commands:
  models [--remote]               List available models (--remote queries API)
  create <prompt> [--output <path>] [--size <WxH>] [--model <id>] [--transparent]
                                  Generate image from text prompt
  edit <instruction> --input <source> [--mask <png>] [--output <path>] [--model <id>]
                                  Edit existing image with instruction
  mask --input <img> (--rect x,y,w,h | --ellipse x,y,w,h)... [--output <png>] [--preview <png>]
                                  Build an edit mask (white = editable) sized to <img>.
                                  Boxes in pixels, or 0-1 fractions of the image.

Shared flags (create + edit):
  --prompt-file <path>            Read the prompt from a file instead of argv
  --ref <img>                     Reference image; repeatable or comma-separated
                                  (max 14). Sent in order as Image 1, 2, ... (for
                                  edit, the --input is Image 1, the --mask Image 2,
                                  and refs follow). Name each one's role in the prompt.
  --image-size 1K|2K|4K|8K        Output resolution (default 1K; 8K = Nano Banana 3)
  --transparent                   RGBA PNG with a real transparent background
                                  (Nano Banana 3; picked automatically)

Edit-only flags:
  --mask <png>                    Hard mask: only white pixels may change (Nano
                                  Banana 3; picked automatically). Auto-resized to
                                  the input. Afterwards the original is pasted back
                                  outside the mask, so nothing else changes.
  --feather <px>                  Soft edge for that paste-back (default 6)
  --no-composite                  Keep the model's whole output instead

Global flags:
  --json                          Output raw JSON

Defaults:
  create model: gemini-nano-banana-3 (Nano Banana 3, stable)
  edit model:   gemini-nano-banana-3 (also used for --mask / --transparent)
  alternatives: gemini-3-pro-image (Nano Banana Pro: 5 character refs + style slot),
                gemini-nano-banana-2.1 (pass via --model)
  size:         1280x960 for create; edits keep the input's aspect ratio
  output:       output.png (create) / edited.png (edit) / mask.png (mask)

Environment:
  GEMINI_API_KEY                  Required. Your Google AI Studio API key.
                                  Get one at: https://aistudio.google.com/apikey
"""

COMMANDS = {
    "models": cmd_models,
    "create": cmd_create,
    "edit": cmd_edit,
    "mask": cmd_mask,
}


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("help", "--help", "-h"):
        print(HELP)
        sys.exit(0)

    command = args[0]
    if command not in COMMANDS:
        print(f"Unknown command: {command}", file=sys.stderr)
        print("Run 'gemini-image help' for usage.", file=sys.stderr)
        sys.exit(1)

    flags, positional = parse_args(args[1:])
    COMMANDS[command](flags, positional)


if __name__ == "__main__":
    main()
