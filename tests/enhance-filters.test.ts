import { describe, expect, it } from "vitest";
import { defaultSettings } from "@/lib/cards/types";
import { bilateralFilter, localContrastClahe, processPixels } from "@/lib/image/enhance";

function rgba(w: number, h: number, value: (x: number, y: number) => number) {
  const data = new Uint8ClampedArray(w * h * 4);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4;
      const v = value(x, y);
      data[i] = v;
      data[i + 1] = v;
      data[i + 2] = v;
      data[i + 3] = 255;
    }
  }
  return data;
}

function lcg(seed: number) {
  let state = seed;
  return () => {
    state = (state * 1664525 + 1013904223) >>> 0;
    return state / 0xffffffff;
  };
}

function stdDev(data: Uint8ClampedArray) {
  let sum = 0;
  let sumSq = 0;
  const n = data.length / 4;
  for (let i = 0; i < data.length; i += 4) {
    sum += data[i];
    sumSq += data[i] * data[i];
  }
  const mean = sum / n;
  return Math.sqrt(sumSq / n - mean * mean);
}

describe("bilateral filter", () => {
  it("leaves a flat image unchanged", () => {
    const src = rgba(16, 16, () => 120);
    expect(Array.from(bilateralFilter(src, 16, 16))).toEqual(Array.from(src));
  });

  it("smooths noise inside a flat region", () => {
    const random = lcg(7);
    const src = rgba(40, 40, () => 120 + Math.round((random() - 0.5) * 20));
    const out = bilateralFilter(src, 40, 40);
    expect(stdDev(out)).toBeLessThan(stdDev(src));
  });

  it("keeps a strong step edge sharp", () => {
    const src = rgba(20, 8, (x) => (x < 10 ? 20 : 220));
    const out = bilateralFilter(src, 20, 8);
    const row = 4 * 20 * 4;
    expect(out[row + 9 * 4]).toBeLessThan(40);
    expect(out[row + 10 * 4]).toBeGreaterThan(200);
  });
});

describe("CLAHE local contrast", () => {
  it("leaves a flat image unchanged", () => {
    const src = rgba(64, 64, () => 90);
    expect(Array.from(localContrastClahe(src, 64, 64))).toEqual(Array.from(src));
  });

  it("widens the contrast of a low-contrast image", () => {
    const random = lcg(11);
    const src = rgba(96, 96, () => 118 + Math.round(random() * 24));
    const out = localContrastClahe(src, 96, 96);
    expect(stdDev(out)).toBeGreaterThan(stdDev(src));
  });

  it("keeps alpha and stays in range", () => {
    const random = lcg(3);
    const src = rgba(33, 47, () => Math.round(random() * 255));
    const out = localContrastClahe(src, 33, 47);
    for (let i = 0; i < out.length; i += 4) {
      expect(out[i + 3]).toBe(255);
      expect(out[i]).toBeGreaterThanOrEqual(0);
      expect(out[i]).toBeLessThanOrEqual(255);
    }
  });
});

describe("processPixels with the batch filters", () => {
  it("is unchanged from the single scanner when both filters are off", () => {
    const random = lcg(5);
    const src = rgba(30, 30, () => Math.round(random() * 255));
    const off = processPixels(src, 30, 30, { ...defaultSettings, bilateral: false, clahe: false });
    const base = processPixels(src, 30, 30, defaultSettings);
    expect(Array.from(off.data)).toEqual(Array.from(base.data));
  });

  it("runs both filters when enabled", () => {
    const random = lcg(9);
    const src = rgba(48, 48, () => 110 + Math.round(random() * 30));
    const plain = processPixels(src, 48, 48, { ...defaultSettings, bilateral: false, clahe: false });
    const filtered = processPixels(src, 48, 48, { ...defaultSettings, bilateral: true, clahe: true });
    expect(Array.from(filtered.data)).not.toEqual(Array.from(plain.data));
  });
});
