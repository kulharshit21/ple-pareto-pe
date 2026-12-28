"""Pillar 3: Task-side cropped PDF/image inspection + bounded Serve validation & rolling message window."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import shlex
from dataclasses import dataclass
from typing import Any

import taskbridge

from tools import exec_output, exec_succeeded, parse_last_json, safe_bounded_int

MAX_IMAGE_BYTES = 3_500_000
MAX_IMAGE_DIM = 2048
MAX_READ_FILE_BYTES = 8_500_000

NON_VISION_HINTS = ("gpt-oss", "deepseek-v4-pro", "deepseek-reasoner", "nemotron-3-ultra")

_VISION_SEM = asyncio.Semaphore(1)

VIEW_IMAGE_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "view_image",
        "description": (
            "Inspect a raster engineering image (.png/.jpg/.jpeg/.gif/.webp) visually at high resolution. "
            "Optionally specify normalized crop_box=[x0,y0,x1,y1] in [0,1] (top-left origin) to zoom into "
            "callouts, tables, or legends."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Image path relative to workdir or absolute."},
                "crop_box": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Optional normalized [x0, y0, x1, y1] in [0, 1].",
                },
                "max_dim": {
                    "type": "integer",
                    "description": "Max output edge pixels (default 2048).",
                },
            },
            "required": ["path"],
        },
    },
}

VIEW_PDF_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "view_pdf",
        "description": (
            "Inspect a specific page or normalized crop region of an engineering drawing/spec PDF. "
            "Rasterizes ONLY the target region inside the task container at 72-300 DPI and extracts page text/search matches."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "PDF path."},
                "page": {"type": "integer", "description": "1-based page number (default 1)."},
                "region": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Normalized [x0, y0, x1, y1] region in [0, 1] (default [0,0,1,1]).",
                },
                "dpi": {"type": "integer", "description": "Render DPI clamped to [72, 300] (default 150)."},
                "search_query": {"type": "string", "description": "Optional case-insensitive query for text snippets."},
            },
            "required": ["path"],
        },
    },
}


@dataclass
class PendingImage:
    """Image prepared for follow-up user message attachment."""

    label: str
    mime: str
    b64: str
    width: int
    height: int
    raw_bytes: int


def is_vision_capable(model_name: str) -> bool:
    low = (model_name or "").lower()
    if any(h in low for h in NON_VISION_HINTS):
        return False
    # Text-only Qwen3/Qwen2.5 checkpoints reject image_url unless tagged with '-vl'/'vision'.
    if ("qwen3" in low or "qwen2.5-" in low) and "vl" not in low and "vision" not in low:
        return False
    return True


def validate_box(box: Any, default: list[float] | None = None) -> tuple[float, float, float, float] | None:
    import math

    if box is None:
        return tuple(default) if default else None  # type: ignore[return-value]
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise ValueError("crop_box/region must be [x0, y0, x1, y1]")
    vals: list[float] = []
    for v in box:
        if v is None or isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise ValueError(f"invalid box coordinate {v!r}; expected finite number in [0, 1]")
        try:
            fv = float(v)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"invalid box coordinate {v!r}: {exc}") from exc
        if not math.isfinite(fv):
            raise ValueError(f"non-finite box coordinate {v!r}")
        vals.append(fv)
    x0, y0, x1, y1 = vals
    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        raise ValueError(f"invalid normalized box {[x0, y0, x1, y1]}; require 0 <= x0 < x1 <= 1, 0 <= y0 < y1 <= 1")
    return (x0, y0, x1, y1)


async def normalize_image_bytes(
    raw: bytes,
    crop_box: tuple[float, float, float, float] | None = None,
    max_dim: int = MAX_IMAGE_DIM,
) -> tuple[bytes, str, tuple[int, int], tuple[int, int]]:
    """Bounded Pillow crop/downscale inside serve container under Semaphore(1)."""
    async with _VISION_SEM:
        from PIL import Image  # Lazy import so serve.py binds port immediately.

        Image.MAX_IMAGE_PIXELS = 45_000_000
        with Image.open(io.BytesIO(raw)) as im:
            im.load()
            orig_size = (int(im.width), int(im.height))
            work = im
            if crop_box is not None:
                x0, y0, x1, y1 = crop_box
                box_px = (
                    max(0, int(round(x0 * work.width))),
                    max(0, int(round(y0 * work.height))),
                    min(work.width, max(1, int(round(x1 * work.width)))),
                    min(work.height, max(1, int(round(y1 * work.height)))),
                )
                work = work.crop(box_px)
            lim = max(256, min(MAX_IMAGE_DIM, int(max_dim or MAX_IMAGE_DIM)))
            if max(work.width, work.height) > lim:
                work = work.copy()
                work.thumbnail((lim, lim), Image.Resampling.LANCZOS)

            if work.mode not in ("RGB", "L", "RGBA"):
                work = work.convert("RGB")
            buf = io.BytesIO()
            work.save(buf, format="PNG", optimize=True)
            data = buf.getvalue()
            mime = "image/png"
            cur = work
            while len(data) > MAX_IMAGE_BYTES and max(cur.width, cur.height) > 512:
                nw = max(256, int(cur.width * 0.75))
                nh = max(256, int(cur.height * 0.75))
                cur = cur.resize((nw, nh), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                cur.save(buf, format="PNG", optimize=True)
                data = buf.getvalue()
            if len(data) > MAX_IMAGE_BYTES:
                rgb = cur.convert("RGB")
                for q in (88, 75, 62):
                    buf = io.BytesIO()
                    rgb.save(buf, format="JPEG", quality=q, optimize=True)
                    data = buf.getvalue()
                    mime = "image/jpeg"
                    if len(data) <= MAX_IMAGE_BYTES:
                        break
            sent_size = (int(cur.width), int(cur.height))
            return data, mime, orig_size, sent_size


_TASK_IMAGE_SHRINK_SCRIPT = r"""
import json, os, sys
path = sys.argv[1]
out_path = sys.argv[2]
crop = json.loads(sys.argv[3])
max_dim = int(sys.argv[4])
try:
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = 80_000_000
    with Image.open(path) as im:
        im.load()
        orig = [im.width, im.height]
        w = im
        if crop:
            x0, y0, x1, y1 = crop
            w = w.crop((int(x0*w.width), int(y0*w.height), max(1, int(x1*w.width)), max(1, int(y1*w.height))))
        if max(w.width, w.height) > max_dim:
            w.thumbnail((max_dim, max_dim))
        w.save(out_path, format="PNG", optimize=True)
        print(json.dumps({"ok": True, "orig": orig, "out": out_path, "size": os.path.getsize(out_path)}))
except Exception as exc:
    print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
"""

_TASK_PDF_SCRIPT = r"""
import json, os, re, shutil, subprocess, sys
path = sys.argv[1]
page_num = max(1, int(sys.argv[2]))
region = json.loads(sys.argv[3])
dpi = max(72, min(300, int(sys.argv[4])))
query = (sys.argv[5] or "").strip().lower()
out_png = sys.argv[6]

if not os.path.isfile(path):
    print(json.dumps({"ok": False, "error": f"file not found: {path}"}))
    sys.exit(0)

num_pages = None
text_excerpt = ""
matches = []
rendered = False
backend = None

# 1) Text / page-count extraction
try:
    import fitz  # type: ignore
    doc = fitz.open(path)
    num_pages = len(doc)
    idx = min(page_num - 1, max(0, num_pages - 1))
    page = doc[idx]
    txt = page.get_text("text") or ""
    text_excerpt = txt[:2500]
    if query:
        for ln in txt.splitlines():
            if query in ln.lower():
                matches.append(ln.strip()[:200])
                if len(matches) >= 12:
                    break
    rect = page.rect
    x0, y0, x1, y1 = region
    clip = fitz.Rect(
        rect.x0 + x0 * rect.width,
        rect.y0 + y0 * rect.height,
        rect.x0 + x1 * rect.width,
        rect.y0 + y1 * rect.height,
    )
    # Clamp zoom if target bitmap would exceed ~2400px longest side
    clip_w_in = max(0.1, (clip.width / 72.0))
    clip_h_in = max(0.1, (clip.height / 72.0))
    eff_dpi = min(dpi, int(2400 / max(clip_w_in, clip_h_in, 1e-3)))
    eff_dpi = max(72, min(300, eff_dpi))
    pix = page.get_pixmap(dpi=eff_dpi, clip=clip, alpha=False)
    pix.save(out_png)
    doc.close()
    rendered = os.path.isfile(out_png)
    backend = f"fitz@{eff_dpi}"
except ImportError:
    pass
except Exception as exc:
    matches.append(f"fitz_warn:{type(exc).__name__}")

if not text_excerpt and shutil.which("pdftotext"):
    try:
        p = subprocess.run(
            ["pdftotext", "-f", str(page_num), "-l", str(page_num), path, "-"],
            capture_output=True, text=True, timeout=20
        )
        if p.returncode == 0 and p.stdout:
            text_excerpt = p.stdout[:2500]
            if query:
                matches = [ln.strip()[:200] for ln in p.stdout.splitlines() if query in ln.lower()][:12]
    except Exception:
        pass

if num_pages is None and shutil.which("pdfinfo"):
    try:
        p = subprocess.run(["pdfinfo", path], capture_output=True, text=True, timeout=15)
        m = re.search(r"Pages:\s+(\d+)", p.stdout or "")
        if m:
            num_pages = int(m.group(1))
    except Exception:
        pass

if not rendered and shutil.which("pdftoppm"):
    try:
        # Estimate page size in pts via pdfinfo for pixel-accurate crop before full render.
        pw, ph = 612.0, 792.0
        if shutil.which("pdfinfo"):
            pi = subprocess.run(
                ["pdfinfo", "-f", str(page_num), "-l", str(page_num), path],
                capture_output=True, text=True, timeout=15
            )
            pm = re.search(r"Page\s+\d+\s+size:\s*([\d.]+)\s*x\s*([\d.]+)\s*pts", pi.stdout or "")
            if pm:
                pw, ph = float(pm.group(1)), float(pm.group(2))
        x0, y0, x1, y1 = region
        frac_w = max(0.05, x1 - x0)
        frac_h = max(0.05, y1 - y0)
        eff_dpi = min(dpi, int(2400 / max((pw * frac_w) / 72.0, (ph * frac_h) / 72.0, 0.1)))
        eff_dpi = max(72, min(300, eff_dpi))
        px_full_w = int(round((pw / 72.0) * eff_dpi))
        px_full_h = int(round((ph / 72.0) * eff_dpi))
        cx = max(0, int(round(x0 * px_full_w)))
        cy = max(0, int(round(y0 * px_full_h)))
        cw = max(16, int(round(frac_w * px_full_w)))
        ch = max(16, int(round(frac_h * px_full_h)))
        prefix = out_png[:-4] if out_png.endswith(".png") else out_png
        res = subprocess.run(
            [
                "pdftoppm", "-png", "-singlefile",
                "-r", str(eff_dpi), "-f", str(page_num), "-l", str(page_num),
                "-x", str(cx), "-y", str(cy), "-W", str(cw), "-H", str(ch),
                path, prefix,
            ],
            capture_output=True, text=True, timeout=45,
        )
        rendered = (res.returncode == 0 and os.path.isfile(prefix + ".png"))
        if rendered and prefix + ".png" != out_png:
            os.replace(prefix + ".png", out_png)
        backend = f"pdftoppm@{eff_dpi}"
    except Exception as exc:
        matches.append(f"pdftoppm_warn:{type(exc).__name__}")

if not rendered:
    try:
        import pypdfium2 as pdfium  # type: ignore
        pdf = pdfium.PdfDocument(path)
        num_pages = num_pages or len(pdf)
        pg = pdf[min(page_num - 1, max(0, len(pdf) - 1))]
        pw, ph = pg.get_size()
        eff_dpi = min(dpi, int(2200 / max(pw / 72.0, ph / 72.0, 0.1)))
        eff_dpi = max(72, min(200, eff_dpi))
        bmp = pg.render(scale=eff_dpi / 72.0)
        im = bmp.to_pil()
        x0, y0, x1, y1 = region
        im = im.crop((int(x0 * im.width), int(y0 * im.height), max(1, int(x1 * im.width)), max(1, int(y1 * im.height))))
        im.save(out_png)
        rendered = os.path.isfile(out_png)
        backend = f"pypdfium2@{eff_dpi}"
    except ImportError:
        pass
    except Exception as exc:
        matches.append(f"pdfium_warn:{type(exc).__name__}")

if not rendered and not text_excerpt:
    try:
        import pypdf  # type: ignore
        r = pypdf.PdfReader(path)
        num_pages = len(r.pages)
        txt = r.pages[min(page_num - 1, max(0, num_pages - 1))].extract_text() or ""
        text_excerpt = txt[:2500]
        if query:
            matches = [ln.strip()[:200] for ln in txt.splitlines() if query in ln.lower()][:12]
    except Exception:
        pass

if num_pages is None:
    try:
        sz = os.path.getsize(path)
        if sz <= 20 * 1024 * 1024:
            with open(path, "rb") as f:
                data = f.read()
            cnt = len(re.findall(rb"/Type\s*/Page\b", data))
            if cnt:
                num_pages = cnt
    except Exception:
        pass

out_sz = os.path.getsize(out_png) if rendered and os.path.isfile(out_png) else 0
print(json.dumps({
    "ok": True,
    "path": path,
    "page": page_num,
    "num_pages": num_pages,
    "rendered": rendered,
    "backend": backend,
    "png_path": out_png if rendered else None,
    "png_bytes": out_sz,
    "text_excerpt": text_excerpt,
    "matches": matches,
}))
"""


async def inspect_image_tool(
    session: taskbridge.Session,
    args: dict[str, Any],
    timeout_sec: int = 45,
) -> tuple[str, PendingImage | None]:
    """Handle `view_image`: reads <=8.5MB via read_file or crops/shrinks inside task container."""
    path = str(args.get("path") or "").strip()
    if not path:
        return json.dumps({"ok": False, "error": "path is required"}), None
    try:
        crop = validate_box(args.get("crop_box"))
    except ValueError as exc:
        return json.dumps({"ok": False, "error": str(exc)}), None
    max_dim = safe_bounded_int(args.get("max_dim"), MAX_IMAGE_DIM, 64, 4096)

    # Check task file size first so >10MB files don't fail TaskError on read_file.
    sz_res = await session.exec(
        f"python3 -c 'import os,sys; p=sys.argv[1]; print(os.path.getsize(p) if os.path.isfile(p) else -1)' {shlex.quote(path)}",
        timeout_sec=min(15, timeout_sec),
    )
    if not exec_succeeded(sz_res):
        return json.dumps({"ok": False, "error": (exec_output(sz_res) or f"stat failed for {path}")[:400]}), None
    file_size = -1
    for ln in reversed(exec_output(sz_res).splitlines()):
        s = ln.strip()
        if not s:
            continue
        try:
            file_size = int(s)
            break
        except ValueError:
            continue
    if file_size < 0:
        return json.dumps({"ok": False, "error": f"file not found: {path}"}), None

    tmp_png: str | None = None
    try:
        if file_size > MAX_READ_FILE_BYTES:
            tmp_png = "/tmp/_ple_view_img.png"
            crop_json = json.dumps(list(crop) if crop else None)
            cmd = (
                f"python3 - {shlex.quote(path)} {shlex.quote(tmp_png)} {shlex.quote(crop_json)} {max_dim} <<'__PLE_IMG_EOF__'\n"
                + _TASK_IMAGE_SHRINK_SCRIPT
                + "\n__PLE_IMG_EOF__\n"
            )
            r = await session.exec(cmd, timeout_sec=timeout_sec)
            if not exec_succeeded(r):
                return json.dumps({"ok": False, "error": (exec_output(r) or "task image shrink failed")[:400]}), None
            info = parse_last_json(exec_output(r), dict)
            if not info.get("ok"):
                return json.dumps({"ok": False, "error": info.get("error", "task image shrink failed")}), None
            raw = await session.read_file(tmp_png)
            # Crop already applied in task container; only bound size in serve.
            crop_for_serve = None
        else:
            raw = await session.read_file(path)
            crop_for_serve = crop

        norm, mime, orig_sz, sent_sz = await normalize_image_bytes(raw, crop_box=crop_for_serve, max_dim=max_dim)
        b64 = base64.b64encode(norm).decode("ascii")
        meta = {
            "ok": True,
            "path": path,
            "orig_size": list(orig_sz),
            "sent_size": list(sent_sz),
            "bytes": len(norm),
            "attached": True,
        }
        label = f"[Attached image for {path} ({sent_sz[0]}x{sent_sz[1]}, crop={list(crop) if crop else 'full'})]"
        return json.dumps(meta), PendingImage(label=label, mime=mime, b64=b64, width=sent_sz[0], height=sent_sz[1], raw_bytes=len(norm))
    except Exception as exc:
        return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), None
    finally:
        if tmp_png:
            await session.exec(f"rm -f {shlex.quote(tmp_png)}", timeout_sec=10)


async def inspect_pdf_tool(
    session: taskbridge.Session,
    args: dict[str, Any],
    timeout_sec: int = 60,
) -> tuple[str, PendingImage | None]:
    """Handle `view_pdf`: clipped task-side render -> read_file -> bounded serve PNG."""
    path = str(args.get("path") or "").strip()
    if not path:
        return json.dumps({"ok": False, "error": "path is required"}), None
    ext = path.lower().rsplit(".", 1)[-1] if "." in path else ""
    if ext in ("png", "jpg", "jpeg", "gif", "webp", "bmp", "tif", "tiff"):
        return json.dumps({"ok": False, "error": f"Raster image (.{ext}): call `view_image` instead of `view_pdf`."}), None
    try:
        region = validate_box(args.get("region"), default=[0.0, 0.0, 1.0, 1.0]) or (0.0, 0.0, 1.0, 1.0)
    except ValueError as exc:
        return json.dumps({"ok": False, "error": str(exc)}), None
    page = safe_bounded_int(args.get("page"), 1, 1, 10_000)
    dpi = safe_bounded_int(args.get("dpi"), 150, 72, 300)
    query = str(args.get("search_query") or "")
    tmp_png = "/tmp/_ple_view_pdf.png"
    try:
        cmd = (
            f"python3 - {shlex.quote(path)} {page} {shlex.quote(json.dumps(list(region)))} "
            f"{dpi} {shlex.quote(query)} {shlex.quote(tmp_png)} <<'__PLE_PDF_EOF__'\n"
            + _TASK_PDF_SCRIPT
            + "\n__PLE_PDF_EOF__\n"
        )
        res = await session.exec(cmd, timeout_sec=timeout_sec)
        if not exec_succeeded(res):
            err = (exec_output(res) or ("pdf exec timed out" if res.get("timed_out") else "pdf exec failed"))[:400]
            return json.dumps({"ok": False, "error": err}), None
        info = parse_last_json(exec_output(res), dict)
        if not info.get("ok"):
            return json.dumps(info), None

        pending: PendingImage | None = None
        if info.get("rendered") and info.get("png_bytes", 0) > 0:
            if info["png_bytes"] > MAX_READ_FILE_BYTES:
                # Re-shrink via PIL inside task if oversized.
                shrink_cmd = (
                    f"python3 - {shlex.quote(tmp_png)} {shlex.quote(tmp_png)} null {MAX_IMAGE_DIM} <<'__PLE_SHRINK_EOF__'\n"
                    + _TASK_IMAGE_SHRINK_SCRIPT
                    + "\n__PLE_SHRINK_EOF__\n"
                )
                await session.exec(shrink_cmd, timeout_sec=20)
            raw = await session.read_file(tmp_png)
            norm, mime, _, sent_sz = await normalize_image_bytes(raw, crop_box=None, max_dim=MAX_IMAGE_DIM)
            b64 = base64.b64encode(norm).decode("ascii")
            info["sent_size"] = list(sent_sz)
            info["bytes"] = len(norm)
            label = f"[Attached PDF image: {path} page={page} region={list(region)} size={sent_sz[0]}x{sent_sz[1]}]"
            pending = PendingImage(label=label, mime=mime, b64=b64, width=sent_sz[0], height=sent_sz[1], raw_bytes=len(norm))
        else:
            info["note"] = "No PDF rasterizer (fitz/pdftoppm/pypdfium2) in task container; using extracted text/matches."
        info.pop("png_path", None)
        info.pop("png_bytes", None)
        return json.dumps(info), pending
    except Exception as exc:
        return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), None
    finally:
        await session.exec(f"rm -f {shlex.quote(tmp_png)}", timeout_sec=10)


def prune_old_images(messages: list[dict[str, Any]], max_images: int) -> int:
    """Keep at most `max_images` live image_url blocks, stubbing oldest images."""
    if max_images < 0:
        max_images = 0
    locations: list[tuple[int, int]] = []
    for mi, msg in enumerate(messages):
        content = msg.get("content")
        if isinstance(content, list):
            for pi, part in enumerate(content):
                if isinstance(part, dict) and part.get("type") == "image_url":
                    locations.append((mi, pi))
    to_drop = len(locations) - max_images
    if to_drop <= 0:
        return 0
    for mi, pi in locations[:to_drop]:
        messages[mi]["content"][pi] = {
            "type": "text",
            "text": "[Earlier image omitted from active context window; re-open if needed.]",
        }
    return to_drop


def strip_all_images(messages: list[dict[str, Any]]) -> int:
    """Replace all image_url blocks with text stubs (used on text-only 400 fallback)."""
    return prune_old_images(messages, max_images=0)
