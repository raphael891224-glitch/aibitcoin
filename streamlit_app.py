import streamlit as st
import sqlite3
import pandas as pd
import plotly.graph_objects as go
import plotly.express as px
from datetime import datetime
import os

# ============================================================
# 페이지 설정
# ============================================================
st.set_page_config(
    page_title="Bitcoin AI Trading Dashboard",
    page_icon="₿",
    layout="wide",
    initial_sidebar_state="expanded"
)

# ============================================================
# CSS 스타일
# ============================================================
st.markdown("""
<style>
    .metric-card {
        background: linear-gradient(135deg, #1e1e2e, #2a2a3e);
        border: 1px solid #3a3a5c;
        border-radius: 12px;
        padding: 20px;
        text-align: center;
    }
    .metric-value {
        font-size: 28px;
        font-weight: bold;
        color: #e0e0ff;
    }
    .metric-label {
        font-size: 13px;
        color: #888aaa;
        margin-top: 4px;
    }
    .buy-badge {
        background: #1a4a2e;
        color: #4ade80;
        padding: 4px 12px;
        border-radius: 20px;
        font-weight: bold;
        font-size: 13px;
    }
    .sell-badge {
        background: #4a1a1a;
        color: #f87171;
        padding: 4px 12px;
        border-radius: 20px;
        font-weight: bold;
        font-size: 13px;
    }
    .hold-badge {
        background: #3a3a1a;
        color: #fbbf24;
        padding: 4px 12px;
        border-radius: 20px;
        font-weight: bold;
        font-size: 13px;
    }
    .reflection-box {
        background: #1a1a2e;
        border-left: 4px solid #6366f1;
        border-radius: 8px;
        padding: 16px;
        margin: 8px 0;
        font-size: 14px;
        line-height: 1.7;
        color: #c8c8e8;
    }
    .lessons-box {
        background: #1a2e1a;
        border-left: 4px solid #4ade80;
        border-radius: 8px;
        padding: 16px;
        margin: 8px 0;
        font-size: 14px;
        line-height: 1.7;
        color: #c8e8c8;
    }
    .score-high   { color: #4ade80; font-weight: bold; font-size: 20px; }
    .score-mid    { color: #fbbf24; font-weight: bold; font-size: 20px; }
    .score-low    { color: #f87171; font-weight: bold; font-size: 20px; }
    .section-title {
        font-size: 18px;
        font-weight: bold;
        color: #a5b4fc;
        margin: 24px 0 12px 0;
        border-bottom: 1px solid #3a3a5c;
        padding-bottom: 8px;
    }
</style>
""", unsafe_allow_html=True)


# ============================================================
# DB 연결 및 데이터 로드
# ============================================================
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trading_log.db")

@st.cache_data(ttl=60)  # 60초마다 자동 갱신
def load_data() -> pd.DataFrame:
    """trading_log 전체 데이터 로드"""
    try:
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql_query("""
            SELECT
                id,
                timestamp,
                decision,
                percentage,
                reason,
                btc_balance,
                krw_balance,
                btc_avg_buy_price,
                btc_krw_price,
                reflection,
                reflection_score,
                lessons
            FROM trading_log
            ORDER BY id DESC
        """, conn)
        conn.close()

        # 타입 변환
        df['timestamp']         = pd.to_datetime(df['timestamp'])
        df['btc_balance']       = pd.to_numeric(df['btc_balance'],       errors='coerce').fillna(0)
        df['krw_balance']       = pd.to_numeric(df['krw_balance'],       errors='coerce').fillna(0)
        df['btc_avg_buy_price'] = pd.to_numeric(df['btc_avg_buy_price'], errors='coerce').fillna(0)
        df['btc_krw_price']     = pd.to_numeric(df['btc_krw_price'],     errors='coerce').fillna(0)
        df['reflection_score']  = pd.to_numeric(df['reflection_score'],  errors='coerce')
        df['percentage']        = pd.to_numeric(df['percentage'],        errors='coerce').fillna(0)

        # 파생 컬럼
        df['total_value_krw'] = df['krw_balance'] + (df['btc_balance'] * df['btc_krw_price'])
        df['profit_loss_pct'] = (
            (df['btc_krw_price'] - df['btc_avg_buy_price'])
            / df['btc_avg_buy_price'].replace(0, float('nan')) * 100
        )

        return df
    except Exception as e:
        st.error(f"DB 연결 오류: {e}\n\nDB 경로: {DB_PATH}")
        return pd.DataFrame()


def get_decision_badge(decision: str) -> str:
    badges = {
        "buy":  '<span class="buy-badge">▲ BUY</span>',
        "sell": '<span class="sell-badge">▼ SELL</span>',
        "hold": '<span class="hold-badge">◆ HOLD</span>',
    }
    return badges.get(str(decision).lower(), decision)


def get_score_class(score) -> str:
    if pd.isna(score):
        return "score-mid"
    if score >= 70:
        return "score-high"
    if score >= 40:
        return "score-mid"
    return "score-low"


# ============================================================
# 사이드바
# ============================================================
with st.sidebar:
    st.title("₿ AI Trading Dashboard")
    st.markdown("---")

    df_all = load_data()

    if not df_all.empty:
        st.markdown("### 📊 데이터 현황")
        st.metric("전체 사이클 수",  f"{len(df_all)}회")
        st.metric("최초 기록",       df_all['timestamp'].min().strftime("%Y-%m-%d"))
        st.metric("최근 기록",       df_all['timestamp'].max().strftime("%Y-%m-%d %H:%M"))

        st.markdown("---")
        st.markdown("### 🔍 필터")

        # 결정 필터
        decision_filter = st.multiselect(
            "매매 결정",
            options=["buy", "sell", "hold"],
            default=["buy", "sell", "hold"]
        )

        # 날짜 범위 필터
        min_date = df_all['timestamp'].min().date()
        max_date = df_all['timestamp'].max().date()
        date_range = st.date_input(
            "날짜 범위",
            value=(min_date, max_date),
            min_value=min_date,
            max_value=max_date
        )

        # 조회 건수
        view_limit = st.slider("상세 이력 조회 건수", 5, 50, 20)

        st.markdown("---")
        if st.button("🔄 데이터 새로고침", use_container_width=True):
            st.cache_data.clear()
            st.rerun()
    else:
        st.warning("데이터가 없습니다.\n\nDB 파일 경로를 확인하세요.")
        st.code(DB_PATH)


# ============================================================
# 메인 화면
# ============================================================
st.title("₿ Bitcoin AI Trading Dashboard")
st.caption(f"DB 경로: {DB_PATH}  |  마지막 업데이트: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

if df_all.empty:
    st.warning("표시할 데이터가 없습니다. 자동매매 봇을 먼저 실행해 주세요.")
    st.stop()

# ── 필터 적용 ─────────────────────────────────────────────────
df = df_all[df_all['decision'].isin(decision_filter)].copy()
if len(date_range) == 2:
    df = df[
        (df['timestamp'].dt.date >= date_range[0]) &
        (df['timestamp'].dt.date <= date_range[1])
    ]


# ============================================================
# 섹션 1 : 핵심 요약 지표 (KPI)
# ============================================================
st.markdown('<div class="section-title">📈 핵심 요약</div>', unsafe_allow_html=True)

latest = df_all.iloc[0]  # 가장 최근 행

total_value   = latest['total_value_krw']
btc_price     = latest['btc_krw_price']
avg_buy_price = latest['btc_avg_buy_price']
profit_pct    = latest['profit_loss_pct']

# 총 평가금액 변화 (직전 대비)
prev_value  = df_all.iloc[1]['total_value_krw'] if len(df_all) > 1 else total_value
value_delta = total_value - prev_value

col1, col2, col3, col4, col5 = st.columns(5)

with col1:
    st.metric(
        label="💰 총 평가금액",
        value=f"₩{total_value:,.0f}",
        delta=f"₩{value_delta:+,.0f}"
    )
with col2:
    st.metric(
        label="₿ BTC 현재가",
        value=f"₩{btc_price:,.0f}"
    )
with col3:
    st.metric(
        label="📊 평균 매수가",
        value=f"₩{avg_buy_price:,.0f}" if avg_buy_price > 0 else "미보유"
    )
with col4:
    profit_str = f"{profit_pct:+.2f}%" if pd.notna(profit_pct) and avg_buy_price > 0 else "N/A"
    st.metric(
        label="📉 BTC 수익률",
        value=profit_str
    )
with col5:
    buy_cnt  = len(df_all[df_all['decision'] == 'buy'])
    sell_cnt = len(df_all[df_all['decision'] == 'sell'])
    hold_cnt = len(df_all[df_all['decision'] == 'hold'])
    st.metric(
        label="🔢 결정 분포",
        value=f"B:{buy_cnt} S:{sell_cnt} H:{hold_cnt}"
    )


# ============================================================
# 섹션 2 : 차트
# ============================================================
st.markdown('<div class="section-title">📊 차트 분석</div>', unsafe_allow_html=True)

chart_tab1, chart_tab2, chart_tab3 = st.tabs(["💹 총 평가금액 추이", "₿ BTC 가격 + 매매 시점", "🧠 AI 자기평가 점수"])

df_chart = df.sort_values('timestamp')  # 차트는 오름차순

# ── 탭 1: 총 평가금액 추이 ─────────────────────────────────
with chart_tab1:
    fig1 = go.Figure()
    fig1.add_trace(go.Scatter(
        x=df_chart['timestamp'],
        y=df_chart['total_value_krw'],
        mode='lines+markers',
        name='총 평가금액',
        line=dict(color='#6366f1', width=2),
        marker=dict(size=5),
        fill='tozeroy',
        fillcolor='rgba(99,102,241,0.1)',
        hovertemplate='%{x}<br>₩%{y:,.0f}<extra></extra>'
    ))
    fig1.update_layout(
        template='plotly_dark',
        height=400,
        xaxis_title="시간",
        yaxis_title="평가금액 (KRW)",
        hovermode='x unified',
        margin=dict(l=0, r=0, t=20, b=0)
    )
    st.plotly_chart(fig1, use_container_width=True)

# ── 탭 2: BTC 가격 + 매매 시점 ────────────────────────────
with chart_tab2:
    fig2 = go.Figure()

    # BTC 가격선
    fig2.add_trace(go.Scatter(
        x=df_chart['timestamp'],
        y=df_chart['btc_krw_price'],
        mode='lines',
        name='BTC 가격',
        line=dict(color='#f59e0b', width=2),
        hovertemplate='%{x}<br>₩%{y:,.0f}<extra></extra>'
    ))

    # 매수 시점
    df_buy = df_chart[df_chart['decision'] == 'buy']
    if not df_buy.empty:
        fig2.add_trace(go.Scatter(
            x=df_buy['timestamp'],
            y=df_buy['btc_krw_price'],
            mode='markers',
            name='BUY',
            marker=dict(symbol='triangle-up', size=14, color='#4ade80'),
            hovertemplate='BUY %{x}<br>₩%{y:,.0f}<extra></extra>'
        ))

    # 매도 시점
    df_sell = df_chart[df_chart['decision'] == 'sell']
    if not df_sell.empty:
        fig2.add_trace(go.Scatter(
            x=df_sell['timestamp'],
            y=df_sell['btc_krw_price'],
            mode='markers',
            name='SELL',
            marker=dict(symbol='triangle-down', size=14, color='#f87171'),
            hovertemplate='SELL %{x}<br>₩%{y:,.0f}<extra></extra>'
        ))

    # 평균 매수가 라인
    if avg_buy_price > 0:
        fig2.add_hline(
            y=avg_buy_price,
            line_dash="dash",
            line_color="#a78bfa",
            annotation_text=f"평균매수가 ₩{avg_buy_price:,.0f}",
            annotation_position="bottom right"
        )

    fig2.update_layout(
        template='plotly_dark',
        height=400,
        xaxis_title="시간",
        yaxis_title="BTC 가격 (KRW)",
        hovermode='x unified',
        margin=dict(l=0, r=0, t=20, b=0)
    )
    st.plotly_chart(fig2, use_container_width=True)

# ── 탭 3: AI 자기평가 점수 ────────────────────────────────
with chart_tab3:
    df_score = df_chart[df_chart['reflection_score'].notna()]

    if df_score.empty:
        st.info("아직 반성 일기 데이터가 없습니다.")
    else:
        fig3 = go.Figure()

        # 점수 색상 매핑
        colors = df_score['reflection_score'].apply(
            lambda s: '#4ade80' if s >= 70 else ('#fbbf24' if s >= 40 else '#f87171')
        )

        fig3.add_trace(go.Bar(
            x=df_score['timestamp'],
            y=df_score['reflection_score'],
            name='자기평가 점수',
            marker_color=colors,
            hovertemplate='%{x}<br>점수: %{y}점<extra></extra>'
        ))

        # 평균선
        avg_score = df_score['reflection_score'].mean()
        fig3.add_hline(
            y=avg_score,
            line_dash="dash",
            line_color="#a78bfa",
            annotation_text=f"평균 {avg_score:.1f}점"
        )

        fig3.update_layout(
            template='plotly_dark',
            height=400,
            yaxis=dict(range=[0, 100]),
            xaxis_title="시간",
            yaxis_title="자기평가 점수",
            margin=dict(l=0, r=0, t=20, b=0)
        )
        st.plotly_chart(fig3, use_container_width=True)


# ============================================================
# 섹션 3 : 통계 요약
# ============================================================
st.markdown('<div class="section-title">📋 통계 요약</div>', unsafe_allow_html=True)

stat_col1, stat_col2 = st.columns(2)

# ── 결정 분포 파이 차트 ───────────────────────────────────
with stat_col1:
    decision_counts = df['decision'].value_counts()
    fig_pie = px.pie(
        values=decision_counts.values,
        names=decision_counts.index,
        color=decision_counts.index,
        color_discrete_map={'buy': '#4ade80', 'sell': '#f87171', 'hold': '#fbbf24'},
        title="매매 결정 분포",
        hole=0.4
    )
    fig_pie.update_layout(
        template='plotly_dark',
        height=300,
        margin=dict(l=0, r=0, t=40, b=0)
    )
    st.plotly_chart(fig_pie, use_container_width=True)

# ── 반성 점수 분포 히스토그램 ─────────────────────────────
with stat_col2:
    df_score_hist = df[df['reflection_score'].notna()]
    if not df_score_hist.empty:
        fig_hist = px.histogram(
            df_score_hist,
            x='reflection_score',
            nbins=10,
            title="AI 자기평가 점수 분포",
            color_discrete_sequence=['#6366f1']
        )
        fig_hist.update_layout(
            template='plotly_dark',
            height=300,
            xaxis_title="점수",
            yaxis_title="빈도",
            margin=dict(l=0, r=0, t=40, b=0)
        )
        st.plotly_chart(fig_hist, use_container_width=True)
    else:
        st.info("반성 점수 데이터가 없습니다.")


# ============================================================
# 섹션 4 : 매매 상세 이력
# ============================================================
st.markdown('<div class="section-title">📝 매매 상세 이력</div>', unsafe_allow_html=True)

df_view = df.head(view_limit)

for _, row in df_view.iterrows():
    ts        = row['timestamp'].strftime("%Y-%m-%d %H:%M")
    decision  = str(row['decision']).lower()
    pct       = int(row['percentage'])
    krw       = row['krw_balance']
    btc       = row['btc_balance']
    cur_price = row['btc_krw_price']
    avg_price = row['btc_avg_buy_price']
    total     = row['total_value_krw']
    score     = row['reflection_score']
    reason    = row['reason']    or ""
    reflection= row['reflection'] or ""
    lessons   = row['lessons']   or ""

    profit_str = (
        f"{((cur_price - avg_price) / avg_price * 100):+.2f}%"
        if avg_price > 0 and btc > 0 else "N/A"
    )

    score_str = (
        f"{int(score)}점"
        if pd.notna(score) else "반성 미작성"
    )

    with st.expander(
        f"{ts}  |  {decision.upper()} {pct}%  |  "
        f"총평가 ₩{total:,.0f}  |  수익률 {profit_str}  |  자기평가 {score_str}",
        expanded=False
    ):
        detail_col1, detail_col2 = st.columns(2)

        with detail_col1:
            st.markdown("**💼 포트폴리오**")
            st.markdown(f"""
| 항목 | 값 |
|------|-----|
| KRW 잔고 | ₩{krw:,.0f} |
| BTC 보유량 | {btc:.8f} BTC |
| BTC 현재가 | ₩{cur_price:,.0f} |
| 평균 매수가 | ₩{avg_price:,.0f} |
| 총 평가금액 | ₩{total:,.0f} |
| 수익률 | {profit_str} |
            """)

        with detail_col2:
            st.markdown("**🤖 AI 결정**")
            st.markdown(
                f"결정: {get_decision_badge(decision)} **{pct}%**",
                unsafe_allow_html=True
            )
            st.markdown(f"**판단 이유:**")
            st.markdown(
                f'<div class="reflection-box">{reason}</div>',
                unsafe_allow_html=True
            )

        # 반성 일기
        if reflection:
            st.markdown("**🪞 AI 반성 일기**")
            score_class = get_score_class(score)
            st.markdown(
                f'자기평가: <span class="{score_class}">{score_str}</span>',
                unsafe_allow_html=True
            )
            st.markdown(
                f'<div class="reflection-box">{reflection}</div>',
                unsafe_allow_html=True
            )

        # 핵심 교훈
        if lessons:
            st.markdown("**💡 핵심 교훈 (다음 사이클 반영)**")
            st.markdown(
                f'<div class="lessons-box">{lessons}</div>',
                unsafe_allow_html=True
            )


# ============================================================
# 섹션 5 : 원본 데이터 테이블
# ============================================================
st.markdown('<div class="section-title">🗃️ 원본 데이터</div>', unsafe_allow_html=True)

with st.expander("전체 데이터 테이블 보기", expanded=False):
    display_df = df[[
        'id', 'timestamp', 'decision', 'percentage',
        'krw_balance', 'btc_balance', 'btc_avg_buy_price',
        'btc_krw_price', 'total_value_krw', 'profit_loss_pct',
        'reflection_score'
    ]].copy()

    display_df.columns = [
        'ID', '시간', '결정', '비율(%)',
        'KRW잔고', 'BTC보유량', '평균매수가',
        'BTC현재가', '총평가금액', '수익률(%)',
        '자기평가'
    ]

    # 숫자 포맷
    for col in ['KRW잔고', '평균매수가', 'BTC현재가', '총평가금액']:
        display_df[col] = display_df[col].apply(
            lambda x: f"₩{x:,.0f}" if pd.notna(x) else "-"
        )
    display_df['수익률(%)'] = display_df['수익률(%)'].apply(
        lambda x: f"{x:+.2f}%" if pd.notna(x) else "-"
    )
    display_df['자기평가'] = display_df['자기평가'].apply(
        lambda x: f"{int(x)}점" if pd.notna(x) else "-"
    )

    st.dataframe(display_df, use_container_width=True, hide_index=True)

    # CSV 다운로드
    csv = df.to_csv(index=False).encode('utf-8-sig')
    st.download_button(
        label="📥 CSV 다운로드",
        data=csv,
        file_name=f"trading_log_{datetime.now().strftime('%Y%m%d_%H%M')}.csv",
        mime='text/csv'
    )
#streamlit run streamlit_app.py