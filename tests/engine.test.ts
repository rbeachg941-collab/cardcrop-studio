import { afterEach, describe, expect, it } from "vitest";
import { engineConfig, engineHeaders, enginePath, engineUrl } from "@/lib/engine";

describe("enginePath", () => {
  it("allows the engine's public API", () => {
    expect(enginePath(["health"])).toBe("health");
    expect(enginePath(["v1", "batches"])).toBe("v1/batches");
    expect(enginePath(["v1", "batches", "abc123", "photos"])).toBe("v1/batches/abc123/photos");
    expect(enginePath(["v1", "listings", "L1", "publish"])).toBe("v1/listings/L1/publish");
    expect(enginePath(["v1", "ebay", "callback"])).toBe("v1/ebay/callback");
  });

  it("rejects anything else", () => {
    expect(enginePath([])).toBeNull();
    expect(enginePath(["docs"])).toBeNull();
    expect(enginePath(["openapi.json"])).toBeNull();
    expect(enginePath(["v1"])).toBeNull();
    expect(enginePath(["v1", "admin"])).toBeNull();
    expect(enginePath(["v1", "assets", ".."])).toBeNull();
    expect(enginePath(["v1", "assets", "a/b"])).toBeNull();
    expect(enginePath(["v2", "batches"])).toBeNull();
  });
});

describe("engineConfig", () => {
  const saved = { url: process.env.ENGINE_URL, key: process.env.ENGINE_API_KEY };
  afterEach(() => {
    process.env.ENGINE_URL = saved.url;
    process.env.ENGINE_API_KEY = saved.key;
    if (saved.url === undefined) delete process.env.ENGINE_URL;
    if (saved.key === undefined) delete process.env.ENGINE_API_KEY;
  });

  it("is off without ENGINE_URL", () => {
    delete process.env.ENGINE_URL;
    expect(engineConfig()).toBeNull();
  });

  it("joins paths under a base path and sends the key", () => {
    process.env.ENGINE_URL = "https://engine.example.com/cardcrop";
    process.env.ENGINE_API_KEY = " secret ";
    const config = engineConfig()!;
    expect(engineUrl(config, "v1/inventory", "?q=reigns").toString()).toBe("https://engine.example.com/cardcrop/v1/inventory?q=reigns");
    expect(engineHeaders(config, { accept: "application/json" }).get("x-engine-key")).toBe("secret");
  });

  it("rejects non-HTTP schemes", () => {
    process.env.ENGINE_URL = "file:///etc/passwd";
    expect(() => engineConfig()).toThrow(/HTTP/);
  });
});
