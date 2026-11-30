import base64
import json
import os
import random
import time
from io import BytesIO
from pathlib import Path
import requests

# 從主 Bot 導入雪梨時間函式，確保計時準確
from reona_bg_db import now_sydney

# ==========================================
# 設定區：Reona 外觀錨點與生圖 API
# ==========================================

# 去 enter.pollinations.ai 申請，免綁卡，填入此處可去浮水印並提升畫質
POLLINATIONS_API_KEY = (os.getenv("POLLINATIONS_API_KEY") or "").strip()

# 生圖狀態儲存路徑
IMAGE_STATE_PATH = Path(os.getenv("REONA_IMAGE_STATE_PATH", "reona_image_state.json"))
DAILY_IMAGE_LIMIT = int(os.getenv("REONA_DAILY_IMAGE_LIMIT", "4"))
# 生圖冷卻時間（秒），預設 10 分鐘
IMAGE_COOLDOWN_SECONDS = int(os.getenv("REONA_IMAGE_COOLDOWN_SEC", "600"))


# Reona 的 2D 動漫外觀錨點（基於參考圖 image_3.png, image_4.png, image_5.png）
REONA_APPEARANCE_PROMPT = (
    "solo, 2D anime style, cel shading, masterpiece, high quality, "
    "detailed face, cute smile, blush, "
    "Reona (Vtuber), long wavy hair with deep blue roots and light cyan-blue gradient tips, blunt bangs, "
    "ahoge (stray hair on head), "
    "bright blue eyes, fair skin, "
    "a pair of whale-fin ears with small blue bows on side of head, "
    "a smooth deep blue whale tail visible from behind, "
    "petite, slender body, 160cm, 40kg "
)

# 服裝對照表（根據當下心情或場景動態切換）
OUTFIT_MAP = {
    "casual_cozy": "wearing a loose white knitted cable-knit sweater and black tights", # 參考 image_3.png
    "maid_outfit": "wearing a detailed deep blue and white maid uniform with ruffles and bows, thigh-high socks", # 參考 image_4.png, image_5.png
    "gym_sporty": "wearing a tight grey sports bra and running shorts, ponytail hairstyle",
    "cafe_date": "wearing a stylish pastel cardigan over a simple top, black jeans",
    "pajama_lazy": "wearing cute animal-ear pajamas, sitting on bed"
}


def _detect_scene_and_outfit(context_text: str) -> tuple[str, str]:
    """根據文字情境，智慧選擇場景描述與對應服裝"""
    context = context_text.lower()
    
    # 根據關鍵字決定場景動作與服裝
    if any(k in context for k in ["健身", "運動", "重訓", "跑步", "流汗"]):
        scene = f"in a bright Sydney gym, holding a water bottle, looking healthy and refreshed after workout"
        outfit = OUTFIT_MAP["gym_sporty"]
    elif any(k in context for k in ["擼貓", "麻糬", "貓", "胖橘"]) and not any(k in context for k in ["外面", "咖啡"]):
        scene = f"in a cozy Sydney apartment living room, sitting on a soft rug, hugging a cute chubby orange tabby cat named 'Mochi'"
        outfit = OUTFIT_MAP["casual_cozy"]
    elif any(k in context for k in ["畫", "插畫", "工作", "板子"]):
        scene = f"in a cozy home studio in Sydney, sitting at a desk with an iPad Pro showing digital art, warm afternoon sun"
        outfit = OUTFIT_MAP["cafe_date"] # 當作居家休閒私服
    elif any(k in context for k in ["咖啡", "早午餐", "吃", "喝", "外面"]):
        scene = f"sitting at a wooden table in a trendy Sydney cafe, holding an iced latte, bright natural daylight"
        outfit = OUTFIT_MAP["cafe_date"]
    elif any(k in context for k in ["晚上", "睡覺", "晚安", "累"]):
        scene = f"in a bedroom with warm cozy bedside lamp light, sitting on edge of bed, looking sleepy and relaxed"
        outfit = OUTFIT_MAP["pajama_lazy"]
    else:
        # 預設日常休閒
        scene = f"standing in front of a window in a modern Sydney apartment, bright Australian daylight, view of city skyline in background"
        outfit = random.choice([OUTFIT_MAP["casual_cozy"], OUTFIT_MAP["cafe_date"]])
        
    return scene, outfit


def generate_reona_image_prompt_sync(context_text: str, hour: int) -> tuple[str, str]:
    """將對話情境轉換為完整的英文生圖 Prompt"""
    is_evening = hour >= 19 or hour < 6
    lighting = "warm indoor evening lamp light" if is_evening else "bright natural Australian daylight"
    
    scene, outfit = _detect_scene_and_outfit(context_text)
    
    # 組合成完整的 Prompt：固定外觀 + 動態場景與服裝 + 光影設定
    full_prompt = (
        f"{REONA_APPEARANCE_PROMPT}, {outfit}, "
        f"smartphone selfie angle, holding phone towards camera, "
        f"{scene}, {lighting}, "
        f"best quality, intricate details"
    )
    
    # 同時回傳中文描述供 Bot 紀錄 Log 用
    scene_desc = f"Reona 穿著{outfit.split(',')[0].replace('wearing ', '')}，{scene}的自拍"
    
    return full_prompt, scene_desc


# ==========================================
# 生圖引擎：Pollinations.ai 免費生圖（雙保險）
# ==========================================
def _can_generate_image_today() -> tuple[bool, str]:
    """檢查每日生圖配額與冷卻時間"""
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
    """記錄生圖成功，更新次數與時間戳"""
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
    """呼叫 Pollinations.ai API 生圖並回傳圖片 Bytes"""
    can_gen, reason = _can_generate_image_today()
    if not can_gen:
        print(f"[Image] Skipped: {reason}")
        return None # 由主 Bot 處理推託訊息

    # 決定 API 端點：有 Key 則走 gen.Flux (無浮水印高清)，無 Key 則走 image.SANA (帶浮水印)
    is_premium = bool(POLLINATIONS_API_KEY)
    base_url = "https://gen.pollinations.ai" if is_premium else "https://image.pollinations.ai"
    
    # 清理 Prompt 以符合 URL 格式
    safe_prompt = requests.utils.quote(scene_prompt)
    
    # 設定生圖參數 (種子碼固定以維持角色微調穩定性，可選)
    # seed = random.randint(10000, 99999)
    
    if is_premium:
        # 高級端點參數 (Flux 模型)
        final_url = f"{base_url}/prompt/{safe_prompt}?nologo=true&private=true&model=flux&seed=12345"
        headers = {"Authorization": f"Bearer {POLLINATIONS_API_KEY}"}
    else:
        # 免費免 Key 端點參數 (SANA 模型，強制帶浮水印)
        final_url = f"{base_url}/prompt/{safe_prompt}?width=768&height=1024&seed=12345"
        headers = {}

    print(f"[Image] Requesting Pollinations ({'Premium' if is_premium else 'Free'}): {scene_prompt[:80]}...")

    try:
        # 設置連線超時 (生圖可能需要較長時間)
        resp = requests.get(final_url, headers=headers, timeout=60)
        
        if resp.status_code == 200 and resp.content:
            # 驗證是否為有效圖片 (防止伺服器回傳錯誤頁面)
            if resp.content.startswith(b"<!DOCTYPE html>") or b"Error" in resp.content[:100]:
                print(f"[Image] Error response from Pollinations: {resp.content[:50]}")
                return None
            
            _record_image_generated()
            return resp.content # 生圖成功
        else:
            print(f"[Image] HTTP {resp.status_code}: {resp.text[:100]}")
            return None
    except requests.Timeout:
        print(f"[Image] Request timed out.")
        return None
    except Exception as exc:
        print(f"[Image] Exception: {exc}")
        return None
