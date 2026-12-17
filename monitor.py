import html
import json
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

FEEDS = [
    ("Frontpage", "https://slickdeals.net/newsearch.php?mode=frontpage&searcharea=deals&searchin=first&rss=1"),
    ("Popular", "https://slickdeals.net/newsearch.php?mode=popdeals&searcharea=deals&searchin=first&rss=1"),
]

# 관심 품목 키워드 (테크 / 전자기기 / 홈 어플라이언스)
CATEGORY_KEYWORDS = [
    # TV / 디스플레이 / 오디오
    "tv", "oled", "mini-led", "qled", "projector", "monitor", "soundbar",
    "speaker", "headphone", "earbud", "airpods", "dac", "amp", "audio",
    # PC / 부품 / 네트워크
    "laptop", "macbook", "ipad", "tablet", "pc", "desktop", "gpu", "rtx",
    "radeon", "cpu", "ryzen", "intel", "ssd", "nvme", "ram", "ddr5", "nas",
    "router", "mesh", "switch", "moca", "keyboard", "mouse", "webcam",
    # 모바일 / 카메라 / 스마트홈
    "phone", "galaxy", "pixel", "iphone", "watch", "camera", "lens",
    "smart home", "smart bulb", "smart plug", "thermostat", "charger", "gan", "power bank",
    # 홈 어플라이언스 / 가전
    "appliance", "dyson", "kitchenaid", "vitamix", "vacuum", "robot vacuum",
    "roborock", "dreame", "air purifier", "humidifier", "dehumidifier",
    "espresso", "coffee", "blender", "air fryer", "microwave", "washer",
    "dryer", "dishwasher", "refrigerator", "fridge", "instant pot", "ninja",
]

# 할인 시그널 (정규식)
DISCOUNT_PATTERNS = [
    r"\b\d{1,2}%\s*off\b",
    r"\ball[- ]time low\b",
    r"\bhistoric low\b",
    r"\bprice drop\b",
    r"\bclearance\b",
    r"\bdiscount\b",
    r"\bymmv\b",
    r"\bcoupon\b",
    r"\bsave\s+\$?\d+",
]

# 제외 키워드 (Used만 제외, Refurbished/Prime 등은 허용)
EXCLUDE_PATTERNS = [
    r"\bused\b",
]

SEEN_FILE = Path("seen_deals.json")
MAX_SEEN_IDS = 1500
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
}


def load_seen() -> list[str]:
    if not SEEN_FILE.exists():
        return []
    try:
        data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
        return [str(x) for x in data] if isinstance(data, list) else []
    except Exception:
        return []


def save_seen(seen_list: list[str]) -> None:
    trimmed = seen_list[-MAX_SEEN_IDS:]
    SEEN_FILE.write_text(json.dumps(trimmed, indent=2), encoding="utf-8")


def extract_deal_id(link: str, guid: str) -> str:
    for text in (link, guid):
        m = re.search(r"/f/(\d+)", text or "")
        if m:
            return m.group(1)
        m = re.search(r"[?&]t=(\d+)", text or "")
        if m:
            return m.group(1)
    return (guid or link or "").strip()


def clean_html(raw: str, max_len: int = 180) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_len].rstrip() + "…" if len(text) > max_len else text


def match_deal(title: str, summary: str) -> tuple[bool, list[str]]:
    combined = f"{title} {summary}".lower()

    # 제외 키워드 검사
    for pat in EXCLUDE_PATTERNS:
        if re.search(pat, combined, re.IGNORECASE):
            return False, []

    reasons = []

    # 카테고리 키워드 검사
    for kw in CATEGORY_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", combined, re.IGNORECASE):
            reasons.append(kw.upper() if len(kw) <= 3 else kw)
            break

    # 할인 시그널 검사
    for pat in DISCOUNT_PATTERNS:
        m = re.search(pat, combined, re.IGNORECASE)
        if m:
            reasons.append(m.group(0))
            break

    return bool(reasons), reasons


def fetch_rss(url: str) -> list[dict]:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as resp:
        xml_bytes = resp.read()

    root = ET.fromstring(xml_bytes)
    items = []
    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        guid = (item.findtext("guid") or "").strip()
        desc = clean_html(item.findtext("description") or "")
        deal_id = extract_deal_id(link, guid)
        if deal_id and title:
            items.append({
                "id": deal_id,
                "title": title,
                "link": link,
                "summary": desc,
            })
    return items


def send_ntfy(source: str, deal: dict, reasons: list[str]) -> None:
    if not NTFY_TOPIC:
        print(f"[DRY-RUN] [{source}] {deal['title']} ({', '.join(reasons)})")
        return

    tag_str = " · ".join(reasons)
    payload = {
        "topic": NTFY_TOPIC,
        "title": f"[{source}] {deal['title']}",
        "message": f"매칭: {tag_str}\n{deal['summary']}",
        "click": deal["link"],
        "priority": 4 if source == "Frontpage" else 3,
        "tags": ["fire" if source == "Frontpage" else "bell"],
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        "https://ntfy.sh",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        resp.read()


def main() -> None:
    seen_list = load_seen()
    seen_set = set(seen_list)
    is_first_run = len(seen_list) == 0

    new_ids = []
    sent_count = 0

    for source, url in FEEDS:
        try:
            deals = fetch_rss(url)
        except Exception as e:
            print(f"[ERROR] {source} 피드 조회 실패: {e}")
            continue

        for deal in deals:
            if deal["id"] in seen_set:
                continue

            seen_set.add(deal["id"])
            new_ids.append(deal["id"])

            matched, reasons = match_deal(deal["title"], deal["summary"])
            if not matched:
                continue

            # 최초 실행 시 알림 폭탄 방지 (최대 3건만 발송)
            if is_first_run and sent_count >= 3:
                continue

            try:
                send_ntfy(source, deal, reasons)
                sent_count += 1
                print(f"[SENT] [{source}] {deal['title']}")
            except Exception as e:
                print(f"[ERROR] 알림 발송 실패: {e}")

    if new_ids:
        seen_list.extend(new_ids)
        save_seen(seen_list)
        print(f"신규 딜 {len(new_ids)}건 기록, 알림 {sent_count}건 발송 완료.")
    else:
        print("새로운 딜이 없습니다.")


if __name__ == "__main__":
    main()
