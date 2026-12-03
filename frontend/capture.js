// Renders what the IDE tab currently shows (the visible viewport) to an image for the user's MCP
// agent. Loaded on demand by qnb/static/agentlink.js; exposed as window.QNBCapture.
import { domToCanvas } from "modern-screenshot";

const MIME = { jpeg: "image/jpeg", png: "image/png", webp: "image/webp" };

function toBlob(canvas, type, quality) {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("이미지 인코딩 실패"))), type, quality);
  });
}

function shrink(canvas, factor) {
  const out = document.createElement("canvas");
  out.width = Math.max(1, Math.round(canvas.width * factor));
  out.height = Math.max(1, Math.round(canvas.height * factor));
  const ctx = out.getContext("2d");
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(canvas, 0, 0, out.width, out.height);
  return out;
}

function crop(canvas, rect, scale) {
  const out = document.createElement("canvas");
  out.width = Math.max(1, Math.round(rect.width * scale));
  out.height = Math.max(1, Math.round(rect.height * scale));
  out.getContext("2d").drawImage(canvas, Math.round(rect.x * scale), Math.round(rect.y * scale), out.width, out.height,
    0, 0, out.width, out.height);
  return out;
}

// rect: the part of the viewport to keep, in CSS pixels ({x, y, width, height}); omitted = all of it
export async function capture({ format = "jpeg", maxWidth = 1280, quality = 0.8, maxBytes = 1900000, filter = null, rect = null } = {}) {
  const width = window.innerWidth;
  const height = window.innerHeight;
  // the kept part, not the whole screen, decides the resolution: a small area stays sharp
  const scale = Math.min(window.devicePixelRatio || 1, maxWidth / (rect ? rect.width : width));
  const background = getComputedStyle(document.body).backgroundColor;
  let canvas = await domToCanvas(document.body, {
    width, height, scale,
    backgroundColor: background && background !== "rgba(0, 0, 0, 0)" ? background : getComputedStyle(document.documentElement).backgroundColor || "#fff",
    style: { transform: `translate(${-window.scrollX}px, ${-window.scrollY}px)` },
    filter,
    timeout: 8000,
  });
  if (rect) canvas = crop(canvas, rect, scale);
  let type = MIME[format] || MIME.jpeg;
  let q = quality;
  let blob = await toBlob(canvas, type, q);
  // stay under the encrypted link's frame limit: lossless → lossy, then lower quality, then smaller
  for (let i = 0; blob.size > maxBytes && i < 8; i++) {
    if (type === MIME.png) type = MIME.jpeg;
    else if (q > 0.5) q = Math.max(0.5, q - 0.15);
    else canvas = shrink(canvas, 0.75);
    blob = await toBlob(canvas, type, q);
  }
  if (blob.size > maxBytes) throw new Error("캡처 이미지가 너무 큽니다.");
  return { blob, width: canvas.width, height: canvas.height };
}
