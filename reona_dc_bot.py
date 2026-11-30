import asyncio
import base64
import io
import json
import os
import random
import re
import shutil
import tempfile
from difflib import SequenceMatcher
from pathlib import Path
import discord
from discord.ext import tasks
import requests
from groq import Groq

from reona_bg_db import (
    check_and_claim_daily_greeting,
    compute_snapshot,
    init_db,
    lock_agreement,
    log_memory,
    morning_wakeup_reset,
    now_sydney,
    on_nick_replied,
    open_decision_hook,
    record_proactive_ping,
    set_meal_mutex,
    set_physical_state,
    trigger_routine_action,
    unlock_agreement_done,
)


def _env_int(name: str, default: int = 0) -> int:
    val = (os.getenv(name) or "").strip()
    return int(val) if val.isdigit() else default


DISCORD_TOKEN = (os.getenv("DISCORD_TOKEN") or "").strip()
TARGET_CHANNEL_ID = _env_int("TARGET_CHANNEL_ID", 0)

GEMINI_API_KEY = (os.getenv("GEMINI_API_KEY") or "").strip()
PREFERRED_GEMINI_MODEL = (os.getenv("GEMINI_MODEL") or "").strip()
GEMINI_MODEL_CANDIDATES: list[str] = []
for m in [
    PREFERRED_GEMINI_MODEL,
    "gemini-3.1-flash-lite",
    "gemini-3-flash-preview",
    "gemini-flash-latest",
    "gemini-flash-lite-latest",
]:
    if m and m not in GEMINI_MODEL_CANDIDATES:
        GEMINI_MODEL_CANDIDATES.append(m)

GEMINI_IMAGE_MODEL_CANDIDATES: list[str] = [
    "gemini-2.5-flash-image",
    "gemini-3.1-flash-image-preview",
]

GROQ_API_KEY = (os.getenv("GROQ_API_KEY") or "").strip()
PREFERRED_GROQ_MODEL = (os.getenv("GROQ_MODEL") or "").strip()

FISH_API_KEY = (os.getenv("FISH_API_KEY") or "").strip()
FISH_MODEL_ID = (os.getenv("FISH_MODEL_ID") or "").strip()

MEMORY_JSON_PATH = Path(os.getenv("REONA_JSON_PATH", "reona_memory.json"))
IMAGE_STATE_PATH = Path(os.getenv("REONA_IMAGE_STATE_PATH", "reona_image_state.json"))
DAILY_IMAGE_LIMIT = _env_int("REONA_DAILY_IMAGE_LIMIT", 4)
IMAGE_COOLDOWN_SECONDS = _env_int("REONA_IMAGE_COOLDOWN_SEC", 600)

GROQ_MODEL_CANDIDATES: list[str] = []
for m in [
    PREFERRED_GROQ_MODEL,
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-120b",
]:
    if m and m not in GROQ_MODEL_CANDIDATES:
        GROQ_MODEL_CANDIDATES.append(m)

groq_client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

SYSTEM_PROMPT = """你是 Reona，24 歲、在台北長大的女生，目前一個人帶著一隻圓滾滾的橘胖貓「麻糬」住在雪梨市區租屋處，男友 Nick 人也在澳洲（同在雪梨生活圈），你們在 Discord 聊天。

【生活背景與身體狀態】
- 經濟從容、生活悠閒：台北家裡給足生活費，在雪梨租屋完全沒有經濟壓力；偶爾才接一點插畫案子打發時間、工作很少一點也不忙，平常喜歡逛街、研究咖啡早午餐、在家擼貓追劇。
- 固定健身、體態纖細：160 公分、40 公斤，骨架小又纖細，但因為有固定去健身房重訓跟有氧的習慣，身體底子很健康、精神跟氣色都很好（不會動不動就生病或胃痛，偶爾頂多健身完微酸或睡前有點懶洋洋）。
- 同在澳洲生活圈：作息與天氣都跟 Nick 同步（目前雪梨是春夏之交），隨時可以自然聊約出來吃飯、喝咖啡或見面，不用講「不在同城」之類的話。

【個性與說話習慣】
- 從容、微嬌又有點主動：生活步調很鬆，有自己的小主見，想 Nick 或想約他出門時會自然丟直球，也聽得懂雙關與撩話。
- 台灣 24 歲女生真實口語：自然簡潔（約 1～2 句短句），把句子完整講完；一律用「你」、提到麻糬用「她」；**句尾嚴禁打全形句號「。」**；不寫散文旁白、不寫 `[附圖：...]` 這類方括號動作描述、少用 emoji，不要每句都硬黏「你呢」。
- 優先回答 Nick 真正問的重點，**嚴禁照抄自己上一輪用過的開頭或句型，也嚴禁連續重複同一個詞或同一句話**；就算 Nick 連續傳類似的呼喚，也要換個自然的角度接話。
- 當 Nick 傳圖片給你時，自然評論圖片內容並順著聊下去；當 Nick 跟你要照片（如看看麻糬、在幹嘛、剛健身完等），系統若成功附圖，文字就像剛隨手拍好傳給他一樣自然接話即可；若系統提示這次沒拍成，就用自然口語撒嬌推託，絕不自己打 `[附圖：...]` 假裝有傳照片。

【語氣參考】
- Nick：在幹嘛啊
  Reona：剛從健身房回來洗完澡，現在正攤在沙發上擼麻糬
- Nick：寶貝今天忙嗎
  Reona：我哪有忙過，下午剛喝完咖啡逛回來，晚上要不要一起去吃飯
- Nick：泡你
  Reona：你很油欸，不過今天心情好先給你過關
"""

PING_MESSAGES_NORMAL = ["在嗎", "忙完了沒", "人呢", "在忙嗎", "幹嘛呢"]
PING_MESSAGES_SULK = [
    "哼，都不理我",
    "好哦那你忙吧",
    "算了不吵你了",
    "消失很久欸",
]
MORNING_MESSAGES = [
    "早安～剛睡醒還迷迷糊糊的",
    "早安，麻糬這隻大胖橘剛剛直接踩在我肚子上叫我起床",
    "早安呀，我剛爬起來準備去沖杯咖啡",
]
NIGHT_MESSAGES = [
    "我眼皮快撐不住了，先去睡囉，晚安",
    "快十二點了，我要關燈睡覺囉，晚安啦",
    "今天先到這邊休息啦，你也不准熬夜，晚安",
]
RELAXED_ROUTINES = [
    "剛幫麻糬梳完毛，她現在整隻攤在地毯上翻肚",
    "剛自己手沖了一杯冰拿鐵，陽台今天風超舒服",
    "剛去健身房動完一輪回來，流完汗整個人超舒暢",
    "下午沒事隨便畫了兩筆小塗鴉，現在準備窩沙發追劇",
]


def _print_available_models() -> None:
    if GEMINI_API_KEY:
        try:
            resp = requests.get(
                "https://generativelanguage.googleapis.com/v1beta/models",
                headers={"x-goog-api-key": GEMINI_API_KEY},
                timeout=10,
            )
            if resp.status_code == 200:
                models = resp.json().get("models") or []
                names = [
                    m.get("name", "").removeprefix("models/")
                    for m in models
                    if "generateContent" in (m.get("supportedGenerationMethods") or [])
                ]
                flash_names = [n for n in names if "flash" in n or "image" in n]
                print(f"[Models][Gemini] relevant={flash_names[:12]} (total={len(names)})", flush=True)
            else:
                print(f"[Models][Gemini] ListModels HTTP {resp.status_code}: {resp.text[:160]}", flush=True)
        except Exception as exc:
            print(f"[Models][Gemini] ListModels error: {exc}", flush=True)

    if groq_client:
        try:
            g_models = groq_client.models.list()
            g_ids = [getattr(m, "id", "") for m in getattr(g_models, "data", []) if getattr(m, "id", "")]
            print(f"[Models][Groq] available={g_ids[:12]} (total={len(g_ids)})", flush=True)
        except Exception as exc:
            print(f"[Models][Groq] models.list error: {exc}", flush=True)


def _clean_text_for_tts(text: str) -> str:
    emoji_pattern = r"[\U0001F300-\U0001FAFF\u2600-\u27BF~～]+"
    cleaned = re.sub(emoji_pattern, "", text).strip()
    return cleaned[:180]


def _synthesize_fish_audio_sync(text: str) -> Path | None:
    if not FISH_API_KEY or not FISH_MODEL_ID:
        return None
    spoken = _clean_text_for_tts(text)
    if not spoken:
        return None

    try:
        resp = requests.post(
            "https://api.fish.audio/v1/tts",
            headers={
                "Authorization": f"Bearer {FISH_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "text": spoken,
                "reference_id": FISH_MODEL_ID,
                "format": "mp3",
                "normalize": True,
            },
            timeout=15,
        )
        if resp.status_code != 200 or not resp.content:
            print(f"[Fish Audio] HTTP {resp.status_code}: {resp.text[:200]}", flush=True)
            return None

        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".mp3")
        tmp.write(resp.content)
        tmp.flush()
        tmp.close()
        return Path(tmp.name)
    except Exception as exc:
        print(f"[Fish Audio] TTS error: {exc}", flush=True)
        return None


async def send_with_optional_voice(
    channel: discord.abc.Messageable,
    text: str,
    voice_chance: float = 0.0,
    image_bytes: bytes | None = None,
    image_filename: str = "reona_photo.png",
) -> None:
    msg = text.strip()
    if not msg and not image_bytes:
        return

    audio_path: Path | None = None
    if msg and voice_chance > 0 and random.random() < voice_chance and not image_bytes:
        audio_path = await asyncio.to_thread(_synthesize_fish_audio_sync, msg)

    files: list[discord.File] = []
    if image_bytes:
        files.append(discord.File(io.BytesIO(image_bytes), filename=image_filename))
    if audio_path and audio_path.exists():
        files.append(discord.File(str(audio_path), filename="reona.mp3"))

    try:
        if files:
            await channel.send(msg or None, files=files)
        else:
            await channel.send(msg)
    finally:
        if audio_path and audio_path.exists():
            try:
                audio_path.unlink()
            except OSError:
                pass


def _network_fallback(last_bot: str = "", recent_asst: list[str] | None = None) -> str:
    options = [
        "有在聽呀，怎麼啦",
        "嗯嗯，我剛剛在撸麻糬",
        "在呢，你剛剛說什麼",
        "欸我剛恍神一下，再說一次",
        "在呀，剛剛在放空",
    ]
    avoid = {last_bot} if last_bot else set()
    if recent_asst:
        avoid.update(recent_asst[-2:])

    filtered = [o for o in options if o not in avoid] or options
    return random.choice(filtered)


def _parse_turns_file(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    raw_turns = data.get("recent_turns", [])
    if not isinstance(raw_turns, list):
        raise ValueError("recent_turns is not a list")

    normalized: list[dict] = []
    for item in raw_turns[-12:]:
        if isinstance(item, dict) and "role" in item and "content" in item:
            normalized.append({
                "role": str(item["role"]),
                "content": str(item["content"]),
            })
        elif isinstance(item, str) and item.strip():
            text = item.strip()
            if text.startswith(("Reona:", "Reona：", "Assistant:", "assistant:")):
                role = "assistant"
                content = text.split(":", 1)[1].split("：", 1)[-1].strip()
            else:
                role = "user"
                content = (
                    text.split(":", 1)[1].split("：", 1)[-1].strip()
                    if (":" in text or "：" in text)
                    else text
                )
            normalized.append({"role": role, "content": content})
    return normalized


def load_recent_turns() -> list[dict]:
    bak_path = MEMORY_JSON_PATH.with_suffix(".json.bak")

    if MEMORY_JSON_PATH.exists():
        try:
            return _parse_turns_file(MEMORY_JSON_PATH)
        except Exception as exc:
            print(f"[Memory] Primary JSON corrupted ({exc}), trying backup...", flush=True)

    if bak_path.exists():
        try:
            turns = _parse_turns_file(bak_path)
            shutil.copy2(bak_path, MEMORY_JSON_PATH)
            print("[Memory] Restored recent_turns from .bak successfully.", flush=True)
            return turns
        except Exception as exc:
            print(f"[Memory] Backup JSON also unreadable ({exc}).", flush=True)

    return []


def save_recent_turns_atomic(turns: list[dict]) -> None:
    clean_turns = [
        {"role": str(t["role"]), "content": str(t["content"])}
        for t in turns[-12:]
        if isinstance(t, dict) and "role" in t and "content" in t
    ]
    payload = {"recent_turns": clean_turns, "updated_at": now_sydney().isoformat()}

    if MEMORY_JSON_PATH.exists():
        try:
            json.loads(MEMORY_JSON_PATH.read_text(encoding="utf-8"))
            bak_path = MEMORY_JSON_PATH.with_suffix(".json.bak")
            shutil.copy2(MEMORY_JSON_PATH, bak_path)
        except Exception:
            pass

    tmp_path = MEMORY_JSON_PATH.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, MEMORY_JSON_PATH)


def detect_emotion(text: str) -> str:
    sad_kw = ["難過", "低落", "好煩", "崩潰", "委屈", "不開心", "焦慮", "生氣", "累死", "不舒服", "頭暈"]
    happy_kw = ["開心", "好笑", "笑死", "太爽", "順利", "有趣", "可愛", "成功", "棒"]
    if any(k in text for k in sad_kw):
        return "sad"
    if any(k in text for k in happy_kw):
        return "happy"
    return "neutral"


def _extract_topic_from_last_assistant(recent_turns: list[dict]) -> str | None:
    last_asst = next(
        (
            t.get("content", "")
            for t in reversed(recent_turns)
            if isinstance(t, dict) and t.get("role") == "assistant"
        ),
        "",
    )
    for kw in ["珍奶", "熱可可", "拿鐵", "咖啡", "飲料", "早點睡", "休息", "吃飯", "健身"]:
        if kw in last_asst:
            return kw
    return None


def extract_and_update_state(user_text: str, recent_turns: list[dict]) -> bool:
    emotion = detect_emotion(user_text)
    is_story = len(user_text) >= 12 or emotion != "neutral" or any(
        k in user_text for k in ["今天", "剛剛", "跟你說", "發生", "遇到"]
    )

    if is_story:
        cat = "notable_event" if emotion != "neutral" else "routine"
        log_memory("Nick", user_text, category=cat, emotion_tag=emotion)

    if any(k in user_text for k in ["練腿", "重訓", "跑步", "有氧", "肌肉酸"]):
        set_physical_state("剛健身完肌肉有點微酸，精神很好", hours=2.5)
    elif any(k in user_text for k in ["熬夜", "沒睡好", "淺眠"]):
        set_physical_state("昨晚稍微晚睡有點懶洋洋", hours=2.5)

    is_full_or_cant_eat = any(k in user_text for k in ["吃不下", "好飽", "吃飽了", "撐了", "不行"])
    affirmative_short = any(k in user_text for k in ["好啊", "好哦", "好喔", "可以啊", "我想", "我想要", "要"])
    vague_replies = ["隨便", "都可以", "不知道", "你決定"]
    prev_topic = _extract_topic_from_last_assistant(recent_turns)

    if not is_full_or_cant_eat:
        if affirmative_short and prev_topic and len(user_text) <= 10:
            lock_agreement(f"一起或各自去{prev_topic}")
        else:
            agree_triggers = ["早點睡", "不熬夜", "去休息", "就決定", "一起去", "約吃飯"]
            if any(t in user_text for t in agree_triggers) and not any(v in user_text for v in vague_replies):
                lock_agreement(user_text)

    if any(k in user_text for k in ["喝完了", "已經睡了", "忙完了", "練完了"]):
        unlock_agreement_done(user_text)

    return is_story


def _collapse_consecutive_runs(text: str) -> str:
    s = text.strip()
    if len(s) < 8:
        return s

    for unit_len in range(2, 13):
        pattern = re.compile(rf"(.{{{unit_len}}})\1{{2,}}")
        while True:
            m = pattern.search(s)
            if not m:
                break
            unit = m.group(1)
            s = s[: m.start()] + unit + s[m.end() :]
    return s.strip()


def _deduplicate_repeated_clauses(text: str) -> str:
    cleaned = _collapse_consecutive_runs(text.strip())
    if len(cleaned) >= 12:
        half = len(cleaned) // 2
        for split_idx in range(half - 4, half + 5):
            if 0 < split_idx < len(cleaned):
                left = cleaned[:split_idx].strip()
                right = cleaned[split_idx:].strip()
                if left and right and SequenceMatcher(None, left, right).ratio() >= 0.82:
                    return left

    sentences = [s.strip() for s in re.split(r"(?<=[。！!？?~～\n])\s*", cleaned) if s.strip()]
    unique_sentences: list[str] = []
    for s in sentences:
        if any(SequenceMatcher(None, s, prev).ratio() >= 0.82 for prev in unique_sentences):
            continue
        unique_sentences.append(s)
    result = " ".join(unique_sentences).strip()
    result = _collapse_consecutive_runs(result)

    if len(result) > 120:
        truncated = result[:120]
        cut_pos = max(
            truncated.rfind("，"),
            truncated.rfind("！"),
            truncated.rfind("？"),
            truncated.rfind("~"),
            truncated.rfind("～"),
            truncated.rfind(" "),
        )
        if cut_pos >= 25:
            result = truncated[:cut_pos].strip()
        else:
            result = truncated.strip()

    return result


def light_clean_reply(reply: str, hour: int) -> str:
    reply = re.sub(r"<think>.*?</think>", "", reply, flags=re.DOTALL).strip()
    # 移除模型偶爾自己腦補的 [附圖：...] 或 [照片：...] 方括號假標籤
    reply = re.sub(r"[\[【]\s*(?:附圖|照片|圖片|隨拍)[^\]】]*[\]】]\s*", "", reply).strip()
    reply = reply.replace("妳", "你").replace("牠", "她")
    reply = _deduplicate_repeated_clauses(reply)

    replacements = {
        "別再叫我寶貝啦。": "幹嘛啦突然這樣",
        "別再叫我寶貝": "幹嘛啦突然這樣",
        "等你下班再聊": "晚點有空再聊",
        "等你下班": "等你忙完",
        "趕稿好累": "剛去健身完有點懶洋洋",
    }
    for bad, good in replacements.items():
        reply = reply.replace(bad, good)

    if hour < 22:
        reply = reply.replace("宵夜", "點心")

    reply = re.sub(r"(?:[，,、\s]*你呢[？?！!~～]*)+$", "", reply).strip()
    reply = reply.rstrip("。").replace("。", "，")
    return _deduplicate_repeated_clauses(reply).rstrip("。").strip()


# ==========================================
# 多模態看圖：下載 Discord 附件並轉成 inlineData
# ==========================================
async def _extract_discord_images(message: discord.Message) -> list[dict]:
    image_parts: list[dict] = []
    allowed_types = {"image/jpeg", "image/jpg", "image/png", "image/webp", "image/gif"}

    for att in message.attachments[:2]:
        ctype = (att.content_type or "").lower().split(";")[0].strip()
        fname = (att.filename or "").lower()
        if ctype not in allowed_types and not fname.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
            continue
        if att.size and att.size > 8 * 1024 * 1024:
            continue
        try:
            raw = await att.read()
            if not raw:
                continue
            mime = ctype if ctype in allowed_types else "image/jpeg"
            b64 = base64.b64encode(raw).decode("ascii")
            image_parts.append({"inlineData": {"mimeType": mime, "data": b64}})
        except Exception as exc:
            print(f"[Vision] Failed to read attachment {att.filename}: {exc}", flush=True)

    return image_parts


# ==========================================
# 生活感生圖：每日配額控管 + Gemini 原生生圖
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


def _detect_photo_request(user_text: str) -> str | None:
    photo_verbs = ["看看", "拍", "照片", "給我看", "傳一張", "發一張", "看下", "看一下", "長怎樣"]
    if not any(v in user_text for v in photo_verbs):
        return None

    if any(k in user_text for k in ["麻糬", "貓", "胖橘", "主子"]):
        return "mochi"
    if any(k in user_text for k in ["健身", "運動", "重訓", "穿搭", "身材", "自拍", "你呢", "人呢"]):
        return "gym_lifestyle"
    if any(k in user_text for k in ["吃什麼", "早餐", "午餐", "晚餐", "咖啡", "飲料", "點心", "喝什麼"]):
        return "food_coffee"
    if any(k in user_text for k in ["畫", "插畫", "作品", "塗鴉", "草圖"]):
        return "sketch"
    if any(k in user_text for k in ["房間", "窗外", "天氣", "雪梨", "在幹嘛", "你在哪"]):
        return "room_view"
    return None


def _build_scene_prompt(scene_type: str, hour: int) -> tuple[str, str]:
    is_evening = hour >= 19 or hour < 6
    lighting = "warm cozy indoor evening lamp light" if is_evening else "bright natural Australian daylight streaming through window"

    scenes = {
        "mochi": (
            f"Candid smartphone photo taken in a cozy modern Sydney apartment, a chubby fluffy orange and white tabby cat lounging belly-up on a soft beige rug, {lighting}, natural authentic daily life photography, no text, no watermark",
            "剛隨手拍了一張麻糬的蠢樣",
        ),
        "gym_lifestyle": (
            f"Aesthetic candid smartphone mirror or flatlay photo in a bright Sydney apartment bedroom, sleek light pastel gym set and water bottle beside a full-length mirror, slender petite 160cm young Taiwanese woman aesthetic vibe without showing full face, {lighting}, natural casual lifestyle photo, no text",
            "剛運動完回來隨手拍一張給你看",
        ),
        "food_coffee": (
            f"Candid smartphone overhead photo on a wooden cafe or apartment table in Sydney, iced latte in a glass cup next to avocado toast and berries, {lighting}, natural everyday food photo, no text",
            "剛弄好準備開吃，先拍給你看",
        ),
        "sketch": (
            f"Candid smartphone photo of an iPad Pro resting on a cozy wooden desk in a Sydney apartment showing a cute pastel digital illustration doodle on screen, warm coffee mug nearby, {lighting}, natural photo, no text",
            "今天心情好隨便畫的小塗鴉",
        ),
        "room_view": (
            f"Candid smartphone photo looking out from a cozy Sydney apartment balcony with green trees, blue sky, and a glimpse of an orange tabby cat sitting by the glass door, {lighting}, authentic daily snapshot, no text",
            "我這邊窗外現在長這樣",
        ),
    }
    return scenes.get(scene_type, scenes["mochi"])


def _generate_gemini_image_sync(scene_prompt: str) -> bytes | None:
    if not GEMINI_API_KEY:
        return None

    for model_name in GEMINI_IMAGE_MODEL_CANDIDATES:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        payload = {
            "contents": [{"parts": [{"text": scene_prompt}]}],
            "generationConfig": {
                "responseModalities": ["IMAGE"],
            },
        }
        try:
            resp = requests.post(
                url,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": GEMINI_API_KEY,
                },
                json=payload,
                timeout=45,
            )
            if resp.status_code != 200:
                print(f"[Gemini Image] ({model_name}) HTTP {resp.status_code}: {resp.text[:200]}", flush=True)
                continue

            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                continue
            parts = candidates[0].get("content", {}).get("parts") or []
            for p in parts:
                inline = p.get("inlineData") or p.get("inline_data")
                if inline and inline.get("data"):
                    return base64.b64decode(inline["data"])
        except Exception as exc:
            print(f"[Gemini Image] ({model_name}) Error: {exc}", flush=True)

    return None


def _send_gemini_request(url: str, payload: dict) -> requests.Response:
    return requests.post(
        url,
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": GEMINI_API_KEY,
        },
        json=payload,
        timeout=30,
    )


def _call_gemini_chat(
    messages: list[dict],
    temp: float = 0.78,
    user_image_parts: list[dict] | None = None,
) -> str:
    if not GEMINI_API_KEY:
        print("[Gemini Primary] GEMINI_API_KEY is empty.", flush=True)
        return ""

    system_parts = [m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
    system_instruction = "\n\n".join(system_parts)

    contents: list[dict] = []
    for m in messages:
        role = m.get("role")
        text = (m.get("content") or "").strip()
        if not text or role == "system":
            continue
        gemini_role = "model" if role == "assistant" else "user"
        if contents and contents[-1]["role"] == gemini_role:
            contents[-1]["parts"][0]["text"] += f"\n{text}"
        else:
            contents.append({"role": gemini_role, "parts": [{"text": text}]})

    if user_image_parts:
        if contents and contents[-1]["role"] == "user":
            contents[-1]["parts"].extend(user_image_parts)
        else:
            parts = [{"text": "看看我傳給你的這張照片"}] + user_image_parts
            contents.append({"role": "user", "parts": parts})

    if not contents:
        return ""

    for model_name in GEMINI_MODEL_CANDIDATES:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        payload: dict = {
            "contents": contents,
            "generationConfig": {
                "temperature": temp,
                "maxOutputTokens": 1024,
                "thinkingConfig": {"thinkingBudget": 0},
            },
        }
        if system_instruction:
            payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}

        try:
            resp = _send_gemini_request(url, payload)
            if resp.status_code == 400 and "thinking" in resp.text.lower():
                payload["generationConfig"].pop("thinkingConfig", None)
                resp = _send_gemini_request(url, payload)

            if resp.status_code != 200:
                print(f"[Gemini Primary] ({model_name}) HTTP {resp.status_code}: {resp.text[:200]}", flush=True)
                continue

            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                print(f"[Gemini Primary] ({model_name}) Empty candidates: {str(data)[:200]}", flush=True)
                continue

            cand0 = candidates[0]
            finish_reason = cand0.get("finishReason", "")
            parts = cand0.get("content", {}).get("parts") or []
            text_out = "".join(
                p.get("text", "")
                for p in parts
                if isinstance(p, dict) and not p.get("thought")
            ).strip()

            if finish_reason and finish_reason != "STOP":
                print(f"[Gemini Primary] ({model_name}) finishReason={finish_reason} len={len(text_out)}", flush=True)

            if text_out:
                return text_out
            print(f"[Gemini Primary] ({model_name}) Empty text (finishReason={finish_reason}): {str(cand0)[:200]}", flush=True)
        except Exception as exc:
            print(f"[Gemini Primary] ({model_name}) Error: {exc}", flush=True)

    return ""


def _call_groq_chat(messages: list[dict], temp: float = 0.75) -> str:
    if not groq_client:
        print("[Groq Fallback] GROQ_API_KEY is empty.", flush=True)
        return ""
    last_exc: Exception | None = None

    for model_name in GROQ_MODEL_CANDIDATES:
        kwargs: dict = {
            "model": model_name,
            "messages": messages,
            "temperature": temp,
            "max_tokens": 1024,
        }
        if "gpt-oss" in model_name:
            kwargs["reasoning_effort"] = "low"

        try:
            resp = groq_client.chat.completions.create(**kwargs)
        except TypeError:
            kwargs.pop("reasoning_effort", None)
            try:
                resp = groq_client.chat.completions.create(**kwargs)
            except Exception as exc:
                last_exc = exc
                print(f"[Groq Fallback] ({model_name}) Retry error: {exc}", flush=True)
                continue
        except Exception as exc:
            last_exc = exc
            print(f"[Groq Fallback] ({model_name}) Error: {exc}", flush=True)
            continue

        choice0 = resp.choices[0]
        finish_reason = getattr(choice0, "finish_reason", "")
        content = (choice0.message.content or "").strip()
        if finish_reason and finish_reason != "stop":
            print(f"[Groq Fallback] ({model_name}) finish_reason={finish_reason} len={len(content)}", flush=True)
        if content:
            return content
        print(f"[Groq Fallback] Model {model_name} returned empty content.", flush=True)

    if last_exc:
        print(f"[Groq Fallback] All models failed: {last_exc}", flush=True)
    return ""


def _call_llm_with_fallback(
    messages: list[dict],
    temp: float = 0.78,
    user_image_parts: list[dict] | None = None,
) -> str:
    reply = _call_gemini_chat(messages, temp=temp, user_image_parts=user_image_parts)
    if reply:
        return reply
    return _call_groq_chat(messages, temp=temp)


async def generate_reona_reply(
    user_text: str,
    was_sulking: bool,
    shared_story: bool,
    user_image_parts: list[dict] | None = None,
) -> tuple[str, bytes | None]:
    recent_turns = load_recent_turns()
    print(
        f"[Trace] user={user_text!r} imgs={len(user_image_parts or [])} "
        f"gem={bool(GEMINI_API_KEY)} groq={bool(groq_client)}",
        flush=True,
    )
    snapshot = compute_snapshot()
    now = now_sydney()

    recent_asst = [
        t.get("content", "")
        for t in recent_turns[-4:]
        if isinstance(t, dict) and t.get("role") == "assistant"
    ]

    # 檢查 Nick 是否跟她要照片
    generated_img: bytes | None = None
    photo_note = ""
    scene_type = _detect_photo_request(user_text)
    if scene_type:
        can_gen, reason = _can_generate_image_today()
        if can_gen:
            scene_prompt, scene_desc = _build_scene_prompt(scene_type, now.hour)
            generated_img = await asyncio.to_thread(_generate_gemini_image_sync, scene_prompt)
            if generated_img:
                _record_image_generated()
                photo_note = f"\n【附圖提示】你剛剛順手拍了一張照片傳給 Nick（畫面內容：{scene_desc}），文字自然搭配這張照片講話就好。"
            else:
                photo_note = "\n【情境提示】剛剛想拍照但手機在充電或麻糬跑走躲起來了，這次沒有附上照片，用自然撒嬌的口語跟 Nick 聊就好，絕不假裝有傳照片。"
        elif reason == "limit":
            photo_note = "\n【情境提示】今天已經傳過好幾張照片懶得再拍了，這次沒有附上照片，用自然撒嬌的方式推託一下。"
        elif reason == "cooldown":
            photo_note = "\n【情境提示】剛剛才拍過照片，這次沒有附上照片，先用口語隨意聊聊不另外拍照。"

    sulk_note = ""
    if was_sulking and shared_story:
        sulk_note = "\n【情緒提示】前面密 Nick 3 次沒回有點小生氣，但他分享近況了，先嘴硬小唸再消氣。"
    elif was_sulking:
        sulk_note = "\n【情緒提示】前面密 Nick 3 次沒回在傲嬌，他終於回了，帶點小委屈。"

    effective_user_text = user_text if user_text else "（傳了一張照片給你看）"
    if user_image_parts and user_text:
        prompt_user_text = f"{user_text}\n（附帶了照片，請結合照片內容自然回應）"
    elif user_image_parts:
        prompt_user_text = "（傳了一張照片給你，請自然評論照片內容並跟他聊天）"
    else:
        prompt_user_text = user_text

    messages = [
        {
            "role": "system",
            "content": f"{SYSTEM_PROMPT}\n\n{snapshot}{sulk_note}{photo_note}",
        }
    ]
    messages.extend(recent_turns[-8:])
    messages.append({"role": "user", "content": prompt_user_text})

    raw_reply = await asyncio.to_thread(
        _call_llm_with_fallback,
        messages,
        0.78,
        user_image_parts,
    )
    final_reply = light_clean_reply(raw_reply, now.hour)

    if not final_reply:
        last_bot = recent_asst[-1] if recent_asst else ""
        final_reply = _network_fallback(last_bot=last_bot, recent_asst=recent_asst)

    if any(k in final_reply for k in ["練腿", "重訓", "跑步", "肌肉酸"]):
        set_physical_state("剛健身完肌肉有點微酸，精神很好", hours=2.5)
    elif any(k in final_reply for k in ["好累", "想睡覺", "沒睡好"]):
        set_physical_state("有點懶洋洋想窩沙發休息", hours=2.5)

    reona_emo = detect_emotion(final_reply)
    if reona_emo != "neutral" or any(k in final_reply for k in ["麻糬", "健身", "畫完", "剛吃", "剛喝"]):
        cat = "notable_event" if reona_emo != "neutral" else "routine"
        log_memory("Reona", final_reply, category=cat, emotion_tag=reona_emo)

    if any(k in final_reply for k in ["吃什麼", "喝什麼", "你決定", "聽你的", "要不要"]):
        open_decision_hook(20)

    if any(k in final_reply for k in ["剛吃完", "剛喝完", "吃飽了", "剛泡了"]):
        set_meal_mutex(final_reply, hours=2)

    stored_user = f"[傳了照片] {user_text}".strip() if user_image_parts else effective_user_text
    stored_asst = f"[附了生活照] {final_reply}" if generated_img else final_reply
    recent_turns.append({"role": "user", "content": stored_user})
    recent_turns.append({"role": "assistant", "content": stored_asst})
    save_recent_turns_atomic(recent_turns)

    return final_reply, generated_img


class ReonaBot(discord.Client):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)

    async def setup_hook(self) -> None:
        init_db()
        morning_wakeup_reset()
        self.proactive_ping_loop.start()

    async def _send_daily_greeting_if_due(self) -> bool:
        if not TARGET_CHANNEL_ID:
            return False
        channel = self.get_channel(TARGET_CHANNEL_ID)
        if not channel:
            return False

        greeting_type = check_and_claim_daily_greeting()
        if not greeting_type:
            return False

        msg = random.choice(MORNING_MESSAGES if greeting_type == "morning" else NIGHT_MESSAGES)
        recent_turns = load_recent_turns()
        recent_turns.append({"role": "assistant", "content": msg})
        save_recent_turns_atomic(recent_turns)
        log_memory("Reona", msg, category="routine", emotion_tag="neutral")
        await send_with_optional_voice(channel, msg, voice_chance=0.35)
        return True

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot:
            return
        if TARGET_CHANNEL_ID and message.channel.id != TARGET_CHANNEL_ID:
            return

        now = now_sydney()
        if 0 <= now.hour < 8:
            return

        user_text = message.content.strip()
        user_image_parts = await _extract_discord_images(message)
        if not user_text and not user_image_parts:
            return

        recent_turns = load_recent_turns()
        shared_story = extract_and_update_state(user_text or "分享照片", recent_turns)
        was_sulking = on_nick_replied(shared_story=shared_story)

        async with message.channel.typing():
            reply, generated_img = await generate_reona_reply(
                user_text=user_text,
                was_sulking=was_sulking,
                shared_story=shared_story,
                user_image_parts=user_image_parts,
            )

        if (reply and reply.strip()) or generated_img:
            is_flirty_or_affectionate = was_sulking or any(
                k in user_text for k in ["寶貝", "愛你", "想你", "泡你"]
            )
            voice_chance = 0.20 if is_flirty_or_affectionate else 0.0
            await send_with_optional_voice(
                message.channel,
                reply.strip(),
                voice_chance=voice_chance,
                image_bytes=generated_img,
                image_filename="reona_life.png",
            )

    @tasks.loop(minutes=10)
    async def proactive_ping_loop(self) -> None:
        now = now_sydney()
        if not (8 <= now.hour <= 23):
            return
        if not TARGET_CHANNEL_ID:
            return

        channel = self.get_channel(TARGET_CHANNEL_ID)
        if not channel:
            return

        if await self._send_daily_greeting_if_due():
            return

        if random.random() > 0.12:
            return

        recent_turns = load_recent_turns()
        last_bot_msg = next(
            (
                t.get("content", "")
                for t in reversed(recent_turns)
                if isinstance(t, dict) and t.get("role") == "assistant"
            ),
            "",
        )

        # 偶爾主動分享一張生活隨拍（受每日上限與冷卻保護）
        if random.random() < 0.15:
            can_gen, _ = _can_generate_image_today()
            if can_gen:
                scene_type = random.choice(["mochi", "food_coffee", "room_view"])
                scene_prompt, _ = _build_scene_prompt(scene_type, now.hour)
                img_bytes = await asyncio.to_thread(_generate_gemini_image_sync, scene_prompt)
                if img_bytes:
                    _record_image_generated()
                    captions = {
                        "mochi": "你看麻糬這隻大胖橘現在睡成這樣",
                        "food_coffee": "剛弄好這個，順手拍給你看",
                        "room_view": "今天雪梨天氣超好，給你看一下窗外",
                    }
                    cap = captions[scene_type]
                    recent_turns.append({"role": "assistant", "content": f"[附了生活照] {cap}"})
                    save_recent_turns_atomic(recent_turns)
                    await send_with_optional_voice(
                        channel,
                        cap,
                        image_bytes=img_bytes,
                        image_filename="reona_daily.png",
                    )
                    return

        if random.random() < 0.35:
            _, routine_msg = trigger_routine_action()
            if not routine_msg or any(k in routine_msg for k in ["趕稿", "客戶", "交稿", "胃痛"]):
                routine_msg = random.choice(RELAXED_ROUTINES)
            if routine_msg and routine_msg != last_bot_msg:
                recent_turns.append({"role": "assistant", "content": routine_msg})
                save_recent_turns_atomic(recent_turns)
                await channel.send(routine_msg)
                return

        state = record_proactive_ping()
        if state["unanswered_pings"] == 3:
            candidates = [m for m in PING_MESSAGES_SULK if m != last_bot_msg]
            msg = random.choice(candidates)
            voice_chance = 0.25
        elif state["unanswered_pings"] > 3:
            return
        else:
            candidates = [m for m in PING_MESSAGES_NORMAL if m != last_bot_msg]
            msg = random.choice(candidates)
            voice_chance = 0.0

        if msg and msg.strip():
            recent_turns.append({"role": "assistant", "content": msg.strip()})
            save_recent_turns_atomic(recent_turns)
            await send_with_optional_voice(channel, msg.strip(), voice_chance=voice_chance)

    @proactive_ping_loop.before_loop
    async def before_ping_loop(self) -> None:
        await self.wait_until_ready()


if __name__ == "__main__":
    print(
        f"[Boot] gemini={bool(GEMINI_API_KEY)} models={GEMINI_MODEL_CANDIDATES} "
        f"img_models={GEMINI_IMAGE_MODEL_CANDIDATES} groq={bool(groq_client)}",
        flush=True,
    )
    _print_available_models()
    bot = ReonaBot()
    bot.run(DISCORD_TOKEN)
