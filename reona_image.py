import json
import os
import random
from pathlib import Path
import requests

from reona_bg_db import now_sydney

# ==========================================
# 設定區：Reona 外觀錨點、固定房間場景與生圖 API
# ==========================================

# 去 enter.pollinations.ai 免卡領取免費 Key，填入可去浮水印並提升日系畫質；不填也能直接免費使用
POLLINATIONS_API_KEY = (os.getenv("POLLINATIONS_API_KEY") or "").strip()

IMAGE_STATE_PATH = Path(os.getenv("REONA_IMAGE_STATE_PATH", "reona_image_state.json"))
DAILY_IMAGE_LIMIT = int(os.getenv("REONA_DAILY_IMAGE_LIMIT", "4"))
IMAGE_COOLDOWN_SECONDS = int(os.getenv("REONA_IMAGE_COOLDOWN_SEC", "600"))

# 純 2D 日系動漫插畫畫風前綴（避免半寫實 3D 感與貼臉大頭照）
ANIME_STYLE_PREFIX = (
    "japanese anime illustration, 2d cel shading, clean crisp lineart, "
    "light novel art style, vibrant anime colors, medium full shot, "
    "full background scenery, detailed indoor room background"
)

# Reona 核心外觀錨點（深藍漸層水藍長捲髮、藍瞳、呆毛、鯨魚鰭耳與鯨魚尾）
REONA_APPEARANCE_PROMPT = (
    "1girl, solo, Reona, petite slender 24-year-old girl, "
    "long wavy hair with deep navy blue roots fading into light cyan-blue gradient tips, "
    "blunt bangs, cute ahoge on top of head, bright sapphire blue eyes, gentle blush, "
    "pair of dark blue and white whale-fin ears on side of head with small ribbons, "
    "smooth deep blue whale tail behind her"
)

# 雪梨市區公寓固定三個區域裝潢錨點（維持每次回家的一致空間感）
ROOM_ANCHORS = {
    "bedroom": (
        "cozy modern Sydney apartment bedroom, fluffy off-white bedsheets and pillows, "
        "dark wooden nightstand with a warm glowing fabric bedside lamp, "
        "large floor-to-ceiling window with beige curtains"
    ),
    "living_room": (
        "bright cozy Sydney apartment living room, light oak wood floor with a plush cream shaggy rug, "
        "soft cream fabric sofa, wooden cat tree in the corner"
    ),
    "desk_balcony": (
        "cozy study corner in a Sydney apartment, warm wooden desk near glass balcony sliding doors, "
        "iPad Pro with stylus and ceramic coffee mug on desk, green Sydney street trees outside"
    ),
    "gym_or_cafe": (
        "stylish bright interior in Sydney with large windows and soft natural lighting"
    ),
}

# 服裝對照表（隨當下行為切換）
OUTFIT_MAP = {
    "casual_cozy": "wearing an oversized cream cable-knit sweater, black tights, short beige lace-up boots",
    "maid_outfit": "wearing a navy blue and white frilly maid dress with a small whale emblem apron and thigh-high white stockings",
    "gym_sporty": "wearing a fitted light grey sports top and athletic shorts, hair tied in a high wavy ponytail",
    "cafe_date": "wearing a soft pastel blue cardigan over a white camisole and high-waisted skirt",
    "pajama_lazy": "wearing loose soft light-blue loungewear pajamas",
}


def _detect_scene_and_outfit(context_text: str, is_evening: bool) -> tuple[str, str, str]:
    """根據對話情境，選擇固定房間區域、動作與對應服裝"""
    context = context_text.lower()
    window_view = (
        "Sydney city skyline night lights outside the window, warm cozy indoor lamp lighting"
        if is_evening
        else "bright sunny Sydney blue sky outside the window, soft natural morning sunlight"
    )

    if any(k in context for k in ["健身", "運動", "重訓", "跑步", "流汗"]):
        room = ROOM_ANCHORS["gym_or_cafe"]
        action = f"standing inside a bright Sydney fitness studio holding a water bottle, refreshed smile, {window_view}"
        outfit = OUTFIT_MAP["gym_sporty"]
    elif any(k in context for k in ["擼貓", "麻糬", "貓", "胖橘"]) and not any(k in context for k in ["咖啡", "外面"]):
        room = ROOM_ANCHORS["living_room"]
        action = f"sitting on the plush cream rug hugging a chubby round orange tabby cat, warm happy smile, {window_view}"
        outfit = OUTFIT_MAP["casual_cozy"]
    elif any(k in context for k in ["畫", "插畫", "工作", "塗鴉", "板子"]):
        room = ROOM_ANCHORS["desk_balcony"]
        action = f"sitting at the wooden desk sketching on an iPad Pro, looking back at camera with a playful smile, {window_view}"
        outfit = OUTFIT_MAP["cafe_date"]
    elif any(k in context for k in ["咖啡", "早午餐", "吃", "喝", "拿鐵"]):
        room = ROOM_ANCHORS["desk_balcony"]
        action = f"sitting by the sunny balcony glass door holding an iced latte glass, relaxed smile, {window_view}"
        outfit = OUTFIT_MAP["cafe_date"]
    elif any(k in context for k in ["女僕", "女仆"]):
        room = ROOM_ANCHORS["bedroom"]
        action = f"sitting gracefully on the edge of the bed with hands on lap, sweet shy smile, {window_view}"
        outfit = OUTFIT_MAP["maid_outfit"]
    elif any(k in context for k in ["晚上", "睡覺", "晚安", "睡衣", "累", "床"]):
        room = ROOM_ANCHORS["bedroom"]
        action = f"sitting comfortably on the bed with a chubby orange tabby cat curled beside her, cozy relaxed smile, {window_view}"
        outfit = OUTFIT_MAP["pajama_lazy"]
    else:
        # 預設在臥室床邊或客廳日常
        room = ROOM_ANCHORS["bedroom"]
        action = f"sitting casually on the bed looking toward the camera with a warm smile, {window_view}"
        outfit = OUTFIT_MAP["casual_cozy"]

    return room, action, outfit


def generate_reona_image_prompt_sync(context_text: str, hour: int) -> tuple[str, str]:
    """將對話情境轉換為純 2D 動漫風 ＋ 固定房間背景的生圖 Prompt"""
    is_evening = hour >= 19 or hour < 6
    room, action, outfit = _detect_scene_and_outfit(context_text, is_evening)

    full_prompt = (
        f"{ANIME_STYLE_PREFIX}, "
        f"{REONA_APPEARANCE_PROMPT}, {outfit}, "
        f"{action}, {room}"
    )
    scene_desc = f"2D 動漫風：Reona 在雪梨公寓裡，{action.split(',')[0]}"
    return full_prompt, scene_desc


# ==========================================
# 生圖引擎：Pollinations.ai 免費生圖
# ==========================================
def _can_generate_image_today() -> tuple[bool, str]:
    now = now_sydney()
    today_str = now.strftime("%Y-%m-%d")
    state = {"date": today_str, "count": 0, "last_ts": 0.0}

    if IMAGE_STATE_PATH.exists():
        try:
            loaded = json.loads(IMAGE_STATE_PATH.read_text(encoding="utf-8"))
            if loaded.get("date") == today_str:
                state = loaded
        except Exception:
            pass

    if state.get("count", 0) >= DAILY_IMAGE_LIMIT:
        return False, "limit"
    if now.timestamp() - float(state.get("last_ts", 0.0)) < IMAGE_COOLDOWN_SECONDS:
        return False, "cooldown"
    return True, "ok"


def _record_image_generated() -> None:
    now = now_sydney()
    today_str = now.strftime("%Y-%m-%d")
    count = 0
    if IMAGE_STATE_PATH.exists():
        try:
            loaded = json.loads(IMAGE_STATE_PATH.read_text(encoding="utf-8"))
            if loaded.get("date") == today_str:
                count = int(loaded.get("count", 0))
        except Exception:
            pass

    payload = {"date": today_str, "count": count + 1, "last_ts": now.timestamp()}
    tmp = IMAGE_STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, IMAGE_STATE_PATH)


def generate_and_save_image_bytes_sync(scene_prompt: str) -> bytes | None:
    can_gen, reason = _can_generate_image_today()
    if not can_gen:
        print(f"[Image] Skipped: {reason}", flush=True)
        return None

    is_premium = bool(POLLINATIONS_API_KEY)
    base_url = "https://gen.pollinations.ai" if is_premium else "https://image.pollinations.ai"
    safe_prompt = requests.utils.quote(scene_prompt)
    seed = random.randint(10000, 999999)

    if is_premium:
        final_url = f"{base_url}/prompt/{safe_prompt}?nologo=true&private=true&model=flux&width=768&height=1024&seed={seed}"
        headers = {"Authorization": f"Bearer {POLLINATIONS_API_KEY}"}
    else:
        final_url = f"{base_url}/prompt/{safe_prompt}?width=768&height=1024&seed={seed}"
        headers = {}

    print(f"[Image] Requesting Pollinations ({'Premium' if is_premium else 'Free'}): {scene_prompt[:90]}...", flush=True)

    try:
        resp = requests.get(final_url, headers=headers, timeout=60)
        if resp.status_code == 200 and resp.content:
            if resp.content.startswith(b"<!DOCTYPE html>") or b"Error" in resp.content[:100]:
                print(f"[Image] Error response from Pollinations: {resp.content[:80]}", flush=True)
                return None
            _record_image_generated()
            return resp.content
        print(f"[Image] HTTP {resp.status_code}: {resp.text[:120]}", flush=True)
        return None
    except requests.Timeout:
        print("[Image] Request timed out.", flush=True)
        return None
    except Exception as exc:
        print(f"[Image] Exception: {exc}", flush=True)
        return None
