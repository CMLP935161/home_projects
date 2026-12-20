"""Generate Script-Fu (TinyScheme) code for GIMP 2.10 batch mode.

Every operation is a small Scheme expression that works on two variables bound
by the per-file wrapper: ``img`` (the image id) and ``drw`` (the active drawable,
refreshed after each step because some operations replace it).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field


def q(s: str) -> str:
    """Quote a Python string as a Scheme string literal."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def num(x: float) -> str:
    """Format a number for Scheme (always with a decimal point for floats)."""
    if isinstance(x, bool):
        return "TRUE" if x else "FALSE"
    if isinstance(x, int):
        return str(x)
    return repr(float(x))


# Helpers prepended to every batch command: GIMP evaluates each -b string
# in a fresh environment, so definitions do not carry over between them.
PRELUDE = r"""
(define (gcli-drw img) (car (gimp-image-get-active-drawable img)))

(define (gcli-resize img w h)
  (let* ((ow (car (gimp-image-width img)))
         (oh (car (gimp-image-height img)))
         (nw (cond ((> w 0) w) ((> h 0) (max 1 (round (/ (* ow h) oh)))) (else ow)))
         (nh (cond ((> h 0) h) ((> w 0) (max 1 (round (/ (* oh w) ow)))) (else oh))))
    (gimp-image-scale img nw nh)))

(define (gcli-scale img pct)
  (gimp-image-scale img
    (max 1 (round (* (car (gimp-image-width img)) pct 0.01)))
    (max 1 (round (* (car (gimp-image-height img)) pct 0.01)))))

(define (gcli-fit img mw mh)
  (let* ((ow (car (gimp-image-width img)))
         (oh (car (gimp-image-height img)))
         (r (min 1 (/ mw ow) (/ mh oh))))
    (if (< r 1)
        (gimp-image-scale img (max 1 (round (* ow r))) (max 1 (round (* oh r)))))))

(define (gcli-base-name t)
  (cond ((= t RGB) "rgb") ((= t GRAY) "gray") ((= t INDEXED) "indexed") (else "unknown")))

(define (gcli-json-str s)
  (let loop ((cs (string->list s)) (acc '()))
    (if (null? cs)
        (string-append "\"" (list->string (reverse acc)) "\"")
        (let ((c (car cs)))
          (loop (cdr cs)
                (cond ((char=? c #\") (append (list #\" #\\) acc))
                      ((char=? c #\\) (append (list #\\ #\\) acc))
                      (else (cons c acc))))))))

(define (gcli-emit port . parts)
  (for-each (lambda (p) (display p port)) parts)
  (newline port))

(define (gcli-prepare-save img out)
  (let ((lower (string-downcase out)))
    (cond ((gcli-ends lower ".xcf") (gcli-drw img))
          ((or (gcli-ends lower ".jpg") (gcli-ends lower ".jpeg") (gcli-ends lower ".bmp"))
           (car (gimp-image-flatten img)))
          ((> (car (gimp-image-get-layers img)) 1)
           (car (gimp-image-merge-visible-layers img CLIP-TO-IMAGE)))
          (else (gcli-drw img)))))

(define (gcli-ends s suffix)
  (let ((ls (string-length s)) (lx (string-length suffix)))
    (and (>= ls lx) (string=? (substring s (- ls lx) ls) suffix))))
"""


@dataclass
class Op:
    """One pipeline step: its name, user-facing argument, and Scheme body."""

    name: str
    arg: str | None
    code: str


@dataclass
class Job:
    index: int
    src: str
    dst: str | None  # None = info only, no save
    ops: list[Op] = field(default_factory=list)


def job_block(job: Job, status_file: str) -> str:
    """Scheme for one file. Writes one JSON line to status_file on success.

    The whole body is inside ``catch`` so a bad file reports an error line
    and the batch continues with the next file.
    """
    steps = "\n".join(
        f"    (set! gcli-step {q(op.name)})\n    {op.code}\n    (set! drw (gcli-drw img))"
        for op in job.ops
    )
    if job.dst is not None:
        save = (
            f"    (set! gcli-step \"save\")\n"
            f"    (set! drw (gcli-prepare-save img {q(job.dst)}))\n"
            f"    (gimp-file-save RUN-NONINTERACTIVE img drw {q(job.dst)} {q(job.dst)})"
        )
    else:
        save = ""
    return "(begin\n" + PRELUDE + f"""
(let ((port (open-output-file {q(status_file)})) (gcli-step "load"))
  (catch
    (begin
      (gcli-emit port "{{\\"index\\":{job.index},\\"ok\\":false,\\"step\\":" (gcli-json-str gcli-step) "}}")
      (close-output-port port))
    (let* ((img (car (gimp-file-load RUN-NONINTERACTIVE {q(job.src)} {q(job.src)})))
           (drw (gcli-drw img))
           (iw (car (gimp-image-width img)))
           (ih (car (gimp-image-height img))))
{steps}
      (let ((w (car (gimp-image-width img)))
            (h (car (gimp-image-height img)))
            (t (car (gimp-image-base-type img)))
            (nl (car (gimp-image-get-layers img)))
            (alpha (car (gimp-drawable-has-alpha drw))))
{save}
        (gcli-emit port "{{\\"index\\":{job.index},\\"ok\\":true"
                   ",\\"input_size\\":[" iw "," ih "]"
                   ",\\"width\\":" w ",\\"height\\":" h
                   ",\\"mode\\":" (gcli-json-str (gcli-base-name t))
                   ",\\"layers\\":" nl
                   ",\\"alpha\\":" (if (= alpha TRUE) "true" "false") "}}")
        (close-output-port port)
        (gimp-image-delete img))))))
"""


# ---------------------------------------------------------------- operations

def _int(s: str, what: str) -> int:
    try:
        return int(s)
    except ValueError:
        raise ValueError(f"{what}: expected an integer, got {s!r}") from None


def _float(s: str, what: str) -> float:
    try:
        return float(s)
    except ValueError:
        raise ValueError(f"{what}: expected a number, got {s!r}") from None


def op_resize(arg: str) -> str:
    """WxH, Wx (keep aspect), xH (keep aspect), or N% ."""
    a = arg.strip().lower()
    if a.endswith("%"):
        pct = _float(a[:-1], "resize")
        if pct <= 0:
            raise ValueError("resize: percent must be > 0")
        return f"(gcli-scale img {num(pct)})"
    if "x" not in a:
        raise ValueError("resize: use WxH, Wx, xH or N%")
    w, h = a.split("x", 1)
    wi = _int(w, "resize width") if w else 0
    hi = _int(h, "resize height") if h else 0
    if wi < 0 or hi < 0 or (wi == 0 and hi == 0):
        raise ValueError("resize: give a positive width and/or height")
    return f"(gcli-resize img {wi} {hi})"


def op_fit(arg: str) -> str:
    """Shrink to fit inside WxH, keeping aspect; never enlarges."""
    if "x" not in arg.lower():
        raise ValueError("fit: use WxH")
    w, h = arg.lower().split("x", 1)
    wi, hi = _int(w, "fit width"), _int(h, "fit height")
    if wi <= 0 or hi <= 0:
        raise ValueError("fit: width and height must be > 0")
    return f"(gcli-fit img {wi} {hi})"


def op_crop(arg: str) -> str:
    """WxH+X+Y"""
    try:
        size, x, y = arg.split("+")
        w, h = size.lower().split("x")
        wi, hi, xi, yi = int(w), int(h), int(x), int(y)
    except ValueError:
        raise ValueError("crop: use WxH+X+Y, e.g. 400x300+10+20") from None
    if wi <= 0 or hi <= 0 or xi < 0 or yi < 0:
        raise ValueError("crop: width/height must be > 0 and offsets >= 0")
    return f"(gimp-image-crop img {wi} {hi} {xi} {yi})"


def op_rotate(arg: str) -> str:
    deg = _float(arg, "rotate") % 360
    exact = {90.0: "ROTATE-90", 180.0: "ROTATE-180", 270.0: "ROTATE-270"}
    if deg == 0:
        return "#t"
    if deg in exact:
        return f"(gimp-image-rotate img {exact[deg]})"
    rad = math.radians(deg)
    return (
        "(begin (gimp-image-flatten img) "
        "(gimp-layer-add-alpha (gcli-drw img)) "
        f"(gimp-item-transform-rotate (gcli-drw img) {num(rad)} TRUE 0 0) "
        "(gimp-image-resize-to-layers img))"
    )


def op_flip(arg: str) -> str:
    a = arg.lower()
    if a in ("h", "horizontal"):
        return "(gimp-image-flip img ORIENTATION-HORIZONTAL)"
    if a in ("v", "vertical"):
        return "(gimp-image-flip img ORIENTATION-VERTICAL)"
    raise ValueError("flip: use h or v")


def op_blur(arg: str) -> str:
    r = _float(arg, "blur")
    if r <= 0:
        raise ValueError("blur: radius must be > 0")
    return f"(plug-in-gauss RUN-NONINTERACTIVE img drw {num(r)} {num(r)} 0)"


def op_sharpen(arg: str) -> str:
    """RADIUS[,AMOUNT[,THRESHOLD]] for unsharp mask."""
    parts = [p for p in arg.split(",") if p]
    if not 1 <= len(parts) <= 3:
        raise ValueError("sharpen: use RADIUS[,AMOUNT[,THRESHOLD]]")
    radius = _float(parts[0], "sharpen radius")
    amount = _float(parts[1], "sharpen amount") if len(parts) > 1 else 0.5
    thresh = _int(parts[2], "sharpen threshold") if len(parts) > 2 else 0
    return (
        f"(plug-in-unsharp-mask RUN-NONINTERACTIVE img drw "
        f"{num(radius)} {num(amount)} {thresh})"
    )


def op_brightness_contrast(arg: str) -> str:
    """B,C each in -1..1"""
    try:
        b, c = (float(x) for x in arg.split(","))
    except ValueError:
        raise ValueError("brightness-contrast: use B,C with values in -1..1") from None
    if not (-1 <= b <= 1 and -1 <= c <= 1):
        raise ValueError("brightness-contrast: values must be in -1..1")
    return f"(gimp-drawable-brightness-contrast drw {num(b)} {num(c)})"


def op_canvas(arg: str) -> str:
    """WxH: resize canvas, centring the image."""
    try:
        w, h = (int(v) for v in arg.lower().split("x"))
    except ValueError:
        raise ValueError("canvas: use WxH") from None
    if w <= 0 or h <= 0:
        raise ValueError("canvas: width and height must be > 0")
    return (
        f"(begin (gimp-image-resize img {w} {h} "
        f"(round (/ (- {w} (car (gimp-image-width img))) 2)) "
        f"(round (/ (- {h} (car (gimp-image-height img))) 2))) "
        "(gimp-layer-resize-to-image-size (gcli-drw img)))"
    )


def _noarg(code: str):
    def f(_arg: str | None) -> str:
        return code
    return f


# name -> (metavar or None for flags, builder, help)
OPERATIONS: dict[str, tuple[str | None, object, str]] = {
    "resize": ("WxH|Wx|xH|N%", op_resize, "Scale the image; omit one side to keep aspect ratio."),
    "fit": ("WxH", op_fit, "Shrink to fit within WxH, keeping aspect ratio (never enlarges)."),
    "crop": ("WxH+X+Y", op_crop, "Crop to a rectangle."),
    "canvas": ("WxH", op_canvas, "Change canvas size, keeping the image centred."),
    "rotate": ("DEG", op_rotate, "Rotate clockwise; 90/180/270 are lossless."),
    "flip": ("h|v", op_flip, "Mirror horizontally or vertically."),
    "autocrop": (None, _noarg("(plug-in-autocrop RUN-NONINTERACTIVE img drw)"),
                 "Trim borders of uniform colour."),
    "grayscale": (None, _noarg("(if (not (= (car (gimp-image-base-type img)) GRAY)) "
                               "(gimp-image-convert-grayscale img))"),
                  "Convert to grayscale mode."),
    "desaturate": (None, _noarg("(if (= (car (gimp-drawable-is-rgb drw)) TRUE) "
                                "(gimp-drawable-desaturate drw DESATURATE-LUMINANCE))"),
                   "Remove colour but stay in RGB mode."),
    "invert": (None, _noarg("(gimp-drawable-invert drw FALSE)"), "Invert colours."),
    "auto-levels": (None, _noarg("(gimp-drawable-levels-stretch drw)"),
                    "Stretch levels automatically."),
    "equalize": (None, _noarg("(gimp-drawable-equalize drw FALSE)"), "Equalize histogram."),
    "blur": ("RADIUS", op_blur, "Gaussian blur."),
    "sharpen": ("R[,AMT[,THR]]", op_sharpen, "Unsharp mask (default amount 0.5)."),
    "brightness-contrast": ("B,C", op_brightness_contrast,
                            "Adjust brightness and contrast, each -1..1."),
    "flatten": (None, _noarg("(gimp-image-flatten img)"),
                "Merge all layers and remove transparency."),
    "merge": (None, _noarg("(gimp-image-merge-visible-layers img CLIP-TO-IMAGE)"),
              "Merge visible layers, keeping transparency."),
    "strip-alpha": (None, _noarg("(if (= (car (gimp-drawable-has-alpha drw)) TRUE) "
                                 "(gimp-layer-flatten drw))"),
                    "Remove the alpha channel of the active layer."),
}


def build_op(name: str, arg: str | None) -> Op:
    _metavar, builder, _help = OPERATIONS[name]
    return Op(name=name, arg=arg, code=builder(arg))  # type: ignore[operator]
