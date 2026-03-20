import os
import time
import json
import base64
import requests
import pyupbit
import sqlite3
import pandas as pd
from datetime import datetime
from urllib.parse import urlparse, parse_qs
from ta.utils import dropna
from ta.trend import MACD, SMAIndicator, EMAIndicator
from ta.momentum import RSIIndicator, StochasticOscillator
from ta.volatility import BollingerBands, AverageTrueRange
from ta.volume import OnBalanceVolumeIndicator
from openai import OpenAI
from dotenv import load_dotenv
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager
from youtube_transcript_api import YouTubeTranscriptApi
from pydantic import BaseModel

load_dotenv()


# ============================================================
# Pydantic 모델 정의
# ============================================================
class TradingDecision(BaseModel):
    decision:   str  # "buy" | "sell" | "hold"
    reason:     str  # 한국어 매매 이유
    percentage: int  # 매수/매도 비율 0~100

class ReflectionResult(BaseModel):
    reflection: str  # 한국어 반성 일기
    score:      int  # 이번 사이클 자기평가 점수 0~100
    lessons:    str  # 다음 매매에 반영할 핵심 교훈 (한국어)


# ============================================================
# DB 설정
# ============================================================
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trading_log.db")

def init_db():
    """
    DB 초기화 및 테이블 생성
    trading_log 테이블:
      - 기존 매매 컬럼 + 반성 일기 컬럼(reflection, reflection_score, lessons) 추가
    """
    conn   = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS trading_log (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp         TEXT    NOT NULL,   -- 사이클 실행 시각 (ISO 8601)
            decision          TEXT    NOT NULL,   -- AI 결정: buy | sell | hold
            percentage        INTEGER NOT NULL,   -- 매수/매도 비율 0~100
            reason            TEXT    NOT NULL,   -- AI 판단 이유 (한국어)
            btc_balance       REAL,               -- 보유 BTC 수량
            krw_balance       REAL,               -- 보유 원화 잔고
            btc_avg_buy_price REAL,               -- BTC 평균 매수가
            btc_krw_price     REAL,               -- BTC 현재가 KRW
            reflection        TEXT,               -- AI 반성 일기 (한국어)
            reflection_score  INTEGER,            -- 자기평가 점수 0~100
            lessons           TEXT                -- 다음 매매에 반영할 핵심 교훈
        )
    """)

    # 기존 DB에 컬럼이 없을 경우 ALTER TABLE로 추가 (하위 호환)
    existing_columns = [
        row[1] for row in cursor.execute("PRAGMA table_info(trading_log)")
    ]
    for col, col_type in [
        ("reflection",       "TEXT"),
        ("reflection_score", "INTEGER"),
        ("lessons",          "TEXT")
    ]:
        if col not in existing_columns:
            cursor.execute(f"ALTER TABLE trading_log ADD COLUMN {col} {col_type}")
            print(f"[DB] 컬럼 추가: {col}")

    conn.commit()
    conn.close()
    print(f"[DB] 초기화 완료 → {DB_PATH}")


def save_trading_log(
    timestamp:         str,
    decision:          str,
    percentage:        int,
    reason:            str,
    btc_balance:       float,
    krw_balance:       float,
    btc_avg_buy_price: float,
    btc_krw_price:     float
) -> int:
    """매매 결정 저장 후 생성된 row id 반환 (반성 일기 업데이트에 사용)"""
    conn   = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("""
        INSERT INTO trading_log (
            timestamp, decision, percentage, reason,
            btc_balance, krw_balance, btc_avg_buy_price, btc_krw_price
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        timestamp, decision, percentage, reason,
        btc_balance, krw_balance, btc_avg_buy_price, btc_krw_price
    ))

    row_id = cursor.lastrowid
    conn.commit()
    conn.close()
    print(f"[DB] 매매 로그 저장 완료 (id={row_id}, decision={decision}, {percentage}%)")
    return row_id


def update_reflection(row_id: int, reflection: str, score: int, lessons: str):
    """저장된 매매 로그에 반성 일기를 업데이트"""
    conn   = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("""
        UPDATE trading_log
        SET reflection       = ?,
            reflection_score = ?,
            lessons          = ?
        WHERE id = ?
    """, (reflection, score, lessons, row_id))

    conn.commit()
    conn.close()
    print(f"[DB] 반성 일기 저장 완료 (id={row_id}, score={score}점)")


def get_recent_logs_for_reflection(limit: int = 10) -> list:
    """
    반성 생성에 사용할 최근 매매 이력 조회
    - 직전 사이클(현재)은 제외하고 그 이전 데이터만 가져옴
    - 가격 변화 계산을 위해 btc_krw_price 포함
    """
    conn   = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("""
        SELECT
            id, timestamp, decision, percentage, reason,
            btc_balance, krw_balance, btc_avg_buy_price, btc_krw_price,
            reflection, reflection_score, lessons
        FROM trading_log
        ORDER BY id DESC
        LIMIT ?
    """, (limit,))

    rows = cursor.fetchall()
    conn.close()

    columns = [
        "id", "timestamp", "decision", "percentage", "reason",
        "btc_balance", "krw_balance", "btc_avg_buy_price", "btc_krw_price",
        "reflection", "reflection_score", "lessons"
    ]
    return [dict(zip(columns, row)) for row in rows]


def get_latest_lessons() -> str:
    """
    가장 최근에 작성된 반성 일기의 핵심 교훈을 가져옴
    → 다음 사이클 AI 분석 시 system prompt에 삽입
    """
    conn   = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("""
        SELECT lessons, reflection_score, timestamp
        FROM trading_log
        WHERE lessons IS NOT NULL
          AND lessons != ''
        ORDER BY id DESC
        LIMIT 3
    """)

    rows = cursor.fetchall()
    conn.close()

    if not rows:
        return "아직 누적된 교훈이 없습니다. 첫 번째 매매 사이클입니다."

    result = []
    for i, (lessons, score, ts) in enumerate(rows, 1):
        result.append(f"[교훈 {i} | {ts} | 자기평가 {score}점]\n{lessons}")

    return "\n\n".join(result)


def print_recent_logs(limit: int = 5):
    """최근 매매 이력 + 반성 요약을 콘솔에 출력"""
    conn   = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("""
        SELECT
            timestamp, decision, percentage,
            krw_balance, btc_balance,
            btc_avg_buy_price, btc_krw_price,
            reflection_score, lessons, reason
        FROM trading_log
        ORDER BY id DESC
        LIMIT ?
    """, (limit,))

    rows = cursor.fetchall()
    conn.close()

    print(f"\n{'=' * 70}")
    print(f"  최근 매매 이력 (최대 {limit}건)")
    print(f"{'=' * 70}")

    if not rows:
        print("  저장된 매매 이력이 없습니다.")
    else:
        for row in rows:
            (ts, dec, pct, krw, btc,
             avg_price, cur_price, r_score, lessons, reason) = row

            krw       = krw       or 0.0
            btc       = btc       or 0.0
            avg_price = avg_price or 0.0
            cur_price = cur_price or 0.0
            total     = krw + (btc * cur_price)

            profit_str = (
                f"{((cur_price - avg_price) / avg_price * 100):+.2f}%"
                if avg_price > 0 and btc > 0 else "N/A"
            )

            score_str   = f"{r_score}점" if r_score is not None else "반성 미작성"
            lessons_str = (lessons[:60] + "...") if lessons and len(lessons) > 60 else (lessons or "-")

            print(
                f"  [{ts}]\n"
                f"    결정: {dec.upper():4s} {pct:3d}%  |  "
                f"총평가: {total:>14,.0f}원  |  수익률: {profit_str}\n"
                f"    자기평가: {score_str}  |  교훈: {lessons_str}\n"
                f"    이유: {reason[:60]}{'...' if len(reason) > 60 else ''}\n"
            )

    print(f"{'=' * 70}\n")


# ============================================================
# AI 반성 일기 생성
# ============================================================
def generate_reflection(
    client:            OpenAI,
    current_log_id:    int,
    current_decision:  TradingDecision,
    btc_krw_price:     float,
    investment_status: dict,
    fear_greed:        list,
    news:              list
):
    """
    매매 직후 AI가 과거 이력을 보고 반성 일기를 작성
    작성된 반성은 DB에 즉시 업데이트됨
    """
    print("\n[REFLECTION] 반성 일기 작성 중...")

    # 과거 이력 조회 (현재 포함 최근 10개)
    recent_logs = get_recent_logs_for_reflection(limit=10)

    # 현재 사이클 가격 vs 직전 사이클 가격 비교
    price_changes = []
    for i in range(len(recent_logs) - 1):
        curr = recent_logs[i]
        prev = recent_logs[i + 1]
        if curr['btc_krw_price'] and prev['btc_krw_price']:
            change_pct = (
                (curr['btc_krw_price'] - prev['btc_krw_price'])
                / prev['btc_krw_price'] * 100
            )
            price_changes.append({
                "from_timestamp": prev['timestamp'],
                "to_timestamp":   curr['timestamp'],
                "from_price":     prev['btc_krw_price'],
                "to_price":       curr['btc_krw_price'],
                "change_pct":     round(change_pct, 2),
                "decision_made":  prev['decision'],  # 해당 시점의 결정
            })

    # 반성용 컨텍스트 구성
    reflection_context = {
        "current_cycle": {
            "timestamp":   datetime.now().isoformat(),
            "decision":    current_decision.decision,
            "percentage":  current_decision.percentage,
            "reason":      current_decision.reason,
            "btc_price":   btc_krw_price,
            "krw_balance": investment_status['KRW']['balance'],
            "btc_balance": investment_status['BTC']['balance'],
            "avg_buy_price": investment_status['BTC']['avg_buy_price'],
        },
        "recent_trading_history": recent_logs,
        "price_changes_between_cycles": price_changes,
        "current_fear_greed": fear_greed[0] if fear_greed else {},
        "current_news": news
    }

    reflection_prompt = """당신은 비트코인 자동매매 AI입니다. 방금 매매 결정을 내렸고, 이제 과거 매매 이력을 돌아보며 깊이 반성하는 시간입니다.

## 반성 일기 작성 지침

아래 데이터를 분석하여 다음 항목을 포함한 반성 일기를 작성하세요:

1. **이번 결정 평가**: 방금 내린 결정(buy/sell/hold)이 적절했는지, 그 근거가 충분했는지
2. **과거 결정 복기**: 이전 사이클들의 결정 이후 실제 가격이 어떻게 움직였는지 분석
3. **잘한 점**: 올바른 판단을 내린 순간이 있었다면 구체적으로
4. **잘못한 점**: 놓쳤던 신호, 과도했던 판단, 아쉬운 타이밍
5. **개선 방향**: 다음 매매에서 반드시 반영해야 할 구체적인 전략 변화

## 출력 형식
- reflection: 위 5가지 항목을 포함한 구체적이고 솔직한 반성 일기 (500자 이상)
- score: 이번 사이클 전반적인 자기평가 점수 (0~100점)
  * 100점: 완벽한 분석과 타이밍
  * 70점: 대체로 좋은 판단이나 일부 아쉬움
  * 50점: 보통, 개선 여지 많음
  * 30점 이하: 명백히 잘못된 판단
- lessons: 다음 매매에 반드시 반영할 핵심 교훈 3가지 (번호 목록으로, 간결하게)

## 분석할 데이터
{context}
""".format(context=json.dumps(reflection_context, ensure_ascii=False, indent=2))

    try:
        completion = client.beta.chat.completions.parse(
            model="gpt-4o",
            messages=[
                {
                    "role": "system",
                    "content": "당신은 비트코인 자동매매 AI로, 과거 매매 이력을 분석해 스스로 반성하고 개선점을 찾는 역할을 합니다. 솔직하고 구체적으로 작성하세요."
                },
                {
                    "role": "user",
                    "content": reflection_prompt
                }
            ],
            response_format=ReflectionResult,
            max_completion_tokens=2000
        )

        message = completion.choices[0].message

        if message.refusal:
            print(f"[REFLECTION REFUSAL] {message.refusal}")
            return

        result: ReflectionResult = message.parsed

        # DB에 반성 일기 업데이트
        update_reflection(
            row_id     = current_log_id,
            reflection = result.reflection,
            score      = result.score,
            lessons    = result.lessons
        )

        print(f"\n{'─' * 60}")
        print(f"[REFLECTION] 자기평가 점수: {result.score}점")
        print(f"[REFLECTION] 핵심 교훈:\n{result.lessons}")
        print(f"[REFLECTION] 반성 일기 (요약):\n{result.reflection[:200]}...")
        print(f"{'─' * 60}\n")

    except Exception as e:
        print(f"[REFLECTION ERROR] {e}")


# ============================================================
# 1. 업비트 차트 캡쳐 (Selenium)
# ============================================================
def capture_upbit_chart():
    options = Options()
    options.add_argument("--headless")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--disable-gpu")

    driver = webdriver.Chrome(
        service=Service(ChromeDriverManager().install()), options=options
    )
    driver.set_page_load_timeout(60)

    try:
        url = "https://upbit.com/full_chart?code=CRIX.UPBIT.KRW-BTC"
        print(f"[CHART] 페이지 접속 중: {url}")
        driver.get(url)
        time.sleep(5)

        menu_button = WebDriverWait(driver, 10).until(
            EC.element_to_be_clickable((By.XPATH,
                "/html/body/div[1]/div/div[3]/span/div/div/div[1]/div/div/cq-menu[1]"))
        )
        menu_button.click()
        time.sleep(1)

        one_hour_button = WebDriverWait(driver, 10).until(
            EC.element_to_be_clickable((By.XPATH,
                "/html/body/div[1]/div/div[3]/span/div/div/div[1]/div/div/cq-menu[1]/cq-menu-dropdown/cq-item[8]"))
        )
        one_hour_button.click()
        print("[CHART] 1시간봉 선택 완료!")
        time.sleep(2)

        indicator_menu = WebDriverWait(driver, 15).until(
            EC.presence_of_element_located((By.XPATH,
                "/html/body/div[1]/div/div[3]/span/div/div/div[1]/div/div/cq-menu[3]"))
        )
        driver.execute_script("arguments[0].click();", indicator_menu)
        time.sleep(2)

        indicator_item = WebDriverWait(driver, 15).until(
            EC.presence_of_element_located((By.XPATH,
                "/html/body/div[1]/div/div[3]/span/div/div/div[1]/div/div/cq-menu[3]/cq-menu-dropdown/cq-scroll/cq-studies/cq-studies-content/cq-item[14]"))
        )
        driver.execute_script("arguments[0].click();", indicator_item)
        print("[CHART] 지표 추가 완료!")
        time.sleep(2)

        filename = os.path.join(os.path.dirname(os.path.abspath(__file__)), "upbit_btc_chart.png")
        driver.save_screenshot(filename)
        print(f"[CHART] 캡쳐 완료 → {filename}")
        return filename

    except Exception as e:
        print(f"[CHART ERROR] {e}")
        return None
    finally:
        driver.quit()


# ============================================================
# 2. 투자 현황 조회
# ============================================================
def get_investment_status(upbit):
    try:
        balances = upbit.get_balances()

        if not isinstance(balances, list):
            print(f"[INVESTMENT WARNING] 잘못된 반환값: {balances}")
            raise ValueError("get_balances() 반환값이 list가 아닙니다")

        result = {
            'KRW': {'balance': 0.0, 'locked': 0.0},
            'BTC': {'balance': 0.0, 'locked': 0.0, 'avg_buy_price': 0.0}
        }
        for b in balances:
            if not isinstance(b, dict):
                continue
            if b.get('currency') == 'KRW':
                result['KRW'] = {
                    'balance': float(b.get('balance', 0)),
                    'locked':  float(b.get('locked',  0))
                }
            elif b.get('currency') == 'BTC':
                result['BTC'] = {
                    'balance':       float(b.get('balance',       0)),
                    'locked':        float(b.get('locked',        0)),
                    'avg_buy_price': float(b.get('avg_buy_price', 0))
                }
        return result

    except Exception as e:
        print(f"[INVESTMENT ERROR] {e}")
        return {
            'KRW': {'balance': 0.0, 'locked': 0.0},
            'BTC': {'balance': 0.0, 'locked': 0.0, 'avg_buy_price': 0.0}
        }


# ============================================================
# 3. 호가 데이터 조회
# ============================================================
def get_orderbook_data():
    try:
        orderbook = pyupbit.get_orderbook(ticker="KRW-BTC")
        if isinstance(orderbook, list) and len(orderbook) > 0:
            data = orderbook[0]
        elif isinstance(orderbook, dict):
            data = orderbook
        else:
            return {}

        return {
            'timestamp':       data.get('timestamp'),
            'total_ask_size':  data.get('total_ask_size'),
            'total_bid_size':  data.get('total_bid_size'),
            'orderbook_units': data.get('orderbook_units', [])[:5]
        }
    except Exception as e:
        print(f"[ORDERBOOK ERROR] {e}")
        return {}


# ============================================================
# 4. 보조지표 추가
# ============================================================
def add_indicators(df):
    df = dropna(df)

    macd = MACD(close=df['close'])
    df['macd']        = macd.macd()
    df['macd_signal'] = macd.macd_signal()
    df['macd_diff']   = macd.macd_diff()
    df['sma_20']      = SMAIndicator(close=df['close'], window=20).sma_indicator()
    df['ema_20']      = EMAIndicator(close=df['close'], window=20).ema_indicator()

    df['rsi']         = RSIIndicator(close=df['close'], window=14).rsi()
    stoch             = StochasticOscillator(
        high=df['high'], low=df['low'], close=df['close']
    )
    df['stoch_k']     = stoch.stoch()
    df['stoch_d']     = stoch.stoch_signal()

    bb = BollingerBands(close=df['close'], window=20)
    df['bb_upper']    = bb.bollinger_hband()
    df['bb_middle']   = bb.bollinger_mavg()
    df['bb_lower']    = bb.bollinger_lband()
    df['atr']         = AverageTrueRange(
        high=df['high'], low=df['low'], close=df['close'], window=14
    ).average_true_range()

    df['obv'] = OnBalanceVolumeIndicator(
        close=df['close'], volume=df['volume']
    ).on_balance_volume()

    return df


# ============================================================
# 5. 차트 데이터 조회
# ============================================================
def get_chart_data():
    try:
        df_daily = pyupbit.get_ohlcv("KRW-BTC", interval="day", count=50)
        df_daily = add_indicators(df_daily)
        df_daily = df_daily.tail(30)
        df_daily.index = df_daily.index.astype(str)

        df_hourly = pyupbit.get_ohlcv("KRW-BTC", interval="minute60", count=24)
        df_hourly = add_indicators(df_hourly)
        df_hourly.index = df_hourly.index.astype(str)

        return {
            'daily':  df_daily.to_json(orient='index'),
            'hourly': df_hourly.to_json(orient='index')
        }
    except Exception as e:
        print(f"[CHART DATA ERROR] {e}")
        return {}


# ============================================================
# 6. 공포/탐욕 지수 조회
# ============================================================
def get_fear_and_greed_index(limit=30):
    try:
        url = f"https://api.alternative.me/fng/?limit={limit}"
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        return [
            {
                'value':          int(item['value']),
                'classification': item['value_classification'],
                'timestamp':      item['timestamp']
            }
            for item in response.json().get('data', [])
        ]
    except Exception as e:
        print(f"[FEAR&GREED ERROR] {e}")
        return []


# ============================================================
# 7. 비트코인 뉴스 조회 (SerpAPI)
# ============================================================
def get_bitcoin_news(num_results=5):
    serpapi_key = os.getenv("SERPAPI_API_KEY")
    if not serpapi_key:
        return []

    try:
        response = requests.get(
            "https://serpapi.com/search.json",
            params={
                "engine": "google_news", "q": "bitcoin OR BTC",
                "gl": "us", "hl": "en", "api_key": serpapi_key
            },
            timeout=15
        )
        response.raise_for_status()
        headlines = []
        for item in response.json().get("news_results", [])[:num_results]:
            title = item.get("highlight", {}).get("title") or item.get("title", "")
            date  = item.get("highlight", {}).get("date", "") or item.get("date", "")
            if title:
                headlines.append({"title": title, "date": date})
        return headlines
    except Exception as e:
        print(f"[NEWS ERROR] {e}")
        return []


# ============================================================
# 8. 유튜브 URL → video ID 추출
# ============================================================
def extract_video_id(url):
    try:
        parsed = urlparse(url)
        if parsed.netloc == "youtu.be":
            return parsed.path.lstrip("/")
        if parsed.netloc in ("www.youtube.com", "youtube.com"):
            if parsed.path == "/watch":
                return parse_qs(parsed.query).get("v", [None])[0]
            if parsed.path.startswith("/shorts/"):
                return parsed.path.split("/shorts/")[1]
        if len(url.strip()) == 11:
            return url.strip()
        return None
    except Exception as e:
        print(f"[URL PARSE ERROR] {e}")
        return None


# ============================================================
# 9. 유튜브 자막 추출
# ============================================================
def get_youtube_transcript(video_ids, languages=['ko', 'en']):
    if isinstance(video_ids, str):
        video_ids = [video_ids]

    ytt_api = YouTubeTranscriptApi()
    results = []
    for video_id in video_ids:
        try:
            fetched   = ytt_api.fetch(video_id, languages=languages)
            full_text = " ".join([s.text for s in fetched])
            if len(full_text) > 3000:
                full_text = full_text[:3000] + "... (truncated)"
            results.append({"video_id": video_id, "transcript": full_text})
        except Exception as e:
            print(f"[YOUTUBE ERROR] video_id: {video_id} → {e}")
            results.append({"video_id": video_id, "transcript": None})
    return results


# ============================================================
# 10. AI 트레이딩 메인 함수
# ============================================================
def ai_trading():
    access = os.getenv("UPBIT_ACCESS_KEY")
    secret = os.getenv("UPBIT_SECRET_KEY")
    upbit  = pyupbit.Upbit(access, secret)

    cycle_timestamp = datetime.now().isoformat()
    print(f"\n========== AI Trading Cycle Start ({cycle_timestamp}) ==========")

    # ── 데이터 수집 ────────────────────────────────────────────
    print("[1] 차트 캡쳐 중...")
    chart_image_path = capture_upbit_chart()

    print("[2] 투자 현황 조회 중...")
    investment_status = get_investment_status(upbit)
    print(json.dumps(investment_status, indent=2, ensure_ascii=False))

    print("[3] 호가 데이터 조회 중...")
    orderbook_data = get_orderbook_data()

    print("[4] 차트 데이터 조회 중...")
    chart_data = get_chart_data()

    print("[5] 공포/탐욕 지수 조회 중...")
    fear_greed = get_fear_and_greed_index(limit=30)

    print("[6] 비트코인 뉴스 조회 중...")
    news = get_bitcoin_news(num_results=5)
    for i, n in enumerate(news, 1):
        print(f"  [{i}] {n['title']} ({n['date']})")

    print("[7] 유튜브 자막 추출 중...")
    youtube_urls      = ["https://www.youtube.com/watch?v=3XbtEX3jUv4"]
    youtube_video_ids = [
        vid for url in youtube_urls
        if (vid := extract_video_id(url)) is not None
    ]
    youtube_transcripts = get_youtube_transcript(youtube_video_ids, languages=['ko', 'en'])
    wonyotti_transcript = (
        youtube_transcripts[0].get("transcript")
        if youtube_transcripts and youtube_transcripts[0].get("transcript")
        else "Transcript not available."
    )

    print("[BTC] 현재가 조회 중...")
    btc_krw_price: float = pyupbit.get_current_price("KRW-BTC") or 0.0
    print(f"[BTC] 현재가: {btc_krw_price:,.0f}원")

    krw_balance       = investment_status['KRW']['balance']
    btc_balance       = investment_status['BTC']['balance']
    btc_avg_buy_price = investment_status['BTC']['avg_buy_price']

    # ── 과거 교훈 조회 → system prompt에 삽입 ─────────────────
    print("[DB] 과거 교훈 조회 중...")
    latest_lessons = get_latest_lessons()
    print(f"[DB] 교훈 조회 완료:\n{latest_lessons[:100]}...")

    # ── 이미지 base64 인코딩 ───────────────────────────────────
    base64_image = None
    if chart_image_path:
        try:
            with open(chart_image_path, "rb") as f:
                base64_image = base64.b64encode(f.read()).decode("utf-8")
            print("[IMAGE] 차트 이미지 인코딩 완료")
        except Exception as e:
            print(f"[IMAGE ERROR] {e}")

    # ── AI 분석 ────────────────────────────────────────────────
    combined_data = {
        "investment_status":    investment_status,
        "orderbook":            orderbook_data,
        "chart_data":           chart_data,
        "fear_and_greed_index": fear_greed,
        "news":                 news
    }

    print("[8] AI 분석 중...")
    client = OpenAI()

    system_prompt = """You are a Bitcoin trading expert AI that strictly follows the trading philosophy and method of Wonyotti (원요티), a legendary Korean Bitcoin trader.

## Wonyotti's Trading Transcript
{wonyotti_transcript}

## Wonyotti's Core Trading Principles
- Read overall market flow, not short-term fluctuations
- Focus on major support and resistance levels
- Value patience — wait for the right moment
- Manage risk strictly, never over-invest
- Read candlestick patterns and volume together
- Avoid trading during uncertain market conditions

## ⭐ Lessons from Previous Trading Cycles (MUST REFLECT)
These are lessons learned from past mistakes and successes.
You MUST actively incorporate these into your current decision:

{latest_lessons}

## Your Task
Based on ALL data provided AND the lessons above,
make a trading decision AS IF you were Wonyotti himself.

- decision: "buy", "sell", or "hold"
- reason: explain in Korean, explicitly mentioning how you reflected the past lessons
- percentage: 0~100
  * buy  → % of KRW balance to use
  * sell → % of BTC balance to use
  * hold → always 0""".format(
        wonyotti_transcript=wonyotti_transcript,
        latest_lessons=latest_lessons
    )

    user_content = [
        {"type": "text", "text": json.dumps(combined_data, ensure_ascii=False)}
    ]
    if base64_image:
        user_content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{base64_image}", "detail": "high"}
        })

    completion = client.beta.chat.completions.parse(
        model="gpt-4o",
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": user_content}
        ],
        response_format=TradingDecision,
        max_completion_tokens=1000
    )

    message       = completion.choices[0].message
    finish_reason = completion.choices[0].finish_reason

    if finish_reason == "length":
        print("[WARNING] 응답 잘림!")
        forced = TradingDecision(decision="hold", reason="AI 응답 잘림", percentage=0)
        row_id = save_trading_log(
            cycle_timestamp, "hold", 0, "AI 응답 잘림",
            btc_balance, krw_balance, btc_avg_buy_price, btc_krw_price
        )
        generate_reflection(client, row_id, forced, btc_krw_price, investment_status, fear_greed, news)
        return

    if message.refusal:
        print(f"[AI REFUSAL] {message.refusal}")
        forced = TradingDecision(decision="hold", reason=message.refusal, percentage=0)
        row_id = save_trading_log(
            cycle_timestamp, "hold", 0, message.refusal,
            btc_balance, krw_balance, btc_avg_buy_price, btc_krw_price
        )
        generate_reflection(client, row_id, forced, btc_krw_price, investment_status, fear_greed, news)
        return

    result: TradingDecision = message.parsed
    decision   = result.decision
    reason     = result.reason
    percentage = result.percentage

    print(f"\n[AI DECISION] {decision.upper()}")
    print(f"[PERCENTAGE] {percentage}%")
    print(f"[REASON] {reason}")

    # ── 매매 실행 ──────────────────────────────────────────────
    UPBIT_MIN_ORDER_KRW = 5000

    if decision == "buy":
        buy_amount = krw_balance * (percentage / 100) * 0.9995
        if buy_amount >= UPBIT_MIN_ORDER_KRW:
            order = upbit.buy_market_order("KRW-BTC", buy_amount)
            print(f"[BUY ORDER] {percentage}% ({buy_amount:,.0f}원) → {order}")
        else:
            print(f"[BUY SKIP] 금액 부족 ({buy_amount:,.0f}원)")

    elif decision == "sell":
        sell_amount = btc_balance * (percentage / 100)
        btc_value   = sell_amount * btc_krw_price
        if btc_value >= UPBIT_MIN_ORDER_KRW:
            order = upbit.sell_market_order("KRW-BTC", sell_amount)
            print(f"[SELL ORDER] {percentage}% ({sell_amount:.8f} BTC) → {order}")
        else:
            print(f"[SELL SKIP] 금액 부족 ({btc_value:,.0f}원)")

    else:
        print(f"[HOLD] {reason}")

    # ── DB 저장 (매매 실행 후) ─────────────────────────────────
    row_id = save_trading_log(
        timestamp         = cycle_timestamp,
        decision          = decision,
        percentage        = percentage,
        reason            = reason,
        btc_balance       = btc_balance,
        krw_balance       = krw_balance,
        btc_avg_buy_price = btc_avg_buy_price,
        btc_krw_price     = btc_krw_price
    )

    # ── 반성 일기 생성 (매매 저장 후 즉시) ────────────────────
    generate_reflection(
        client            = client,
        current_log_id    = row_id,
        current_decision  = result,
        btc_krw_price     = btc_krw_price,
        investment_status = investment_status,
        fear_greed        = fear_greed,
        news              = news
    )

    # ── 최근 이력 출력 ─────────────────────────────────────────
    print_recent_logs(limit=5)
    print(f"========== AI Trading Cycle End ==========\n")


# ============================================================
# 11. 메인 루프
# ============================================================
init_db()
ai_trading()

# if __name__ == "__main__":
#     init_db()
#     print("=== Bitcoin AI Auto-Trading Bot Started ===")
#     INTERVAL_SECONDS = 60 * 60
#     MAX_RETRIES = 3
#     while True:
#         for attempt in range(1, MAX_RETRIES + 1):
#             try:
#                 ai_trading()
#                 break
#             except Exception as e:
#                 print(f"[ERROR] 시도 {attempt}/{MAX_RETRIES}: {e}")
#                 if attempt < MAX_RETRIES:
#                     print("[RETRY] 30초 후 재시도...")
#                     time.sleep(30)
#                 else:
#                     print("[FATAL] 최대 재시도 횟수 초과")
#         next_run = time.strftime('%H:%M:%S', time.localtime(time.time() + INTERVAL_SECONDS))
#         print(f"\n[SLEEP] 1시간 대기 중... (다음 실행: {next_run})\n")
#         time.sleep(INTERVAL_SECONDS)
