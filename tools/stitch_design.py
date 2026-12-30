import base64
import json
import time
from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parents[1]
DESIGNS_DIR = ROOT / ".stitch" / "designs"
DESIGNS_DIR.mkdir(parents=True, exist_ok=True)

cfg = json.loads(Path.home() / ".gemini" / "config" / "mcp_config.json".read_text(encoding="utf-8"))
st = cfg["mcpServers"]["stitch"]
API_HEADERS = dict(st["headers"])
MCP_HEADERS = dict(st["headers"])
MCP_HEADERS.update({"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
URL = st["serverUrl"]

_req_id = 0


def mcp_call(client: httpx.Client, tool_name: str, arguments: dict) -> dict:
    global _req_id
    _req_id += 1
    payload = {
        "jsonrpc": "2.0",
        "id": _req_id,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments},
    }
    resp = client.post(URL, headers=MCP_HEADERS, json=payload)
    resp.raise_for_status()
    data = resp.json()
    if "error" in data:
        raise RuntimeError(f"MCP error calling {tool_name}: {data['error']}")
    res = data["result"]
    if res.get("structuredContent"):
        return res["structuredContent"]
    for part in res.get("content", []):
        if part.get("type") == "text":
            try:
                return json.loads(part["text"])
            except Exception:
                return {"text": part["text"]}
    return res


def extract_screens(obj) -> list[dict]:
    found = []
    if isinstance(obj, dict):
        if ("screenshot" in obj or "htmlCode" in obj) and "name" in obj:
            found.append(obj)
            return found
        for v in obj.values():
            found.extend(extract_screens(v))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(extract_screens(item))
    return found


def download_asset(client: httpx.Client, url: str) -> bytes:
    r = client.get(url, headers=API_HEADERS, follow_redirects=True)
    if r.status_code in (401, 403):
        r = client.get(url, follow_redirects=True)
    r.raise_for_status()
    body = r.content
    # Stitch returns {"dataString": <base64>} wrappers, not raw bytes
    if body[:1] == b"{":
        try:
            return base64.b64decode(json.loads(body)["dataString"])
        except (ValueError, KeyError):
            pass
    return body


def save_screen_assets(client: httpx.Client, screen: dict, slug: str) -> None:
    (DESIGNS_DIR / f"{slug}.json").write_text(json.dumps(screen, indent=2, ensure_ascii=False), encoding="utf-8")
    ss_url = (screen.get("screenshot") or {}).get("downloadUrl")
    html_url = (screen.get("htmlCode") or {}).get("downloadUrl")
    if ss_url:
        content = download_asset(client, ss_url)
        (DESIGNS_DIR / f"{slug}.png").write_bytes(content)
        print(f"  Saved PNG -> {slug}.png ({len(content)} bytes)")
    if html_url:
        content = download_asset(client, html_url)
        (DESIGNS_DIR / f"{slug}.html").write_bytes(content)
        print(f"  Saved HTML -> {slug}.html ({len(content)} bytes)")


with httpx.Client(timeout=240.0) as client:
    client.post(
        URL,
        headers=MCP_HEADERS,
        json={
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "tlt-stitch", "version": "1.0"}},
        },
    ).raise_for_status()

    projs = mcp_call(client, "list_projects", {}).get("projects", [])
    proj_id = ""
    for p in projs:
        if p.get("title") == "Teams Live Translator Studio v3":
            proj_id = p["name"].split("/")[-1]
            break
    if not proj_id:
        created = mcp_call(client, "create_project", {"title": "Teams Live Translator Studio v3"})
        proj_id = created["name"].split("/")[-1]
    print("Project ID:", proj_id)

    existing = mcp_call(client, "list_screens", {"projectId": proj_id}).get("screens", [])
    print(f"Existing screens in project: {len(existing)}")

    if existing:
        hud_screens = [mcp_call(client, "get_screen", {"name": existing[0]["name"]})]
    else:
        hud_prompt = """
A sleek, studio-grade desktop floating overlay window for a real-time bilingual voice translator app called "Teams Live Translator" (Traditional Chinese UI labels).
The aesthetic must feel editorial, calm, refined, and architectural like a broadcast audio studio console — crisp hairline borders, subtle elevated glassmorphism surface layers, zero loud neon glows, sharp alignment, generous negative space.

**PLATFORM:** Desktop Application Window (1120x420 translucent floating desktop HUD), dark studio charcoal-slate atmosphere.

**PAGE STRUCTURE:**
1. **Top Control Deck (compact two-row command bar with subtle 1px hairline divider):**
   - Left status pill: pulsing live emerald status dot, label "即時監聽中", sleek thin audio level meter bar, and compact language pair chip "AUTO → 繁中".
   - Middle functional control clusters grouped cleanly inside subtle pill containers:
     * Source cluster: dropdown "🎯 鎖定視窗", Process-Explorer crosshair target icon button, active target badge pill "🎯 chrome.exe｜郭正亮 ✕", source/target language selectors ("自動偵測" → "繁體中文").
     * Engine cluster: seamless engine selector ("離線翻譯" / "智慧自動" / "免費線上" / "LM Studio"), primary action pill "⏸ 暫停", sharp crimson-tinted "⛔ 中斷" force-abort pill.
     * Utility cluster: "🎬 字幕模式" (Cinema Subtitle Mode toggle), "🎨 皮膚" skin theme switcher dropdown, opacity fine-tune slider ("88%"), "🔠 自適字體", "📦 離線包 (1·82MB)", "📌 置頂", "🔓 穿透", "👥 語者 (1)", "📜 紀錄", "⚙ 設定", minimize/maximize/close window controls on far right.
2. **Primary Subtitle Stage (spacious vertical card feed bottom-anchored):**
   - Clean stacked subtitle cards with subtle depth separation and left vertical speaker color accent strip (no harsh borders):
     * Card 1 (finalized): speaker pill badge "● 郭正亮" in refined sky tint + muted secondary original transcript line ("所以川普其實非常清楚半導體供應鏈的重要性") + prominent crisp bold translation line ("So Trump is actually very clear about the importance of the semiconductor supply chain.").
     * Card 2 (live interim): subtle cool slate tint card showing "● 郭正亮" + "即時辨識中，停頓即翻譯…" with live source text.
3. **Footer Telemetry Strip:**
   - Left subtle monospace status: "UI: D3D11 GPU | ASR: CUDA int8_float16 (small) | 譯: 離線 NMT | 聲紋: CAM++".
   - Right matching high-legibility hotkey pill badges: "Ctrl+Alt+T 穿透" and "Ctrl+Alt+X 強制中斷".
""".strip()
        t0 = time.perf_counter()
        print("Generating Screen 1: Main Studio Overlay HUD...")
        res_hud = mcp_call(
            client,
            "generate_screen_from_text",
            {"projectId": proj_id, "prompt": hud_prompt, "deviceType": "DESKTOP", "modelId": "GEMINI_3_8_FLASH"},
        )
        print(f"Screen 1 done in {time.perf_counter()-t0:.1f}s")
        hud_screens = extract_screens(res_hud)

    for idx, sc in enumerate(hud_screens):
        save_screen_assets(client, sc, f"hud_main_{idx}")

    # Screen 2: Cinema Subtitle Mode
    if len(existing) < 2:
        cinema_prompt = """
A compact, ultra-clean floating cinema subtitle overlay window ("字幕模式") positioned over a dark widescreen desktop video frame.
Designed to feel like high-end theatrical film subtitles paired with an ultra-minimal translucent studio pill that reveals controls only on hover.

**PLATFORM:** Desktop Compact Overlay Window (920x150 borderless floating bar).

**PAGE STRUCTURE:**
1. **Top Hover Micro-Capsule (delicate translucent pill bar centered or top-right, only appears on hover):**
   - Contains small refined buttons: "↔ 展開完整介面", "⏸", "📌 置頂", "🔓 穿透", "🎨", "⛔".
2. **Pure Subtitle Canvas (drag anywhere to move across any monitor):**
   - Centered clean cinematic typography with soft readability scrim, minimal speaker tag "郭正亮" in subtle pill, crisp muted source caption above, and large, effortlessly readable Traditional Chinese subtitle below:
     "所以川普非常清楚全球半導體供應鏈的關鍵地位。"
   - Whisper-quiet resize grip on bottom-right corner.
""".strip()
        t1 = time.perf_counter()
        print("Generating Screen 2: Cinema Subtitle Mode...")
        res_cin = mcp_call(
            client,
            "generate_screen_from_text",
            {"projectId": proj_id, "prompt": cinema_prompt, "deviceType": "DESKTOP", "modelId": "GEMINI_3_8_FLASH"},
        )
        print(f"Screen 2 done in {time.perf_counter()-t1:.1f}s")
        for idx, sc in enumerate(extract_screens(res_cin)):
            save_screen_assets(client, sc, f"cinema_subtitle_{idx}")

    # Variants for 4 Skin Presets
    if hud_screens and hud_screens[0].get("name"):
        screen_id = hud_screens[0]["name"].split("/")[-1]
        t2 = time.perf_counter()
        print(f"Generating 4 Skin Variants for Screen {screen_id}...")
        res_var = mcp_call(
            client,
            "generate_variants",
            {
                "projectId": proj_id,
                "selectedScreenIds": [screen_id],
                "prompt": "Create 4 refined visual skin presets (themes) with completely distinct moods and cohesive palettes: 1) Light Nordic Frost editorial theme (translucent porcelain frosted white glass, slate ink, calm indigo accent); 2) Warm Amber Audio Mastering Studio (deep warm charcoal brown, brushed gold-amber accent); 3) Deep Botanical Sage (dark moss pine slate, soft mint emerald accent); 4) Pure Cinema Monochrome (ultra-clean graphite black, silver highlights, subtle crimson alert contrast).",
                "variantOptions": {
                    "variantCount": 4,
                    "creativeRange": "EXPLORE",
                    "aspects": ["COLOR_SCHEME"],
                },
            },
        )
        print(f"Variants done in {time.perf_counter()-t2:.1f}s")
        for idx, sc in enumerate(extract_screens(res_var)):
            save_screen_assets(client, sc, f"hud_skin_variant_{idx}")

print("STITCH GENERATION COMPLETE!")
