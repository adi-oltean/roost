// An animated GIF from frames of pixels, with nothing but what Node has:
// there is no ffmpeg or ImageMagick to rely on here (docs/screenshots.md,
// rule 10). One palette for the whole animation, taken from what the frames
// hold most of; each frame after the first stores only the rectangle that
// changed, with what did not change inside it left transparent.
//
//   encode([{ w, h, data }], delayCs) -> Buffer      data: RGBA bytes, w*h*4
//   frames may carry `hold` (hundredths of a second) to stay up longer

function palette(frames) {
  // 32768 buckets of colour (5 bits a channel): how often each occurs, and
  // the sum of what fell in it, so a bucket's colour is the mean of its own.
  const n = new Uint32Array(32768), r = new Float64Array(32768), g = new Float64Array(32768), b = new Float64Array(32768);
  for (const f of frames) {
    const d = f.data;
    for (let i = 0; i < d.length; i += 4) {
      const k = ((d[i] >> 3) << 10) | ((d[i + 1] >> 3) << 5) | (d[i + 2] >> 3);
      n[k]++; r[k] += d[i]; g[k] += d[i + 1]; b[k] += d[i + 2];
    }
  }
  const keys = [];
  for (let k = 0; k < 32768; k++) if (n[k]) keys.push(k);
  keys.sort((x, y) => n[y] - n[x]);
  const top = keys.slice(0, 255);                 // 255 is kept for "unchanged"
  const pal = new Uint8Array(256 * 3);
  top.forEach((k, i) => { pal[i * 3] = Math.round(r[k] / n[k]); pal[i * 3 + 1] = Math.round(g[k] / n[k]); pal[i * 3 + 2] = Math.round(b[k] / n[k]); });
  const of = new Int16Array(32768).fill(-1);
  top.forEach((k, i) => { of[k] = i; });
  const nearest = (k) => {
    if (of[k] >= 0) return of[k];
    const R = ((k >> 10) & 31) << 3, G = ((k >> 5) & 31) << 3, B = (k & 31) << 3;
    let best = 0, bd = Infinity;
    for (let i = 0; i < top.length; i++) {
      const dr = pal[i * 3] - R, dg = pal[i * 3 + 1] - G, db = pal[i * 3 + 2] - B;
      const dd = dr * dr * 2 + dg * dg * 4 + db * db;
      if (dd < bd) { bd = dd; best = i; }
    }
    return (of[k] = best);
  };
  return { pal, nearest };
}

function lzw(px) {
  const out = [];
  let cur = 0, bits = 0;
  const emit = (code, size) => {
    cur |= code << bits; bits += size;
    while (bits >= 8) { out.push(cur & 255); cur >>>= 8; bits -= 8; }
  };
  const CLEAR = 256, END = 257;
  let dict = new Map(), next = 258, size = 9;
  emit(CLEAR, size);
  let prefix = px[0];
  for (let i = 1; i < px.length; i++) {
    const c = px[i], key = (prefix << 8) | c, hit = dict.get(key);
    if (hit !== undefined) { prefix = hit; continue; }
    emit(prefix, size);
    if (next < 4096) {
      dict.set(key, next++);
      if (next > (1 << size) && size < 12) size++;
    } else {
      emit(CLEAR, size);
      dict = new Map(); next = 258; size = 9;
    }
    prefix = c;
  }
  emit(prefix, size);
  emit(END, size);
  if (bits > 0) out.push(cur & 255);
  return out;
}

function encode(frames, delayCs = 10) {
  const w = frames[0].w, h = frames[0].h;
  const { pal, nearest } = palette(frames);
  const idx = frames.map((f) => {
    const d = f.data, o = new Uint8Array(w * h);
    for (let i = 0, p = 0; i < d.length; i += 4, p++)
      o[p] = nearest(((d[i] >> 3) << 10) | ((d[i + 1] >> 3) << 5) | (d[i + 2] >> 3));
    return o;
  });
  const u16 = (v) => [v & 255, (v >> 8) & 255];
  const out = [];
  const push = (a) => { for (const v of a) out.push(v); };
  push([...Buffer.from("GIF89a"), ...u16(w), ...u16(h), 0xF7, 0, 0]);
  push(pal);
  push([0x21, 0xFF, 11, ...Buffer.from("NETSCAPE2.0"), 3, 1, 0, 0, 0]);      // loop for ever
  // A frame that changes nothing only lengthens the one before it.
  const parts = [];
  for (let i = 0; i < idx.length; i++) {
    const hold = frames[i].hold || delayCs;
    if (i === 0) { parts.push({ x: 0, y: 0, w, h, px: idx[0], delay: hold, clear: false }); continue; }
    const a = idx[i - 1], b = idx[i];
    let x0 = w, y0 = h, x1 = -1, y1 = -1;
    for (let y = 0, p = 0; y < h; y++) for (let x = 0; x < w; x++, p++)
      if (a[p] !== b[p]) { if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; }
    if (x1 < 0) { parts[parts.length - 1].delay += hold; continue; }
    const fw = x1 - x0 + 1, fh = y1 - y0 + 1, px = new Uint8Array(fw * fh);
    for (let y = 0; y < fh; y++) for (let x = 0; x < fw; x++) {
      const p = (y0 + y) * w + x0 + x;
      px[y * fw + x] = a[p] === b[p] ? 255 : b[p];
    }
    parts.push({ x: x0, y: y0, w: fw, h: fh, px, delay: hold, clear: true });
  }
  for (const f of parts) {
    push([0x21, 0xF9, 4, (1 << 2) | (f.clear ? 1 : 0), ...u16(Math.min(65535, f.delay)), 255, 0]);
    push([0x2C, ...u16(f.x), ...u16(f.y), ...u16(f.w), ...u16(f.h), 0, 8]);
    const data = lzw(f.px);
    for (let i = 0; i < data.length; i += 255) {
      const n = Math.min(255, data.length - i);
      out.push(n);
      for (let j = 0; j < n; j++) out.push(data[i + j]);
    }
    out.push(0);
  }
  out.push(0x3B);
  return Buffer.from(out);
}

module.exports = { encode };
