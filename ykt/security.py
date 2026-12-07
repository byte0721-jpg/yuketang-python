# -*- coding: utf-8 -*-
"""雨课堂作业页「安全核验」自动完成。

核验弹层在 `#homework-automation-risk-challenge` 的 shadow DOM 里，点位用
canvas 绘制（起 → 1 → 2 → 3 → 终）。DOM 读不到文字，所以由注入的
`CANVAS_TEXT_RECORDER` 记录 fillText 坐标，再按 起→1→2→3→终 画一条
Catmull-Rom 曲线，用真实鼠标事件（Playwright CDP，isTrusted=true）
在约 1.0~1.5 秒内按住拖动完成。
"""
from __future__ import annotations

import math
import random
import re
import time

HOST_ID = "homework-automation-risk-challenge"
HOST_SELECTOR = "#" + HOST_ID
LABELS = ("起", "1", "2", "3", "终")

# 允许英文界面 / 不同文案
_ALIASES = {
    "起点": "起",
    "start": "起",
    "startpoint": "起",
    "start point": "起",
    "终点": "终",
    "end": "终",
    "finish": "终",
    "finishpoint": "终",
    "endpoint": "终",
}

_STATUS_FAIL_RE = re.compile(r"失败|错误|重试|fail|error|wrong", re.IGNORECASE)
_STATUS_OK_RE = re.compile(r"成功|通过|success|passed", re.IGNORECASE)


def _label(text: str) -> str | None:
    t = (text or "").strip()
    if t in LABELS:
        return t
    low = t.lower().replace("_", "")
    if low in _ALIASES:
        return _ALIASES[low]
    return None


_GEOM_JS = r"""
(sel) => {
  const host = document.querySelector(sel);
  if (!host || !document.contains(host)) return null;
  const hs = getComputedStyle(host);
  if (hs.display === 'none' || hs.visibility === 'hidden') return null;
  const sr = host.shadowRoot;
  const canvas = sr && sr.querySelector('canvas');
  if (canvas) {
    const box = canvas.getBoundingClientRect();
    const style = getComputedStyle(canvas);
    if (box.width >= 40 && box.height >= 30 &&
        style.display !== 'none' && style.visibility !== 'hidden') {
      return {
        x: box.x, y: box.y, w: box.width, h: box.height,
        bw: canvas.width || 0, bh: canvas.height || 0
      };
    }
  }
  // shadow root 为 closed 时外部拿不到 canvas：用 fillText 记录器里保存的矩形
  const log = window.__yktCanvasText || [];
  for (let i = log.length - 1; i >= 0; i--) {
    const e = log[i];
    if (e.cw >= 40 && e.ch >= 30) {
      return { x: e.left, y: e.top, w: e.cw, h: e.ch, bw: e.w || 0, bh: e.h || 0 };
    }
  }
  return null;
}
"""


def _frame_offset(ctx) -> tuple[float, float]:
    """Playwright 的 page.mouse 使用主页面视口坐标，iframe 内要加偏移。"""
    try:
        if not hasattr(ctx, "frame_element"):
            return 0.0, 0.0
        box = ctx.frame_element().bounding_box()
        if box:
            return float(box.get("x") or 0.0), float(box.get("y") or 0.0)
    except Exception:
        pass
    return 0.0, 0.0


def find_challenge(page) -> tuple[object, dict] | None:
    """返回 (context, canvas geometry)；没有可见核验时返回 None。"""
    contexts = [page]
    try:
        contexts.extend(f for f in page.frames if f != page.main_frame)
    except Exception:
        pass
    for ctx in contexts:
        try:
            geom = ctx.evaluate(_GEOM_JS, HOST_SELECTOR)
        except Exception:
            continue
        if geom:
            return ctx, geom
    return None


def challenge_visible(page) -> bool:
    return find_challenge(page) is not None


def _status_text(ctx) -> str:
    try:
        return str(
            ctx.evaluate(
                r"""
                (sel) => {
                  const host = document.querySelector(sel);
                  const sr = host && host.shadowRoot;
                  if (!sr) return '';
                  const node = sr.querySelector('.status, .error');
                  return node ? (node.innerText || '') : '';
                }
                """,
                HOST_SELECTOR,
            )
            or ""
        )
    except Exception:
        return ""


def _read_points(ctx, geom: dict) -> list[tuple[float, float]] | None:
    try:
        entries = ctx.evaluate("() => (window.__yktCanvasText || []).slice(-240)") or []
    except Exception:
        return None
    latest: dict[str, dict] = {}
    for entry in entries:
        key = _label(entry.get("t"))
        if key:
            latest[key] = entry
    if not all(label in latest for label in LABELS):
        return None
    bw = float(geom.get("bw") or 0) or float(geom.get("w") or 1)
    bh = float(geom.get("bh") or 0) or float(geom.get("h") or 1)
    width, height = float(geom["w"]), float(geom["h"])
    raw = [(float(latest[label]["x"]), float(latest[label]["y"])) for label in LABELS]
    # 高分屏下 canvas.width 可能是 CSS 尺寸的 N 倍：
    # 若坐标本身就落在 CSS 尺寸内（绘制时已 ctx.scale），不要再缩放。
    if max(x for x, _ in raw) <= width * 1.02 and max(y for _, y in raw) <= height * 1.02:
        sx = sy = 1.0
    else:
        sx = width / bw
        sy = height / bh
    ox, oy = _frame_offset(ctx)
    return [
        (
            ox + float(geom["x"]) + float(latest[label]["x"]) * sx,
            oy + float(geom["y"]) + float(latest[label]["y"]) * sy,
        )
        for label in LABELS
    ]


def _prime_points(ctx) -> None:
    """兜底：记录器没装上的旧页面，装上后触发一次重绘。"""
    from .js import CANVAS_TEXT_RECORDER

    try:
        ctx.evaluate(CANVAS_TEXT_RECORDER)
        ctx.evaluate(
            r"""
            (sel) => {
              const host = document.querySelector(sel);
              const canvas = host && host.shadowRoot && host.shadowRoot.querySelector('canvas');
              if (!canvas) return;
              const r = canvas.getBoundingClientRect();
              canvas.dispatchEvent(new PointerEvent('pointermove', {
                bubbles: true, clientX: r.x + r.width / 2, clientY: r.y + r.height / 2,
                pointerId: 1, pointerType: 'mouse', isPrimary: true
              }));
            }
            """,
            HOST_SELECTOR,
        )
    except Exception:
        pass


def _hermite(p0, p1, p2, p3, t):
    # Catmull-Rom 切向量
    m1x, m1y = (p2[0] - p0[0]) * 0.5, (p2[1] - p0[1]) * 0.5
    m2x, m2y = (p3[0] - p1[0]) * 0.5, (p3[1] - p1[1]) * 0.5
    t2, t3 = t * t, t * t * t
    h00 = 2 * t3 - 3 * t2 + 1
    h10 = t3 - 2 * t2 + t
    h01 = -2 * t3 + 3 * t2
    h11 = t3 - t2
    return (
        h00 * p1[0] + h10 * m1x + h01 * p2[0] + h11 * m2x,
        h00 * p1[1] + h10 * m1y + h01 * p2[1] + h11 * m2y,
    )


def _curve(points: list[tuple[float, float]], per_segment: int = 14) -> list[tuple[float, float]]:
    pts = [points[0]] + list(points) + [points[-1]]
    out: list[tuple[float, float]] = []
    for i in range(1, len(pts) - 2):
        for step in range(per_segment):
            out.append(_hermite(pts[i - 1], pts[i], pts[i + 1], pts[i + 2], step / per_segment))
    out.append(points[-1])

    # 轻微曲线抖动，避免完全笔直的机械轨迹；端点保持精确。
    phase = random.uniform(0, math.tau)
    amp = random.uniform(0.5, 1.2)
    jittered: list[tuple[float, float]] = [out[0]]
    for i in range(1, len(out) - 1):
        x0, y0 = out[i - 1]
        x1, y1 = out[i + 1]
        dx, dy = x1 - x0, y1 - y0
        length = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / length, dx / length
        off = amp * math.sin(phase + i * 0.21)
        x, y = out[i]
        jittered.append((x + nx * off, y + ny * off))
    jittered.append(out[-1])
    return jittered


def _drag(page, points: list[tuple[float, float]]) -> None:
    start = points[0]
    end = points[-1]
    # 从起点斜上方接近，先动再按下
    ax, ay = start[0] - random.uniform(8, 18), start[1] + random.uniform(4, 12)
    page.mouse.move(ax, ay)
    for k in range(1, 7):
        page.mouse.move(ax + (start[0] - ax) * k / 6, ay + (start[1] - ay) * k / 6)
        page.wait_for_timeout(random.randint(6, 14))
    page.wait_for_timeout(random.randint(45, 95))
    page.mouse.down()
    page.wait_for_timeout(random.randint(45, 85))

    path = _curve(points)
    duration = random.uniform(1.02, 1.32)
    started = time.time()
    total = len(path) - 1
    for i in range(1, total):
        x, y = path[i]
        page.mouse.move(x, y)
        target = duration * i / total
        remaining = target - (time.time() - started)
        if remaining > 0:
            page.wait_for_timeout(max(1, int(remaining * 1000)))
    page.mouse.move(*end)
    page.wait_for_timeout(random.randint(20, 60))
    page.mouse.up()


def solve_challenge(page, log, attempts: int = 3, pump=None) -> bool:
    """自动完成安全核验；成功返回 True。"""
    for attempt in range(1, attempts + 1):
        found = find_challenge(page)
        if not found:
            return True
        ctx, geom = found
        points = _read_points(ctx, geom)
        if not points:
            _prime_points(ctx)
            page.wait_for_timeout(150)
            found = find_challenge(page)
            if not found:
                return True
            ctx, geom = found
            points = _read_points(ctx, geom)
        if not points:
            log.warning("安全核验：读不到 起/1/2/3/终 坐标")
            return False

        log.info(f"安全核验：曲线拖动 起→1→2→3→终（第 {attempt}/{attempts} 次）")
        _drag(page, points)

        deadline = time.time() + 3.0
        while time.time() < deadline:
            if pump is not None:
                try:
                    pump()
                except Exception:
                    pass
            found = find_challenge(page)
            if not found:
                return True
            status = _status_text(found[0])
            if _STATUS_OK_RE.search(status):
                return True
            if _STATUS_FAIL_RE.search(status):
                log.warning("安全核验：本次轨迹未通过，重试")
                break
            page.wait_for_timeout(200)
    return find_challenge(page) is None
